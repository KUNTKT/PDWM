"""Round metrics: python metrics.py <results dir>"""
import collections, glob, json, os, sys
d = sys.argv[1]
S = json.load(open(os.path.join(d, "summary.json")))
inputs = sum(v["inputs"] for v in S["scenarios"].values()); wall = sum(v["wall_s"] for v in S["scenarios"].values())
tok = sum(m.get("prompt_tokens", 0) + m.get("completion_tokens", 0) for m in S["ops_total"].values() if isinstance(m, dict))
front = sum(S["ops_total"].get(op, {}).get("calls", 0) for op in ("scene", "parse", "reply", "patch"))
fb = {op: m.get("fallbacks", 0) for op, m in S["ops_total"].items() if m.get("fallbacks")}
print(f"scenarios {len(S['scenarios'])} inputs {inputs} s/input {wall/inputs:.2f} tok/input {tok/inputs:.0f} front_calls/input {front/inputs:.2f} fallbacks {fb}")
viol = collections.Counter()
for op, m in S["ops_total"].items():
    for k, v in m.items():
        if k.startswith("viol:"): viol[f"{op}:{k[5:]}"] += v
print("violations:", dict(viol.most_common(25)))
errs = {k: v["status"][-200:] for k, v in S["scenarios"].items() if v["status"] != "ok"}
if errs: print("ERRORS:", json.dumps(errs, indent=1))
# lore/bio/confide counts from transcripts
bios = collections.Counter(); conf = 0; lore = collections.Counter()
for p in glob.glob(os.path.join(d, "s*_*.json")):
    T = json.load(open(p))["transcript"]
    for t in T:
        if t["kind"] == "bio": bios["authored" if t["accepted"] else "template"] += 1
        if t["kind"] == "lore": lore["authored" if t["accepted"] else "template"] += 1
        if t["kind"] == "confide": conf += 1
print(f"lore {dict(lore)} bios {dict(bios)} confided {conf}")
rp = os.path.join(d, "review.json")
if os.path.exists(rp):
    R = json.load(open(rp)); c = collections.Counter(); n = len(R)
    for sc, v in R.items():
        for comp in v.get("complaints", []): c[comp.get("issue")] += 1
    print("review per scenario:", {k: round(v / n, 1) for k, v in sorted(c.items())})
    def avg(x):
        x = [v for v in x if isinstance(v, (int, float))]
        return round(sum(x) / len(x), 1) if x else None
    fun = {sc.split("_")[0]: avg(v.get("fun_score", [])) for sc, v in R.items()}
    vals = [v for v in fun.values() if v is not None]
    print("fun:", fun, "mean", round(sum(vals) / len(vals), 2) if vals else None)
