"""Opening setup operator: a free-text premise from the player -> a validated *theme* that re-skins the world.

The theme changes only labels and the origin settlement's composition: world name, faction and ruler names, region
names, faiths, tensions, name pools, which places the starting town has, its size and terrain, and the era (which
sets the macro layer's starting pressure). Every number, rule and probability stays in the rule layer. The LLM
output is schema-constrained, validated, retried once and otherwise replaced by the default (Harrowmere) theme.
"""
from __future__ import annotations

import json
import re

import affordances as AF
import gen
import macro

ERAS = ["peace", "war", "plague", "famine"]
_ORIG = {"first": list(gen.FIRST), "last": list(gen.LAST), "syl_a": list(gen.SYL_A), "syl_b": list(gen.SYL_B), "regions": list(gen.REGION_A),
         "faiths": list(gen.FAITHS), "tensions": list(gen.TENSIONS), "factions": list(macro.FACTION_NAMES), "rulers": list(macro.RULER_NAMES)}
SIZES = ["hamlet", "village", "town"]
SHOP_IDS = [k for k, v in gen.CATALOG.items() if v[0] == "shop"]
PUBLIC_IDS = [k for k, v in gen.CATALOG.items() if v[0] == "public"]
WORK_IDS = [k for k, v in gen.CATALOG.items() if v[0] == "work"]


def theme_schema() -> dict:
    name_list = {"type": "array", "items": {"type": "string"}}
    return {"type": "object", "properties": {
        "world_name": {"type": "string"},
        "era": {"type": "string", "enum": ERAS},
        "factions": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "rulers": name_list}, "required": ["name", "rulers"], "additionalProperties": False}},
        "region_names": name_list,
        "faiths": name_list,
        "tensions": name_list,
        "first_names": name_list,
        "last_names": name_list,
        "place_prefixes": name_list,
        "place_suffixes": name_list,
        "origin": {"type": "object", "properties": {
            "name": {"type": "string"},
            "size": {"type": "string", "enum": SIZES},
            "terrain": {"type": "string", "enum": gen.TERRAINS},
            "shops": {"type": "array", "items": {"type": "string", "enum": SHOP_IDS}},
            "public": {"type": "array", "items": {"type": "string", "enum": PUBLIC_IDS}},
            "work": {"type": "array", "items": {"type": "string", "enum": WORK_IDS}},
            "flavor": {"type": "string"}},
            "required": ["name", "size", "terrain", "shops", "public", "work", "flavor"], "additionalProperties": False},
        "laws_flavor": {"type": "string"},
        "packs": {"type": "array", "items": {"type": "string", "enum": list(AF.PACKS)}},
        "violence": {"type": "string", "enum": AF.VIOLENCE},
        "magic": {"type": "boolean"}},
        "required": ["world_name", "era", "factions", "region_names", "faiths", "tensions", "first_names", "last_names",
                     "place_prefixes", "place_suffixes", "origin", "laws_flavor", "packs", "violence", "magic"], "additionalProperties": False}


SYSTEM_SETUP = (
    "You design the setting of a text game from a player's premise. You only choose names and labels; the game's rules, "
    "economy and probabilities are fixed and not yours to change. Fill every field: world_name; era (peace, war, plague or "
    "famine: the state the world starts in); exactly 3 factions, each with a name and 3 possible ruler names/titles; 8 "
    "region names; 4 faiths; 6 'tensions' (short lowercase noun phrases such as 'the toll on the bridge', never questions); 30 first names and 25 last names in "
    "the premise's style; 12 place-name prefixes and 10 suffixes that combine into settlement names; the origin "
    "settlement: name, size, terrain, which shops (from the allowed list, 2-5), public places (1-3) and workplaces (1-3), "
    "and a 2-sentence flavor paragraph with no numbers; laws_flavor: one sentence of atmosphere (no mechanics); packs: which "
    "action packs exist in this world: common (always), crime (theft, brawls, arson), magic (charms, curses, scrying), war "
    "(duels, killing, recruiting); violence: how far violence can go in this world (none, fists, lethal); magic: whether "
    "magic exists. Names "
    "must be plain words without digits, underscores or colons. Output JSON only."
)


def validate_theme(t: dict) -> list[str]:
    errs = []
    bad = lambda s: not isinstance(s, str) or not s.strip() or re.search(r"[\d_:{}\[\]]", s) or len(s) > 60
    if bad(t.get("world_name", "")):
        errs.append("bad_world_name")
    if len(t.get("factions", [])) != 3 or any(bad(f.get("name", "")) or len(f.get("rulers", [])) < 2 or any(bad(r) for r in f["rulers"]) for f in t.get("factions", [])):
        errs.append("bad_factions")
    for key, lo in (("region_names", 6), ("faiths", 3), ("tensions", 4), ("first_names", 20), ("last_names", 15), ("place_prefixes", 8), ("place_suffixes", 6)):
        v = t.get(key, [])
        if len(v) < lo or any(bad(x) for x in v) or len(set(x.lower() for x in v)) < lo:
            errs.append(f"bad_list:{key}")
    o = t.get("origin", {})
    if bad(o.get("name", "")) or len(o.get("shops", [])) < 2 or len(o.get("work", [])) < 1 or len(o.get("public", [])) < 1:
        errs.append("bad_origin")
    if len(o.get("flavor", "").split()) < 15 or len(o.get("flavor", "").split()) > 90 or re.search(r"\d", o.get("flavor", "")):
        errs.append("bad_origin_flavor")
    if len(t.get("laws_flavor", "").split()) < 5 or len(t.get("laws_flavor", "").split()) > 40:
        errs.append("bad_laws_flavor")
    if not t.get("packs") or any(p not in AF.PACKS for p in t["packs"]):
        errs.append("bad_packs")
    return errs


def default_theme() -> dict:
    return {"world_name": "the Weirlands", "era": "peace",
            "factions": [{"name": n, "rulers": _ORIG["rulers"][i::3]} for i, n in enumerate(_ORIG["factions"][:3])],
            "region_names": list(_ORIG["regions"]), "faiths": list(_ORIG["faiths"]), "tensions": list(_ORIG["tensions"]),
            "first_names": list(_ORIG["first"]), "last_names": list(_ORIG["last"]), "place_prefixes": list(_ORIG["syl_a"]), "place_suffixes": list(_ORIG["syl_b"]),
            "origin": None, "laws_flavor": "", "packs": list(AF.DEFAULT_PACKS), "violence": "fists", "magic": False, "actions": {}}


def apply_theme(theme: dict) -> None:
    """Re-skin the generator and macro name pools in place (one game per process)."""
    gen.FIRST[:] = theme["first_names"]
    gen.LAST[:] = theme["last_names"]
    gen.SYL_A[:] = theme["place_prefixes"]
    gen.SYL_B[:] = theme["place_suffixes"]
    gen.REGION_A[:] = theme["region_names"]
    gen.FAITHS[:] = theme["faiths"]
    gen.TENSIONS[:] = theme["tensions"]
    macro.FACTION_NAMES[:] = [f["name"] for f in theme["factions"]] + _ORIG["factions"][3:]
    rulers = []
    for i in range(max(len(f["rulers"]) for f in theme["factions"])):
        for f in theme["factions"]:
            rulers.append(f["rulers"][i % len(f["rulers"])])
    macro.RULER_NAMES[:] = rulers


def origin_spec_from_theme(seed: int, theme: dict, region: dict) -> dict:
    """The starting settlement built from the theme's choices on top of the procedural generator."""
    o = theme["origin"]
    region = dict(region, terrain=o["terrain"])
    spec = gen.make_spec(seed, (0, 0), region)
    # rebuild the location set from the theme's choices, then let the generator re-people it
    wanted = ["market"] + [p for p in o["public"] if p != "market"] + o["shops"] + o["work"] + ["north_houses"] + (["south_houses"] if o["size"] != "hamlet" else [])
    wanted = list(dict.fromkeys(wanted))
    forced = gen.make_spec_with(seed, (0, 0), region, wanted, o["size"])
    forced["name"] = o["name"]
    forced["flavor"] = o["flavor"].strip() + " " + forced["flavor"].split(". ", 1)[-1]
    forced["handmade"] = True
    forced["theme"] = theme["world_name"]
    return forced


def era_pressure_patch(era: str) -> dict:
    """What the era does to the macro layer: a starting-state override consumed by Macro."""
    return {"peace": {}, "war": {"war_months": 6}, "plague": {"plague_months": 4}, "famine": {"famine_years": 1}}[era]


def setup_user(premise: str) -> str:
    return (f"Player's premise: {json.dumps(premise)}\nAllowed shops: {SHOP_IDS}. Allowed public places: {PUBLIC_IDS}. "
            f"Allowed workplaces: {WORK_IDS}. Terrains: {gen.TERRAINS}. Eras: {ERAS}. Action packs: {list(AF.PACKS)}.")
