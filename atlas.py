"""Atlas: the container of all settlements of the infinite world, with four fidelity tiers.

  hot    the settlement the player is in: hourly schedule, daily settle + LLM-narrated events (driven by game.py)
  warm   visited in the last WARM_DAYS days: numeric settle_day every day, events kept as template facts (no LLM)
  cold   older: compressed to a small summary (numbers + memories of the player); on return, catch_up() samples
         the consequences of the whole absence in closed form (cost independent of how long you were away)
  latent never visited: nothing but the seed; make_spec() recreates the same place whenever it is first perceived
"""
from __future__ import annotations

import math

import gen
import world as W
from macro import Macro

WARM_DAYS = 7
NARRATE_MAX = 3          # catch-up events handed to the LLM on return; the rest are applied silently
IMPORTANCE = {"dies": 6, "shop_closes": 5, "shop_reopens": 5, "leaves": 4, "conscripted": 4, "refugee_arrives": 3, "finds_work": 3, "public_quarrel": 2, "windfall": 1}


def _z(u: float) -> float:
    """Rough standard-normal quantile from a uniform (Tukey lambda-ish), good enough for sampling cash."""
    u = min(max(u, 1e-6), 1 - 1e-6)
    return (u ** 0.14 - (1 - u) ** 0.14) / 0.1975


class Atlas:
    def __init__(self, seed: int, origin_spec: dict | None = None, era: dict | None = None):
        self.seed = seed
        self.macro = Macro(seed, era=era)
        self.day = 1
        self.s: dict[str, dict] = {}
        self.origin_spec = origin_spec or W.harrowmere_spec()
        self.origin_spec["region"] = self.macro.region((0, 0))["id"]
        if origin_spec and origin_spec.get("terrain"):
            self.macro.region((0, 0))["terrain"] = origin_spec["terrain"]

    # ------------------------------------------------------------ specs and entries
    def key(self, coords) -> str:
        return gen.key(coords)

    def spec(self, coords) -> dict:
        k = self.key(coords)
        if k in self.s:
            return self.s[k]["spec"]
        if tuple(coords) == (0, 0):
            return self.origin_spec
        return gen.make_spec(self.seed, tuple(coords), self.macro.region(coords))

    def entry(self, coords) -> dict | None:
        return self.s.get(self.key(coords))

    def ensure(self, coords) -> dict:
        """Materialise a latent settlement (first perception). Its clock starts now: nothing happened before it was seen."""
        k = self.key(coords)
        if k not in self.s:
            spec = self.spec(coords)
            w = W.new_world(self.seed, spec, self.day)
            self.s[k] = {"key": k, "coords": tuple(coords), "spec": spec, "world": w, "tier": "warm", "frozen_day": None,
                         "summary": None, "last_visit_day": self.day, "visits": 0, "news_month": self.day // 30}
        return self.s[k]

    def world(self, coords) -> dict:
        e = self.ensure(coords)
        if e["world"] is None:
            self.wake(coords)
        return e["world"]

    def pressure(self, coords, day: int | None = None) -> dict:
        return self.macro.region_params(self.spec(coords)["region"], self.day if day is None else day)

    def region_of(self, coords) -> dict:
        return self.macro.region(coords)

    def roads(self, coords) -> list[dict]:
        return gen.roads(self.seed, tuple(coords), self.macro.terrain_of)

    def newcomer(self, coords):
        spec = self.spec(coords)
        return lambda tag, home: gen.new_npc(self.seed, spec, tag, "unemployed", None, home)

    # ------------------------------------------------------------ tiers
    def set_hot(self, coords):
        e = self.ensure(coords)
        if e["world"] is None:
            self.wake(coords)
        e["tier"] = "hot"
        e["last_visit_day"] = self.day
        e["visits"] += 1

    def hibernate(self, coords) -> None:
        """Cold tier: keep only the compressed summary."""
        e = self.ensure(coords)
        if e["world"] is not None:
            e["summary"] = W.compress(e["world"])
            e["frozen_day"] = e["world"]["time"]["day"]
            e["world"] = None
        e["tier"] = "cold"

    def wake(self, coords) -> list[dict]:
        """Cold -> warm: restore from the summary and sample what the absence did. Returns catch-up events."""
        e = self.ensure(coords)
        if e["world"] is not None:
            e["tier"] = "warm"
            return []
        w = W.restore(self.seed, e["spec"], e["summary"], self.day)
        events = self.catch_up(w, e["frozen_day"], self.day)
        e["world"], e["tier"], e["summary"] = w, "warm", None
        return events

    def leave(self, coords):
        e = self.ensure(coords)
        e["tier"] = "warm"
        e["last_visit_day"] = self.day

    def new_day(self, hot_key: str) -> dict[str, list[dict]]:
        """Called once per global day by the game AFTER it advanced the hot settlement. Settles warm settlements
        numerically and demotes stale ones to cold. Returns {key: template events} for warm settlements."""
        out = {}
        for k, e in self.s.items():
            if k == hot_key or e["world"] is None:
                continue
            if self.day - e["last_visit_day"] > WARM_DAYS:
                self.hibernate(e["coords"])
                continue
            w = e["world"]
            while w["time"]["day"] < self.day:
                for _ in range(24):
                    W.tick_hour(w)
                evs = W.settle_day(w, self.pressure(e["coords"], w["time"]["day"]), newcomer=self.newcomer(e["coords"]))
                for ev in evs:
                    ev["silent"] = True
                out.setdefault(k, []).extend(evs)
        return out

    # ------------------------------------------------------------ closed-form catch-up
    def catch_up(self, w: dict, from_day: int, to_day: int) -> list[dict]:
        """Sample the consequences of n = to_day - from_day days in O(#npcs + #shops), not O(n).
        Deterministic in (seed, settlement, from_day, to_day), so the result does not depend on when you look."""
        n = to_day - from_day
        spec = w["spec"]
        if n <= 0:
            return []
        seed, k = self.seed, spec["key"]
        # average pressure over the window (three samples)
        Ps = [self.macro.region_params(spec["region"], d) for d in (from_day, (from_day + to_day) // 2, to_day)]
        P = {kk: (sum(p[kk] for p in Ps) / 3 if isinstance(Ps[0][kk], (int, float)) and not isinstance(Ps[0][kk], bool) else any(p[kk] for p in Ps)) for kk in Ps[0]}
        w["pressure"] = self.macro.region_params(spec["region"], to_day)
        H = lambda *p: W._h(seed, "catch", k, from_day, to_day, *p)
        events = []

        def ev(type_, day, loc, npcs, effects):
            e = {"type": type_, "day": int(day), "location": loc, "npcs": npcs, "effects": effects,
                 "id": f"{k}:{type_}_{loc}_{int(day)}" + (f"_{npcs[0]}" if npcs else ""), "catchup": True}
            events.append(e)
            return e

        for nid, x in w["npcs"].items():
            x["mood"] = "calm"
        # shops
        for lid, L in w["locations"].items():
            if L["type"] != "shop" or L["open_state"] != "open":
                continue
            info = spec["locations"][lid]
            m = info["base_revenue"] * P["revenue"] - info["costs"] * P["price"]
            final = L["cash"] + n * m + _z(H("cash", lid)) * 8.7 * math.sqrt(n)
            owner = w["npcs"][L["owner"]]
            closes = (m < -1 and n > L["cash"] / max(0.5, -m) + 3) or final < -40
            if closes and owner["alive"] and not owner["away"]:
                cday = from_day + min(n - 1, max(1, int(L["cash"] / max(0.5, -m)) + 3 if m < -1 else int(H("cday", lid) * n)))
                L["open_state"], L["cash"], L["closed_days"] = "closed", min(int(final), -1), 3
                owner["occupation"], owner["mood"] = "unemployed", "anxious"
                ev("shop_closes", cday, lid, [owner["id"]], {"open_state": "closed", "owner_occupation": "unemployed", "owner_mood": "anxious"})
                open_work = [l for l, v in w["locations"].items() if v["type"] == "work"]
                if open_work and cday + 3 <= to_day and H("rejob", lid) < 0.8:
                    new_wp = open_work[int(H("job", lid) * len(open_work))]
                    owner["occupation"], owner["workplace"], owner["mood"] = "worker", new_wp, "calm"
                    ev("finds_work", cday + 3, new_wp, [owner["id"]], {"occupation": "worker", "workplace": new_wp, "mood": "calm"})
                else:
                    w["threads"].append({"id": f"seeks_work_{owner['id']}_{cday}", "type": "seeks_work", "npc": owner["id"], "opened_day": cday, "status": "open"})
            else:
                L["cash"] = int(max(-20, final))
                owner["money"] += int(5 * n * (0.8 if m > 0 else 0.4))
        # closed shops may have reopened under a new owner (rule: after 10 closed days, p=0.08/day)
        for lid, L in w["locations"].items():
            if L["type"] != "shop" or L["open_state"] != "closed":
                continue
            cday = max(from_day, to_day - L["closed_days"]) if L["closed_days"] < n else from_day
            closed_here = [e for e in events if e["type"] == "shop_closes" and e["location"] == lid]
            if closed_here:
                cday = closed_here[0]["day"]
            rem = to_day - cday - 10
            if rem > 0 and H("reopen", lid) < 1 - 0.92 ** rem:
                rday = cday + 10 + int(H("rday", lid) * rem)
                taker = W.pick_new_owner(w, lid, rday)
                if taker:
                    W.reopen_shop(w, lid, taker, rday)
                    L["cash"] = int(100 + (to_day - rday) * (spec["locations"][lid]["base_revenue"] * P["revenue"] - spec["locations"][lid]["costs"] * P["price"]) * 0.5)
                    ev("shop_reopens", rday, lid, [taker], {"open_state": "open", "new_owner": taker})
            else:
                L["closed_days"] += n
        # open job threads from before
        for th in w["threads"]:
            if th["status"] == "open" and th["type"] == "seeks_work" and to_day - th["opened_day"] >= 3:
                x = w["npcs"][th["npc"]]
                open_work = [l for l, v in w["locations"].items() if v["type"] == "work"]
                if open_work and x["alive"] and not x["away"]:
                    new_wp = open_work[int(H("job2", th["npc"]) * len(open_work))]
                    x["occupation"], x["workplace"], x["mood"] = "worker", new_wp, "calm"
                    th["status"] = "closed"
                    ev("finds_work", max(from_day, th["opened_day"] + 3), new_wp, [x["id"]], {"occupation": "worker", "workplace": new_wp, "mood": "calm"})
        # wages and the dole
        for nid, x in w["npcs"].items():
            if not x["alive"] or x["away"]:
                continue
            if x["occupation"] == "unemployed":
                x["money"] = max(0, x["money"] - 3 * n)
            elif x["workplace"] and w["locations"][x["workplace"]]["type"] != "shop":
                x["money"] += 4 * n
            if H("windfall", nid) < 1 - 0.99 ** n:
                x["money"] += 50
                if H("wfday", nid) > 0.7:   # only recent ones are worth telling
                    x["mood"] = "happy"
                    ev("windfall", to_day - int(H("wfd2", nid) * min(n, 5)), x["home"], [nid], {"money": "+50", "mood": "happy"})
        # feuds drift, quarrels (at most two are reported; the rest just leave their mark on the numbers)
        done = set()
        n_quarrels = 0
        for nid, x in w["npcs"].items():
            for other, v in list(x["relationships"].items()):
                if v >= 0 or (other, nid) in done or not w["npcs"][other]["alive"]:
                    continue
                done.add((nid, other))
                drift = int(n * 0.08 + (H("feud", nid, other) - 0.5) * 2)
                v2 = v - max(0, drift)
                if v2 <= -5:
                    qday = from_day + int(max(1, (v + 5) / 0.08))
                    if qday < to_day:
                        if n_quarrels < 2:
                            ev("public_quarrel", qday, spec["square"], [nid, other], {"mood": "angry", "relationship": -3})
                            n_quarrels += 1
                        v2 = max(-5, -3 - int((to_day - qday) * 0.25))
                x["relationships"][other] = v2
                w["npcs"][other]["relationships"][nid] = v2
        # sickness, conscription, refugees
        for nid, x in w["npcs"].items():
            if not x["alive"] or x["away"]:
                continue
            if x["ill_until"] >= from_day:
                x["ill_until"] = -1   # whatever it was, it is over
            if P["plague"] > 0 and H("ill", nid) < 1 - (1 - 0.015 * P["plague"]) ** n:
                illday = from_day + int(H("illday", nid) * n)
                if H("death", nid) < 0.12 * P["plague"] + 0.02:
                    x["alive"], x["mood"] = False, "sad"
                    ev("dies", illday + 4, x["home"], [nid], {"alive": False})
                    for o in x["relationships"]:
                        w["npcs"][o]["mood"] = "sad"
                elif illday > to_day - 6:
                    x["ill_until"], x["mood"] = illday + 6, "sad"
                    ev("falls_ill", illday, x["home"], [nid], {"mood": "sad", "bedridden_until_day": x["ill_until"]})
            if P["conscription"] > 0 and x["alive"] and x["occupation"] in ("worker", "farmer", "dockworker", "miner", "quarryman", "woodcutter") \
                    and H("conscript", nid) < 1 - (1 - P["conscription"]) ** n:
                x["away"], x["occupation"] = True, "conscripted"
                ev("conscripted", from_day + int(H("cday", nid) * n), spec["square"], [nid], {"away": True, "occupation": "conscripted"})
        n_ref = int(P["refugees"] * n + H("nref"))
        homes = [l for l, v in spec["locations"].items() if v["type"] == "home"]
        for i in range(min(n_ref, 3)):
            tag = f"ref{from_day}_{i}"
            row = gen.new_npc(seed, spec, tag, "unemployed", None, homes[int(H("rhome", i) * len(homes))])
            nid, name, occ, wp, home, money, soc = row
            aday = from_day + int(H("aday", i) * n)
            x = W.npc_runtime({"id": nid, "name": name, "occupation": "unemployed", "workplace": None, "home": home, "money": money, "mood": "anxious",
                               "alive": True, "location": home, "sociability": soc, "relationships": {}})
            open_work = [l for l, v in w["locations"].items() if v["type"] == "work"]
            if open_work and aday + 3 <= to_day:
                x["occupation"], x["workplace"], x["mood"] = "worker", open_work[int(H("rjob", i) * len(open_work))], "calm"
            else:
                w["threads"].append({"id": f"seeks_work_{nid}_{aday}", "type": "seeks_work", "npc": nid, "opened_day": aday, "status": "open"})
            w["npcs"][nid] = x
            spec["npcs"].append(list(row))
            ev("refugee_arrives", aday, spec["square"], [nid], {"new_resident": nid, "occupation": x["occupation"], "home": home})
        for nid, plan in list(w.get("departures", {}).items()):   # planned departures that fell due while nobody watched
            if to_day >= plan["day"]:
                del w["departures"][nid]
                if nid in w["npcs"] and w["npcs"][nid]["alive"] and not w["npcs"][nid]["away"]:
                    w["npcs"][nid]["away"] = True
                    ev("leaves", plan["day"], spec["square"], [nid], {"left_for": plan["to"]})
        # rank: the few most important recent events get narrated, the rest are silent template facts
        events.sort(key=lambda e: (-IMPORTANCE.get(e["type"], 0), -e["day"]))
        for i, e in enumerate(events):
            e["silent"] = i >= NARRATE_MAX
        events.sort(key=lambda e: e["day"])
        w["events"].extend(events)
        return events
