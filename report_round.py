"""One compact table per round directory: objective metrics, absolute review, pairwise verdicts, claim faithfulness
(every judge file present), probe contradiction rates. Usage: python report_round.py results/yy20 [results/yy20_noflesh ...]"""
import glob
import json
import os
import statistics
import sys


def metrics(d):
    S = json.load(open(os.path.join(d, "summary.json")))
    sc = S["scenarios"]
    inputs = sum(v["inputs"] for v in sc.values()); wall = sum(v["wall_s"] for v in sc.values())
    ops = S["ops_total"]
    tok = sum(m["prompt_tokens"] + m["completion_tokens"] for m in ops.values())
    fb = {op: m["fallbacks"] for op, m in ops.items() if m.get("fallbacks")}
    auth = {}
    for op in ("lore", "bio", "place"):
        if op in ops and ops[op]["calls"]:
            auth[op] = f"{ops[op]['calls'] - ops[op]['fallbacks']}/{ops[op]['calls']}"
    viol = {k[5:]: v for op, m in ops.items() for k, v in m.items() if k.startswith("viol:") and v}
    errs = [k for k, v in sc.items() if not v["status"].startswith("ok")]
    return {"scenarios": len(sc), "inputs": inputs, "s_per_input": round(wall / inputs, 2), "tok_per_input": round(tok / inputs), "fallbacks": fb,
            "authored": auth, "flags": S.get("flags"), "errors": errs, "top_violations": dict(sorted(viol.items(), key=lambda x: -x[1])[:6])}


def review(d):
    out = {}
    for p in glob.glob(os.path.join(d, "review*.json")):
        R = json.load(open(p))
        scores = []
        for v in R.values():
            if isinstance(v, dict):
                fs = v.get("fun_score")
                fs = fs if isinstance(fs, list) else [fs]
                scores += [x for x in fs if isinstance(x, (int, float))]
        if scores:
            out[os.path.basename(p)] = {"fun_mean": round(statistics.mean(scores), 2), "n": len(scores), "min": min(scores), "max": max(scores)}
    return out


def pairwise(d):
    out = {}
    for p in glob.glob(os.path.join(d, "pairwise_vs_*.json")):
        P = json.load(open(p))
        out[os.path.basename(p)[12:-5]] = P["wins"]
    return out


def claims(d):
    out = {}
    for p in glob.glob(os.path.join(d, "claims*.json")):
        C = json.load(open(p))
        out[os.path.basename(p)] = C["rates"]
    return out


def probe(d):
    out = {}
    for p in glob.glob(os.path.join(d, "probe_judged*.json")):
        P = json.load(open(p))
        out[os.path.basename(p)] = {c: {t: (v.get("contradictory_rate"), v.get("same_rate"), v["n"]) for t, v in r.items()} for c, r in P["rates"].items()}
    return out


for d in sys.argv[1:]:
    print("=" * 90 + f"\n{d}")
    if os.path.exists(os.path.join(d, "summary.json")):
        print("metrics ", json.dumps(metrics(d)))
    for name, fn in (("review  ", review), ("pairwise", pairwise), ("claims  ", claims), ("probe   ", probe)):
        r = fn(d)
        if r:
            print(name, json.dumps(r))
