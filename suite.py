"""The frozen evaluation suite: fixed seeds, fixed scenarios, fixed judge protocol.

  python suite.py --lock     record the source hash of every suite scenario (do this once, when the suite is declared frozen)
  python suite.py            verify nothing in the suite changed since the lock; exit 1 and name the drift otherwise

Rounds are comparable only when this check passes. Metrics on a suite run: metrics.py (objective counts from the logs),
review.py (absolute complaints, kept for continuity), pairwise.py (A/B preference against a reference round).
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import sys

import playtest as P

SUITE = {
    "version": 1,
    "seed": 0,
    "scenarios": ["s1_shopping_gossip", "s3_provocation", "s4_help_unemployed", "s7_travel_and_return", "s9_premise_viking", "s11_affordances",
                  "s13_natural_player", "s14_bot_merchant", "s15_bot_romantic", "s16_bot_detective", "s17_bot_wanderer", "s18_quests",
                  "s19_main_thread", "s20_full_arc", "s21_biographer", "s22_bot_confidant"],
    "judge": {"model": "Qwen3-8B", "absolute": "review.py (complaints by type, fun 1-10; chunks of 70 lines; temperature 0.3)",
              "pairwise": "pairwise.py (A vs B per scenario, both orders, temperature 0; win rate and ties)"},
    "objective": "metrics.py: inputs, s/input, tok/input, front calls/input, fallbacks, validator hits, lore/bio/env authored vs template, confidences",
}
LOCK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "suite_lock.json")


def _src(name: str) -> str:
    fn = P.SCENARIOS[name]
    # scenarios are lambdas over named functions or bots: hash the named function's source when there is one, else the lambda's
    target = None
    for cand in (name, name.split("_")[0] + "_" + "_".join(name.split("_")[1:])):
        target = getattr(P, cand, None) or target
    src = inspect.getsource(target) if target else inspect.getsource(fn)
    if "bot" in name:
        src += json.dumps(P.PERSONAS, sort_keys=True) + P.SYSTEM_PLAYER
    if name in P.PREMISES:
        src += P.PREMISES[name]
    src += inspect.getsource(P.llm_player) + inspect.getsource(P.readable)
    return hashlib.sha256(src.encode()).hexdigest()[:16]


def hashes() -> dict:
    return {n: _src(n) for n in SUITE["scenarios"]}


if __name__ == "__main__":
    h = hashes()
    if "--lock" in sys.argv:
        json.dump({"suite": SUITE, "hashes": h}, open(LOCK, "w"), indent=1)
        print("locked", len(h), "scenarios ->", LOCK)
        sys.exit(0)
    if not os.path.exists(LOCK):
        print("no lock file; run with --lock first"); sys.exit(1)
    lock = json.load(open(LOCK))
    drift = [n for n in h if lock["hashes"].get(n) != h[n]] + [n for n in lock["hashes"] if n not in h]
    if drift or lock["suite"] != SUITE:
        print("SUITE DRIFT:", drift or "suite definition changed"); sys.exit(1)
    print("suite v%d intact: %d scenarios, seed %d" % (SUITE["version"], len(h), SUITE["seed"]))
