"""Procedural settlement generator: coordinates + world seed -> a deterministic settlement *spec*.

A spec is the static skeleton of one node of the infinite world (what world.new_world turns into live state):
locations (with type, owner, economics, display name, flavor), NPC seed rows, relationships, kinship, items for
sale, and a flavor paragraph. No LLM is involved: the skeleton is pure rules, so an unvisited place costs nothing
and the same coordinates always yield the same place. The LLM only ever dresses a skeleton (scene/reply ops).
"""
from __future__ import annotations

import hashlib

# ----------------------------------------------------------------- deterministic hashing helpers

def h01(*parts) -> float:
    s = "|".join(str(p) for p in parts).encode()
    return int(hashlib.sha256(s).hexdigest()[:12], 16) / 16**12


def pick(seq, *parts):
    return seq[int(h01(*parts) * len(seq)) % len(seq)]


def key(coords) -> str:
    return f"{coords[0]},{coords[1]}"


# ----------------------------------------------------------------- name tables (ids never leak into prose)

FIRST = ["Ada", "Bram", "Cass", "Dunstan", "Elke", "Fenn", "Greta", "Hob", "Ilse", "Joss", "Kit", "Lotte", "Marek", "Nell",
         "Osric", "Pim", "Quenby", "Rolf", "Sibyl", "Tobin", "Una", "Vero", "Wat", "Ysa", "Aldo", "Berit", "Corin", "Dagny",
         "Edric", "Frida", "Garen", "Hilde", "Ivo", "Jutta", "Kord", "Liesl", "Milo", "Nora", "Orla", "Piet", "Runa", "Stig",
         "Tilde", "Ulf", "Veit", "Wenna", "Alys", "Bosh", "Cerys", "Dov"]
LAST = ["Harrow", "Quill", "Vesk", "Brannock", "Marrow", "Tolliver", "Fenn", "Ashby", "Lind", "Caskey", "Dray", "Pike",
        "Stroud", "Kemble", "Orrin", "Thane", "Wick", "Hale", "Garrow", "Moss", "Brindle", "Coyle", "Dunmore", "Elsing",
        "Farrow", "Gant", "Holloway", "Ives", "Kestrel", "Larkin", "Mallory", "Nock", "Oakes", "Penrose", "Rook", "Sayer",
        "Tarn", "Umber", "Vance", "Wold"]
SYL_A = ["Har", "Wyn", "Cold", "Ash", "Bar", "Dun", "Elm", "Fair", "Grim", "Hol", "Kes", "Lan", "Mar", "Nor", "Oak", "Pen",
         "Red", "Sal", "Thorn", "Wes", "Bal", "Cor", "Dal", "Fen", "Gal", "Hen", "Ket", "Lin", "Mer", "Nan"]
SYL_B = ["row", "ford", "mere", "bury", "wick", "ley", "ton", "dale", "combe", "stead", "haven", "bridge", "mouth", "field",
         "moor", "worth", "cross", "hythe", "stow", "well"]
REGION_A = ["the Greyfold", "the Low Marches", "the Vale of Orn", "the Salt Reach", "the Thornwold", "the Upper Weir",
            "the Ashen Hills", "the Long Fen", "the Redcliffs", "the Hollow Downs", "the Kettle Lands", "the Wendmoor"]
FAITHS = ["the River Saints", "the Old Oak faith", "the Lantern Church", "the Twin Moons", "the Ledger Creed", "the Salt Mothers"]
TENSIONS = ["a dispute over grazing rights", "a tithe the chapel keeps raising", "the toll on the only bridge",
            "a mine that pays late", "smugglers on the river", "an old blood feud between two families",
            "a new tax collector", "a drought that will not break"]

TERRAINS = ["river", "plain", "hills", "coast", "forest"]

# location catalogue: id -> (type, display name, flavor, keyword list, items {name: price})
CATALOG = {
    "market": ("public", "the market square", "the market square with its stalls and well", ["market", "square"], {"salt": 3, "cloth": 8, "lamp oil": 4}),
    "chapel": ("public", "the chapel", "a small stone chapel", ["chapel"], {}),
    "town_hall": ("public", "the town hall", "the town hall with its ledgers and notice board", ["town hall", "hall"], {}),
    "shrine": ("public", "the wayside shrine", "a wayside shrine under an old tree", ["shrine"], {}),
    "bakery": ("shop", "the bakery", "a low brick bakery with a long oven", ["bakery"], {"bread": 3, "pie": 6}),
    "tavern": ("shop", "the tavern", "the tavern, all smoke and benches", ["tavern"], {"ale": 2, "meal": 5}),
    "smithy": ("shop", "the smithy", "the smithy, ringing with hammer blows when it is open", ["smithy", "forge"], {"knife": 15, "nails": 4}),
    "inn": ("shop", "the inn", "the inn, a two-storey timber house", ["inn"], {"room": 8}),
    "apothecary": ("shop", "the apothecary", "the apothecary, shelves of jars and dried herbs", ["apothecary"], {"tonic": 7}),
    "tannery": ("shop", "the tannery", "the tannery by the water, sharp with the smell of hides", ["tannery"], {"boots": 12}),
    "chandler": ("shop", "the chandler's", "the chandler's shop, candles and rope and salt", ["chandler"], {"candle": 2, "rope": 5}),
    "farm": ("work", "the fields", "the fields outside the settlement", ["farm", "fields"], {}),
    "mill": ("work", "the mill", "the water mill on the weir", ["mill"], {}),
    "docks": ("work", "the docks", "the docks, barges and nets", ["docks", "dock"], {}),
    "mine": ("work", "the mine", "the mine mouth in the hillside, carts and timber props", ["mine"], {}),
    "quarry": ("work", "the quarry", "the quarry, white dust and chisels", ["quarry"], {}),
    "orchard": ("work", "the orchard", "the orchard rows behind low stone walls", ["orchard"], {}),
    "saltworks": ("work", "the saltworks", "the saltworks, shallow pans steaming by the shore", ["saltworks", "salt pans"], {}),
    "lumber_camp": ("work", "the lumber camp", "the lumber camp at the forest edge, stacked logs and saw pits", ["lumber camp", "camp"], {}),
    "charcoal_pits": ("work", "the charcoal pits", "the charcoal pits, smoke and blackened faces", ["charcoal pits", "pits"], {}),
    "north_houses": ("home", "the north lane", "the lane of houses north of the square", ["north lane"], {}),
    "south_houses": ("home", "the south lane", "the lane of houses south of the square", ["south lane"], {}),
    "east_houses": ("home", "the east lane", "the lane of houses along the east road", ["east lane"], {}),
}
SHOP_ECON = {"bakery": (40, 30), "tavern": (60, 45), "smithy": (50, 42), "inn": (35, 34), "apothecary": (30, 26), "tannery": (38, 33), "chandler": (34, 30)}
SHOP_OCC = {"bakery": "baker", "tavern": "innkeeper", "smithy": "smith", "inn": "innkeeper", "apothecary": "apothecary", "tannery": "tanner", "chandler": "chandler"}
WORK_OCC = {"farm": "farmer", "mill": "miller", "docks": "dockworker", "mine": "miner", "quarry": "quarryman", "orchard": "orchard hand",
            "saltworks": "salt worker", "lumber_camp": "woodcutter", "charcoal_pits": "charcoal burner"}
TERRAIN_WORK = {"river": ["mill", "docks", "farm"], "plain": ["farm", "orchard", "mill"], "hills": ["mine", "quarry", "farm"],
                "coast": ["docks", "saltworks", "farm"], "forest": ["lumber_camp", "charcoal_pits", "farm"]}
OUTDOOR = {"farm", "docks", "orchard", "saltworks", "lumber_camp", "quarry"}


QUIRKS = ["keeps bees behind the house", "has a bad knee that aches before rain", "owes the tavern a small debt", "sings badly and loudly", "cannot read",
          "lost a brother to the river years ago", "is saving for a milk cow", "collects river stones", "is afraid of dogs", "grows the best onions in the lane",
          "was once a soldier", "has a cat called Soot", "makes a bitter herb tea everyone dreads", "is courting someone quietly", "never misses a festival",
          "has a limp from a cart accident", "tells the same three jokes", "is the fastest walker in the settlement", "mends nets for extra coin", "plays the fiddle at weddings",
          "dreams of seeing the sea", "distrusts clerks and ledgers", "feeds the crows every morning", "has a scar across one hand", "cannot sleep past dawn",
          "is known for an honest scale", "bets on dog races when there are any", "knows every birth in the settlement", "once walked to the capital and back", "keeps a kitchen garden of herbs"]


def quirks_of(seed: int, key: str, nid: str) -> list[str]:
    a = int(h01(seed, "quirkA", key, nid) * len(QUIRKS))
    b = int(h01(seed, "quirkB", key, nid) * (len(QUIRKS) - 1))
    if b >= a:
        b += 1
    return [QUIRKS[a], QUIRKS[b]]


def settlement_name(seed, coords) -> str:
    return pick(SYL_A, seed, "nameA", key(coords)) + pick(SYL_B, seed, "nameB", key(coords))


def person_name(seed, tag, surname=None) -> tuple[str, str]:
    first = pick(FIRST, seed, "first", tag)
    last = surname or pick(LAST, seed, "last", tag)
    return first, last


# ----------------------------------------------------------------- the generator

def choose_locations(seed: int, k: str, size: str, terrain: str) -> list[str]:
    """Which places a settlement of this size in this terrain has (deterministic)."""
    out = ["market", "north_houses"]
    if size != "hamlet":
        out.append("south_houses")
    if size == "town":
        out.append("east_houses")
    out.append("chapel" if h01(seed, "chapel", k) < 0.7 or size == "town" else "shrine")
    if size == "town":
        out.append("town_hall")
    shop_p = {"hamlet": 0.35, "village": 0.65, "town": 0.9}[size]
    for sid in ("tavern", "bakery", "smithy", "inn", "apothecary", "tannery", "chandler"):
        p = shop_p if sid in ("tavern", "bakery", "smithy", "inn") else shop_p * 0.5
        if h01(seed, "shop", sid, k) < p:
            out.append(sid)
    if "tavern" not in out and "inn" not in out:
        out.append("tavern")
    n_work = {"hamlet": 1, "village": 2, "town": 3}[size]
    out += TERRAIN_WORK[terrain][:n_work]
    return out


def make_spec(seed: int, coords: tuple[int, int], region: dict) -> dict:
    """Deterministic settlement skeleton for these coordinates in this region."""
    k = key(coords)
    r = h01(seed, "size", k)
    size = "hamlet" if r < 0.35 else "village" if r < 0.8 else "town"
    return make_spec_with(seed, coords, region, choose_locations(seed, k, size, region["terrain"]), size)


def make_spec_with(seed: int, coords: tuple[int, int], region: dict, wanted: list[str], size: str) -> dict:
    """Skeleton with a given list of location ids (used by make_spec and by a themed origin)."""
    k = key(coords)
    terrain = region["terrain"]
    name = settlement_name(seed, coords)

    locs: dict[str, dict] = {}

    def add(lid):
        t, disp, flav, wordsl, items = CATALOG[lid]
        locs[lid] = {"type": t, "name": disp, "flavor": flav, "words": wordsl, "items": dict(items)}
        if t == "shop":
            locs[lid]["base_revenue"], locs[lid]["costs"] = SHOP_ECON[lid]

    for lid in wanted:
        if lid in CATALOG and lid not in locs:
            add(lid)
    if not any(v["type"] == "home" for v in locs.values()):
        add("north_houses")
    if "market" not in locs:
        add("market")
    homes = [l for l, v in locs.items() if v["type"] == "home"]

    npcs = []   # rows: id, name, occupation, workplace, home, money, sociability
    rels = []
    kin = []    # [a, b, what_b_is_to_a, what_a_is_to_b]
    used = set()
    used_first = set()

    def npc(tag, occ, wp, money_lo, money_hi, surname=None, home=None):
        nid = f"{name.lower()}_{tag}"
        first, last = person_name(seed, k + tag, surname)
        full = f"{first} {last}"
        tries = 0
        while (first in used_first or full in used) and tries < 40:   # first names unique inside one settlement (validators match on them)
            tag += "x"; tries += 1
            first, last = person_name(seed, k + tag, surname)
            full = f"{first} {last}"
        if first in used_first:   # name pool exhausted (small themed pools): disambiguate explicitly
            first = first + " the Younger"
            full = f"{first} {last}"
        used.add(full)
        used_first.add(first)
        home = home or pick(homes, seed, "home", k, tag)
        money = int(money_lo + h01(seed, "money", k, tag) * (money_hi - money_lo))
        soc = round(0.3 + h01(seed, "soc", k, tag) * 0.6, 2)
        npcs.append((nid, full, occ, wp, home, money, soc))
        return nid, last, home

    for lid, L in locs.items():
        if L["type"] == "shop":
            oid, last, home = npc(lid, SHOP_OCC[lid], lid, 80, 220)
            L["owner"] = oid
            if h01(seed, "helper", k, lid) < 0.5:   # a family member helps in the shop
                hid, _, _ = npc(lid + "_kin", "worker", lid, 20, 60, surname=last, home=home)
                rel = pick([("your daughter", "your mother"), ("your son", "your father"), ("your wife", "your husband"), ("your brother", "your sister")], seed, "kin", k, lid)
                kin.append([oid, hid, rel[0], rel[1]])
                rels.append((oid, hid, 4))
        elif L["type"] == "work":
            n_workers = {"hamlet": 2, "village": 2, "town": 3}[size]
            head, last, home = npc(lid, WORK_OCC[lid], lid, 50, 110)
            prev = head
            for i in range(n_workers - 1):
                same_family = h01(seed, "wfam", k, lid, i) < 0.3
                wid, _, _ = npc(f"{lid}_{i}", "worker", lid, 25, 70, surname=last if same_family else None, home=home if same_family else None)
                if same_family:
                    kin.append([head, wid, "your brother", "your sister"] if h01(seed, "sib", k, lid, i) < 0.5 else [head, wid, "your son", "your father"])
                    rels.append((head, wid, 4))
                prev = wid
    if "chapel" in locs:
        npc("priest", "priest", "chapel", 40, 80, home="chapel")
    if "town_hall" in locs:
        npc("clerk", "clerk", "town_hall", 90, 140)
    # a merchant with a stall at the square for villages and towns (the stall sells the square's wares)
    if size != "hamlet":
        mid, _, _ = npc("merchant", "merchant", "market", 150, 300)
        locs["market"]["owner"] = mid
    else:
        locs["market"]["items"] = {}

    ids = [n[0] for n in npcs]
    # grudges and friendships among unrelated people
    n_rel = max(2, len(ids) // 3)
    for i in range(n_rel):
        a = pick(ids, seed, "relA", k, i)
        b = pick(ids, seed, "relB", k, i)
        if a == b or any({a, b} == {x, y} for x, y, _ in rels):
            continue
        v = pick([-4, -3, -2, 1, 2, 3], seed, "relV", k, i)
        rels.append((a, b, v))

    outdoor = [l for l in locs if l in OUTDOOR]
    tavern = "tavern" if "tavern" in locs else ("inn" if "inn" in locs else None)
    flavor = (f"{name}, a {size} of {region['name']}, {terrain} country" +
              (f" where people keep {region['faith']}" if region.get("faith") else "") +
              f". Around the square: {', '.join(sorted(v['name'] for l, v in locs.items() if v['type'] in ('shop', 'public') and l != 'market'))}; "
              f"people work at {', '.join(sorted(v['name'] for v in locs.values() if v['type'] == 'work'))}. Shops open 06:00-18:00; people work by day, "
              f"some drink at {locs[tavern]['name'] if tavern else 'home'} in the evening, everyone sleeps at home at night.")
    items = {}
    for lid, L in locs.items():
        for it, price in L["items"].items():
            items[it] = {"shop": lid, "price": price}
    return {"key": k, "coords": list(coords), "name": name, "size": size, "terrain": terrain, "region": region["id"],
            "locations": locs, "npcs": npcs, "rels": rels, "kin": kin, "items": items, "square": "market",
            "tavern": tavern, "inn": "inn" if "inn" in locs else None, "outdoor": outdoor, "flavor": flavor, "handmade": False}


BASE_PRICE = {it: p for _, _, _, _, items in CATALOG.values() for it, p in items.items()}
BASE_PRICE.update({"fish": 4, "herbs": 5, "sign": 3, "letter": 0})
# what is cheap where: terrain -> {item: factor}
TERRAIN_PRICE = {"coast": {"fish": 0.5, "salt": 0.5, "bread": 1.3, "cloth": 1.2, "nails": 1.3}, "river": {"fish": 0.7, "bread": 1.0, "salt": 1.3},
                 "plain": {"bread": 0.7, "pie": 0.7, "fish": 1.8, "salt": 1.5, "cloth": 0.9}, "hills": {"nails": 0.7, "knife": 0.75, "bread": 1.3, "fish": 1.9, "salt": 1.6},
                 "forest": {"herbs": 0.5, "candle": 0.7, "rope": 0.8, "fish": 1.6, "cloth": 1.3, "salt": 1.5}}


def local_price_factor(seed: int, spec: dict, item: str) -> float:
    """Why trade exists: the same item costs differently from place to place (terrain + a stable per-settlement wobble)."""
    f = TERRAIN_PRICE.get(spec["terrain"], {}).get(item, 1.0)
    f *= 0.85 + h01(seed, "price", spec["key"], item) * 0.4     # 0.85..1.25
    if spec["size"] == "hamlet":
        f *= 1.1
    return round(f, 2)


def new_npc(seed: int, spec: dict, tag: str, occupation: str, workplace: str | None, home: str) -> tuple:
    """A new NPC row (refugee, newcomer) for an existing settlement."""
    nid = f"{spec['name'].lower()}_{tag}"
    first, last = person_name(seed, spec["key"] + tag)
    money = int(10 + h01(seed, "money", spec["key"], tag) * 30)
    soc = round(0.3 + h01(seed, "soc", spec["key"], tag) * 0.6, 2)
    return (nid, f"{first} {last}", occupation, workplace, home, money, soc)


# ----------------------------------------------------------------- roads

DIRS = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}


def roads(seed: int, coords: tuple[int, int], terrain_of) -> list[dict]:
    """Roads out of a settlement. Deterministic and symmetric: a road exists iff both ends agree (same hash)."""
    out = []
    for d, (dx, dy) in DIRS.items():
        to = (coords[0] + dx, coords[1] + dy)
        a, b = sorted([key(coords), key(to)])
        if h01(seed, "road", a, b) < 0.72:
            days = 1 + int(h01(seed, "roaddays", a, b) * 3)   # 1..3 days
            out.append({"dir": d, "to": to, "days": days, "through": terrain_of(to)})
    if not out:  # never strand the player: force one road
        d = pick(list(DIRS), seed, "forceroad", key(coords))
        dx, dy = DIRS[d]
        to = (coords[0] + dx, coords[1] + dy)
        out.append({"dir": d, "to": to, "days": 2, "through": terrain_of(to)})
    return out


def opposite(d: str) -> str:
    return {"north": "south", "south": "north", "east": "west", "west": "east"}[d]
