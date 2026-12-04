"""Macro world layer: factions, regions and slow world events, all pure functions of (world seed, id, month).

Nothing here is stepped or stored per observer: whether region R is at war in month M is the same whichever
settlement asks and whenever it asks, so cold settlements can catch up consistently. The layer never names an
individual; it only emits *pressure* parameters that the settlement rules read (prices, revenue, plague,
conscription, road safety) and short chronicle lines that enter the rumor system as news.
"""
from __future__ import annotations

from gen import FAITHS, REGION_A, TENSIONS, TERRAINS, h01, pick

DAYS_PER_MONTH = 30
REGION_CELL = 3           # a region is a 3x3 block of settlement coordinates
FACTION_NAMES = ["the Crown of Aldmark", "the Free Cities of the Weir", "the Thornish Lords", "the Salt League"]
RULER_NAMES = ["Queen Ysolt", "the Council of Nine", "the Regent Oswy", "King Audric", "the Guild Assembly", "Lady Caskey", "Prince Tamsin", "the Harbour Senate", "Duke Marrow"]


def region_coords(coords) -> tuple[int, int]:
    return (coords[0] // REGION_CELL, coords[1] // REGION_CELL)


def region_id(coords) -> str:
    rx, ry = region_coords(coords)
    return f"r{rx}_{ry}"


class Macro:
    def __init__(self, seed: int, n_factions: int = 3, era: dict | None = None):
        self.seed = seed
        self.era = era or {}   # starting-state overrides from the opening setup: war_months / plague_months / famine_years
        self.factions = []
        for i in range(n_factions):
            self.factions.append({"id": f"f{i}", "name": FACTION_NAMES[i],
                                  "seat": (int(h01(seed, "seatx", i) * 9) - 4, int(h01(seed, "seaty", i) * 9) - 4)})
        self._regions: dict[str, dict] = {}

    # -------------------------------------------------------------- regions (lazy, deterministic)
    def region(self, coords) -> dict:
        rid = region_id(coords)
        if rid not in self._regions:
            rx, ry = region_coords(coords)
            terrain = pick(TERRAINS, self.seed, "terrain", rid)
            # faction: nearest seat with a hashed wobble so borders are irregular
            best = min(self.factions, key=lambda f: abs(f["seat"][0] - rx * REGION_CELL) + abs(f["seat"][1] - ry * REGION_CELL) + h01(self.seed, "wob", rid, f["id"]) * 3)
            self._regions[rid] = {"id": rid, "cell": (rx, ry), "name": pick(REGION_A, self.seed, "rname", rid), "terrain": terrain,
                                  "faith": pick(FAITHS, self.seed, "faith", rid), "faction": best["id"],
                                  "tension": pick(TENSIONS, self.seed, "tension", rid)}
        return self._regions[rid]

    def terrain_of(self, coords) -> str:
        return self.region(coords)["terrain"]

    def neighbors_of_region(self, rid: str) -> list[str]:
        rx, ry = self._regions[rid]["cell"] if rid in self._regions else (int(rid[1:].split("_")[0]), int(rid.split("_")[1]))
        return [f"r{rx+dx}_{ry+dy}" for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))]

    # -------------------------------------------------------------- slow events as pure functions of month
    def at_war(self, fa: str, fb: str, month: int) -> bool:
        """War episodes between two factions: start with p=0.06/month, last 2-6 months. Pure function of month."""
        a, b = sorted([fa, fb])
        if a == b:
            return False
        if {a, b} == {"f0", "f1"} and month < self.era.get("war_months", 0):
            return True
        m = 0
        while m <= month:
            if h01(self.seed, "war", a, b, m) < 0.06:
                length = 2 + int(h01(self.seed, "warlen", a, b, m) * 5)
                if m <= month < m + length:
                    return True
                m += length
            else:
                m += 1
        return False

    def wars(self, month: int) -> list[tuple[str, str]]:
        out = []
        for i, f in enumerate(self.factions):
            for g in self.factions[i + 1:]:
                if self.at_war(f["id"], g["id"], month):
                    out.append((f["id"], g["id"]))
        return out

    def plague(self, rid: str, month: int) -> float:
        """Plague intensity 0..1 in a region this month: outbreaks p=0.04/month lasting 2-4 months, fading."""
        pm = self.era.get("plague_months", 0)
        if month < pm:
            return round(1.0 - month / pm, 2)
        m = 0
        while m <= month:
            if h01(self.seed, "plague", rid, m) < 0.04:
                length = 2 + int(h01(self.seed, "plaguelen", rid, m) * 3)
                if m <= month < m + length:
                    return round(1.0 - (month - m) / length, 2)
                m += length
            else:
                m += 1
        return 0.0

    def harvest(self, rid: str, month: int) -> float:
        """Harvest factor: 0.7 (famine) .. 1.2 (plenty), changes yearly with a monthly wobble."""
        year = month // 12
        base = 0.7 + h01(self.seed, "harvest", rid, year) * 0.5
        if year < self.era.get("famine_years", 0):
            base = 0.72
        return round(base + (h01(self.seed, "hwob", rid, month) - 0.5) * 0.1, 2)

    def famine(self, rid: str, month: int) -> bool:
        return month // 12 < self.era.get("famine_years", 0) or 0.7 + h01(self.seed, "harvest", rid, month // 12) * 0.5 < 0.85

    def ruler(self, fid: str, month: int) -> str:
        """Succession: a new ruler with p=0.03/month. Each faction draws from its own name pool."""
        i = int(fid[1:])
        n = sum(1 for m in range(1, month + 1) if h01(self.seed, "succ", fid, m) < 0.03)
        pool = RULER_NAMES[i::len(self.factions)] or RULER_NAMES
        return pool[n % len(pool)]

    def region_at_war(self, rid: str, month: int) -> bool:
        rx, ry = (int(rid[1:].split("_")[0]), int(rid.split("_")[1]))
        reg = self.region((rx * REGION_CELL, ry * REGION_CELL))
        own = reg["faction"]
        if not any(own in w for w in self.wars(month)):
            return False
        # only border regions feel the war: a neighbouring region held by the enemy
        enemies = {x for w in self.wars(month) if own in w for x in w if x != own}
        for nb in self.neighbors_of_region(rid):
            nrx, nry = (int(nb[1:].split("_")[0]), int(nb.split("_")[1]))
            if self.region((nrx * REGION_CELL, nry * REGION_CELL))["faction"] in enemies:
                return True
        return False

    def region_params(self, rid: str, day: int) -> dict:
        """Pressure parameters a settlement's rules read for this day. Pure function."""
        month = day // DAYS_PER_MONTH
        war = self.region_at_war(rid, month)
        plague = self.plague(rid, month)
        harvest = self.harvest(rid, month)
        price = round(max(0.9, min(1.8, harvest ** -0.5 * (1.25 if war else 1.0))), 2)
        revenue = round(max(0.6, min(1.2, harvest ** 0.5 * (0.8 if war else 1.0) * (1 - 0.25 * plague))), 2)
        return {"month": month, "war": war, "plague": plague, "harvest": harvest, "price": price, "revenue": revenue,
                "conscription": 0.004 if war else 0.0, "road_safety": round(max(0.2, 1.0 - (0.5 if war else 0) - 0.2 * plague), 2),
                "refugees": 0.04 if war else (0.015 if plague > 0.5 else 0.0)}

    # -------------------------------------------------------------- chronicle: what changed between two months
    def news(self, rid: str, month_from: int, month_to: int) -> list[dict]:
        """Chronicle entries (templated) relevant to a region for months in (month_from, month_to]."""
        out = []
        fname = {f["id"]: f["name"] for f in self.factions}
        for m in range(max(0, month_from) + 1, month_to + 1):
            prev, cur = set(self.wars(m - 1)), set(self.wars(m))
            for a, b in cur - prev:
                out.append({"month": m, "kind": "war", "text": f"War has broken out between {fname[a]} and {fname[b]}."})
            for a, b in prev - cur:
                out.append({"month": m, "kind": "peace", "text": f"{fname[a][0].upper() + fname[a][1:]} and {fname[b]} have made peace."})
            if self.plague(rid, m) > 0 and self.plague(rid, m - 1) == 0:
                out.append({"month": m, "kind": "plague", "text": "A sickness has broken out in the region; whole households are keeping to their beds."})
            if self.plague(rid, m) == 0 and self.plague(rid, m - 1) > 0:
                out.append({"month": m, "kind": "plague_end", "text": "The sickness has passed from the region at last."})
            if m % 12 == 0 and self.famine(rid, m):
                out.append({"month": m, "kind": "famine", "text": "The harvest has failed in the region and bread is dear."})
            for f in self.factions:
                if self.ruler(f["id"], m) != self.ruler(f["id"], m - 1):
                    r = self.ruler(f["id"], m); out.append({"month": m, "kind": "ruler", "text": f"{r[0].upper() + r[1:]} now rules {f['name']}."})
        return out

    def describe(self, rid: str, day: int) -> str:
        reg = self.region((int(rid[1:].split("_")[0]) * REGION_CELL, int(rid.split("_")[1]) * REGION_CELL))
        f = next(x for x in self.factions if x["id"] == reg["faction"])
        p = self.region_params(rid, day)
        bits = [f"{reg['name']}, held by {f['name']} under {self.ruler(f['id'], p['month'])}", f"the talk of the region is {reg['tension']}"]
        if p["war"]:
            bits.append("the region is on a war border")
        if p["plague"] > 0:
            bits.append("sickness is abroad")
        if p["harvest"] < 0.85:
            bits.append("the harvest failed")
        elif p["harvest"] > 1.1:
            bits.append("the harvest was good")
        return "; ".join(bits) + "."
