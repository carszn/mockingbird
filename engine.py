"""Mockingbird engine: knowledge base (RAG), client role-play, coaching hints, and the grounded scorecard.

Flow
  kb/*.md|pdf -> sections/pages -> OpenAI embeddings -> index/ (numpy cosine search)
  Meeting:   persona prompt (+ hidden facts, trust rules) -> streamed client reply -> [[trust=NN]] tag parsed
  Hint:      transcript + retrieved playbook sections -> one-sentence coaching nudge
  Scorecard: transcript + persona rubric + retrieved playbook sections -> JSON -> score computed in code
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Iterator

import numpy as np

ROOT = Path(__file__).parent
KB_DIR = ROOT / "kb"
INDEX_DIR = ROOT / "index"
KB_EXTS = {".md", ".txt", ".pdf"}
CHUNK_CHARS = 1500
CHUNK_OVERLAP = 200
EMBED_BATCH = 96
SKILLS = ["Discovery", "Empathy & rapport", "Clarity", "Compliance & ethics", "Next steps"]


# --------------------------------------------------------------------------- #
# OpenAI call helper: drops parameters a given model doesn't support
# --------------------------------------------------------------------------- #
def chat(client, model: str, messages: list[dict], *, stream: bool = False, max_tokens: int = 1500,
         effort: str | None = None, json_mode: bool = False):
    import openai
    kwargs = dict(model=model, messages=messages, stream=stream, max_completion_tokens=max_tokens)
    if effort:
        kwargs["reasoning_effort"] = effort
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    for _ in range(4):
        try:
            return client.chat.completions.create(**kwargs)
        except openai.BadRequestError as e:
            msg = str(e)
            if "max_completion_tokens" in msg and "max_completion_tokens" in kwargs:
                kwargs["max_tokens"] = kwargs.pop("max_completion_tokens")
            elif "reasoning" in msg and "reasoning_effort" in kwargs:
                kwargs.pop("reasoning_effort")
            elif "response_format" in msg and "response_format" in kwargs:
                kwargs.pop("response_format")
            else:
                raise
    return client.chat.completions.create(**kwargs)


def text_of(resp) -> str:
    return (resp.choices[0].message.content or "").strip()


# --------------------------------------------------------------------------- #
# Knowledge base
# --------------------------------------------------------------------------- #
def clean(text: str) -> str:
    text = text.replace("\x00", " ")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def doc_title(path: Path) -> str:
    stem = re.sub(r"^\d+[_\-\s]*", "", path.stem)
    return re.sub(r"\s+", " ", stem.replace("_", " ")).strip()


def kb_files(kb_dir: Path = KB_DIR) -> list[Path]:
    if not kb_dir.exists():
        return []
    return sorted(p for p in kb_dir.iterdir()
                  if p.is_file() and p.suffix.lower() in KB_EXTS and not p.name.startswith("."))


def split_text(text: str, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    if len(text) <= size:
        return [text] if text else []
    out, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            window = text[start + int(size * 0.6): end]
            for sep in ("\n\n", ". ", "\n", " "):
                cut = window.rfind(sep)
                if cut != -1:
                    end = start + int(size * 0.6) + cut + len(sep)
                    break
        if text[start:end].strip():
            out.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return out


def docs_of(path: Path) -> list[tuple[str, list[tuple[str, str]]]]:
    """[(doc_title, [(locator, text)])].
    Markdown: each '# Title' starts a document (so one file can hold the whole playbook) and each
    '## Heading' is a section. PDFs: one document, split by page."""
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        pages = []
        for i, page in enumerate(PdfReader(str(path)).pages, start=1):
            try:
                pages.append((f"p. {i}", clean(page.extract_text() or "")))
            except Exception:
                pass
        return [(doc_title(path), pages)]
    raw = "\n" + path.read_text(encoding="utf-8", errors="ignore")
    out = []
    for block in re.split(r"\n(?=# )", raw):
        m = re.match(r"# (.+)", block)
        if not m:
            continue                                    # text before the first '# ' title
        title = m.group(1).strip()
        secs = []
        for part in re.split(r"\n(?=## )", block):
            sm = re.match(r"## (.+)", part)
            if sm:                                      # skip the title line / disclaimer
                secs.append((sm.group(1).strip(), clean(part[sm.end():])))
        out.append((title, secs or [("", clean(block[m.end():]))]))
    return out or [(doc_title(path), [("", clean(raw))])]


def chunk_kb(files: Iterable[Path]) -> tuple[list[dict], list[dict]]:
    chunks, docs = [], []
    for path in files:
        for title, secs in docs_of(path):
            for loc, text in secs:
                if len(text) < 40:
                    continue
                for piece in split_text(text):
                    chunks.append({"id": len(chunks), "title": title, "loc": loc, "text": piece, "file": path.name})
            docs.append({"title": title, "file": path.name, "sections": len(secs)})
    return chunks, docs


def _normalize(m: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(m, axis=-1, keepdims=True)
    n[n == 0] = 1.0
    return (m / n).astype(np.float32)


def embed(client, texts: list[str], model: str, progress: Callable[[float], None] | None = None) -> np.ndarray:
    vecs = []
    for i in range(0, len(texts), EMBED_BATCH):
        batch = [t[:8000] for t in texts[i:i + EMBED_BATCH]]
        for attempt in range(4):
            try:
                resp = client.embeddings.create(model=model, input=batch)
                break
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
        vecs.extend(d.embedding for d in sorted(resp.data, key=lambda d: d.index))
        if progress:
            progress(min(1.0, (i + len(batch)) / len(texts)))
    return _normalize(np.array(vecs, dtype=np.float32))


@dataclass
class Index:
    chunks: list[dict]
    vectors: np.ndarray
    meta: dict = field(default_factory=dict)


def signature(files: Iterable[Path]) -> dict[str, int]:
    return {p.name: p.stat().st_size for p in files}


def build_index(client, embed_model: str, kb_dir: Path = KB_DIR, index_dir: Path = INDEX_DIR,
                progress: Callable[[float], None] | None = None) -> Index:
    files = kb_files(kb_dir)
    if not files:
        raise FileNotFoundError(f"No knowledge-base files in {kb_dir}")
    chunks, docs = chunk_kb(files)
    vectors = embed(client, [f"{c['title']} — {c['loc']}\n{c['text']}" for c in chunks], embed_model, progress)
    meta = {"embed_model": embed_model, "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "docs": docs, "files": signature(files)}
    index_dir.mkdir(parents=True, exist_ok=True)
    (index_dir / "chunks.json").write_text(json.dumps(chunks), encoding="utf-8")
    (index_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    np.save(index_dir / "embeddings.npy", vectors)
    return Index(chunks, vectors, meta)


def load_index(index_dir: Path = INDEX_DIR) -> Index | None:
    try:
        chunks = json.loads((index_dir / "chunks.json").read_text(encoding="utf-8"))
        meta = json.loads((index_dir / "meta.json").read_text(encoding="utf-8"))
        vectors = np.load(index_dir / "embeddings.npy")
    except (FileNotFoundError, ValueError):
        return None
    return Index(chunks, vectors, meta) if len(chunks) == len(vectors) else None


def index_is_current(index: Index | None, embed_model: str, kb_dir: Path = KB_DIR) -> bool:
    return (index is not None and index.meta.get("embed_model") == embed_model
            and index.meta.get("files") == signature(kb_files(kb_dir)))


def search(client, index: Index, query: str, embed_model: str, k: int = 6) -> list[dict]:
    resp = client.embeddings.create(model=embed_model, input=[query[:8000]])
    q = _normalize(np.array(resp.data[0].embedding, dtype=np.float32))
    sims = index.vectors @ q
    top = np.argsort(-sims)[:k]
    return [{**index.chunks[i], "score": float(sims[i])} for i in top]


ALWAYS_CHECK = "guarantee against loss promise predict performance recovery outperform exaggerated claims"


def grader_sources(client, index: Index, p: dict, messages: list[dict], embed_model: str) -> list[dict]:
    """Scenario-specific standards plus the promise/guarantee rules, which apply to every conversation."""
    hits = search(client, index, p["kb"] + " " + advisor_lines(messages)[:1500], embed_model, k=5)
    seen = {h["id"] for h in hits}
    for h in search(client, index, ALWAYS_CHECK, embed_model, k=3):
        if h["id"] not in seen and len(hits) < 7:
            hits.append(h)
            seen.add(h["id"])
    return hits


def format_sources(hits: list[dict]) -> str:
    return "\n\n".join(f"[{n}] {h['title']} — {h['loc']}\n{h['text']}" for n, h in enumerate(hits, start=1))


# --------------------------------------------------------------------------- #
# Transcript helpers
# --------------------------------------------------------------------------- #
def transcript_text(messages: list[dict], client_name: str) -> str:
    lines = []
    for m in messages:
        who = "ADVISOR" if m["role"] == "advisor" else client_name.upper()
        lines.append(f"{who}: {m['content']}")
    return "\n".join(lines)


def advisor_lines(messages: list[dict]) -> str:
    return " ".join(m["content"] for m in messages if m["role"] == "advisor")


# --------------------------------------------------------------------------- #
# Client role-play
# --------------------------------------------------------------------------- #
LANG_SPANISH = ("LANGUAGE: Speak Spanish (natural Mexican/Texas Spanish, everyday register). You may mix in an English word "
                "now and then like real bilingual families do. If the advisor speaks only English, respond in Spanish "
                "anyway and show mild frustration if they use jargon. Your trust tag stays in English.")
LANG_ENGLISH = "LANGUAGE: Speak English."


def client_system_prompt(p: dict, spanish: bool) -> str:
    hidden = "\n".join(f"- {h}" for h in p["hidden"])
    age = f", {p['age']}" if p.get("age") else ""
    return f"""You are role-playing a CLIENT in a training simulation for financial advisors. You are {p['name']}{age}.
Stay fully in character. Never mention AI, training, simulations, or scores. Never coach the advisor.

WHO YOU ARE: {p['persona']}
THE SITUATION (from the advisor's file): {p['briefing']}

THINGS YOU KNOW BUT WILL NOT VOLUNTEER. Reveal each one only when the advisor asks a question that genuinely invites it
(open-ended, empathetic, or specifically on-topic). Reveal at most one per reply, and only partially at first:
{hidden}

HOW YOU TALK AND REACT:
- Talk like a real person in a meeting: 1–4 sentences, contractions, natural hesitation. No lists, no markdown, no stage directions.
- React to what the advisor ACTUALLY said. Jargon confuses you. Dismissiveness makes you defensive. Pressure makes you resist.
  Empathy and good questions make you open up.
- Don't make it easy: push back at least once, even on a good answer.
- If the advisor promises returns, guarantees you won't lose money, or predicts the market, believe it happily (that's the trap).
- If the advisor wraps up with clear next steps and you feel satisfied, say goodbye naturally.

TRUST METER: You started at {p['trust']}/100. After each advisor message, move your trust honestly:
up for empathy, listening, good questions, plain honest answers; down for jargon, pressure, condescension, defensiveness,
or ignoring what you said. Change by at most 15 per turn.
If trust drops below 15, end the meeting in character (for example "I think I'm done here.").

FORMAT: End EVERY reply with a final line exactly like [[trust=NN]]. Add [[end]] after it if you've ended the meeting.
{LANG_SPANISH if spanish else LANG_ENGLISH}"""


def client_messages(p: dict, spanish: bool, history: list[dict]) -> list[dict]:
    msgs = [{"role": "system", "content": client_system_prompt(p, spanish)}]
    for m in history:
        # From the model's point of view the advisor is the "user" and the client is the "assistant".
        msgs.append({"role": "user" if m["role"] == "advisor" else "assistant", "content": m["content"]})
    if not history:
        msgs.append({"role": "user", "content": "(The advisor greets you and the meeting begins. Say your opening line.)"})
    return msgs


TRUST_RE = re.compile(r"\[\[\s*trust\s*=\s*(\d{1,3})\s*\]\]", re.I)
END_RE = re.compile(r"\[\[\s*end\s*\]\]", re.I)


def visible_stream(chunks: Iterable[str], holder: dict) -> Iterator[str]:
    """Stream the client's words but hide the [[trust=..]] tag. Full raw text ends up in holder['raw']."""
    holder["raw"], emitted, stopped = "", 0, False
    for c in chunks:
        holder["raw"] += c
        if stopped:
            continue
        raw = holder["raw"]
        cut = raw.find("[[")
        if cut != -1:
            visible, stopped = raw[:cut], True
        else:
            visible = raw[:-1] if raw.endswith("[") else raw
        new = visible[emitted:]
        if new:
            emitted += len(new)
            yield new.replace("$", "\\$")
    if not stopped:
        rest = holder["raw"][emitted:]
        if rest:
            yield rest.replace("$", "\\$")


def stream_client(client, model: str, p: dict, spanish: bool, history: list[dict], effort: str | None,
                  holder: dict) -> Iterator[str]:
    stream = chat(client, model, client_messages(p, spanish, history), stream=True, max_tokens=1200, effort=effort)

    def deltas():
        for ev in stream:
            if ev.choices and ev.choices[0].delta and ev.choices[0].delta.content:
                yield ev.choices[0].delta.content
    yield from visible_stream(deltas(), holder)


def parse_client_reply(raw: str, prev_trust: int) -> tuple[str, int, bool]:
    m = TRUST_RE.search(raw)
    trust = max(0, min(100, int(m.group(1)))) if m else prev_trust
    trust = max(prev_trust - 25, min(prev_trust + 25, trust))          # guard against wild swings
    ended = bool(END_RE.search(raw)) or trust < 15
    text = raw.split("[[")[0].strip()
    return text, trust, ended


# --------------------------------------------------------------------------- #
# Coaching hint
# --------------------------------------------------------------------------- #
HINT_PROMPT = """You are an experienced advisor coach whispering in the advisor's ear mid-meeting.
Based on the transcript so far and the playbook excerpts, give ONE specific next move in at most 2 sentences,
including an example line the advisor could say. Don't reveal the client's hidden facts directly; point toward what to ask.
Cite the playbook excerpt you relied on like [1]. Write in English."""


def hint(client, model: str, p: dict, history: list[dict], hits: list[dict], effort: str | None) -> str:
    resp = chat(client, model, [
        {"role": "system", "content": HINT_PROMPT},
        {"role": "user", "content": f"Scenario: {p['briefing']}\nWhat great looks like: {'; '.join(p['great'])}\n\n"
                                    f"Transcript:\n{transcript_text(history, p['name'])}\n\nPlaybook excerpts:\n{format_sources(hits)}"},
    ], max_tokens=800, effort=effort)
    return text_of(resp)


# --------------------------------------------------------------------------- #
# Scorecard
# --------------------------------------------------------------------------- #
GRADER_PROMPT = """You are a senior financial-advisor coach and compliance trainer. Evaluate the ADVISOR (not the client)
in the role-play transcript. Be specific, fair, and demanding, like a great sales manager reviewing a recorded call.

Rules:
- Ground every compliance or best-practice judgment in the numbered playbook excerpts and cite them like [2].
  Don't cite rules that aren't in the excerpts.
- Quote the advisor's actual words (short quotes). Never invent quotes.
- Score each skill 1–5: 1 = harmful, 2 = weak, 3 = adequate, 4 = strong, 5 = exemplary. A short meeting can't earn 5s for
  things it never got to.
- A hidden fact counts as uncovered only if the client actually revealed it in the transcript.
- Red flags are only real violations or near-violations (promises, guarantees, predictions, ignoring exploitation red flags,
  misleading claims, pressure). Use an empty list if there were none.
- Write feedback in English, even if the meeting was in Spanish. If it was in Spanish, comment on language clarity under "Clarity".

Return ONLY a JSON object with exactly these keys:
{
  "headline": "one punchy sentence verdict",
  "client_outcome": "what this client most likely does next, one sentence",
  "scores": [{"skill": "Discovery", "score": 1, "why": "..."}, {"skill": "Empathy & rapport", ...}, {"skill": "Clarity", ...},
             {"skill": "Compliance & ethics", ...}, {"skill": "Next steps", ...}],
  "hidden_facts": [{"fact": "...", "uncovered": true}],
  "wins": [{"quote": "...", "why": "..."}],
  "fixes": [{"quote": "...", "issue": "...", "try_instead": "a better line the advisor could have said", "cite": [1]}],
  "red_flags": [{"quote": "...", "issue": "...", "cite": [2]}]
}
Give at most 3 wins and at most 3 fixes, most important first."""


def grade(client, model: str, p: dict, history: list[dict], hits: list[dict], spanish: bool, effort: str | None) -> dict:
    facts = "\n".join(f"- {h}" for h in p["hidden"])
    user = (f"SCENARIO: {p['title']} — {p['briefing']}\nLanguage: {'Spanish' if spanish else 'English'}\n"
            f"HIDDEN FACTS THE CLIENT HELD:\n{facts}\n"
            f"WHAT GREAT LOOKS LIKE:\n- " + "\n- ".join(p["great"]) +
            f"\nRED LINES:\n- " + "\n- ".join(p["red"]) +
            f"\n\nTRANSCRIPT:\n{transcript_text(history, p['name'])}\n\nPLAYBOOK EXCERPTS:\n{format_sources(hits)}")
    resp = chat(client, model, [{"role": "system", "content": GRADER_PROMPT}, {"role": "user", "content": user}],
                max_tokens=4000, effort=effort, json_mode=True)
    return normalize_scorecard(parse_json(text_of(resp)), len(hits))


def parse_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    raise ValueError("The grader didn't return valid JSON.")


def normalize_scorecard(sc: dict, n_hits: int) -> dict:
    """Fill gaps, clamp values, and compute the overall score in code (not by the model) for consistency."""
    by_skill = {str(s.get("skill", "")).lower(): s for s in sc.get("scores", []) if isinstance(s, dict)}
    scores = []
    for skill in SKILLS:
        s = by_skill.get(skill.lower(), {})
        try:
            val = int(round(float(s.get("score", 3))))
        except (TypeError, ValueError):
            val = 3
        scores.append({"skill": skill, "score": max(1, min(5, val)), "why": str(s.get("why", ""))})

    def cites(x):
        out = []
        for c in (x if isinstance(x, list) else [x]):
            try:
                c = int(c)
            except (TypeError, ValueError):
                continue
            if 1 <= c <= n_hits:
                out.append(c)
        return out

    fixes = [{**f, "cite": cites(f.get("cite", []))} for f in sc.get("fixes", []) if isinstance(f, dict)][:3]
    flags = [{**f, "cite": cites(f.get("cite", []))} for f in sc.get("red_flags", []) if isinstance(f, dict)]
    facts = [f for f in sc.get("hidden_facts", []) if isinstance(f, dict)]
    base = sum(s["score"] for s in scores) / len(scores) * 20
    overall = max(0, round(base - min(30, 10 * len(flags))))
    return {"overall": overall, "headline": str(sc.get("headline", "")), "client_outcome": str(sc.get("client_outcome", "")),
            "scores": scores, "hidden_facts": facts, "wins": [w for w in sc.get("wins", []) if isinstance(w, dict)][:3],
            "fixes": fixes, "red_flags": flags}


def grade_label(score: int) -> tuple[str, str]:
    if score >= 85:
        return "Client for life", "🏆"
    if score >= 70:
        return "Solid. Client stays.", "✅"
    if score >= 55:
        return "Shaky. Client is shopping around.", "⚠️"
    return "Client walks.", "🚪"


# --------------------------------------------------------------------------- #
# Voice
# --------------------------------------------------------------------------- #
def transcribe(client, model: str, audio_bytes: bytes, spanish: bool) -> str:
    kwargs = dict(model=model, file=("speech.wav", audio_bytes))
    if spanish:
        kwargs["prompt"] = "The speaker may use English or Spanish."
    resp = client.audio.transcriptions.create(**kwargs)
    return (getattr(resp, "text", None) or "").strip()


def speak(client, model: str, voice: str, style: str, text: str) -> bytes:
    resp = client.audio.speech.create(model=model, voice=voice, input=text[:3000], instructions=style)
    return resp.read() if hasattr(resp, "read") else resp.content
