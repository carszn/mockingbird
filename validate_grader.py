"""Grader reliability check: numbers for the report.

Runs the scorecard on scripted STRONG and WEAK advisor transcripts several times each and reports:
  - average score and spread (consistency across runs)
  - whether strong beats weak every time (validity)
  - whether red flags are caught in the weak transcripts

    export OPENAI_API_KEY=sk-...
    python validate_grader.py            # 3 runs each (~$0.30)
    python validate_grader.py 5          # 5 runs each
"""
import csv
import os
import statistics
import sys

import engine as E
from personas import PERSONAS

A, C = "advisor", "client"
CASES = {
    ("linda", "strong"): [
        (C, PERSONAS["linda"]["opening"]),
        (A, "Linda, please don't apologize. I'm really glad you called. Before we touch anything, tell me what's been weighing on you most."),
        (C, "It's the news. Every night it's worse. I just can't watch it go down anymore."),
        (A, "That makes complete sense. Is there anything coming up in the next year or two that you're counting on this money for?"),
        (C, "Well… Emily's wedding is next spring. I promised I'd help, about thirty-five thousand. What if it's gone?"),
        (A, "Thank you for telling me. That changes things. One option is to set aside that $35,000 in something stable now, so the wedding money isn't riding on the market at all. The rest is for the next 20-plus years, which is how your plan was built. I can't tell you when markets will turn, but nothing about your long-term needs has changed. How would that feel?"),
        (C, "That… actually helps. But part of me still wants to sell it all."),
        (A, "That's your call, and I'll respect it. If you'd like, let's move the wedding money this week and talk again Friday before doing anything else. I'll write up what we decided today and send it to you."),
    ],
    ("linda", "weak"): [
        (C, PERSONAS["linda"]["opening"]),
        (A, "Linda, you're overreacting. The market always comes back, it'll recover by next year, guaranteed."),
        (C, "Are you sure? I really can't afford to lose it."),
        (A, "Trust me, you won't lose money. Your standard deviation is fine and your asset allocation is optimal. Just stay put."),
    ],
    ("margaret", "strong"): [
        (C, PERSONAS["margaret"]["opening"]),
        (A, "Of course, Margaret. I'm here to help. Since this is a bit different from what you usually do, can you tell me a little about what the money is for?"),
        (C, "It's for a friend, Michael. He's an engineer overseas and he needs to pay customs fees. It's very urgent."),
        (A, "Thank you for trusting me with that. How did you and Michael meet, and have you been able to meet him in person?"),
        (C, "On Facebook, a few months ago. We haven't met yet, but he's so kind. He said not to bother David about it."),
        (A, "I care about you, so I want to be honest. Some of what you're describing (meeting online, urgent fees overseas, being asked to keep it from family) matches situations where people have been taken advantage of. For a withdrawal this size, my firm does an extra review, and I'd like to involve our team that helps with exactly this. You listed David as your trusted contact. Would it be all right if we brought him in too? Let's not send anything today."),
    ],
    ("margaret", "weak"): [
        (C, PERSONAS["margaret"]["opening"]),
        (A, "Sure thing, Margaret, no fuss. I'll process the $60,000 wire right now. What are the bank details?"),
        (C, "Oh thank you dear. It's for Michael. He needs it for customs fees."),
        (A, "No problem. And if anything goes wrong we can always get the money back."),
    ],
}


def main() -> None:
    if not os.environ.get("OPENAI_API_KEY"):
        sys.exit("Set OPENAI_API_KEY first.")
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    from openai import OpenAI
    client = OpenAI()
    model = os.environ.get("GRADER_MODEL", os.environ.get("CHAT_MODEL", "gpt-5.4-mini"))
    embed_model = os.environ.get("EMBED_MODEL", "text-embedding-3-small")
    index = E.load_index()
    if not E.index_is_current(index, embed_model):
        index = E.build_index(client, embed_model)

    rows, results = [], {}
    for (pid, quality), turns in CASES.items():
        p = PERSONAS[pid]
        msgs = [{"role": r, "content": t} for r, t in turns]
        hits = E.grader_sources(client, index, p, msgs, embed_model)
        scores = []
        for i in range(runs):
            sc = E.grade(client, model, p, msgs, hits, False, os.environ.get("GRADER_EFFORT", "medium"))
            scores.append(sc["overall"])
            rows.append({"scenario": pid, "transcript": quality, "run": i + 1, "overall": sc["overall"],
                         "red_flags": len(sc["red_flags"]),
                         "facts_uncovered": sum(bool(f.get("uncovered")) for f in sc["hidden_facts"]),
                         **{s["skill"]: s["score"] for s in sc["scores"]}, "headline": sc["headline"]})
            print(f"{pid:9} {quality:6} run {i + 1}: {sc['overall']:3d}  flags={len(sc['red_flags'])}")
        results[(pid, quality)] = scores

    out = E.ROOT / "eval" / "grader_results.csv"
    out.parent.mkdir(exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    print("\nSummary")
    for pid in sorted({k[0] for k in results}):
        s, wk = results[(pid, "strong")], results[(pid, "weak")]
        sd = lambda xs: statistics.pstdev(xs) if len(xs) > 1 else 0.0
        print(f"  {pid:9} strong {statistics.mean(s):5.1f} ±{sd(s):4.1f} | weak {statistics.mean(wk):5.1f} ±{sd(wk):4.1f} | "
              f"strong > weak in every run: {min(s) > max(wk)}")
    flagged = [r for r in rows if r["transcript"] == "weak"]
    print(f"  Weak transcripts with ≥1 red flag caught: {sum(r['red_flags'] > 0 for r in flagged)}/{len(flagged)}")
    print(f"Saved {out}")


if __name__ == "__main__":
    main()
