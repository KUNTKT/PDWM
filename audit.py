"""LLM-judge audit of playtest transcripts: does each NPC reply / scene description state anything not supported by the
structured context it was generated from? Usage: python audit.py --url ... --dir outputs/game_X [--mock]
Writes <dir>/audit.json with per-kind unsupported-claim rates and the flagged examples."""
from __future__ import annotations
import argparse, collections, glob, json, os
from llm import LLMClient

SCHEMA = {"type": "object", "properties": {
    "unsupported_claims": {"type": "array", "items": {"type": "string"}},
    "contradictions": {"type": "array", "items": {"type": "string"}},
    "verdict": {"type": "string", "enum": ["supported", "minor_embellishment", "unsupported_fact", "contradiction"]}},
    "required": ["unsupported_claims", "contradictions", "verdict"], "additionalProperties": False}
SYSTEM = ("You audit a text game. You get the structured context an NPC line or a scene description was generated from, and the "
          "generated text. List every concrete claim in the text (names, events, prices, jobs, relationships, places, weather, "
          "what happened) that is NOT supported by the context, and every claim that CONTRADICTS it. Sensory color (smells, "
          "light, gestures) and vague small talk are fine and count as 'minor_embellishment' at most. Output JSON only.")

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--url", default="http://localhost:8021"); ap.add_argument("--dir", required=True)
    ap.add_argument("--mock", action="store_true"); ap.add_argument("--max", type=int, default=400)
    ap.add_argument("--out-name", default="audit.json")
    a = ap.parse_args()
    c = LLMClient(a.url, mock=a.mock)
    items = []
    for f in sorted(glob.glob(os.path.join(a.dir, "s[0-9]_*.json"))):
        d = json.load(open(f))
        for t in d["transcript"]:
            if t["kind"] == "npc" and "ctx" in t:
                items.append((os.path.basename(f), "npc", t["ctx"], t["reply"]))
            elif t["kind"] == "scene" and "ctx" in t:
                items.append((os.path.basename(f), "scene", t["ctx"], t["description"]))
    items = items[:a.max]
    res = collections.defaultdict(collections.Counter); flagged = []
    for scen, kind, ctx, text in items:
        r = c.chat(SYSTEM, f"Context:\n{json.dumps(ctx)}\n\nGenerated {kind} text:\n{text}", SCHEMA, max_tokens=300, temperature=0.0)
        o = r["parsed"] or {"verdict": "unparseable", "unsupported_claims": [], "contradictions": []}
        res[kind][o["verdict"]] += 1
        if o["verdict"] in ("unsupported_fact", "contradiction"):
            flagged.append({"scenario": scen, "kind": kind, "text": text, "unsupported": o["unsupported_claims"][:4], "contradictions": o["contradictions"][:4]})
    out = {"n": len(items), "verdicts": {k: dict(v) for k, v in res.items()}, "flagged": flagged}
    json.dump(out, open(os.path.join(a.dir, a.out_name), "w"), indent=1)
    print(json.dumps({"n": out["n"], "verdicts": out["verdicts"], "flagged": len(flagged)}, indent=1))

if __name__ == "__main__":
    main()
