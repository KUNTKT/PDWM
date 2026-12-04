"""Affordances: the action space is a weighted distribution that depends on the place, the world and the era.

An ACTION is data: where it can be done (location types / ids with a weight 0..1), what it needs, which bounded
EFFECT primitives it applies on success and on failure, its base success rate, time cost and whether witnesses
mind. Actions are grouped in PACKS; a theme enables packs (magic worlds can cast, war worlds can kill). The parse
operator only ever sees the actions whose weight here is > 0, so an out-of-domain action cannot even be chosen;
anything else is an 'attempt' that the LLM narrates in-world without touching state.

Effect primitives (all clamped by the rules):
  rel(target, k)          relationship with the player, |k| <= 3 (daily cap still applies)
  rel_all(k)              everyone present
  mood(target, m)         one of world.MOODS
  coins(k)                player money, k may be negative; never below 0; gains come from the target when given
  coins_from(target, k)   take from an NPC (steal / win), bounded by what they have
  item(name, k)           player inventory
  fact(kind)              a fact/rumor about the deed, known by witnesses (spreads like any other)
  heal(target)            end an illness
  injure(target)          bedridden for a few days
"""
from __future__ import annotations

# location type -> default weight for every pack; specific ids override
PLACE_DEFAULT = {"shop": 0.6, "public": 0.8, "work": 0.6, "home": 0.4}

PACKS = {
    "common": {
        "sing": {"desc": "sing or play music for whoever is here", "where": {"tavern": 1.0, "market": 0.8, "inn": 0.7, "chapel": 0.5, "*": 0.3},
                 "needs": ["someone_present"], "p": 0.7, "time": 20, "ok": [("rel_all", 1)], "fail": [("rel_all", -1)], "fact": None},
        "pray": {"desc": "pray or light a candle", "where": {"chapel": 1.0, "shrine": 1.0, "*": 0.1}, "needs": [], "p": 1.0, "time": 15,
                 "ok": [("mood_self", "calm")], "fail": [], "fact": None},
        "fish": {"desc": "fish from the bank or the pier", "where": {"docks": 1.0, "mill": 0.6, "saltworks": 0.4, "*": 0.0}, "needs": ["daylight"],
                 "p": 0.5, "time": 120, "ok": [("item", "fish", 1)], "fail": [], "fact": None},
        "swim": {"desc": "swim in the river or the sea", "where": {"docks": 1.0, "saltworks": 0.8, "mill": 0.5, "*": 0.0}, "needs": ["daylight"],
                 "p": 0.9, "time": 60, "ok": [("mood_self", "happy")], "fail": [("injure_self",)], "fact": None},
        "forage": {"desc": "gather herbs, mushrooms or fruit", "where": {"farm": 0.8, "orchard": 1.0, "lumber_camp": 0.7, "charcoal_pits": 0.3, "*": 0.0},
                   "needs": ["daylight"], "p": 0.6, "time": 120, "ok": [("item", "herbs", 1)], "fail": [], "fact": None},
        "gamble": {"desc": "gamble at dice with someone", "where": {"tavern": 1.0, "inn": 0.6, "docks": 0.4, "*": 0.0}, "needs": ["target", "coins:5"],
                   "p": 0.45, "time": 30, "ok": [("coins_from", 5), ("rel", -1)], "fail": [("coins", -5), ("rel", 1)], "fact": None},
        "chores": {"desc": "help with the chores of the place (sweep, carry, mend)", "where": {"shop": 1.0, "work": 0.8, "home": 0.6, "*": 0.3},
                   "needs": ["target"], "p": 0.9, "time": 60, "ok": [("rel", 2), ("mood", "calm")], "fail": [("rel", 0)], "fact": None},
        "write": {"desc": "write a letter, a poem or a notice", "where": {"town_hall": 1.0, "inn": 0.8, "chapel": 0.6, "*": 0.5}, "needs": [],
                  "p": 1.0, "time": 30, "ok": [("item", "letter", 1)], "fail": [], "fact": None},
        "boast": {"desc": "boast or tell tall tales about yourself", "where": {"tavern": 1.0, "market": 0.7, "inn": 0.6, "*": 0.3}, "needs": ["someone_present"],
                  "p": 0.5, "time": 15, "ok": [("rel_all", 1), ("fact", "boast")], "fail": [("rel_all", -1), ("fact", "boast")], "fact": "boast"},
    },
    "crime": {
        "pickpocket": {"desc": "pick someone's pocket", "where": {"market": 1.0, "tavern": 0.8, "docks": 0.6, "*": 0.3}, "needs": ["target"], "stealth": True,
                       "p": 0.4, "time": 10, "ok": [("coins_from", 8)], "fail": [("rel", -3), ("rel_all", -2), ("fact", "theft")], "fact": "theft"},
        "brawl": {"desc": "start a fist fight with someone", "where": {"tavern": 1.0, "docks": 0.8, "market": 0.5, "chapel": 0.1, "*": 0.4}, "needs": ["target"],
                  "p": 0.5, "time": 15, "ok": [("rel", -3), ("injure", ), ("fact", "brawl")], "fail": [("rel", -3), ("injure_self",), ("fact", "brawl")], "fact": "brawl"},
        "arson": {"desc": "set fire to the place", "where": {"shop": 0.5, "work": 0.5, "home": 0.5, "*": 0.1}, "needs": ["night"],
                  "p": 0.5, "time": 20, "ok": [("close_place",), ("fact", "arson")], "fail": [("fact", "arson"), ("rel_all", -3)], "fact": "arson"},
    },
    "magic": {
        "heal": {"desc": "cast a healing charm on someone", "where": {"*": 0.8}, "needs": ["target", "coins:0"], "p": 0.7, "time": 30,
                 "ok": [("heal",), ("rel", 3), ("fact", "healing")], "fail": [("mood_self", "sad")], "fact": "healing"},
        "curse": {"desc": "lay a curse on someone", "where": {"*": 0.6, "chapel": 0.2}, "needs": ["target"], "p": 0.5, "time": 30,
                  "ok": [("injure",), ("mood", "sad"), ("fact", "curse")], "fail": [("injure_self",), ("fact", "curse")], "fact": "curse"},
        "scry": {"desc": "scry for news of distant places", "where": {"chapel": 1.0, "shrine": 1.0, "inn": 0.5, "*": 0.4}, "needs": [], "p": 0.6, "time": 60,
                 "ok": [("reveal_rumor",)], "fail": [("mood_self", "anxious")], "fact": None},
    },
    "war": {
        "duel": {"desc": "challenge someone to a duel", "where": {"market": 1.0, "docks": 0.7, "tavern": 0.7, "chapel": 0.1, "*": 0.5}, "needs": ["target"],
                 "p": 0.5, "time": 30, "ok": [("injure",), ("rel", -2), ("rel_all", 1), ("fact", "duel")], "fail": [("injure_self",), ("rel", -2), ("fact", "duel")], "fact": "duel"},
        "kill": {"desc": "attack someone with intent to kill", "where": {"*": 0.4, "chapel": 0.1, "market": 0.3}, "needs": ["target", "item:knife"],
                 "p": 0.5, "time": 10, "ok": [("kill",), ("rel_all", -3), ("fact", "murder")], "fail": [("injure_self",), ("rel", -3), ("rel_all", -3), ("fact", "assault")], "fact": "murder"},
        "recruit": {"desc": "try to recruit someone to your cause", "where": {"tavern": 1.0, "market": 0.8, "*": 0.4}, "needs": ["target"], "p": 0.4, "time": 30,
                    "ok": [("rel", 2), ("fact", "recruiting")], "fail": [("rel", -1), ("fact", "recruiting")], "fact": "recruiting"},
    },
}
DEFAULT_PACKS = ["common", "crime"]
PACK_WEIGHT = {"common": 1.0, "crime": 0.5, "magic": 1.0, "war": 1.0}
ERA_PACK_BONUS = {"war": {"war": 1.0, "crime": 0.8}, "plague": {"magic": 1.0}, "famine": {"crime": 0.9}, "peace": {}}


def weight_here(action: dict, loc_id: str, loc_type: str) -> float:
    w = action["where"]
    if loc_id in w:
        return w[loc_id]
    if loc_type in w:
        return w[loc_type]
    return w.get("*", PLACE_DEFAULT.get(loc_type, 0.3))


def available(packs: list[str], era: str, loc_id: str, loc_type: str) -> dict[str, dict]:
    """{action_id: action with 'w' (0..1) and 'pack'} for the actions possible at this place in this world."""
    out = {}
    for p in packs:
        pw = max(PACK_WEIGHT.get(p, 1.0), ERA_PACK_BONUS.get(era, {}).get(p, 0.0))
        for aid, a in PACKS.get(p, {}).items():
            w = weight_here(a, loc_id, loc_type) * pw
            if w > 0:
                out[aid] = dict(a, w=round(w, 2), pack=p)
    return out


def describe_for_parser(avail: dict[str, dict]) -> list[str]:
    return [f"{aid}: {a['desc']}" + (" (unusual here)" if a["w"] < 0.4 else "") for aid, a in avail.items()]


# ================================================================== LLM-authored actions (the packs above are only the fallback)
#
# The rules own a small vocabulary of effect primitives and their caps; the LLM authors ACTIONS as data at world setup
# (a batch that fits the premise) and on demand (when the player tries something unlisted). Every proposal passes
# validate_action(): unknown primitives, magnitudes over the cap, or effects beyond the world's violence/magic level
# are rejected, and a rejected proposal falls back to an in-world refusal.

EFFECT_KINDS = ["rel", "rel_all", "mood", "mood_self", "coins", "coins_from", "item", "heal", "injure", "injure_self", "close_place", "kill", "reveal_rumor"]
NEEDS = ["target", "someone_present", "daylight", "night", "coins:5", "coins:10", "item:knife", "item:letter", "item:fish", "item:herbs"]
VIOLENCE = ["none", "fists", "lethal"]
CAPS = {"rel": 3, "rel_all": 2, "coins": 10, "coins_from": 10, "item": 2}
VIOLENT = {"injure": 1, "injure_self": 1, "close_place": 2, "kill": 2}   # minimum violence level that allows the primitive
MAGICAL = {"heal", "reveal_rumor"}


def action_schema(place_ids: list[str]) -> dict:
    eff = {"type": "object", "properties": {"kind": {"type": "string", "enum": EFFECT_KINDS}, "value": {"type": "integer", "minimum": -10, "maximum": 10},
                                             "text": {"type": "string"}}, "required": ["kind", "value", "text"], "additionalProperties": False}
    return {"type": "object", "properties": {
        "id": {"type": "string"}, "desc": {"type": "string"},
        "where": {"type": "array", "items": {"type": "object", "properties": {"place": {"type": "string", "enum": place_ids + ["shop", "public", "work", "home", "*"]},
                                                                              "weight": {"type": "integer", "minimum": 0, "maximum": 10}},
                                             "required": ["place", "weight"], "additionalProperties": False}},
        "needs": {"type": "array", "items": {"type": "string", "enum": NEEDS}},
        "success_percent": {"type": "integer", "minimum": 5, "maximum": 100},
        "minutes": {"type": "integer", "minimum": 5, "maximum": 240},
        "on_success": {"type": "array", "items": eff}, "on_failure": {"type": "array", "items": eff},
        "witnessed_as": {"type": "string"}},
        "required": ["id", "desc", "where", "needs", "success_percent", "minutes", "on_success", "on_failure", "witnessed_as"], "additionalProperties": False}


def batch_schema(place_ids: list[str]) -> dict:
    return {"type": "object", "properties": {"actions": {"type": "array", "items": action_schema(place_ids)}}, "required": ["actions"], "additionalProperties": False}


def propose_schema(place_ids: list[str]) -> dict:
    return {"type": "object", "properties": {"possible": {"type": "boolean"}, "outcome": {"type": "string"}, "action": action_schema(place_ids)},
            "required": ["possible", "outcome", "action"], "additionalProperties": False}


SYSTEM_AUTHOR = (
    "You author ACTIONS for a text game as data. The game's rules own the effects; you only combine them. Effect kinds: rel "
    "(relationship with the target, value -3..3), rel_all (everyone present, -2..2), mood / mood_self (text = calm, happy, "
    "anxious, angry or sad), coins (player's purse, -10..10), coins_from (taken from the target, 1..10), item (text = item "
    "name, value = count 1..2), heal, injure, injure_self (bedridden a few days), close_place (the place shuts), kill, "
    "reveal_rumor (a vision of news from elsewhere). Needs: target (a present person), someone_present, daylight, night, "
    "coins:N, item:X. 'where' gives weights 0-10 per place id or place type (shop, public, work, home) or '*' for "
    "anywhere: 10 = the natural thing to do there, 1-3 = unusual, 0 = impossible; think like reality: you cannot swim in a "
    "chapel or forge in a field. id is a short snake_case verb phrase; desc one short clause; witnessed_as a one-word kind "
    "(theft, brawl, healing, ...) if people would talk about it, else an empty string. Keep effects modest. Output JSON only."
)


def author_user(theme: dict, place_ids: list[str], n: int) -> str:
    return (f"World: {theme['world_name']} ({theme.get('laws_flavor', '')}). Era: {theme['era']}. Violence allowed: {theme.get('violence', 'fists')}. "
            f"Magic exists: {theme.get('magic', False)}. Places that exist: {place_ids}.\nPropose {n} actions a player would plausibly try in this "
            f"world beyond talking, trading and working: everyday things, local customs, pastimes, risks. Spread them over the places.")


def propose_user(theme: dict, text: str, loc_id: str, loc_type: str, hour: int, present: list[str], known_ids: list[str]) -> str:
    return (f"World: {theme['world_name']} ({theme.get('laws_flavor', '')}). Violence allowed: {theme.get('violence', 'fists')}. Magic exists: {theme.get('magic', False)}. "
            f"The player is at {loc_id} ({loc_type}) at {hour:02d}:00; present people: {present}. Actions already defined: {known_ids}.\n"
            f"The player typed: {text!r}.\nIf this is something a person could plausibly do HERE in THIS world, set possible=true and define it as an "
            f"action (even if risky or unusual: give it a low weight or success). If it is impossible here or in this world, set possible=false and "
            f"write in outcome ONE sentence, second person, present tense, saying in-world why it comes to nothing. Fill action either way.")


def validate_action(a: dict, theme: dict, place_ids: list[str]) -> list[str]:
    errs = []
    import re as _re
    if not _re.fullmatch(r"[a-z][a-z_]{2,30}", a.get("id", "")):
        errs.append("bad_id")
    if not 2 <= len(a.get("desc", "").split()) <= 14:
        errs.append("bad_desc")
    if not a.get("where") or all(w["weight"] == 0 for w in a["where"]):
        errs.append("no_place")
    lvl = VIOLENCE.index(theme.get("violence", "fists"))
    for lst in ("on_success", "on_failure"):
        for e in a.get(lst, []):
            k = e["kind"]
            if k in CAPS and abs(e["value"]) > CAPS[k]:
                errs.append(f"over_cap:{k}")
            if k in VIOLENT and lvl < VIOLENT[k]:
                errs.append(f"violence:{k}")
            if k in MAGICAL and not theme.get("magic", False):
                errs.append(f"magic:{k}")
            if k in ("mood", "mood_self") and e["text"] not in ("calm", "happy", "anxious", "angry", "sad"):
                errs.append("bad_mood")
            if k == "item" and not _re.fullmatch(r"[a-z][a-z ]{1,20}", e["text"]):
                errs.append("bad_item")
    if not a.get("on_success") and not a.get("on_failure"):
        errs.append("no_effects")
    return errs


def to_runtime(a: dict) -> dict:
    """LLM action spec -> the runtime shape used by game.do_affordance (same as the fallback packs)."""
    def eff(e):
        k, v, t = e["kind"], e["value"], e["text"]
        if k in ("rel", "rel_all", "coins", "coins_from"):
            return (k, v if k != "coins_from" else max(1, abs(v)))
        if k in ("mood", "mood_self"):
            return (k, t)
        if k == "item":
            return (k, t.strip(), max(1, min(2, abs(v) or 1)))
        return (k,)
    kind = a["witnessed_as"].strip().lower() or None
    stealth = any(e["kind"] == "coins_from" for e in a["on_success"]) and kind in (None, "theft", "stealing", "pickpocketing")
    return {"desc": verb_phrase(a["desc"]), "where": {w["place"]: w["weight"] / 10 for w in a["where"]}, "needs": list(a["needs"]), "p": a["success_percent"] / 100,
            "time": a["minutes"], "ok": [eff(e) for e in a["on_success"]], "fail": [eff(e) for e in a["on_failure"]],
            "fact": kind, "authored": True, "stealth": stealth}


def verb_phrase(desc: str) -> str:
    """Normalise an action description to a bare verb phrase: 'You sing a song.' -> 'sing a song'."""
    import re as _re
    d = desc.strip().rstrip(".!")
    d = _re.sub(r"^(you|the player|try to|tries to|attempt to)\s+", "", d, flags=_re.I)
    d = _re.sub(r"^(you|the player)\s+", "", d, flags=_re.I)
    return d[:1].lower() + d[1:] if d else "do that"


def available_from(actions: dict[str, dict], loc_id: str, loc_type: str) -> dict[str, dict]:
    out = {}
    for aid, a in actions.items():
        w = weight_here(a, loc_id, loc_type)
        if w > 0:
            out[aid] = dict(a, w=round(w, 2), pack="authored")
    return out
