"""PDWM smoke test: rules-decide + LLM-details (R) vs LLM-as-simulator (F), on a vLLM server.

Arms
  R        rules decide events; LLM instantiates details under a JSON schema; validator + up to 2 retries; fallback template
  F        LLM evolves each location node daily (free content, JSON schema for shape); violations logged; state committed as is
  F_nog    like F for a few days but WITHOUT guided decoding, to measure raw schema validity

Usage: python run_smoke.py --url http://host:8021 --out outputs/qwen3_8b --days 30 [--mock]
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures as cf
import copy
import json
import os
import statistics
import time

import world as W
from llm import (LLMClient, free_evolution_schema, free_user, instantiate_schema, instantiate_user,
                 SYSTEM_FREE, SYSTEM_INSTANTIATE)


def vtype(v: str) -> str:
    return v.split(":")[0]


class Meter:
    def __init__(self):
        self.calls = 0
        self.lat = []
        self.prompt_tok = 0
        self.compl_tok = 0
        self.schema_valid = 0
        self.wall = 0.0

    def add(self, r):
        self.calls += 1
        self.lat.append(r["latency"])
        u = r.get("usage") or {}
        self.prompt_tok += u.get("prompt_tokens", 0)
        self.compl_tok += u.get("completion_tokens", 0)
        self.schema_valid += 1 if r["schema_valid"] else 0

    def summary(self):
        return {"calls": self.calls, "schema_valid_rate": round(self.schema_valid / max(1, self.calls), 4),
                "latency_mean_s": round(statistics.mean(self.lat), 2) if self.lat else None,
                "latency_p95_s": round(sorted(self.lat)[int(0.95 * (len(self.lat) - 1))], 2) if self.lat else None,
                "prompt_tokens": self.prompt_tok, "completion_tokens": self.compl_tok,
                "wall_s": round(self.wall, 1),
                "completion_tok_per_s": round(self.compl_tok / self.wall, 1) if self.wall else None}


# ------------------------------------------------------------------ arm R

def run_R(client: LLMClient, days: int, seed: int, workers: int, log):
    world = W.new_world(seed)
    init = copy.deepcopy(world)
    meter = Meter()
    viol_first = collections.Counter()
    viol_final = collections.Counter()
    n_events = n_first_ok = n_retry_ok = n_fallback = 0
    samples = []
    t_wall = time.time()

    def handle(event):
        nonlocal n_first_ok, n_retry_ok, n_fallback
        involved = [W.npc_brief(world, n) for n in event["npcs"]]
        presence = {h: W.present_at(world, event["location"], event["day"], h) for h in (7, 9, 12, 15, 17, 19, 21)}
        candidates = sorted({x for v in presence.values() for x in v} | set(event["npcs"]))
        schema = instantiate_schema(event["type"], candidates)
        errs_hist = []
        for attempt in range(3):
            r = client.chat(SYSTEM_INSTANTIATE, instantiate_user(event, involved, presence, errs_hist[-1] if errs_hist else None), schema)
            meter.add(r)
            out = r["parsed"] or {}
            errs = W.check_instantiation(world, event, out) if r["parsed"] is not None else ["unparseable"]
            errs_hist.append(errs if not errs else errs + ["text:" + (r["text"] or "")[:300].replace("\n", " ")])
            if attempt == 0:
                for e in errs:
                    viol_first[vtype(e)] += 1
            if not errs:
                if attempt == 0:
                    n_first_ok += 1
                else:
                    n_retry_ok += 1
                return event, out, errs_hist, r["text"]
        n_fallback += 1
        for e in errs_hist[-1]:
            viol_final[vtype(e)] += 1
        return event, None, errs_hist, None

    for d in range(days):
        events = W.advance_day(world)
        n_events += len(events)
        with cf.ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(handle, events))
        for event, out, errs_hist, text in results:
            if out is not None:
                for mc in out.get("mood_changes", []):
                    world["npcs"][mc["npc"]]["mood"] = mc["mood"]
            if len(samples) < 12:
                samples.append({"event": event, "out": out, "errors": errs_hist})
        log(f"R day {d}: {len(events)} events, calls so far {meter.calls}")
    meter.wall = time.time() - t_wall
    return {"arm": "R", "days": days, "events": n_events, "first_attempt_ok": n_first_ok, "retry_ok": n_retry_ok,
            "fallback": n_fallback,
            "violations_first_attempt": dict(viol_first), "violations_after_retry": dict(viol_final),
            "violations_first_per_100_patches": round(100 * sum(viol_first.values()) / max(1, n_events), 1),
            "violations_committed_per_100_patches": round(100 * sum(viol_final.values()) / max(1, n_events), 1),
            "llm": meter.summary(), "health": W.world_health(world, init), "samples": samples}


# ------------------------------------------------------------------ arm F

def run_F(client: LLMClient, days: int, seed: int, workers: int, log, guided: bool = True, name: str = "F", checkpoint=None):
    world = W.new_world(seed)
    init = copy.deepcopy(world)
    meter = Meter()
    viol = collections.Counter()
    n_patches = 0
    samples = []
    recent: list[str] = []
    schema = free_evolution_schema() if guided else None
    t_wall = time.time()
    nodes = [l for l in world["locations"]]

    def handle(loc):
        view = W.node_view(world, loc)
        r = client.chat(SYSTEM_FREE, free_user(view, recent), schema, max_tokens=900)
        return loc, r

    for d in range(days):
        world["time"]["day"] = d + 1
        before = copy.deepcopy(world)
        with cf.ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(handle, nodes))
        day_summaries = []
        for loc, r in results:
            meter.add(r)
            n_patches += 1
            out = r["parsed"]
            if out is None or not isinstance(out, dict):
                viol["unparseable"] += 1
                continue
            errs = W.check_free_evolution(before, loc, out)
            for e in errs:
                viol[vtype(e)] += 1
            W.apply_free_evolution(world, loc, out)
            for ev in out.get("events", [])[:2]:
                day_summaries.append(f"day {d+1} {loc}: {ev.get('summary','')[:120]}")
            if len(samples) < 8:
                samples.append({"loc": loc, "day": d + 1, "out": out, "errors": errs})
        recent.extend(day_summaries[:6])
        log(f"{name} day {d}: {len(results)} nodes, violations so far {sum(viol.values())}")
        if checkpoint:
            meter.wall = time.time() - t_wall
            checkpoint({"arm": name, "guided": guided, "days_done": d + 1, "patches": n_patches, "violations": dict(viol),
                        "violations_per_100_patches": round(100 * sum(viol.values()) / max(1, n_patches), 1),
                        "llm": meter.summary(), "health": W.world_health(world, init), "samples": samples})
    meter.wall = time.time() - t_wall
    return {"arm": name, "guided": guided, "days": days, "patches": n_patches, "violations": dict(viol),
            "violations_per_100_patches": round(100 * sum(viol.values()) / max(1, n_patches), 1),
            "llm": meter.summary(), "health": W.world_health(world, init), "samples": samples}


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8021")
    ap.add_argument("--model", default="m")
    ap.add_argument("--out", required=True)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--nog-days", type=int, default=4)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--r-seeds", type=int, default=3, help="run arm R for this many consecutive seeds")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--arms", default="R,F,F_nog")
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--label", default="")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    logf = open(os.path.join(a.out, "log.txt"), "a")

    def log(msg):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        logf.write(line + "\n"); logf.flush()

    client = LLMClient(a.url, a.model, mock=a.mock)
    report = {"label": a.label, "model": a.model, "seed": a.seed, "arms": {}}
    arms = a.arms.split(",")
    if "R" in arms:
        for s in range(a.r_seeds):
            key = "R" if a.r_seeds == 1 else f"R_s{a.seed + s}"
            report["arms"][key] = run_R(client, a.days, a.seed + s, a.workers, log)
            json.dump(report, open(os.path.join(a.out, "report.json"), "w"), indent=1)
    def ckpt(name):
        def _f(partial):
            report["arms"][name] = partial
            json.dump(report, open(os.path.join(a.out, "report.json"), "w"), indent=1)
        return _f
    if "F" in arms:
        report["arms"]["F"] = run_F(client, a.days, a.seed, a.workers, log, guided=True, name="F", checkpoint=ckpt("F"))
        json.dump(report, open(os.path.join(a.out, "report.json"), "w"), indent=1)
    if "F_nog" in arms:
        report["arms"]["F_nog"] = run_F(client, a.nog_days, a.seed, a.workers, log, guided=False, name="F_nog", checkpoint=ckpt("F_nog"))
        json.dump(report, open(os.path.join(a.out, "report.json"), "w"), indent=1)
    log("done")
    print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk != "samples"} for k, v in report["arms"].items()}, indent=1))


if __name__ == "__main__":
    main()
