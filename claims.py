"""Claim-level faithfulness: every NPC line and LLM scene is split into atomic claims, each judged against the structured
context the model was given (supported / unsupported / contradicted). FActScore-style, with the world state as the source.

  python claims.py --url http://localhost:8021 --dir outputs/game_X_yy19            judge a round -> <dir>/claims.json (+ rates)
  python claims.py --sample results/yy17 results/yy18 --n 300 --out calib/sample.jsonl   draw a labeling sample across rounds
  python claims.py --label calib/sample.jsonl                                        label it yourself in the terminal (s/u/c/n, q to stop)
  python claims.py --compare <dir> [--a-name claims.json --b-name claims_Qwen3-14B.json]   agreement of two judges on the same claims
  python claims.py --agree calib/sample.jsonl                                       model-vs-you agreement (accuracy, Cohen's kappa)

The judge is the served model; the self-labeled sample calibrates it (report agreement in the paper, and only trust rates
whose kappa is decent). A claim is "unsupported" when the context neither says nor implies it; "contradicted" when the
context says otherwise (a wrong place, a wrong relative, a fact the speaker could not know).
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import random

from llm import LLMClient

SPLIT_SCHEMA = {"type": "object", "properties": {"claims": {"type": "array", "items": {"type": "string"}}}, "required": ["claims"], "additionalProperties": False}
SPLIT_SYSTEM = (
    "Split a short piece of game text into its atomic factual claims: one simple sentence each, about the world (who, what, where, "
    "when, relations, states, prices, events, reasons), in the third person, keeping names and keeping negations exactly as said "
    "('refused to bury' stays a refusal). Skip anything that is not a checkable fact: greetings, questions, invitations, offers, "
    "refusals, advice, intentions, wishes, feelings, opinions, and trivial statements (that someone is a person, that the speaker is "
    "speaking). At most 8 claims. Output JSON only."
)
LABELS = ["supported", "unsupported", "contradicted", "not_checkable"]
JUDGE_SCHEMA = {"type": "object", "properties": {"label": {"type": "string", "enum": LABELS}, "why": {"type": "string"}},
                "required": ["label", "why"], "additionalProperties": False}
JUDGE_SYSTEM = (
    "You check one claim made by a character or narrator in a text game against the structured context that character was given, "
    "plus a line of background that is true of the whole world. Labels: supported = the context or background states or directly "
    "implies it, including small colour consistent with it (a busy morning, a smile, a tired look). contradicted = the context or "
    "background says otherwise: a wrong place, a wrong relative or job, a wrong price or deadline, a person or event that the context "
    "rules out. unsupported = neither says nor implies it: an invented detail, person, event, reason or rumour. Use unsupported, not "
    "contradicted, when the context is merely silent. not_checkable = the claim is not a fact about the world (an invitation, "
    "offer, refusal, intention, advice, feeling or a trivial statement). Output JSON only."
)


def units(path: str):
    """(id, kind, text, context, world line) for every LLM-rendered utterance in a scenario file."""
    J = json.load(open(path))
    name = os.path.basename(path)[:-5]
    for i, t in enumerate(J["transcript"]):
        if t["kind"] == "npc" and t.get("ctx") and t.get("reply"):
            yield f"{name}#{i}", "npc", t["reply"], t["ctx"], t.get("world", "")
        elif t["kind"] == "scene" and t.get("ctx") and t.get("description") and not t.get("template"):
            yield f"{name}#{i}", "scene", t["description"], t["ctx"], t.get("world", "")


def judge_round(client: LLMClient, d: str, out_name: str = "claims.json") -> dict:
    """A second judge (out_name != claims.json) reuses the first judge's claim split when claims.json exists, so the two
    label the same claims and `--compare` can report their agreement."""
    out = {"units": [], "rates": {}}
    counts = collections.Counter()
    prior = {}
    if out_name != "claims.json" and os.path.exists(os.path.join(d, "claims.json")):
        prior = {u["id"]: [c["claim"] for c in u["claims"]] for u in json.load(open(os.path.join(d, "claims.json")))["units"]}
        out["split_from"] = "claims.json"
    for path in sorted(glob.glob(os.path.join(d, "s*_*.json"))):
        for uid, kind, text, ctx, world in units(path):
            if uid in prior:
                claims = prior[uid]
            else:
                r = client.chat(SPLIT_SYSTEM, "Text: " + json.dumps(text), SPLIT_SCHEMA, max_tokens=300, temperature=0.0)
                claims = [c for c in ((r["parsed"] or {}).get("claims") or []) if isinstance(c, str) and c.strip()][:8]
            labels = []
            for c in claims:
                j = client.chat(JUDGE_SYSTEM, (f"Background: {world}\n" if world else "") + "Context:\n" + json.dumps(ctx)[:6000] + "\nClaim: " + json.dumps(c),
                                JUDGE_SCHEMA, max_tokens=120, temperature=0.0)
                p = j["parsed"] or {}
                lab = p.get("label", "unsupported")
                labels.append({"claim": c, "label": lab, "why": p.get("why", "")})
                counts[(kind, lab)] += 1
            out["units"].append({"id": uid, "kind": kind, "text": text, "claims": labels})
        print(f"{os.path.basename(path)}: {sum(len(u['claims']) for u in out['units'])} claims so far", flush=True)
    for kind in ("npc", "scene"):   # rates over checkable claims; not_checkable reported as a share of all claims
        n_all = sum(v for (k, _), v in counts.items() if k == kind)
        n = n_all - counts[(kind, "not_checkable")]
        out["rates"][kind] = {lab: round(counts[(kind, lab)] / n, 3) if n else None for lab in ("supported", "unsupported", "contradicted")} | \
                             {"claims": n, "not_checkable_share": round(counts[(kind, "not_checkable")] / n_all, 3) if n_all else None}
    json.dump(out, open(os.path.join(d, out_name), "w"), indent=1)
    print(json.dumps(out["rates"], indent=1))
    return out


def sample(dirs: list[str], n: int, out: str):
    rows = []
    for d in dirs:
        cj = os.path.join(d, "claims.json")
        if os.path.exists(cj):
            for u in json.load(open(cj))["units"]:
                ctx = None
                for path in glob.glob(os.path.join(d, u["id"].split("#")[0] + ".json")):
                    T = json.load(open(path))["transcript"]
                    ctx = T[int(u["id"].split("#")[1])].get("ctx"); world = T[int(u["id"].split("#")[1])].get("world", "")
                for c in u["claims"]:
                    rows.append({"round": os.path.basename(d.rstrip("/")), "unit": u["id"], "kind": u["kind"], "text": u["text"], "claim": c["claim"],
                                 "model": c["label"], "context": ctx, "world": world, "human": None})
    random.Random(0).shuffle(rows)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w") as f:
        for r in rows[:n]:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"wrote {min(n, len(rows))} of {len(rows)} claims to {out}")


def label(path: str):
    rows = [json.loads(l) for l in open(path)]
    keys = {"s": "supported", "u": "unsupported", "c": "contradicted", "n": "not_checkable"}
    for i, r in enumerate(rows):
        if r.get("human"):
            continue
        print("\n" + "=" * 100 + f"\n[{i + 1}/{len(rows)}] {r['kind']} ({r['round']})\nCONTEXT: " + json.dumps(r["context"], ensure_ascii=False)[:1800])
        print("TEXT: " + r["text"] + "\nCLAIM: " + r["claim"])
        while True:
            k = input("s=supported  u=unsupported  c=contradicted  n=not_checkable  q=quit > ").strip().lower()
            if k == "q":
                _save(path, rows); return
            if k in keys:
                r["human"] = keys[k]; break
        if (i + 1) % 10 == 0:
            _save(path, rows)
    _save(path, rows)


def _save(path, rows):
    with open(path, "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def agree(path: str):
    rows = [json.loads(l) for l in open(path) if json.loads(l).get("human")]
    if not rows:
        print("no labels yet"); return
    labs = LABELS
    n = len(rows)
    acc = sum(r["model"] == r["human"] for r in rows) / n
    pm = collections.Counter(r["model"] for r in rows); ph = collections.Counter(r["human"] for r in rows)
    pe = sum(pm[l] / n * ph[l] / n for l in labs)
    kappa = (acc - pe) / (1 - pe) if pe < 1 else 1.0
    conf = collections.Counter((r["human"], r["model"]) for r in rows)
    print(f"labeled {n}  accuracy {acc:.2f}  kappa {kappa:.2f}")
    print("human \\ model " + " ".join(f"{l[:7]:>8}" for l in labs))
    for h in labs:
        print(f"{h[:13]:>13} " + " ".join(f"{conf[(h, m)]:>8}" for m in labs))
    # the rates you can quote: human-labeled unsupported+contradicted share per kind
    for kind in ("npc", "scene"):
        rk = [r for r in rows if r["kind"] == kind]
        if rk:
            bad = sum(r["human"] != "supported" for r in rk) / len(rk)
            print(f"{kind}: {len(rk)} labeled claims, {bad:.1%} not supported (human)")


def compare(d: str, a_name: str, b_name: str):
    """Agreement of two judges that labeled the same claims (accuracy, Cohen's kappa, confusion)."""
    A = {u["id"]: u for u in json.load(open(os.path.join(d, a_name)))["units"]}
    B = {u["id"]: u for u in json.load(open(os.path.join(d, b_name)))["units"]}
    pairs = []
    for uid, ua in A.items():
        ub = B.get(uid)
        if not ub:
            continue
        la = {c["claim"]: c["label"] for c in ua["claims"]}
        for c in ub["claims"]:
            if c["claim"] in la:
                pairs.append((la[c["claim"]], c["label"], ua["kind"]))
    if not pairs:
        print("no shared claims"); return
    labs = LABELS
    n = len(pairs)
    acc = sum(a == b for a, b, _ in pairs) / n
    pa = collections.Counter(a for a, _, _ in pairs); pb = collections.Counter(b for _, b, _ in pairs)
    pe = sum(pa[l] / n * pb[l] / n for l in labs)
    kappa = (acc - pe) / (1 - pe) if pe < 1 else 1.0
    conf = collections.Counter((a, b) for a, b, _ in pairs)
    print(f"{a_name} vs {b_name}: {n} shared claims  agreement {acc:.2f}  kappa {kappa:.2f}")
    print(f"{a_name[:12]:>12} \\ {b_name[:12]:<12} " + " ".join(f"{l[:7]:>8}" for l in labs))
    for a in labs:
        print(f"{a[:25]:>25} " + " ".join(f"{conf[(a, b)]:>8}" for b in labs))
    for kind in ("npc", "scene"):
        pk = [(a, b) for a, b, k in pairs if k == kind]
        if pk:
            print(f"{kind}: {len(pk)} claims; not-supported rate {a_name}: {sum(a != 'supported' for a, _ in pk) / len(pk):.1%}  {b_name}: {sum(b != 'supported' for _, b in pk) / len(pk):.1%}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8021"); ap.add_argument("--dir"); ap.add_argument("--mock", action="store_true")
    ap.add_argument("--sample", nargs="*"); ap.add_argument("--n", type=int, default=300); ap.add_argument("--out", default="calib/sample.jsonl")
    ap.add_argument("--label"); ap.add_argument("--agree"); ap.add_argument("--out-name", default="claims.json")
    ap.add_argument("--compare", help="dir: agreement between two judges' files (--a-name, --b-name) on the same claims")
    ap.add_argument("--a-name", default="claims.json"); ap.add_argument("--b-name", default="claims_Qwen3-14B.json")
    a = ap.parse_args()
    if a.compare:
        compare(a.compare, a.a_name, a.b_name)
    elif a.dir:
        judge_round(LLMClient(a.url, mock=a.mock), a.dir, a.out_name)
    elif a.sample:
        sample(a.sample, a.n, a.out)
    elif a.label:
        label(a.label)
    elif a.agree:
        agree(a.agree)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
