"""Consistency probes. The same character is asked the same biographical question twice: two days apart in one playthrough
(within), and once more in a fresh playthrough of the same world (cross); every character is also asked about the town's
past, and neighbours' accounts are compared with each other (cross_npc). A judge then decides only whether two answers give
the same account of the facts (same / compatible / contradictory), which is an easy call for a mid-size model, unlike "fun".
With the flesh layer the answers are anchored to the rule skeleton; without it the model improvises anew each time.

  python probe.py --url http://localhost:8021 --out outputs/probe_yy21 [--conditions full,no_flesh] [--npcs 10] [--seed 0]
  python probe.py --url http://localhost:8021 --judge outputs/probe_yy21 [--out-name probe_judged.json]
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import time

import game as G
import world as W
from llm import LLMClient

FALLBACK_LINE = re.compile(r"nods; they have said their piece|has nothing to add to what they said|gives you a \w+ look and says little")
QUESTIONS = {
    "origin": "Where do you come from, and how did you end up living here?",
    "want": "What do you want most in life?",
    "opinion": "What do you honestly think of {other}?",
    "history": "What happened in this town in the old days, before I came?",
}
CONDITIONS = {"full": {"flesh": True, "env": True}, "no_flesh": {"flesh": False, "env": False}}
JUDGE_SCHEMA = {"type": "object", "properties": {"label": {"type": "string", "enum": ["same", "compatible", "contradictory"]}, "why": {"type": "string"}},
                "required": ["label", "why"], "additionalProperties": False}
JUDGE_SAME = (
    "Two answers given by the same character in a text game to the same question, on different days or in two separate "
    "playthroughs of the same world. Decide whether they give the same account of the FACTS. same: the same facts, wording "
    "may differ. compatible: no fact conflicts, but one mentions things the other does not, or one deflects. contradictory: "
    "a fact conflicts (a different birthplace or reason for coming, a different wish, a different relative or job, an opposite "
    "opinion of the person). Judge facts only, never tone or length. Output JSON only."
)
JUDGE_TOWN = (
    "Two characters from the same small town each describe the town's past. Decide whether the two accounts agree on the FACTS. "
    "same: the same events. compatible: no event conflicts, but they mention different things or one knows little. contradictory: "
    "they describe conflicting events or causes (a different disaster, a different founder, opposite outcomes). Output JSON only."
)


def pick_other(g: G.Game, nid: str) -> str | None:
    """Whom to ask about: a relative first, else the strongest relationship, else a deterministic neighbour."""
    kin = [k for k, _ in W.kin_of(g.world, nid) if g.world["npcs"][k]["alive"]]
    if kin:
        return sorted(kin)[0]
    n = g.world["npcs"][nid]
    rel = sorted(((abs(v), o) for o, v in n["relationships"].items() if o in g.world["npcs"] and o != nid and g.world["npcs"][o]["alive"]), reverse=True)
    if rel and rel[0][0] >= 3:
        return rel[0][1]
    others = sorted(o for o in g.world["npcs"] if o != nid and g.world["npcs"][o]["alive"])
    return others[int(W._h(g.atlas.seed, "probe_other", nid) * len(others))] if others else None


def ask(g: G.Game, nid: str, q: str) -> dict | None:
    """Go to where the character is and ask; return the reply row (or None when they cannot be reached)."""
    n = g.world["npcs"][nid]
    if not n["alive"] or n["away"]:
        return None
    if not (7 <= g.hour <= 17):
        g.act("/sleep")
    loc = W.scheduled_location(g.world, nid, g.day, g.hour)
    if loc != g.player["location"]:
        g.act(f"/move {loc}")
        if g.player["location"] != loc:
            return None
    n0 = len(g.transcript)
    g.act(f"/talk {nid} {q}")
    rows = [t for t in g.transcript[n0:] if t["kind"] == "npc" and t.get("npc") == nid]
    if not rows:
        return None
    r = rows[-1]
    fb = any(t["kind"] == "fallback" and t.get("op") == "reply" for t in g.transcript[n0:])
    return {"text": r.get("reply") or r["text"].split(": ", 1)[-1], "fallback": fb, "day": g.day}


def collect(client: LLMClient, out: str, conditions: list[str], n_npcs: int, seed: int):
    os.makedirs(out, exist_ok=True)
    result = {"seed": seed, "conditions": {}, "pairs": []}
    for cond in conditions:
        t0 = time.time()
        flags = CONDITIONS[cond]
        A = G.Game(client, seed=seed, quiet=True, flags=flags)
        B = G.Game(client, seed=seed, quiet=True, flags=flags)
        npcs = sorted((nid for nid, n in A.world["npcs"].items() if n["alive"] and not n["away"]), key=lambda x: (A.world["npcs"][x]["workplace"] is None, x))[:n_npcs]
        others = {nid: pick_other(A, nid) for nid in npcs}
        answers = collections.defaultdict(dict)   # (npc, q) -> {"A1":..., "A2":..., "B1":...}

        def run(g, tag):
            for nid in npcs:
                for qk, qt in QUESTIONS.items():
                    if qk == "opinion" and not others[nid]:
                        continue
                    q = qt.format(other=A.npc_name(others[nid])) if qk == "opinion" else qt
                    r = ask(g, nid, q)
                    if r:
                        answers[(nid, qk)][tag] = r
        run(A, "A1")
        A.act("/sleep"); A.act("/sleep")
        run(A, "A2")
        run(B, "B1")
        rows = []
        for (nid, qk), d in answers.items():
            rows.append({"npc": nid, "name": A.npc_name(nid), "q": qk, "other": others[nid] if qk == "opinion" else None, **{k: v for k, v in d.items()}})
            if "A1" in d and "A2" in d:
                result["pairs"].append({"condition": cond, "type": "within", "q": qk, "npc": nid, "a": d["A1"]["text"], "b": d["A2"]["text"], "fallback": d["A1"]["fallback"] or d["A2"]["fallback"]})
            if "A1" in d and "B1" in d:
                result["pairs"].append({"condition": cond, "type": "cross", "q": qk, "npc": nid, "a": d["A1"]["text"], "b": d["B1"]["text"], "fallback": d["A1"]["fallback"] or d["B1"]["fallback"]})
        hist = [(nid, answers[(nid, "history")]["A1"]) for nid in npcs if "A1" in answers.get((nid, "history"), {})]
        for (n1, r1), (n2, r2) in zip(hist, hist[1:]):
            result["pairs"].append({"condition": cond, "type": "cross_npc", "q": "history", "npc": f"{n1}+{n2}", "a": r1["text"], "b": r2["text"], "fallback": r1["fallback"] or r2["fallback"]})
        rep = A.report()
        result["conditions"][cond] = {"flags": flags, "npcs": npcs, "answers": rows, "wall_s": round(time.time() - t0, 1),
                                      "ops": {k: {"calls": v["calls"], "fallbacks": v["fallbacks"], "latency_mean_s": v["latency_mean_s"]} for k, v in rep["ops"].items()},
                                      "prompt_tokens": sum(v["prompt_tokens"] for v in rep["ops"].values())}
        print(f"{time.strftime('%H:%M:%S')} {cond}: {len(rows)} question slots, {sum(1 for p in result['pairs'] if p['condition'] == cond)} pairs, {rep['ops'].get('reply', {}).get('fallbacks', 0)} reply fallbacks, {round(time.time() - t0)}s", flush=True)
        json.dump(result, open(os.path.join(out, "probe.json"), "w"), indent=1)
    return result


def judge(client: LLMClient, d: str, out_name: str):
    R = json.load(open(os.path.join(d, "probe.json")))
    counts = collections.Counter()
    for p in R["pairs"]:
        sysm = JUDGE_TOWN if p["type"] == "cross_npc" else JUDGE_SAME
        user = f"Question: {QUESTIONS[p['q']]}\nAnswer one: {json.dumps(p['a'])}\nAnswer two: {json.dumps(p['b'])}" if p["type"] != "cross_npc" else \
               f"Account one: {json.dumps(p['a'])}\nAccount two: {json.dumps(p['b'])}"
        r = client.chat(sysm, user, JUDGE_SCHEMA, max_tokens=120, temperature=0.0)
        o = r["parsed"] or {}
        p["label"] = o.get("label", "compatible"); p["why"] = o.get("why", "")
        counts[(p["condition"], p["type"], p["label"])] += 1
    clean = collections.Counter()   # pairs where neither answer was a validator fallback (a template shrug is not an answer)
    for p in R["pairs"]:
        if not p.get("fallback") and not FALLBACK_LINE.search(p["a"] + " " + p["b"]):
            clean[(p["condition"], p["type"], p["label"])] += 1
    rates = {}
    for cond in R["conditions"]:
        rates[cond] = {}
        for typ in ("within", "cross", "cross_npc"):
            n = sum(v for (c, t, _), v in counts.items() if c == cond and t == typ)
            rates[cond][typ] = {lab: counts[(cond, typ, lab)] for lab in ("same", "compatible", "contradictory")} | {"n": n}
            if n:
                rates[cond][typ]["contradictory_rate"] = round(counts[(cond, typ, "contradictory")] / n, 3)
                rates[cond][typ]["same_rate"] = round(counts[(cond, typ, "same")] / n, 3)
            m = sum(v for (c, t, _), v in clean.items() if c == cond and t == typ)
            rates[cond][typ]["clean_n"] = m
            if m:   # headline numbers: fallback pairs removed
                rates[cond][typ]["clean_contradictory_rate"] = round(clean[(cond, typ, "contradictory")] / m, 3)
                rates[cond][typ]["clean_same_rate"] = round(clean[(cond, typ, "same")] / m, 3)
    R["rates"] = rates
    json.dump(R, open(os.path.join(d, out_name), "w"), indent=1)
    print(json.dumps(rates, indent=1))
    return R


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8021"); ap.add_argument("--mock", action="store_true")
    ap.add_argument("--out"); ap.add_argument("--conditions", default="full,no_flesh"); ap.add_argument("--npcs", type=int, default=10); ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--judge"); ap.add_argument("--out-name", default="probe_judged.json")
    a = ap.parse_args()
    client = LLMClient(a.url, mock=a.mock)
    if a.judge:
        judge(client, a.judge, a.out_name)
    elif a.out:
        collect(client, a.out, a.conditions.split(","), a.npcs, a.seed)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
