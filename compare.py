"""Compact comparison of playtest result dirs: python compare.py results/game_A results/game_B ..."""
import json, os, sys, collections
dirs = sys.argv[1:]
ops = ["scene", "parse", "reply", "patch", "instantiate", "player_bot"]
print(f"{'op':12s} " + " | ".join(f"{os.path.basename(d)[:28]:>28s}" for d in dirs))
rows = collections.defaultdict(dict)
for d in dirs:
    s = json.load(open(os.path.join(d, "summary.json")))["ops_total"]
    for op in ops:
        m = s.get(op)
        if not m: rows[op][d] = "-"; continue
        viol = {k[5:]: v for k, v in m.items() if k.startswith("viol:")}
        rows[op][d] = f"{m['calls']:3d} calls {m['fallbacks']:2d} fb {m['latency_mean_s']:4.2f}s " + ",".join(f"{k}={v}" for k, v in sorted(viol.items(), key=lambda kv: -kv[1])[:4])
for op in ops:
    print(f"{op:12s} " + " | ".join(f"{rows[op].get(d,'-'):>28s}" for d in dirs))
for d in dirs:
    s = json.load(open(os.path.join(d, "summary.json")))["scenarios"]
    print(os.path.basename(d), {k: (v["status"][:5], v["inputs"], v["day"]) for k, v in s.items()})
    for f in sorted(os.listdir(d)):
        if f.startswith("s") and f.endswith(".json") and f != "summary.json":
            t = json.load(open(os.path.join(d, f)))["transcript"]
            fb = [x for x in t if x["kind"] == "fallback"]
            for x in fb[:3]:
                print("   FB", f[:3], x["op"], x["errors"][:2], (x.get("text") or "")[:120].replace("\n", " "))
