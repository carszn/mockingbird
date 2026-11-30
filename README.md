# 🐦 Mockingbird: a flight simulator for financial-advisor client conversations

**The problem:** An advisor's hardest moments aren't the math. They're conversations:
- a panicked retiree who wants to sell everything
- a 31-year-old putting his 401(k) into crypto
- a widow wiring $60k to someone she met online
- a client furious about a loss

New advisors learn these by shadowing, by awkward role-plays with busy managers, or by getting them
wrong with real clients. Mistakes cost clients, and some, like promising a recovery or missing elder
exploitation, are compliance violations.

**The product:** Pick a client and talk to them by typing or speaking. The AI client reacts to what
you actually say:
- They hide facts that only good questions uncover.
- Their trust rises and falls with each reply.
- They walk out if you lose them.

Afterward you get a scorecard grounded in CFP Board, FINRA, and SEC standards. It quotes your own
words, shows what you missed, gives a better line to say, and cites the rule behind each point.

**Why GenAI is the only real option:** The product must hold an open-ended conversation that reacts
to anything the user says, then judge free-form speech against professional standards.

| Alternative | Why it falls short |
|---|---|
| Video course or script | Can't respond to what you say |
| Role-play with a manager | Expensive, inconsistent, awkward, not on demand |
| Plain ChatGPT | No consistent client characters, hidden facts, or trust mechanics, and no grading tied to the actual rules |

**Target users:** new advisors and paraplanners (years 0–3), firm training managers, CFP® candidates.

---

## Deploy it (about 30 minutes)

### 1. OpenAI API key
1. Go to platform.openai.com → API keys → create a key. Add about $10 of credit.
2. **Set a monthly budget limit** in the account's billing/limits settings. The link is public, so
   anyone who opens it spends your credit.
3. Cost: about 5¢ per meeting, including the scorecard, with the default model.

### 2. GitHub
1. Go to github.com → **New repository** → name it `mockingbird` → **Create**.
2. Click **"uploading an existing file"** and drag in everything in this folder:
   - `app.py`, `engine.py`, `personas.py`, `validate_grader.py`, `requirements.txt`, `README.md`
   - the `kb/`, `eval/`, and `.streamlit/` folders
3. Mac Finder hides `.streamlit/`. It only holds colors, so skipping it is fine.
   **Never upload a real secrets file or your key.**
4. Commit.

### 3. Streamlit Community Cloud
1. Go to share.streamlit.io → sign in with GitHub → **Create app** → choose "from GitHub".
2. Pick your repo `mockingbird`, branch `main`, file `app.py`. Choose a clean URL, e.g.
   `mockingbird-advisor`.
3. Open **Advanced settings → Secrets** and paste:
   ```toml
   OPENAI_API_KEY = "sk-..."
   ADMIN_KEY = "pick-any-word"
   ```
4. Click **Deploy**. The first load indexes the playbook in a few seconds.
5. **Make sure the app is public.** If the repo is private, the app starts private. Change it under
   the app's Settings → Sharing.
6. **Test in an incognito window.** It must work without logging in.

**If something breaks:**
- "Model isn't available": add `CHAT_MODEL = "gpt-4.1-mini"` (or any chat model your key has) to Secrets.
- A "reasoning" error: add `CLIENT_EFFORT = ""` and `GRADER_EFFORT = ""`.
- `.streamlit/secrets.toml.example` lists every setting.

---

## Live demo script (about 2½ minutes)

1. **Margaret ("Wire $60,000 today")** is the most dramatic one. Type:
   - "Of course, Margaret. Since this is different from what you usually do, can you tell me what the money's for?"
   - She mentions Michael. Ask how they met. The romance-scam red flags come out.
2. Click **💡 Coach hint** once to show the live coaching.
3. Click **🏁 End meeting**. The scorecard shows:
   - the score
   - "Discovery: 3 of 4 hidden facts uncovered"
   - your own quotes, with a better line to say
   - the FINRA Rule 2165 / 4512 citations
4. **Audience Q&A:** hand a classmate Greg ("You lost my money") or Tyler (crypto). Their mistakes
   become the demo. Turn on 🔊 so the room hears the client.

Before class, open the app 10 minutes early so it's awake. If the classroom mic is blocked, typing
works the same.

---

## Pilot it

- Send the link to 3–5 people: advisors at your firm and classmates.
- Optional: put a 3-question Google Form link in Secrets as `FEEDBACK_FORM_URL`. It shows up as a
  sidebar button.
- Every scorecard has 👍/👎 plus a comment box ("Was this scorecard fair?").
- To download `sessions.csv` (scenario, turns, trust start→end, walkouts, skill scores, hidden facts
  found, transcript) and `feedback.csv`, open `https://<your-app>.streamlit.app/?admin=<ADMIN_KEY>`.
  Download them before the app restarts, because Community Cloud storage resets.

## Numbers for the report: grader reliability

```bash
pip install -r requirements.txt
export OPENAI_API_KEY=sk-...          # Windows: set OPENAI_API_KEY=sk-...
python validate_grader.py
```

This grades scripted strong and weak advisor transcripts 3 times each and reports:
- average score ± spread (consistency)
- whether strong beat weak in every run (validity)
- how many weak transcripts had their violation flagged

Results save to `eval/grader_results.csv`. It costs about 30¢.

---

## How it works (for the report's technical section)

```
kb/Coaching_Playbook.md (10 docs: CFP Board, FINRA, SEC) ─► split by section ─► OpenAI embeddings ─► index/

MEETING
  persona prompt (personality + HIDDEN facts + trust rules) + conversation so far
     ─► client reply streamed live, ending with a hidden [[trust=NN]] tag that the app strips and parses
     ─► trust meter updates; below 15 the client walks out; optional voice in (transcription) and out (TTS)

COACH HINT   transcript + 4 most relevant playbook sections ─► one-sentence next move with a citation

SCORECARD    transcript + scenario rubric (hidden facts, what great looks like, red lines)
             + 5–7 retrieved playbook sections (scenario-specific + always the guarantee/prediction rules)
             ─► model returns JSON (5 skill scores, facts uncovered, wins, fixes, red flags, citations)
             ─► app validates it, drops bad citations, and computes the overall score itself
```

| Design choice | Why |
|---|---|
| Hidden facts the client only reveals to good questions | Makes discovery measurable ("3 of 4 uncovered"). That's the core advisor skill. |
| Live trust meter + walkout | Instant feedback and real stakes. It's what makes the simulator feel like a game. |
| Client "falls for" promises and guarantees | Mirrors real life. Clients love hearing "it'll come back", and the scorecard catches it. |
| Scorecard grounded in a retrieved playbook, with citations | Feedback is tied to actual standards (Reg BI, FINRA 2111/2150/2165/2210/4512, CFP Board), not the model's opinion. |
| Guarantee/prediction rules always retrieved | The most common violation across every scenario can always be cited. |
| Overall score computed in code from the skill scores, minus 10 per red flag | More consistent than letting the model pick a number. Can be audited. |
| Six scenarios across difficulty levels, plus custom clients and Spanish mode | Covers the highest-stakes conversation types; Spanish serves a large, underserved client segment. |
| Usage/feedback logs, per-session caps | Pilot-ready iteration and cost control on a public link. |

**Limits to state honestly:**
- The playbook is an original training summary, not the official rule text. Firms would add their
  own procedures and the official PDFs (drop PDFs into `kb/` and they're indexed automatically).
- An LLM grader can vary from run to run. That's why the score is computed in code and checked with
  `validate_grader.py`.
- This is a practice tool, not compliance approval.
- The TTS model is scheduled for retirement in January 2027. Voice output would need migrating; the
  rest is unaffected.

## Files

| File | Purpose |
|---|---|
| `app.py` | Streamlit UI: pick a client → meeting → scorecard |
| `engine.py` | Retrieval, client role-play, trust parsing, hints, grading, voice |
| `personas.py` | The six clients: personality, hidden facts, rubric, red lines |
| `kb/Coaching_Playbook.md` | Coaching playbook: 10 docs, 46 sections, sources linked in each. Drop extra PDFs/markdown into `kb/` and they're indexed automatically |
| `validate_grader.py` | Grader reliability test → `eval/grader_results.csv` |
