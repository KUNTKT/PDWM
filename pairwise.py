"""Pairwise judge: which of two rounds' sessions is the better game, scenario by scenario, both orders.

  python pairwise.py --url http://localhost:8021 --a outputs/game_X_yy18 --b outputs/game_X_yy19 [--out pairwise_vs_yy18.json]

Absolute 1-10 scores from a small judge collapse to 2-3 for everything; a forced choice between two transcripts of the
same scripted inputs is what it can still do. Each pair is judged twice with the order swapped (position bias); a
scenario counts as a win only if both orders agree, otherwise it is a tie. Writes win/tie counts and the reasons.
"""
from __future__ import annotations

import argparse
import glob
import json
import os

from llm import LLMClient

SCHEMA = {"type": "object", "properties": {"better": {"type": "string", "enum": ["first", "second", "same"]}, "why": {"type": "string"}},
          "required": ["better", "why"], "additionalProperties": False}
SYSTEM = (
    "You compare two sessions of the same text game, played with the same inputs (lines starting with '>'). Judge which session a "
    "demanding player would rather have played: NPCs that answer what was asked with concrete, consistent, non-repetitive detail; "
    "a world that reacts to the player; descriptions that are specific to the place and moment; no broken output. Ignore length. "
    "Answer 'first' or 'second', or 'same' only if there is truly nothing to choose. Output JSON only."
)


def strip(path: str) -> str:
    return "\n".join(l for l in open(path).read().splitlines() if l.strip() and not l.startswith("   [") and not l.startswith("   (bot thinks"))[:14000]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8021"); ap.add_argument("--a", required=True); ap.add_argument("--b", required=True)
    ap.add_argument("--out", default=None); ap.add_argument("--mock", action="store_true")
    a = ap.parse_args()
    client = LLMClient(a.url, mock=a.mock)
    out = {"a": a.a, "b": a.b, "scenarios": {}}
    wins = {"a": 0, "b": 0, "tie": 0}
    for pa in sorted(glob.glob(os.path.join(a.a, "s*_*.txt"))):
        name = os.path.basename(pa)[:-4]
        pb = os.path.join(a.b, name + ".txt")
        if not os.path.exists(pb):
            continue
        ta, tb = strip(pa), strip(pb)
        votes = []
        for first, second, tag in ((ta, tb, "ab"), (tb, ta, "ba")):
            r = client.chat(SYSTEM, f"SESSION FIRST:\n{first}\n\nSESSION SECOND:\n{second}\n\nWhich is better?", SCHEMA, max_tokens=200, temperature=0.0)
            p = r["parsed"] or {}
            pick = p.get("better", "same")
            votes.append(("a" if pick == "first" else "b" if pick == "second" else "tie") if tag == "ab" else ("b" if pick == "first" else "a" if pick == "second" else "tie"))
            out["scenarios"].setdefault(name, []).append({"order": tag, "pick": pick, "why": p.get("why", "")})
        verdict = votes[0] if votes[0] == votes[1] else "tie"
        wins[verdict] += 1
        out["scenarios"][name].append({"verdict": verdict})
        print(f"{name}: {votes} -> {verdict}", flush=True)
    out["wins"] = wins
    print("WINS", wins)
    json.dump(out, open(a.out or os.path.join(a.b, "pairwise_vs_" + os.path.basename(a.a.rstrip("/")) + ".json"), "w"), indent=1)


if __name__ == "__main__":
    main()
