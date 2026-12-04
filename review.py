"""Reviewer: an LLM reads a playtest transcript as a demanding player and files structured complaints.

python review.py --url http://localhost:8021 --dir outputs/game_X [--out-name review.json]
Complaints are suggestions for the human in the loop, not ground truth: every item is checked by hand before a fix.
"""
from __future__ import annotations

import argparse
import glob
import json
import os

from llm import LLMClient

ISSUES = ["contradiction", "repetition", "generic_reply", "unresponsive", "confusing", "boring", "bug", "good"]
SCHEMA = {"type": "object", "properties": {"complaints": {"type": "array", "items": {"type": "object", "properties": {
    "quote": {"type": "string"}, "issue": {"type": "string", "enum": ISSUES}, "severity": {"type": "integer", "minimum": 1, "maximum": 3},
    "why": {"type": "string"}, "suggestion": {"type": "string"}}, "required": ["quote", "issue", "severity", "why", "suggestion"], "additionalProperties": False}},
    "overall": {"type": "string"}, "fun_score": {"type": "integer", "minimum": 1, "maximum": 10}},
    "required": ["complaints", "overall", "fun_score"], "additionalProperties": False}
SYSTEM = (
    "You are a demanding player reviewing a session of a text game set in a small-world simulation (NPCs with memory, rumors, "
    "a world that moves on while you are away). Read the transcript (lines starting with '>' are the player's inputs; the rest "
    "is what the game showed). File complaints a real player would make: contradictions (the game says two incompatible things), "
    "repetition (the same description or line again), generic_reply (an NPC says nothing concrete), unresponsive (the game ignored "
    "or misread the input), confusing (unclear what happened or what to do), boring (nothing happens, no reason to act), bug "
    "(obviously broken output: ids, empty text, wrong names). Also note up to 2 'good' moments. Quote the exact text. Be concrete "
    "and terse. Output JSON only."
)


def chunks(lines, n=70):
    for i in range(0, len(lines), n):
        yield lines[i:i + n]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8021")
    ap.add_argument("--dir", required=True)
    ap.add_argument("--out-name", default="review.json")
    ap.add_argument("--mock", action="store_true")
    a = ap.parse_args()
    client = LLMClient(a.url, mock=a.mock)
    out = {}
    for path in sorted(glob.glob(os.path.join(a.dir, "s*_*.txt"))):
        name = os.path.basename(path)[:-4]
        lines = [l for l in open(path).read().splitlines() if l.strip() and not l.startswith("   [") and not l.startswith("   (bot thinks")]   # drop debug rows and the bot's own thoughts
        items, overall, scores = [], [], []
        for ch in chunks(lines):
            r = client.chat(SYSTEM, "Transcript:\n" + "\n".join(ch) + "\nFile your complaints.", SCHEMA, max_tokens=900, temperature=0.3)
            p = r["parsed"] or {}
            items += [c for c in p.get("complaints", []) if isinstance(c, dict)]
            overall.append(p.get("overall", "")); scores.append(p.get("fun_score"))
        out[name] = {"complaints": items, "overall": overall, "fun_score": [s for s in scores if s]}
        print(f"{name}: {len(items)} complaints, fun {out[name]['fun_score']}", flush=True)
    json.dump(out, open(os.path.join(a.dir, a.out_name), "w"), indent=1, ensure_ascii=False)
    tally = {}
    for v in out.values():
        for c in v["complaints"]:
            tally[c["issue"]] = tally.get(c["issue"], 0) + 1
    print(json.dumps(tally))


if __name__ == "__main__":
    main()
