"""Mockingbird — a flight simulator for financial-advisor client conversations.

Run locally:  streamlit run app.py
Deploy:       Streamlit Community Cloud (see README.md)
"""
from __future__ import annotations

import csv
import json
import os
import time

import streamlit as st

import engine as E
from personas import DIFFICULTY, PERSONAS, custom_persona

st.set_page_config(page_title="Mockingbird · Client conversation simulator", page_icon="🐦", layout="wide")


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
def setting(name: str, default=None):
    try:
        if name in st.secrets:
            return st.secrets[name]
    except Exception:
        pass
    return os.environ.get(name, default)


API_KEY = setting("OPENAI_API_KEY")
CHAT_MODEL = setting("CHAT_MODEL", "gpt-5.4-mini")
GRADER_MODEL = setting("GRADER_MODEL", CHAT_MODEL)
EMBED_MODEL = setting("EMBED_MODEL", "text-embedding-3-small")
TRANSCRIBE_MODEL = setting("TRANSCRIBE_MODEL", "gpt-4o-mini-transcribe")
TTS_MODEL = setting("TTS_MODEL", "gpt-4o-mini-tts")
CLIENT_EFFORT = setting("CLIENT_EFFORT", "low") or None
GRADER_EFFORT = setting("GRADER_EFFORT", "medium") or None
MAX_TURNS = int(setting("MAX_TURNS", 16))
MAX_MEETINGS = int(setting("MAX_MEETINGS_PER_SESSION", 20))
FEEDBACK_FORM_URL = setting("FEEDBACK_FORM_URL")
ADMIN_KEY = setting("ADMIN_KEY")
LOG_DIR = E.ROOT / "logs"
ADVISOR_AVATAR = "🧑‍💼"


def md(text: str) -> str:
    """Escape $ so Streamlit doesn't render dollar amounts as LaTeX."""
    return str(text).replace("\\$", "$").replace("$", "\\$")


def log_row(name: str, row: dict) -> None:
    try:
        LOG_DIR.mkdir(exist_ok=True)
        path = LOG_DIR / name
        new = not path.exists()
        with path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)
    except Exception:
        pass


def api_error(e: Exception) -> None:
    import openai
    if isinstance(e, openai.AuthenticationError):
        st.error("The OpenAI API key was rejected. Check OPENAI_API_KEY in the app's secrets.")
    elif isinstance(e, openai.RateLimitError):
        st.error("Rate limit or spending cap reached. Wait a minute or check the OpenAI billing settings.")
    elif isinstance(e, openai.NotFoundError):
        st.error(f"A model isn't available on this API key ({e}). Set CHAT_MODEL / GRADER_MODEL in secrets.")
    else:
        st.error(f"Something went wrong ({type(e).__name__}). Try again.")


# --------------------------------------------------------------------------- #
# Resources
# --------------------------------------------------------------------------- #
@st.cache_resource(show_spinner=False)
def get_client(api_key: str):
    from openai import OpenAI
    return OpenAI(api_key=api_key, timeout=90, max_retries=2)


@st.cache_resource(show_spinner=False)
def cached_index(embed_model: str, sig: tuple):
    idx = E.load_index()
    return idx if E.index_is_current(idx, embed_model) else None


def get_index(client) -> E.Index:
    sig = tuple(sorted(E.signature(E.kb_files()).items()))
    idx = cached_index(EMBED_MODEL, sig)
    if idx is not None:
        return idx
    bar = st.progress(0.0, text="First run: loading the coaching playbook…")
    E.build_index(client, EMBED_MODEL, progress=lambda p: bar.progress(p, text=f"Indexing standards… {p:.0%}"))
    bar.empty()
    cached_index.clear()
    return cached_index(EMBED_MODEL, sig)


if not API_KEY:
    st.error("**OPENAI_API_KEY is not set.** Add it under *App settings → Secrets* on Streamlit Cloud, "
             "or in `.streamlit/secrets.toml` locally.")
    st.stop()

client = get_client(API_KEY)
try:
    index = get_index(client)
except Exception as e:
    st.error(f"Couldn't load the coaching playbook: {e}")
    st.stop()

ss = st.session_state
for k, v in dict(stage="pick", pid=None, persona=None, spanish=False, messages=[], trust=50, trust_hist=[],
                 ended=False, walked_out=False, hints=[], scorecard=None, sources=[], meetings=0, mic_n=0, last_audio=None,
                 started_at=0.0, session_id=f"{int(time.time() * 1000) % 10**9:09d}").items():
    ss.setdefault(k, v)


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #
def start_meeting(pid: str | None, custom: str = "") -> None:
    if ss.meetings >= MAX_MEETINGS:
        st.warning("You've reached this pilot session's meeting limit. Open the app in a new browser session to continue.")
        return
    p = custom_persona(custom) if custom else PERSONAS[pid]
    spanish = bool(ss.get("pref_spanish")) or bool(p.get("spanish"))
    use_static = p.get("opening") and spanish == bool(p.get("spanish"))
    ss.update(stage="meeting", pid=pid or "custom", persona=p, spanish=spanish, ended=False, walked_out=False, hints=[], scorecard=None,
              sources=[], trust=p["trust"], trust_hist=[p["trust"]], last_audio=None, started_at=time.time(),
              messages=[{"role": "client", "content": p["opening"]}] if use_static else [])
    ss.meetings += 1


def go(stage: str) -> None:
    ss.stage = stage


def client_turn() -> None:
    """Stream the client's next line, update trust, optionally voice it."""
    p = ss.persona
    with st.chat_message("client", avatar=p["avatar"]):
        holder: dict = {}
        try:
            st.write_stream(E.stream_client(client, CHAT_MODEL, p, ss.spanish, ss.messages, CLIENT_EFFORT, holder))
        except Exception as e:
            api_error(e)
            st.stop()
    text, trust, ended = E.parse_client_reply(holder.get("raw", ""), ss.trust)
    if not text:
        text = "…"
    ss.messages.append({"role": "client", "content": text})
    ss.trust = trust
    ss.trust_hist.append(trust)
    advisor_turns = sum(m["role"] == "advisor" for m in ss.messages)
    ss.walked_out = ended and trust < 35          # client ended it unhappy (vs. a friendly goodbye)
    ss.ended = ended or advisor_turns >= MAX_TURNS
    if ss.get("pref_voice_out"):
        try:
            ss.last_audio = E.speak(client, TTS_MODEL, p.get("voice", "alloy"), p.get("voice_style", ""), text)
        except Exception:
            ss.last_audio = None


# --------------------------------------------------------------------------- #
# Sidebar
# --------------------------------------------------------------------------- #
with st.sidebar:
    st.markdown("## 🐦 Mockingbird")
    st.caption("A flight simulator for the client conversations that make or break an advisor.")
    st.toggle("🇲🇽 Client speaks Spanish", key="pref_spanish", help="Applies to the next meeting you start.")
    st.toggle("🎙️ Answer by voice", key="pref_voice_in")
    st.toggle("🔊 Client talks out loud", key="pref_voice_out")
    with st.expander("How it works"):
        st.markdown("1. **Pick a client.** Each one is hiding something.\n"
                    "2. **Run the meeting.** The client reacts to what you actually say. Lose their trust and they walk.\n"
                    "3. **Get coached.** A scorecard grounded in CFP Board, FINRA & SEC standards, with quotes from your own words.")
    with st.expander(f"Coaching playbook ({len(index.meta.get('docs', []))} docs)"):
        for d in index.meta.get("docs", []):
            st.markdown(f"- {d['title']}")
    if FEEDBACK_FORM_URL:
        st.link_button("Give pilot feedback", FEEDBACK_FORM_URL, use_container_width=True)
    if ADMIN_KEY and st.query_params.get("admin") == ADMIN_KEY:
        st.divider()
        st.markdown("**Admin**")
        for name in ("sessions.csv", "feedback.csv"):
            path = LOG_DIR / name
            if path.exists():
                st.download_button(f"Download {name}", path.read_bytes(), file_name=name, use_container_width=True)
        st.caption(f"Client: {CHAT_MODEL} · Grader: {GRADER_MODEL} · Index {index.meta.get('built_at', '?')}")


# --------------------------------------------------------------------------- #
# Stage 1: pick a client
# --------------------------------------------------------------------------- #
def page_pick() -> None:
    st.title("🐦 Mockingbird")
    st.markdown("##### Practice the hardest client conversations before a real client is on the line. "
                "Pick a client, talk it through, and get a scorecard grounded in CFP Board, FINRA & SEC standards.")
    st.write("")
    items = list(PERSONAS.items())
    for row in range(0, len(items), 3):
        cols = st.columns(3)
        for col, (pid, p) in zip(cols, items[row:row + 3]):
            with col.container(border=True):
                st.markdown(f"### {p['avatar']} {p['name']}")
                d = p["difficulty"]
                st.caption(f"{p['age']} · {'●' * d}{'○' * (3 - d)} {DIFFICULTY[d]}" + (" · 🇲🇽 Español" if p.get("spanish") else ""))
                st.markdown(f"**{p['title']}**")
                st.markdown(md(p["teaser"]))
                st.button("Start meeting", key=f"start_{pid}", on_click=start_meeting, args=(pid,),
                          use_container_width=True, type="primary" if pid == "linda" else "secondary")
    with st.expander("🎭 Build your own client"):
        desc = st.text_area("Describe the client and situation",
                            placeholder="e.g. 55-year-old small business owner who just sold his company for $4M and wants to buy a "
                                        "vineyard with half of it. His wife thinks it's a terrible idea.", key="custom_desc")
        if st.button("Start custom meeting", disabled=not (desc or "").strip()):
            start_meeting(None, custom=desc.strip())
            st.rerun()


# --------------------------------------------------------------------------- #
# Stage 2: the meeting
# --------------------------------------------------------------------------- #
def page_meeting() -> None:
    p = ss.persona
    first = p["name"].split()[0]
    top_l, top_r = st.columns([3, 1])
    with top_l:
        st.markdown(f"## {p['avatar']} {p['name']}")
        d = p["difficulty"]
        st.caption(f"{p['title']} · {'●' * d}{'○' * (3 - d)} {DIFFICULTY[d]}" + (" · 🇲🇽 Spanish" if ss.spanish else ""))
    with top_r:
        prev = ss.trust_hist[-2] if len(ss.trust_hist) > 1 else ss.trust
        st.metric("Client trust", f"{ss.trust}/100", delta=ss.trust - prev if len(ss.trust_hist) > 1 else None,
                  chart_data=ss.trust_hist if len(ss.trust_hist) > 1 else None, chart_type="line", border=True)

    with st.expander("📋 Your briefing", expanded=len(ss.messages) <= 1):
        st.markdown(md(p["briefing"]))
        st.caption("Your goal: find out what's really going on, help, and stay inside the rules. "
                   f"Max {MAX_TURNS} replies. If trust drops too low, {first} walks out.")

    if not ss.messages:                      # generated opening line (custom client or language switch)
        client_turn()
        st.rerun()

    for m in ss.messages:
        avatar = p["avatar"] if m["role"] == "client" else ADVISOR_AVATAR
        with st.chat_message("client" if m["role"] == "client" else "advisor", avatar=avatar):
            st.markdown(md(m["content"]))

    if ss.last_audio:
        st.audio(ss.last_audio, format="audio/mp3", autoplay=True)
        ss.last_audio = None

    for h in ss.hints:
        st.info(f"💡 **Coach:** {md(h)}")

    advisor_turns = sum(m["role"] == "advisor" for m in ss.messages)
    if ss.ended:
        if ss.walked_out:
            st.error(f"🚪 {first} walked out. Trust hit {ss.trust}/100.")
        else:
            st.success("Meeting wrapped up. Time for your scorecard.")

    c1, c2, c3 = st.columns([1, 1.4, 1])
    if c1.button("💡 Coach hint", use_container_width=True, disabled=ss.ended):
        with st.spinner("Coach is thinking…"):
            try:
                hits = E.search(client, index, p["kb"] + " " + E.advisor_lines(ss.messages)[-1500:], EMBED_MODEL, k=4)
                ss.hints.append(E.hint(client, CHAT_MODEL, p, ss.messages, hits, CLIENT_EFFORT))
            except Exception as e:
                api_error(e)
        st.rerun()
    c2.button("🏁 End meeting & get my scorecard", type="primary", use_container_width=True,
              disabled=advisor_turns == 0, on_click=go, args=("debrief",))
    c3.button("↩️ Pick another client", use_container_width=True, on_click=go, args=("pick",))

    if ss.ended:
        return

    said = st.chat_input(f"Respond to {first}…")
    if ss.get("pref_voice_in"):
        audio = st.audio_input("…or answer out loud", key=f"mic_{ss.mic_n}")
        if audio is not None:
            with st.spinner("Transcribing…"):
                try:
                    said = E.transcribe(client, TRANSCRIBE_MODEL, audio.getvalue(), ss.spanish) or said
                except Exception as e:
                    api_error(e)
            ss.mic_n += 1                    # fresh recorder next time

    if said and said.strip():
        ss.messages.append({"role": "advisor", "content": said.strip()})
        with st.chat_message("advisor", avatar=ADVISOR_AVATAR):
            st.markdown(md(said.strip()))
        client_turn()
        st.rerun()


# --------------------------------------------------------------------------- #
# Stage 3: the scorecard
# --------------------------------------------------------------------------- #
def report_markdown(p: dict, sc: dict) -> str:
    lines = [f"# Mockingbird scorecard: {p['name']}: {p['title']}", "",
             f"**Score: {sc['overall']}/100**: {sc['headline']}", f"_{sc['client_outcome']}_", "",
             f"Trust: {ss.trust_hist[0]} → {ss.trust}", "", "## Skills"]
    lines += [f"- {s['skill']}: {s['score']}/5. {s['why']}" for s in sc["scores"]]
    lines += ["", "## Hidden facts"] + [f"- {'✅' if f.get('uncovered') else '❌'} {f.get('fact', '')}" for f in sc["hidden_facts"]]
    lines += ["", "## What worked"] + [f"- \"{w.get('quote', '')}\": {w.get('why', '')}" for w in sc["wins"]]
    lines += ["", "## What to fix"] + [f"- You said \"{f.get('quote', '')}\". {f.get('issue', '')} Try: \"{f.get('try_instead', '')}\""
                                       for f in sc["fixes"]]
    if sc["red_flags"]:
        lines += ["", "## Red flags"] + [f"- \"{f.get('quote', '')}\": {f.get('issue', '')}" for f in sc["red_flags"]]
    lines += ["", "## Transcript", E.transcript_text(ss.messages, p["name"])]
    return "\n".join(lines)


def cite_tag(nums: list[int]) -> str:
    if not nums:
        return ""
    names = []
    for n in nums:
        h = ss.sources[n - 1]
        names.append(f"[{n}] {h['title']}: {h['loc']}")
    return "  \n📎 _" + " · ".join(md(x) for x in names) + "_"


def page_debrief() -> None:
    p = ss.persona
    if ss.scorecard is None:
        with st.spinner("Reviewing your meeting against CFP Board, FINRA & SEC standards…"):
            try:
                ss.sources = E.grader_sources(client, index, p, ss.messages, EMBED_MODEL)
                ss.scorecard = E.grade(client, GRADER_MODEL, p, ss.messages, ss.sources, ss.spanish, GRADER_EFFORT)
            except Exception as e:
                api_error(e)
                st.button("Try again", on_click=lambda: None)
                st.button("↩️ Back to the meeting", on_click=go, args=("meeting",))
                return
        sc = ss.scorecard
        facts = sc["hidden_facts"]
        log_row("sessions.csv", {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "session": ss.session_id, "scenario": ss.pid, "spanish": ss.spanish,
            "advisor_turns": sum(m["role"] == "advisor" for m in ss.messages), "hints": len(ss.hints),
            "trust_start": ss.trust_hist[0], "trust_end": ss.trust, "walked_out": ss.walked_out,
            "overall": sc["overall"], **{s["skill"]: s["score"] for s in sc["scores"]},
            "red_flags": len(sc["red_flags"]), "facts_uncovered": sum(bool(f.get("uncovered")) for f in facts),
            "facts_total": len(facts), "minutes": round((time.time() - ss.started_at) / 60, 1),
            "transcript": json.dumps(ss.messages, ensure_ascii=False)})

    sc = ss.scorecard
    label, icon = E.grade_label(sc["overall"])
    st.markdown(f"## {p['avatar']} {p['name']}: debrief")
    a, b, c = st.columns([1, 2.2, 1.2])
    a.metric("Score", f"{sc['overall']}/100", border=True)
    with b:
        st.markdown(f"### {icon} {md(label)}")
        st.markdown(f"**{md(sc['headline'])}**  \n_{md(sc['client_outcome'])}_")
    c.metric("Client trust", f"{ss.trust}/100", delta=ss.trust - ss.trust_hist[0], chart_data=ss.trust_hist,
             chart_type="line", border=True)

    left, right = st.columns([1.1, 1])
    with left:
        st.markdown("#### Skills")
        for s in sc["scores"]:
            st.progress(s["score"] / 5, text=f"**{s['skill']}**: {s['score']}/5")
            if s["why"]:
                st.caption(md(s["why"]))
    with right:
        facts = sc["hidden_facts"]
        found = sum(bool(f.get("uncovered")) for f in facts)
        st.markdown(f"#### Discovery: {found} of {len(facts)} hidden facts uncovered")
        for f in facts:
            st.markdown(f"{'✅' if f.get('uncovered') else '🔒'} {md(f.get('fact', ''))}")

    if sc["red_flags"]:
        st.markdown("#### 🚩 Red flags")
        for f in sc["red_flags"]:
            st.error(f"**You said:** “{md(f.get('quote', ''))}”  \n{md(f.get('issue', ''))}{cite_tag(f.get('cite', []))}")

    w, fx = st.columns(2)
    with w:
        st.markdown("#### 👍 What worked")
        for x in sc["wins"]:
            st.success(f"“{md(x.get('quote', ''))}”  \n{md(x.get('why', ''))}")
    with fx:
        st.markdown("#### 🔧 What to fix")
        for x in sc["fixes"]:
            st.warning(f"**You said:** “{md(x.get('quote', ''))}”  \n{md(x.get('issue', ''))}  \n"
                       f"**Try:** “{md(x.get('try_instead', ''))}”{cite_tag(x.get('cite', []))}")

    cited = sorted({n for x in sc["fixes"] + sc["red_flags"] for n in x.get("cite", [])}) or \
        list(range(1, len(ss.sources) + 1))
    with st.expander(f"📚 Standards behind this scorecard ({len(cited)})"):
        for n in cited:
            h = ss.sources[n - 1]
            st.markdown(f"**[{n}] {md(h['title'])}: {md(h['loc'])}**")
            st.caption(md(h["text"][:900]))
    with st.expander("🗒️ Transcript"):
        for m in ss.messages:
            who = "You" if m["role"] == "advisor" else p["name"]
            st.markdown(f"**{who}:** {md(m['content'])}")

    st.write("")
    b1, b2, b3 = st.columns(3)
    b1.button("🔁 Run it back", type="primary", use_container_width=True, on_click=start_meeting,
              args=(None if ss.pid == "custom" else ss.pid,), kwargs={"custom": p["briefing"] if ss.pid == "custom" else ""})
    b2.button("👥 New client", use_container_width=True, on_click=go, args=("pick",))
    b3.download_button("⬇️ Download scorecard", report_markdown(p, sc), file_name=f"mockingbird_{ss.pid}_scorecard.md",
                       use_container_width=True)

    st.divider()
    st.markdown("**Was this scorecard fair?**")
    fb_key = f"fb_{ss.session_id}_{ss.meetings}"
    rating = st.feedback("thumbs", key=fb_key)
    comment = st.text_input("Anything the coach got wrong? (optional)", key=f"{fb_key}_c")
    if (rating is not None or comment) and not ss.get(f"{fb_key}_logged"):
        if st.button("Send feedback"):
            log_row("feedback.csv", {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "session": ss.session_id,
                                     "scenario": ss.pid, "overall": sc["overall"],
                                     "rating": {1: "up", 0: "down"}.get(rating, ""), "comment": comment})
            ss[f"{fb_key}_logged"] = True
            st.toast("Thanks! Logged for the pilot.")


# --------------------------------------------------------------------------- #
# Router
# --------------------------------------------------------------------------- #
if ss.stage == "meeting" and ss.persona:
    page_meeting()
elif ss.stage == "debrief" and ss.persona:
    page_debrief()
else:
    page_pick()
