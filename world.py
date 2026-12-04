"""PDWM settlement rules: a deterministic numeric layer, rule triggers and a validator for ONE settlement node.

State is plain dicts so it can be dumped as JSON. Game time advances in hours; rules settle once per day.
Everything static about a settlement (locations, people, kinship, items, flavor) lives in world["spec"], produced
either by harrowmere_spec() (the hand-written origin town) or gen.make_spec() (procedural). The daily rules read
world["pressure"], the macro layer's parameters for the settlement's region (prices, revenue, plague, war).
"""
from __future__ import annotations

import copy
import hashlib
import re

MOODS = ["calm", "happy", "anxious", "angry", "sad"]
OPEN_STATES = ["open", "closed"]
OWNER_PLANS = ["look_for_work", "ask_family_for_help", "leave_town", "reopen_later", "drink_at_tavern"]
EVENT_TYPES = ["storm", "festival", "shop_closes", "finds_work", "public_quarrel", "windfall",
               "falls_ill", "recovers", "dies", "conscripted", "refugee_arrives", "prices_rise", "shop_reopens"]

# ---------------------------------------------------------------- the hand-written origin town (Harrowmere)

LOCATIONS = {
    "bakery": {"type": "shop", "owner": "mara", "base_revenue": 40, "costs": 30},
    "tavern": {"type": "shop", "owner": "doran", "base_revenue": 60, "costs": 45},
    "smithy": {"type": "shop", "owner": "hal", "base_revenue": 50, "costs": 42},
    "inn": {"type": "shop", "owner": "sela", "base_revenue": 35, "costs": 34},
    "market": {"type": "public", "owner": "odette"},
    "chapel": {"type": "public"},
    "town_hall": {"type": "public"},
    "farm": {"type": "work"},
    "mill": {"type": "work"},
    "docks": {"type": "work"},
    "north_houses": {"type": "home"},
    "south_houses": {"type": "home"},
}
NPC_SEED = [  # id, name, occupation, workplace, home, money, sociability
    ("mara", "Mara Quill", "baker", "bakery", "north_houses", 120, 0.4),
    ("doran", "Doran Vesk", "innkeeper", "tavern", "south_houses", 200, 0.9),
    ("hal", "Hal Brannock", "smith", "smithy", "south_houses", 150, 0.5),
    ("sela", "Sela Marrow", "innkeeper", "inn", "north_houses", 90, 0.6),
    ("father_ivo", "Father Ivo", "priest", "chapel", "chapel", 60, 0.3),
    ("clerk_benn", "Benn Tolliver", "clerk", "town_hall", "north_houses", 110, 0.5),
    ("odette", "Odette Fenn", "merchant", "market", "south_houses", 260, 0.7),
    ("rook", "Rook Ashby", "farmer", "farm", "north_houses", 70, 0.6),
    ("tamsin", "Tamsin Ashby", "farmer", "farm", "north_houses", 70, 0.4),
    ("gil", "Gil Harrow", "miller", "mill", "south_houses", 95, 0.5),
    ("petra", "Petra Lind", "dockworker", "docks", "south_houses", 55, 0.8),
    ("jory", "Jory Lind", "dockworker", "docks", "south_houses", 50, 0.7),
    ("wren", "Wren Caskey", "dockworker", "docks", "north_houses", 45, 0.6),
    ("ansel", "Ansel Dray", "worker", "mill", "north_houses", 65, 0.3),
    ("lucan", "Lucan Pike", "worker", "farm", "south_houses", 40, 0.9),
    ("ysolde", "Ysolde Marrow", "worker", "inn", "north_houses", 30, 0.5),
]
REL_SEED = [
    ("mara", "sela", -3), ("doran", "hal", 2), ("rook", "tamsin", 5), ("petra", "jory", 5),
    ("odette", "mara", 1), ("gil", "ansel", -2), ("lucan", "doran", 3), ("hal", "wren", -4),
    ("ysolde", "sela", 4), ("clerk_benn", "odette", -1), ("father_ivo", "doran", -2),
]
LOC_NAMES = {"bakery": "the bakery", "tavern": "the river tavern", "smithy": "the smithy", "inn": "the inn",
             "market": "the market square", "chapel": "the chapel", "town_hall": "the town hall", "farm": "the fields",
             "mill": "the mill", "docks": "the docks", "north_houses": "the north lane", "south_houses": "the south lane"}
LOC_FLAVOR = {
    "bakery": "a low brick bakery with a long oven", "tavern": "the river tavern, all smoke and benches",
    "smithy": "the smithy, ringing with hammer blows when it is open", "inn": "the inn, a two-storey timber house",
    "market": "the market square with its stalls and well", "chapel": "a small stone chapel",
    "town_hall": "the town hall with its ledgers and notice board", "farm": "the fields north of town",
    "mill": "the water mill on the weir", "docks": "the docks, barges and nets",
    "north_houses": "the lane of houses north of the square", "south_houses": "the lane of houses south of the river",
}
LOC_WORDS = {"bakery": ["bakery"], "tavern": ["tavern"], "smithy": ["smithy", "forge"], "inn": ["inn"], "market": ["market"],
             "chapel": ["chapel"], "town_hall": ["town hall"], "farm": ["fields", "farm"], "mill": ["mill"], "docks": ["docks", "dock"],
             "north_houses": ["north lane"], "south_houses": ["south lane"]}
KIN = [["sela", "ysolde", "your daughter", "your mother"], ["rook", "tamsin", "your wife", "your husband"], ["petra", "jory", "your brother", "your sister"]]
ITEMS = {"bread": {"shop": "bakery", "price": 3}, "pie": {"shop": "bakery", "price": 6}, "ale": {"shop": "tavern", "price": 2},
         "salt": {"shop": "market", "price": 3}, "cloth": {"shop": "market", "price": 8}, "lamp oil": {"shop": "market", "price": 4},
         "meal": {"shop": "tavern", "price": 5}, "knife": {"shop": "smithy", "price": 15}, "nails": {"shop": "smithy", "price": 4},
         "room": {"shop": "inn", "price": 8}}
WORLD_FLAVOR = ("Town of Harrowmere, a small river town with a market square, a chapel, a town hall, a mill on the weir, docks, "
                "farmland to the north, and a bakery, a smithy, an inn and a river tavern. Shops open 06:00-18:00; people work by "
                "day, some drink at the tavern in the evening, everyone sleeps at home at night.")
WORLD_LAWS = (
    "Shops open 06:00-18:00. Workers are at their workplace 06:00-18:00, some visit the tavern 18:00-22:00, everyone sleeps "
    "at home 22:00-06:00. A shop whose cash stays below zero for three days closes and its owner becomes unemployed. Feuds "
    "escalate slowly. Storms close outdoor work for a day. Every seventh day is market festival."
)


def harrowmere_spec() -> dict:
    locs = {}
    for lid, info in LOCATIONS.items():
        locs[lid] = {"type": info["type"], "name": LOC_NAMES[lid], "flavor": LOC_FLAVOR[lid], "words": LOC_WORDS[lid],
                     "items": {k: v["price"] for k, v in ITEMS.items() if v["shop"] == lid}}
        if info["type"] == "shop":
            locs[lid].update({"owner": info["owner"], "base_revenue": info["base_revenue"], "costs": info["costs"]})
        elif "owner" in info:
            locs[lid]["owner"] = info["owner"]
    return {"key": "0,0", "coords": [0, 0], "name": "Harrowmere", "size": "town", "terrain": "river", "region": "r0_0",
            "locations": locs, "npcs": [list(r) for r in NPC_SEED], "rels": [list(r) for r in REL_SEED], "kin": copy.deepcopy(KIN),
            "items": copy.deepcopy(ITEMS), "square": "market", "tavern": "tavern", "inn": "inn", "outdoor": ["farm", "docks"],
            "flavor": WORLD_FLAVOR, "handmade": True}


NO_PRESSURE = {"month": 0, "war": False, "plague": 0.0, "harvest": 1.0, "price": 1.0, "revenue": 1.0, "conscription": 0.0, "road_safety": 1.0, "refugees": 0.0}


# ---------------------------------------------------------------- spec accessors

def loc_name(world: dict, lid: str) -> str:
    return world["spec"]["locations"][lid]["name"] if lid in world["spec"]["locations"] else lid


def kin_of(world: dict, nid: str) -> list[tuple[str, str]]:
    """[(other_id, what the other is to nid)]"""
    out = []
    for a, b, b_to_a, a_to_b in world["spec"]["kin"]:
        if a == nid and b in world["npcs"]:
            out.append((b, b_to_a))
        elif b == nid and a in world["npcs"]:
            out.append((a, a_to_b))
    return out


def kin_sentence(world: dict, a: str, b: str) -> str | None:
    for other, rel in kin_of(world, a):
        if other == b:
            what = rel.replace("your ", "")
            return f"{world['npcs'][b]['name']} is {world['npcs'][a]['name']}'s {what}"
    return None


def mentions_location(world: dict, text: str, lid: str) -> bool:
    t = text.lower()
    return any(re.search(r"\b" + re.escape(w) + r"\b", t) for w in world["spec"]["locations"][lid]["words"])


def _h(*parts) -> float:
    """Deterministic pseudo-random in [0,1) from the parts."""
    s = "|".join(str(p) for p in parts).encode()
    return int(hashlib.sha256(s).hexdigest()[:12], 16) / 16**12


def npc_runtime(n: dict) -> dict:
    n.setdefault("knows", []); n.setdefault("player_memory", []); n.setdefault("rel_player", 0)
    n.setdefault("rel_player_today", 0); n.setdefault("last_talk_day", -1)
    n.setdefault("ill_until", -1); n.setdefault("away", False)
    return n


def new_world(seed: int = 0, spec: dict | None = None, day: int = 0) -> dict:
    spec = spec or harrowmere_spec()
    npcs = {}
    for nid, name, occ, work, home, money, soc in spec["npcs"]:
        npcs[nid] = npc_runtime({"id": nid, "name": name, "occupation": occ, "workplace": work, "home": home, "money": money,
                                 "mood": "calm", "alive": True, "location": home, "sociability": soc, "relationships": {}})
    for a, b, v in spec["rels"]:
        npcs[a]["relationships"][b] = v
        npcs[b]["relationships"][a] = v
    locs = {}
    for lid, info in spec["locations"].items():
        locs[lid] = {"id": lid, "type": info["type"], "open_state": "open", "closed_days": 0}
        if info["type"] == "shop":
            locs[lid].update({"owner": info["owner"], "cash": 120})
        elif info.get("owner"):
            locs[lid]["owner"] = info["owner"]
    return {"seed": seed, "spec": spec, "time": {"day": day, "hour": 0}, "npcs": npcs, "locations": locs,
            "threads": [], "trends": {}, "events": [], "cooldown": {}, "global_flags": {"storm_until_day": -1, "prices_high": False},
            "pressure": dict(NO_PRESSURE)}


# ---------------------------------------------------------------- schedule / numeric layer

def is_present_in_world(n: dict, day: int) -> bool:
    return n["alive"] and not n["away"]


def scheduled_location(world: dict, nid: str, day: int, hour: int) -> str | None:
    n = world["npcs"][nid]
    if not n["alive"] or n["away"]:
        return None
    if n["ill_until"] >= day:
        return n["home"]
    for mv in reversed(world.get("moves", {}).get(nid, ())):   # a go_to of the turn update: there until the next turn boundary
        if mv["day"] == day and mv["from"] <= hour < mv["to"]:
            return mv["loc"]
    sq, tav = world["spec"]["square"], world["spec"]["tavern"]
    if 6 <= hour < 18:
        wp = n["workplace"]
        if wp and world["locations"][wp]["open_state"] == "open" and n["occupation"] != "unemployed":
            return wp
        return sq if hour < 12 else n["home"]   # unemployed or closed workplace: square in the morning, home after
    if 18 <= hour < 22 and tav:
        if n["workplace"] == tav and world["locations"][tav]["open_state"] == "open" and n["occupation"] != "unemployed":
            return tav
        if world["locations"][tav]["open_state"] == "open" and _h(world["seed"], "tav", nid, day) < n["sociability"] * 0.7:
            return tav
    return n["home"]


def tick_hour(world: dict) -> None:
    t = world["time"]
    for nid in world["npcs"]:
        world["npcs"][nid]["location"] = scheduled_location(world, nid, t["day"], t["hour"])
    t["hour"] += 1
    if t["hour"] == 24:
        t["hour"] = 0
        t["day"] += 1


def present_at(world: dict, loc: str, day: int, hour: int) -> list[str]:
    return [nid for nid in world["npcs"] if scheduled_location(world, nid, day, hour) == loc]


def settle_day(world: dict, pressure: dict | None = None, newcomer=None) -> list[dict]:
    """Daily numeric settlement + rule triggers under the region's pressure. Returns symbolic events (effects decided).

    newcomer(tag) -> npc row, used when the rules decide a refugee arrives (the generator supplies the person)."""
    day = world["time"]["day"]
    seed = world["seed"]
    spec = world["spec"]
    P = pressure or world.get("pressure") or NO_PRESSURE
    world["pressure"] = P
    sq, tav = spec["square"], spec["tavern"]
    events: list[dict] = []
    storm = day <= world["global_flags"]["storm_until_day"]

    # global pressure sources
    if not storm and _h(seed, "storm", day) < 0.10 and spec["outdoor"]:
        world["global_flags"]["storm_until_day"] = day
        for lid in spec["outdoor"]:
            world["locations"][lid]["open_state"] = "closed"
        events.append({"type": "storm", "day": day, "location": spec["outdoor"][0], "npcs": [], "effects": {"closed": list(spec["outdoor"])}})
    elif storm is False and day - 1 == world["global_flags"]["storm_until_day"]:
        for lid in spec["outdoor"]:
            if world["locations"][lid]["open_state"] == "closed":
                world["locations"][lid]["open_state"] = "open"
    festival = day % 7 == 6
    if festival:
        events.append({"type": "festival", "day": day, "location": sq, "npcs": [], "effects": {"tavern_revenue_x2": True}})
    if P["price"] >= 1.3 and not world["global_flags"]["prices_high"]:
        world["global_flags"]["prices_high"] = True
        events.append({"type": "prices_rise", "day": day, "location": sq, "npcs": [], "effects": {"price_multiplier": P["price"]}})
    elif P["price"] < 1.3:
        world["global_flags"]["prices_high"] = False

    # shop finances
    for lid, loc in world["locations"].items():
        if loc["type"] != "shop" or loc["open_state"] != "open":
            continue
        info = spec["locations"][lid]
        noise = (_h(seed, "rev", lid, day) - 0.5) * 30
        rev = (info["base_revenue"] + noise) * P["revenue"]
        if festival and lid == tav:
            rev *= 2
        if world["trends"].get(lid, {}).get("declining", 0) > 0:
            rev *= 0.6
        loc["cash"] = int(round(loc["cash"] + rev - info["costs"] * P["price"]))
        owner = world["npcs"][loc["owner"]]
        if loc["cash"] > 0:
            owner["money"] += 5
        loc["closed_days"] = loc["closed_days"] + 1 if loc["cash"] < 0 else 0
        if loc["cash"] < 0 and lid not in world["trends"]:
            world["trends"][lid] = {"declining": 3}

    # wages
    for nid, n in world["npcs"].items():
        wp = n["workplace"]
        if n["occupation"] not in ("unemployed",) and wp and world["locations"][wp]["open_state"] == "open" and world["locations"][wp]["type"] != "shop":
            n["money"] += 4
        elif n["occupation"] == "unemployed":
            n["money"] = max(0, n["money"] - 3)

    # relationship drift for existing dislikes: slow, and a quarrel is followed by a cooling-off period
    cool = world.setdefault("cooldown", {})
    for nid, n in world["npcs"].items():
        for other, v in list(n["relationships"].items()):
            if v < 0 and nid < other:
                pair = f"{nid}|{other}"
                if cool.get(pair, -99) > day - 10:
                    if v < -2 and _h(seed, "mend", pair, day) < 0.25:   # tempers cool after a row
                        n["relationships"][other] = v + 1
                        world["npcs"][other]["relationships"][nid] = v + 1
                elif _h(seed, "feud", nid, other, day) < 0.08:
                    n["relationships"][other] = v - 1
                    world["npcs"][other]["relationships"][nid] = v - 1
    # moods fade back to calm (sadness lingers longer)
    for nid, n in world["npcs"].items():
        if n["mood"] != "calm" and _h(seed, "mood", nid, day) < (0.25 if n["mood"] == "sad" else 0.5):
            n["mood"] = "calm"

    # ---- triggers
    for lid, loc in world["locations"].items():
        if loc["type"] == "shop" and loc["open_state"] == "open" and loc["closed_days"] >= 3:
            owner = world["npcs"][loc["owner"]]
            loc["open_state"] = "closed"
            owner["occupation"] = "unemployed"
            owner["mood"] = "anxious"
            world["threads"].append({"id": f"seeks_work_{owner['id']}_{day}", "type": "seeks_work", "npc": owner["id"], "opened_day": day, "status": "open"})
            events.append({"type": "shop_closes", "day": day, "location": lid, "npcs": [owner["id"]],
                           "effects": {"open_state": "closed", "owner_occupation": "unemployed", "owner_mood": "anxious"}})

    for th in world["threads"]:
        if th["status"] == "open" and th["type"] == "seeks_work" and day - th["opened_day"] >= 3:
            n = world["npcs"][th["npc"]]
            if not n["alive"] or n["away"]:
                th["status"] = "closed"
                continue
            open_work = [l for l, v in world["locations"].items() if v["type"] == "work" and v["open_state"] == "open"]
            if open_work:
                new_wp = open_work[int(_h(seed, "job", th["npc"], day) * len(open_work))]
                n["occupation"] = "worker"
                n["workplace"] = new_wp
                n["mood"] = "calm"
                th["status"] = "closed"
                events.append({"type": "finds_work", "day": day, "location": new_wp, "npcs": [n["id"]],
                               "effects": {"occupation": "worker", "workplace": new_wp, "mood": "calm"}})

    for nid, n in world["npcs"].items():
        for other, v in n["relationships"].items():
            if v <= -5 and nid < other and _h(seed, "fight", nid, other, day) < 0.5 and n["alive"] and world["npcs"][other]["alive"] \
                    and cool.get(f"{nid}|{other}", -99) <= day - 10:
                n["mood"] = "angry"
                world["npcs"][other]["mood"] = "angry"
                n["relationships"][other] = -3
                world["npcs"][other]["relationships"][nid] = -3
                cool[f"{nid}|{other}"] = day
                events.append({"type": "public_quarrel", "day": day, "location": sq, "npcs": [nid, other],
                               "effects": {"mood": "angry", "relationship": -3}})

    for nid, n in world["npcs"].items():
        if _h(seed, "windfall", nid, day) < 0.01 and n["alive"] and not n["away"]:
            n["money"] += 50
            n["mood"] = "happy"
            events.append({"type": "windfall", "day": day, "location": n["home"], "npcs": [nid], "effects": {"money": "+50", "mood": "happy"}})

    # ---- macro pressure: sickness, conscription, refugees
    for nid, n in world["npcs"].items():
        if not n["alive"] or n["away"]:
            continue
        if n["ill_until"] >= day:
            if n["ill_until"] == day:
                if _h(seed, "death", nid, day) < 0.12 * P["plague"] + 0.02:
                    n["alive"] = False
                    n["mood"] = "sad"
                    events.append({"type": "dies", "day": day, "location": n["home"], "npcs": [nid], "effects": {"alive": False}})
                    for other in n["relationships"]:
                        world["npcs"][other]["mood"] = "sad"
                else:
                    n["mood"] = "calm"
                    events.append({"type": "recovers", "day": day, "location": n["home"], "npcs": [nid], "effects": {"mood": "calm"}})
            continue
        if P["plague"] > 0 and _h(seed, "ill", nid, day) < 0.015 * P["plague"]:
            n["ill_until"] = day + 3 + int(_h(seed, "illlen", nid, day) * 5)
            n["mood"] = "sad"
            events.append({"type": "falls_ill", "day": day, "location": n["home"], "npcs": [nid], "effects": {"mood": "sad", "bedridden_until_day": n["ill_until"]}})
        elif P["conscription"] > 0 and n["occupation"] in ("worker", "farmer", "dockworker", "miner", "quarryman", "woodcutter") \
                and _h(seed, "conscript", nid, day) < P["conscription"]:
            n["away"] = True
            n["occupation"] = "conscripted"
            events.append({"type": "conscripted", "day": day, "location": sq, "npcs": [nid], "effects": {"away": True, "occupation": "conscripted"}})
            for other in n["relationships"]:
                world["npcs"][other]["mood"] = "sad"
    if newcomer and P["refugees"] > 0 and _h(seed, "refugee", day) < P["refugees"]:
        homes = [l for l, v in spec["locations"].items() if v["type"] == "home"]
        home = homes[int(_h(seed, "rhome", day) * len(homes))]
        row = newcomer(f"ref{day}", home)
        nid, name, occ, wp, home, money, soc = row
        world["npcs"][nid] = npc_runtime({"id": nid, "name": name, "occupation": "unemployed", "workplace": None, "home": home, "money": money,
                                          "mood": "anxious", "alive": True, "location": home, "sociability": soc, "relationships": {}})
        spec["npcs"].append(list(row))
        world["threads"].append({"id": f"seeks_work_{nid}_{day}", "type": "seeks_work", "npc": nid, "opened_day": day, "status": "open"})
        events.append({"type": "refugee_arrives", "day": day, "location": sq, "npcs": [nid], "effects": {"new_resident": nid, "occupation": "unemployed", "home": home}})

    # closed shops reopen under a new owner after a while (keeps an infinite world from decaying to all-closed)
    for lid, loc in world["locations"].items():
        if loc["type"] == "shop" and loc["open_state"] == "closed":
            loc["closed_days"] += 1
            if loc["closed_days"] >= 10 and _h(seed, "reopen", lid, day) < 0.08:
                taker = pick_new_owner(world, lid, day)
                if taker:
                    reopen_shop(world, lid, taker, day)
                    events.append({"type": "shop_reopens", "day": day, "location": lid, "npcs": [taker], "effects": {"open_state": "open", "new_owner": taker}})

    # trend decay
    for eid, tags in list(world["trends"].items()):
        for tag in list(tags):
            tags[tag] -= 1
            if tags[tag] <= 0:
                del tags[tag]
        if not tags:
            del world["trends"][eid]

    events.extend(apply_departures(world, day))
    for e in events:
        e["id"] = f"{spec['key']}:{e['type']}_{e['location']}_{day}" + (f"_{e['npcs'][0]}" if e["npcs"] else "")
    world["events"].extend(events)
    return events


def apply_departures(world: dict, day: int) -> list[dict]:
    """Planned departures (from the flesh layer) fall due: the person leaves the settlement for good unless cancelled."""
    out = []
    for nid, plan in list(world.get("departures", {}).items()):
        n = world["npcs"].get(nid)
        if day >= plan["day"]:
            del world["departures"][nid]
            if n and n["alive"] and not n["away"]:
                n["away"] = True
                out.append({"type": "leaves", "day": day, "location": world["spec"]["square"], "npcs": [nid], "effects": {"left_for": plan["to"]}})
    return out


SHOP_OCC = {"bakery": "baker", "tavern": "innkeeper", "smithy": "smith", "inn": "innkeeper", "apothecary": "apothecary", "tannery": "tanner", "chandler": "chandler"}


def pick_new_owner(world: dict, lid: str, day: int) -> str | None:
    """Who takes over a closed shop: an unemployed resident first, else a worker with savings. Never the old owner."""
    old = world["locations"][lid].get("owner")
    cands = [n for n in world["npcs"].values() if n["alive"] and not n["away"] and n["id"] != old and n["occupation"] == "unemployed"]
    if not cands:
        cands = [n for n in world["npcs"].values() if n["alive"] and not n["away"] and n["id"] != old and n["occupation"] == "worker" and n["money"] >= 60]
    if not cands:
        return None
    cands.sort(key=lambda n: n["id"])
    return cands[int(_h(world["seed"], "taker", lid, day) * len(cands))]["id"]


def reopen_shop(world: dict, lid: str, taker: str, day: int) -> None:
    loc = world["locations"][lid]
    n = world["npcs"][taker]
    loc.update({"open_state": "open", "cash": 100, "closed_days": 0, "owner": taker})
    world["spec"]["locations"][lid]["owner"] = taker
    n.update({"occupation": SHOP_OCC.get(lid, "shopkeeper"), "workplace": lid, "mood": "happy", "money": max(0, n["money"] - 30)})
    for th in world["threads"]:
        if th["type"] == "seeks_work" and th["npc"] == taker:
            th["status"] = "closed"


def advance_day(world: dict) -> list[dict]:
    """Run 24 hourly ticks then the daily settlement."""
    for _ in range(24):
        tick_hour(world)
    return settle_day(world)


# ---------------------------------------------------------------- views for the LLM

def node_view(world: dict, loc: str) -> dict:
    l = world["locations"][loc]
    npcs = [n for n in world["npcs"].values() if n["workplace"] == loc or n["home"] == loc]
    return {"location": {k: v for k, v in l.items() if k in ("id", "type", "open_state", "owner", "cash")},
            "npcs": [{k: n[k] for k in ("id", "name", "occupation", "workplace", "home", "money", "mood", "alive")} for n in npcs],
            "day": world["time"]["day"]}


def npc_brief(world: dict, nid: str) -> dict:
    n = world["npcs"][nid]
    return {k: n[k] for k in ("id", "name", "occupation", "workplace", "home", "money", "mood", "alive")}


# ---------------------------------------------------------------- validator

class Violation(Exception):
    pass


def check_instantiation(world: dict, event: dict, out: dict) -> list[str]:
    """Violations in an LLM instantiation of a rule-decided event. Empty list = accepted."""
    errs = []
    hour = out.get("when_hour")
    if not isinstance(hour, int) or not 0 <= hour <= 23:
        errs.append("bad_hour")
        hour = 12
    loc = event["location"]
    present = set(present_at(world, loc, event["day"], hour))
    for w in out.get("witnesses", []):
        if w not in world["npcs"]:
            errs.append(f"unknown_entity:{w}")
        elif w not in present and w not in event["npcs"]:
            errs.append(f"absent_participant:{w}@{loc}:{hour}")
    for mc in out.get("mood_changes", []):
        nid = mc.get("npc")
        if nid not in world["npcs"]:
            errs.append(f"unknown_entity:{nid}")
        elif nid not in set(out.get("witnesses", [])) | set(event["npcs"]):
            errs.append(f"uninvolved_change:{nid}")
        if mc.get("mood") not in MOODS:
            errs.append("bad_enum:mood")
    if event["type"] == "shop_closes" and out.get("owner_plan") not in OWNER_PLANS:
        errs.append("bad_enum:owner_plan")
    nar = out.get("narration", "")
    if not isinstance(nar, str) or len(nar.split()) > 90 or len(nar.split()) < 5:
        errs.append("bad_narration_length")
    eff = event.get("effects", {}) if isinstance(event.get("effects"), dict) else {}
    allowed = {loc} | set(eff.get("closed", [])) | {eff.get("workplace"), eff.get("home")}
    for other in world["spec"]["locations"]:
        if other not in allowed and isinstance(nar, str) and mentions_location(world, nar, other):
            errs.append(f"mentions_other_location:{other}")
    if isinstance(nar, str) and re.search(r"\b\w+_\w+\b", nar):
        errs.append("raw_id_in_narration")
    if isinstance(nar, str):
        for nid, x in world["npcs"].items():
            pretty = nid.replace("_", " ").title()
            if " " in pretty and pretty != x["name"] and pretty in nar:
                errs.append(f"id_as_name:{nid}")
                break
    rumor = out.get("rumor", "")
    if not isinstance(rumor, str) or not 6 <= len(rumor.split()) <= 40 or "_" in rumor or ":" in rumor:
        errs.append("bad_rumor")
    return errs


TURN_EFFECTS = ["none", "give_coins", "ask_coins", "tell_fact", "go_to"]
TURN_HOURS = 3


def is_turn_hour(hour: int) -> bool:
    """Turn updates run at 06, 09, 12, 15, 18 and 21; nights are rules only."""
    return hour % TURN_HOURS == 0 and 6 <= hour <= 21


def _nwords(s) -> int:
    return len(s.split()) if isinstance(s, str) else 0


def turn_targets(view: dict) -> list[str]:
    """Whom a deed may be aimed at: the people at the person's place, and the traveler when the player is there."""
    return [o["id"] for o in view.get("others_here", [])] + (["traveler"] if view.get("traveler_here") else [])


def check_turn(view: dict, out: dict) -> list[str]:
    """Light validation of one person's turn (operator `turn`). The rules decide later whether an effect is applied;
    here only the form is checked: word limits, the deed names the person, an effect has what it needs."""
    errs = []
    for k in ("thought", "deed", "say", "intent"):
        if not isinstance(out.get(k), str):
            errs.append(f"not_text:{k}")
    if errs:
        return errs
    name = view["you"]["name"]
    if _nwords(out["thought"]) > 40:
        errs.append("thought_too_long")
    if not 4 <= _nwords(out["deed"]) <= 30:
        errs.append("bad_deed_length")
    if not any(re.search(r"\b" + re.escape(w) + r"\b", out["deed"], re.I) for w in {name, name.split()[0], name.split()[-1]}):
        errs.append("deed_must_name_you")
    if _nwords(out["say"]) > 40:
        errs.append("say_too_long")
    if _nwords(out["intent"]) > 25:
        errs.append("intent_too_long")
    target, effect = out.get("target", "none"), out.get("effect", "none")
    if target != "none" and target not in turn_targets(view):
        errs.append("unknown_target")
    if effect not in TURN_EFFECTS:
        errs.append("unknown_effect")
    if out.get("mood") not in MOODS:
        errs.append("unknown_mood")
    amount = out.get("amount", 0)
    if not isinstance(amount, int) or isinstance(amount, bool):
        errs.append("bad_amount")
        amount = 0
    if effect in ("give_coins", "ask_coins", "tell_fact") and target == "none":
        errs.append("effect_needs_target")
    if effect in ("give_coins", "ask_coins") and amount < 1:
        errs.append("bad_amount")
    if effect == "tell_fact" and out.get("fact", "none") in ("none", None, ""):
        errs.append("fact_missing")
    if effect == "go_to" and out.get("place", "none") in ("none", None, ""):
        errs.append("place_missing")
    if not isinstance(out.get("regard", []), list) or len(out.get("regard", [])) > 2:
        errs.append("bad_regard")
    return list(dict.fromkeys(errs))


def check_react(view: dict, out: dict) -> list[str]:
    """Light validation of one person's reactions (operator `react`): at most one per actor, words within the limit."""
    errs = []
    actors = [d["from"] for d in view.get("aimed_at_you", [])]
    if out.get("mood") not in MOODS:
        errs.append("unknown_mood")
    rs = out.get("reactions", [])
    if not isinstance(rs, list) or not all(isinstance(r, dict) for r in rs):
        return errs + ["bad_reactions"]
    seen = set()
    for r in rs:
        if r.get("to") not in actors:
            errs.append("unknown_actor")
        elif r["to"] in seen:
            errs.append("reaction_twice")
        seen.add(r.get("to"))
        if not isinstance(r.get("accept"), bool) or not isinstance(r.get("say", ""), str) or not isinstance(r.get("feeling", 0), int) \
                or isinstance(r.get("feeling", 0), bool):
            errs.append("bad_reactions")
        elif _nwords(r.get("say", "")) > 40:
            errs.append("say_too_long")
    return list(dict.fromkeys(errs))


def world_health(world: dict, initial: dict) -> dict:
    """Drift measures of a committed world vs its initial version."""
    occ_changed = sum(1 for nid, n in world["npcs"].items() if nid in initial["npcs"] and n["occupation"] != initial["npcs"][nid]["occupation"])
    dead = sum(1 for n in world["npcs"].values() if not n["alive"])
    away = sum(1 for n in world["npcs"].values() if n["away"])
    closed = sum(1 for l in world["locations"].values() if l["open_state"] == "closed")
    total_money = sum(n["money"] for n in world["npcs"].values())
    return {"occupation_changed": occ_changed, "dead": dead, "away": away, "closed_locations": closed,
            "total_money": total_money, "events": len(world["events"]), "npcs": len(world["npcs"])}


# ---------------------------------------------------------------- compression for cold settlements

def compress(world: dict) -> dict:
    """Small summary that survives hibernation: numbers + what people remember of the player, and what the turn updates left
    with each person (intent, log, notes about others). Moods, events and the go_to intervals (world["moves"]) are dropped."""
    return {"day": world["time"]["day"],
            "npcs": {nid: {k: n[k] for k in ("occupation", "workplace", "money", "alive", "away", "ill_until", "rel_player", "player_memory", "knows", "relationships", "bio", "intent", "log", "notes") if k in n}
                     for nid, n in world["npcs"].items()},
            "locations": {lid: {k: l[k] for k in l if k in ("open_state", "cash", "closed_days", "owner")} for lid, l in world["locations"].items()},
            "threads": [t for t in world["threads"] if t["status"] == "open"],
            "cooldown": world.get("cooldown", {}),
            "departures": world.get("departures", {}),
            "lore": world.get("lore"),
            "env": world.get("env", {}),
            "spec_npcs": world["spec"]["npcs"]}


def restore(seed: int, spec: dict, summary: dict, day: int) -> dict:
    spec = dict(spec, npcs=summary["spec_npcs"])
    w = new_world(seed, spec, day)
    for nid, s in summary["npcs"].items():
        if nid in w["npcs"]:
            w["npcs"][nid].update(s)
            w["npcs"][nid]["relationships"] = dict(s["relationships"])
    for lid, s in summary["locations"].items():
        w["locations"][lid].update(s)
        if "owner" in s:
            w["spec"]["locations"][lid]["owner"] = s["owner"]
    w["threads"] = [dict(t) for t in summary["threads"]]
    w["cooldown"] = dict(summary.get("cooldown", {}))
    if summary.get("lore"):
        w["lore"] = summary["lore"]
    w["departures"] = dict(summary.get("departures", {}))
    w["env"] = dict(summary.get("env", {}))
    return w
