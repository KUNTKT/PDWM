"""The flesh layer: biographies, wants, fears, secrets, opinions and a settlement's past.

Rules decide the *structure* of every story: where a person came from, what kind of want and fear fits their station,
what kind of secret binds them to whom (a debt to the richest neighbour, the reason behind an existing grudge, a plan
to leave, an old love), which past event touched which place, whose opinion of whom exists and with what sign. All of
that is a pure function of (seed, settlement, person) and of the live numbers (money, relationships, kin).
The LLM only phrases each skeleton once, in the world's style; the text is validated against the roster and the
structure (a debt must name the creditor, a flood must mention the river place, no digits, no new people) and
otherwise replaced by a rule template. Phrased lore is data afterwards: it goes into the person's dialogue context,
a secret is unlocked by the rules' relationship numbers (or a favour done), and everything survives hibernation.
"""
from __future__ import annotations

import json
import re

import world as W

# ------------------------------------------------------------------ catalogs of *kinds* (the LLM writes the specifics)

ORIGIN_KINDS = ["born_here", "neighbour", "far"]
YEARS = ["since last winter", "for three years now", "for ten years", "for twenty years"]

WANTS = {
    "owner": ["to clear the debt on the shop", "to hand the shop to {kin} one day", "a second stall at the square", "to sell up and move to a bigger town",
              "to see {kin} settled well", "to be made alderman of the settlement"],
    "merchant": ["a cart and a mule for the far roads", "a contract with the lord's steward", "to buy out the rival stall", "to retire by the sea"],
    "worker": ["a plot of land of your own", "to be taken on properly at {workplace}", "to save enough to leave for {neighbour}", "to marry",
               "a milk cow and a shed", "to be rid of {workplace} and never see it again"],
    "head": ["a good harvest and no levy", "to pay the tithe without borrowing", "to pass {workplace} to {kin}", "a second boat or cart",
             "to be left alone by clerks and stewards"],
    "priest": ["to mend the chapel roof before winter", "to win back the people who stopped coming", "a bell for the chapel", "to be moved to a richer parish"],
    "clerk": ["a post in the capital", "to be rid of the ledger for good", "to marry above your station"],
    "unemployed": ["any steady work at all", "to leave before winter", "to be taken back at {workplace}"],
}
FEARS = ["the levy taking {kin}", "the shop failing", "a hard winter", "the river rising again", "falling ill with no one to nurse you",
         "debts you cannot pay", "{feud} getting the better of you", "growing old alone", "the roads closing", "a bad harvest and dear bread", "the steward's men coming to count what you own"]
LEAK_WORDS = {"old_love": r"\b(love|loved|lover|heart|courted|kiss)\b", "debt": r"\b(owe|owed|debt|debts|borrow|lent)\b", "hoard": r"\b(hoard|hidden|hid|chest|coins|buried|floorboard)\b",
              "plan_to_leave": r"\b(leave|leaving|go away|run)\b", "past_crime": r"\b(stole|stolen|took|crime|guilt|guilty)\b", "hidden_letter": r"\b(letter|letters)\b",
              "secret_skill": r"\b(secret|skill|read|write)\b", "kin_worry": r"\b(worry|worried|hiding|till|courting)\b", "grudge_reason": r"\b(cheated|wronged|betrayed)\b"}
SECRET_KINDS = {  # kind -> (gate relationship, needs binding)
    "grudge_reason": (4, "feud"), "debt": (5, "creditor"), "hoard": (5, None), "plan_to_leave": (3, None), "kin_worry": (3, "kin"),
    "old_love": (5, "other"), "past_crime": (5, "history"), "secret_skill": (3, None), "hidden_letter": (4, "other"),
}
FOUNDING = {"river": ["a ferry crossing", "a mill on the weir"], "coast": ["a fishing camp", "a salt-boilers' camp"], "plain": ["a crossroads market", "a lord's grant to settlers"],
            "hills": ["a mine camp", "a shepherds' gathering"], "forest": ["a charcoal burners' clearing", "a hunting lodge"]}
HISTORY = [  # kind, terrain filter (None = any), place preference
    ("flood", ("river", "coast"), None), ("fire", None, "shop"), ("bad_winter", None, None), ("levy_took_the_young", None, "market"),
    ("plague_year", None, "chapel"), ("thief_hanged", None, "market"), ("bridge_fell", ("river",), None), ("wedding_feast", None, "tavern"),
    ("wheel_broke", None, "work"), ("lord_visited", None, "market"), ("drought", ("plain", "hills"), "work"), ("wolves", ("forest", "hills"), None)]
HISTORY_TEXT = {"flood": "the river rose and flooded {place}", "fire": "a fire burned {place} to the ground and it was rebuilt", "bad_winter": "a winter so hard the old folk still measure cold by it, when {place} stood shut for weeks",
                "levy_took_the_young": "the lord's levy marched the young men away from {place}", "plague_year": "a sickness that filled the ground by {place}",
                "thief_hanged": "a thief was hanged at {place} by the steward's order", "bridge_fell": "the bridge by {place} fell and took a cart and its driver",
                "wedding_feast": "a wedding feast at {place} that lasted three days", "wheel_broke": "the wheel at {place} broke and work stopped a season",
                "lord_visited": "the lord came through {place} with forty riders and paid for nothing", "drought": "a drought that cracked the fields at {place}",
                "wolves": "a winter when wolves came down as far as {place}"}
CRIMES = ["hid a deserter in your cellar and took his pay for it", "took coin from the pockets of the dead", "informed on a neighbour to the steward's men", "emptied the chapel's alms box",
          "let a fire spread to settle a score", "sold grain you had promised to the hungry", "swore falsely at the hearing and a man was punished for it"]
KIN_WORRIES = ["has been talking of leaving for good", "is courting someone you distrust", "is ill and hiding it from everyone", "has been taking coins from the till",
               "owes money to someone and will not say who", "wants to sell up against your wishes"]
AGO = ["two winters ago", "five years ago", "twelve years ago", "a generation ago", "before anyone now living was born"]
LANDMARKS = ["an old oak everyone meets under", "a burnt beam kept as a reminder", "a drowned bell that is said to ring in floods", "a stone with worn carvings nobody can read",
             "the hanging tree, bare on one side", "a small shrine of {faith} with fresh flowers", "a cracked millstone used as a step", "a boundary stone the children dare each other to touch"]
CUSTOMS = ["on festival day the children race to the well", "no one works on the day after the first frost", "every door has a sprig of herbs for luck",
           "the bell is rung for every birth", "strangers are given bread before they are asked their business", "the first fish of spring is given to the chapel",
           "the eldest in each house keeps the lamp burning till the last person is home"]


def _p(seed, *parts) -> float:
    return W._h(seed, "lore", *parts)


def _pick(seq, seed, *parts):
    return seq[int(_p(seed, *parts) * len(seq)) % len(seq)]


# ------------------------------------------------------------------ settlement skeleton

def settlement_skeleton(seed: int, spec: dict, region: dict) -> dict:
    k = spec["key"]
    terrain = spec["terrain"]
    locs = spec["locations"]
    shops = [l for l, v in locs.items() if v["type"] == "shop"]
    works = [l for l, v in locs.items() if v["type"] == "work"]
    publics = [l for l, v in locs.items() if v["type"] == "public"]

    def place_for(pref):
        pool = {"shop": shops, "work": works, "market": ["market"], "chapel": [l for l in publics if l == "chapel"] or publics, "tavern": [l for l in shops if l in ("tavern", "inn")] or shops}.get(pref)
        pool = pool or list(locs)
        return pool[int(_p(seed, "hplace", k, pref) * len(pool))] if pool else "market"

    cands = [h for h in HISTORY if h[1] is None or terrain in h[1]]
    n = 2 if spec["size"] != "hamlet" else 1
    hist = []
    for i in range(n):
        kind, _, pref = cands[int(_p(seed, "hkind", k, i) * len(cands))]
        if any(h["kind"] == kind for h in hist):
            kind, _, pref = cands[(int(_p(seed, "hkind", k, i) * len(cands)) + 1) % len(cands)]
        place = place_for(pref) if pref else _pick(list(locs), seed, "hplace2", k, i)
        hist.append({"kind": kind, "place": place, "ago": AGO[min(len(AGO) - 1, i + int(_p(seed, "ago", k, i) * 3))]})
    hist.sort(key=lambda h: AGO.index(h["ago"]))
    lm_place = _pick([l for l in locs if locs[l]["type"] != "home"], seed, "lmplace", k)
    return {"key": k, "name": spec["name"], "founding": _pick(FOUNDING.get(terrain, FOUNDING["plain"]), seed, "found", k),
            "history": hist, "landmark": {"what": _pick(LANDMARKS, seed, "lm", k).format(faith=region.get("faith", "the old faith")), "place": lm_place},
            "custom": _pick(CUSTOMS, seed, "custom", k)}


def settlement_schema(skel: dict) -> dict:
    props = {"founding": {"type": "string"}}
    for i in range(len(skel["history"])):
        props[f"event_{i + 1}"] = {"type": "string"}
    props.update({"landmark": {"type": "string"}, "custom": {"type": "string"}, "saying": {"type": "string"}})
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def history_of(out: dict, skel: dict) -> list[str]:
    return [str(out.get(f"event_{i + 1}", "")).strip() for i in range(len(skel["history"]))]


SYSTEM_LORE = (
    "You write the remembered past of one small settlement in a text game, in plain spoken words, as the locals would tell "
    "it. Everything that happened has already been decided (given as structured notes): you only phrase it. Never add people, "
    "names, places, numbers or events that are not in the notes; use the place names exactly as given. founding: one or two "
    "sentences (how the place began, from the given kind). event_1, event_2: one sentence for each given event, in the given order, each "
    "naming its place exactly as given and roughly when (use the given words for how long ago). landmark: one sentence about the given thing "
    "at the given place. custom: one sentence. saying: a local proverb of at most twelve words, no names. Output JSON only.\n\nWorld: "
)


def settlement_user(skel: dict, spec: dict) -> str:
    L = lambda l: spec["locations"][l]["name"]
    notes = {"settlement": f"{skel['name']}, a {spec['size']} in {spec['terrain']} country", "began_as": skel["founding"],
             "events": [{"what": HISTORY_TEXT[h["kind"]].format(place=L(h["place"])), "when": h["ago"]} for h in skel["history"]],
             "landmark": {"what": skel["landmark"]["what"], "at": L(skel["landmark"]["place"])}, "custom": skel["custom"],
             "place_names": sorted({v["name"] for v in spec["locations"].values()})}
    return "Notes:\n" + json.dumps(notes)


def settlement_fallback(skel: dict, spec: dict) -> dict:
    L = lambda l: spec["locations"][l]["name"]
    out = {"founding": f"{skel['name']} began as {skel['founding']}; the houses came later.",
           "landmark": f"At {L(skel['landmark']['place'])} stands {skel['landmark']['what']}.", "custom": skel["custom"][0].upper() + skel["custom"][1:] + ".",
           "saying": "Cold hands, warm bread."}
    for i, h in enumerate(skel["history"]):
        out[f"event_{i + 1}"] = f"{h['ago'][0].upper() + h['ago'][1:]}, {HISTORY_TEXT[h['kind']].format(place=L(h['place']))}."
    return out


def validate_settlement(out: dict, skel: dict, spec: dict, roster: set[str]) -> list[str]:
    errs = []
    wc = lambda s: len(str(s).split())
    if not (8 <= wc(out.get("founding", "")) <= 60):
        errs.append("bad_founding_length")
    hist = history_of(out, skel)
    for h, s in zip(skel["history"], hist):
        if not (6 <= wc(s) <= 45):
            errs.append("bad_history_length")
        elif not W.mentions_location({"spec": spec}, s, h["place"]):
            errs.append(f"history_place_missing:{h['place']}")
    if not (5 <= wc(out.get("landmark", "")) <= 40) or not W.mentions_location({"spec": spec}, out.get("landmark", ""), skel["landmark"]["place"]):
        errs.append("bad_landmark")
    if not (4 <= wc(out.get("custom", "")) <= 40):
        errs.append("bad_custom_length")
    if not (3 <= wc(out.get("saying", "")) <= 14):
        errs.append("bad_saying_length")
    blob = " ".join([out.get("founding", ""), *hist, out.get("landmark", ""), out.get("custom", ""), out.get("saying", "")])
    if re.search(r"\d", blob):
        errs.append("digits")
    unknown = unknown_names(blob, roster)
    if unknown:
        errs.append("unknown_name:" + unknown[0])
    return errs


# ------------------------------------------------------------------ person skeleton

def _role(n: dict, world: dict) -> str:
    wp = n["workplace"]
    if n["occupation"] == "unemployed":
        return "unemployed"
    if n["occupation"] in ("priest", "clerk", "merchant"):
        return n["occupation"]
    if wp and world["locations"][wp].get("owner") == n["id"]:
        return "owner" if world["locations"][wp]["type"] == "shop" else "head"
    if wp and world["locations"][wp]["type"] == "work" and n["occupation"] != "worker":
        return "head"
    return "worker"


def npc_skeleton(seed: int, world: dict, nid: str, neighbours: list[str], far_region: str, overrides: dict | None = None) -> dict:
    """Pure rules: the shape of this person's story. neighbours = names of settlements by road; far_region = a region name."""
    n = world["npcs"][nid]
    k = world["spec"]["key"]
    role = _role(n, world)
    kin = W.kin_of(world, nid)
    kin_name = world["npcs"][kin[0][0]]["name"].split()[0] if kin else None
    rels = sorted(n["relationships"].items(), key=lambda kv: kv[1])
    feud = next((o for o, v in rels if v <= -3 and world["npcs"][o]["alive"]), None)
    friend = next((o for o, v in reversed(rels) if v >= 2 and world["npcs"][o]["alive"] and not any(o == kk for kk, _ in kin)), None)
    others = [o for o in world["npcs"] if o != nid and world["npcs"][o]["alive"] and not any(o == kk for kk, _ in kin)]
    first = lambda o: world["npcs"][o]["name"].split()[0]
    wp_name = W.loc_name(world, n["workplace"]) if n["workplace"] else "the square"
    fam = f"{n['name'].split()[-1]}|{n['home']}"   # relatives in one household share an origin
    r = _p(seed, "origin", k, fam)
    origin = "born_here" if r < 0.55 else "neighbour" if (r < 0.85 and neighbours) else "far"
    origin_place = (_pick(neighbours, seed, "oplace", k, fam) if origin == "neighbour" else far_region if origin == "far" else world["spec"]["name"])
    years = "all your life" if origin == "born_here" else _pick(YEARS, seed, "years", k, fam)
    want = _pick(WANTS[role], seed, "want", k, nid)
    if "{kin}" in want and not kin_name:
        want = WANTS[role][0]
    want = want.format(kin=kin_name, workplace=wp_name, neighbour=neighbours[0] if neighbours else "the city")
    # the secret: bound to the live numbers and relationships
    rich = sorted(others, key=lambda o: -world["npcs"][o]["money"])
    if feud and _p(seed, "sgrudge", k, nid) < 0.6:
        secret = {"kind": "grudge_reason", "about": feud}
    elif n["money"] < 40 and rich:
        secret = {"kind": "debt", "about": rich[0]}
    elif n["money"] > 150:
        secret = {"kind": "hoard", "about": None}
    elif n["sociability"] < 0.45 and _p(seed, "sleave", k, nid) < 0.6:
        secret = {"kind": "plan_to_leave", "about": None}
    elif kin and _p(seed, "skin", k, nid) < 0.5:
        secret = {"kind": "kin_worry", "about": kin[0][0], "detail": _pick(KIN_WORRIES, seed, "kworry", k, nid)}
    else:
        pool = ["old_love", "secret_skill", "hidden_letter"] + (["past_crime"] if world.get("lore") and world["lore"]["history"] else [])
        kind = _pick(pool, seed, "skind", k, nid)
        secret = {"kind": kind, "about": (_pick(others, seed, "sother", k, nid) if kind in ("old_love", "hidden_letter") and others else None)}
    secret["gate"] = SECRET_KINDS[secret["kind"]][0]
    if secret["kind"] == "past_crime":
        secret["history"] = int(_p(seed, "shist", k, nid) * len(world["lore"]["history"]))
        secret["detail"] = _pick(CRIMES, seed, "crime", k, nid)
    if secret["kind"] in LEAK_WORDS and re.search(LEAK_WORDS[secret["kind"]], want, re.I):   # a want that would spell the secret out
        want = next(w for w in WANTS[role] if ("{kin}" not in w or kin_name) and not re.search(LEAK_WORDS[secret["kind"]], w, re.I))
        want = want.format(kin=kin_name, workplace=wp_name, neighbour=neighbours[0] if neighbours else "the city")
    fears = [f for f in FEARS if ("{kin}" not in f or kin_name) and ("{feud}" not in f or feud) and (f != "the shop failing" or role in ("owner", "merchant"))
             and (f != "the river rising again" or world["spec"]["terrain"] in ("river", "coast")) and (f != "the levy taking {kin}" or world["pressure"].get("war"))
             and (f != "debts you cannot pay" or secret["kind"] != "debt") and (f != "{feud} getting the better of you" or secret["kind"] != "grudge_reason")]
    fear = _pick(fears, seed, "fear", k, nid).format(kin=kin_name, feud=first(feud) if feud else "")
    # opinions: kin first, then the feud or friend, then one more person
    targets = [kk for kk, _ in kin[:1]] + [o for o in (feud, friend) if o] + ([_pick(others, seed, "oprand", k, nid)] if others else [])
    opinions = []
    for o in dict.fromkeys(targets):
        if o == nid or len(opinions) >= 3:
            continue
        v = n["relationships"].get(o, 0)
        sign = "warm" if (v >= 2 or any(o == kk for kk, _ in kin)) else "sour" if v <= -2 else "mixed"
        opinions.append({"of": o, "sign": sign})
    hist_tie = None
    if world.get("lore") and world["lore"]["history"] and origin == "born_here" and _p(seed, "htie", k, nid) < 0.5:
        hist_tie = int(_p(seed, "htie2", k, nid) * len(world["lore"]["history"]))
    skel = {"id": nid, "origin": origin, "origin_place": origin_place, "years": years, "want": want, "fear": fear, "secret": secret,
            "opinions": opinions, "history_tie": hist_tie}
    skel.update(overrides or {})
    return skel


def npc_schema(skel: dict) -> dict:
    props = {"origin": {"type": "string"}, "want": {"type": "string"}, "fear": {"type": "string"}, "secret": {"type": "string"},
             "opinions": {"type": "array", "items": {"type": "object", "properties": {
                 "of": {"type": "string", "enum": [o["of"] for o in skel["opinions"]] or ["none"]}, "text": {"type": "string"}},
                 "required": ["of", "text"], "additionalProperties": False}},
             "someone_from_your_past": {"type": "object", "properties": {"name": {"type": "string"}, "who": {"type": "string"}},
                                        "required": ["name", "who"], "additionalProperties": False}}
    req = ["origin", "want", "fear", "secret", "opinions", "someone_from_your_past"]
    if skel["history_tie"] is not None:
        props["you_remember"] = {"type": "string"}
        req.append("you_remember")
    return {"type": "object", "properties": props, "required": req, "additionalProperties": False}


SYSTEM_BIO = (
    "You write what one person in a small settlement knows about their own life, for a text game: private notes addressed to "
    "them in the second person ('you'), plain spoken, concrete, no flourishes. The shape of the story has been decided and is "
    "given as structured notes; you only put flesh on it. Never add people, places, shops or events that are not in the notes; "
    "the only new person you may introduce is someone_from_your_past (someone dead or long gone, never anyone in the lists; "
    "name 'none' if you add nobody). Never use digits: say sums and years in words. origin: one or two sentences (where you "
    "came from, how long you have been here, what you did before; it must match the given origin). want: one sentence, what you "
    "want most, matching the given want, with a concrete reason. fear: one sentence, matching the given fear. secret: one or two "
    "sentences, the specific thing you hide, exactly of the given kind, naming the given person where one is given (a debt names "
    "the creditor and the sum in words; a grudge reason says what happened between you; a plan to leave says where and when; a "
    "hoard says where it is hidden; a kin worry says what the relative did or wants; an old love names the person; a past crime "
    "says what you did during the given event; a secret skill says what you can do; a hidden letter says from whom and what it "
    "says; a kin worry says exactly the given detail about that relative; a past crime says exactly the given deed, done during the given event). opinions: for each listed person one sentence of what you think of them, matching the given sign (warm, sour or mixed) "
    "and consistent with the given family tie or grudge. you_remember (only if asked): one sentence of what you saw during the "
    "given past event. The secret stays in the secret field only: origin, want, fear and opinions must not mention it, hint at it or "
    "name the person it concerns ('being found out' stays vague). Every field is written in the second person ('you'), never 'I' or "
    "'my'. Output JSON only.\n\nWorld: "
)


def npc_user(skel: dict, world: dict, lore: dict, quirks: list[str], other_side: str | None) -> str:
    n = world["npcs"][skel["id"]]
    nm = lambda o: world["npcs"][o]["name"]
    kin = [f"{nm(kk)} is {rel}" for kk, rel in W.kin_of(world, skel["id"])]
    sec = dict(skel["secret"])
    sec_note = {"kind": sec["kind"]}
    if sec.get("about"):
        sec_note["person"] = nm(sec["about"]) + f" ({world['npcs'][sec['about']]['occupation']})"
    if sec["kind"] == "past_crime":
        sec_note["event"] = lore["history"][sec["history"]]
    if sec.get("detail"):
        sec_note["detail"] = sec["detail"]
    if other_side:
        sec_note["what_the_other_side_says"] = other_side
    notes = {"you": {"name": n["name"], "trade": n["occupation"], "workplace": W.loc_name(world, n["workplace"]) if n["workplace"] else "none", "home": W.loc_name(world, n["home"]),
                     "money": "poor" if n["money"] < 60 else "comfortable" if n["money"] < 150 else "well off", "family_here": kin or "none", "small_things": quirks},
             "origin": {"kind": skel["origin"], "place": skel["origin_place"], "here_for": skel["years"]},
             "want": skel["want"], "fear": skel["fear"], "secret": sec_note,
             "opinions": [{"of": o["of"], "name": nm(o["of"]), "trade": world["npcs"][o["of"]]["occupation"], "sign": o["sign"],
                           "tie": next((rel for kk, rel in W.kin_of(world, skel["id"]) if kk == o["of"]), "none"),
                           "standing": "a grudge" if n["relationships"].get(o["of"], 0) <= -3 else "friends" if n["relationships"].get(o["of"], 0) >= 2 else "neighbours"} for o in skel["opinions"]],
             "settlement_past": {"founding": lore["founding"], "events": lore["history"], "landmark": lore["landmark"]},
             "people_here": [f"{x['name']}, {x['occupation']}" for x in world["npcs"].values() if x["id"] != skel["id"]][:20],
             "places_here": sorted({v["name"] for v in world["spec"]["locations"].values()})}
    if skel["history_tie"] is not None:
        notes["you_remember_event"] = lore["history"][skel["history_tie"]]
    return "Notes:\n" + json.dumps(notes)


def npc_fallback(skel: dict, world: dict, lore: dict) -> dict:
    nm = lambda o: world["npcs"][o]["name"].split()[0]
    n = world["npcs"][skel["id"]]
    sec = skel["secret"]
    stext = {"grudge_reason": f"Years ago {nm(sec['about'])} cheated you over a cart of goods and never made it right; that is what the bad blood is about." if sec.get("about") else "",
             "debt": f"You owe {nm(sec['about'])} a sum you cannot pay, and they know it." if sec.get("about") else "",
             "hoard": "You keep a purse of coin hidden under the hearthstone at home that nobody knows of.",
             "plan_to_leave": "You mean to leave this place before winter and have told no one.",
             "kin_worry": f"{nm(sec['about'])} {sec.get('detail', 'has been talking of leaving')}, and you have told no one." if sec.get("about") else "",
             "old_love": f"You were once close to {nm(sec['about'])}, closer than anyone knows." if sec.get("about") else "",
             "past_crime": f"Years ago, during the trouble everyone still talks of, you {sec.get('detail', 'took something that was not yours')}, and nobody ever found out.",
             "secret_skill": "You can read and write, which you have hidden because people would ask you to do their letters for nothing.",
             "hidden_letter": f"You keep a letter from {nm(sec['about'])} that you were meant to burn." if sec.get("about") else ""}[sec["kind"]] or "You have a debt you have told no one about."
    origin = {"born_here": f"You were born here in {world['spec']['name']} and have never lived anywhere else.",
              "neighbour": f"You came here from {skel['origin_place']} {skel['years']}.",
              "far": f"You came here from {skel['origin_place']}, far off, {skel['years']}."}[skel["origin"]]
    ops = [{"of": o["of"], "text": {"warm": f"{nm(o['of'])} is a good sort and you would trust them with anything.", "sour": f"You have never thought much of {nm(o['of'])}.",
                                   "mixed": f"{nm(o['of'])} is all right, though you keep your distance."}[o["sign"]]} for o in skel["opinions"]]
    out = {"origin": origin, "want": f"What you want most is {skel['want']}.", "fear": f"What you fear is {skel['fear']}.", "secret": stext, "opinions": ops,
           "someone_from_your_past": {"name": "none", "who": "none"}}
    if skel["history_tie"] is not None:
        out["you_remember"] = f"You remember when {lore['history'][skel['history_tie']][0].lower() + lore['history'][skel['history_tie']][1:]}"
    return out


KIN_WORDS = r"(son|daughter|wife|husband|brother|sister|mother|father)"


def validate_npc(out: dict, skel: dict, world: dict, roster: set[str]) -> list[str]:
    errs = []
    wc = lambda s: len(str(s).split())
    n = world["npcs"][skel["id"]]
    nm = lambda o: world["npcs"][o]["name"].split()[0]
    for f, lo, hi in (("origin", 6, 60), ("want", 5, 40), ("fear", 4, 35), ("secret", 6, 70)):
        if not (lo <= wc(out.get(f, "")) <= hi):
            errs.append(f"bad_{f}_length")
    sec = skel["secret"]
    stext = out.get("secret", "")
    if sec.get("about") and not re.search(r"\b" + re.escape(nm(sec["about"])) + r"\b", stext):
        errs.append("secret_names_nobody")
    kinds_words = {"debt": r"\b(owe|owed|borrow|lent|debt|pay back)\b", "plan_to_leave": r"\b(leave|leaving|go|gone|away|road)\b", "hoard": r"\b(hid|hidden|hide|buried|keep|kept|under|behind)\b",
                   "old_love": r"\b(love|loved|close|courted|kiss|heart|promised)\b", "hidden_letter": r"\b(letter|wrote|written|note)\b"}
    if sec["kind"] in kinds_words and not re.search(kinds_words[sec["kind"]], stext, re.I):
        errs.append("secret_wrong_kind")
    if sec.get("detail"):   # the rules chose the deed or the worry: the text must carry it
        dw = {w for w in re.findall(r"[a-z']+", sec["detail"].lower()) if len(w) > 3 and w not in ("your", "with", "from", "that", "them", "have", "been", "someone", "will")}
        if len(dw & set(re.findall(r"[a-z']+", stext.lower()))) < 2:
            errs.append("secret_wrong_kind")
    ops = out.get("opinions", [])
    if {o.get("of") for o in ops} != {o["of"] for o in skel["opinions"]}:
        errs.append("opinions_mismatch")
    stop = {"your", "you", "have", "that", "this", "with", "from", "about", "because", "would", "which", "been", "were", "than", "them", "they", "what", "when", "will", "into", "some"}
    sec_words = {w for w in re.findall(r"[a-z']+", stext.lower()) if len(w) > 3 and w not in stop and not any(w == x["name"].split()[0].lower() or w == x["name"].split()[-1].lower() for x in world["npcs"].values())}
    for f in ("origin", "want", "fear"):
        fw = set(re.findall(r"[a-z']+", str(out.get(f, "")).lower()))
        if (len(sec_words & fw) >= 3 or (sec.get("about") and sec["kind"] in ("old_love", "debt", "hidden_letter") and re.search(r"\b" + re.escape(nm(sec["about"])) + r"\b", str(out.get(f, ""))))
                or (sec["kind"] in LEAK_WORDS and re.search(LEAK_WORDS[sec["kind"]], str(out.get(f, "")), re.I)) or re.search(r"\b(found out|secret|hide|hiding)\b", str(out.get(f, "")), re.I)):
            errs.append(f"secret_leak:{f}")
            break
    if any(re.search(r"\b(I|I'm|I've|my|me)\b", str(out.get(f, ""))) for f in ("origin", "want", "fear", "secret")):
        errs.append("first_person")
    for o in ops:
        if not (3 <= wc(o.get("text", "")) <= 40):
            errs.append("bad_opinion_length")
    past = out.get("someone_from_your_past", {}) or {}
    pname = (past.get("name") or "none").strip()
    if pname.lower() != "none" and (pname in roster or pname.split()[0] in roster):
        errs.append("past_person_is_a_neighbour")
    allowed = set(roster) | ({pname, pname.split()[0]} if pname.lower() != "none" else set())
    blob = " ".join([out.get("origin", ""), out.get("want", ""), out.get("fear", ""), stext, out.get("you_remember", "")] + [o.get("text", "") for o in ops])
    if re.search(r"\d", blob):
        errs.append("digits")
    unknown = unknown_names(blob, allowed)
    if unknown:
        errs.append("unknown_name:" + unknown[0])
    kin_ids = {kk for kk, _ in W.kin_of(world, skel["id"])}
    for m in re.finditer(r"\b(?:my|your) " + KIN_WORDS + r",? ([A-Z][a-z]+)", blob):
        who = m.group(2)
        oid = next((o for o in world["npcs"] if world["npcs"][o]["name"].split()[0] == who), None)
        if oid and oid not in kin_ids:
            errs.append(f"kin_contradiction:{who}")
    if skel["history_tie"] is not None and not (5 <= wc(out.get("you_remember", "")) <= 45):
        errs.append("bad_remember_length")
    if re.search(r"\b" + re.escape(n["name"].split()[0]) + r"\b (is|was|has|lives|works)\b", blob):
        errs.append("third_person")
    return errs


STOP = {"I", "You", "The", "A", "It", "No", "Yes", "Aye", "Well", "Day", "Not", "My", "We", "They", "He", "She", "If", "But", "And", "That", "This", "There",
        "What", "Why", "How", "Go", "Come", "Just", "So", "Oh", "Hm", "Hmm", "Ah", "God", "Lord", "Father", "Mother", "River", "Market", "Town", "Nothing",
        "Much", "Keep", "Best", "Good", "Fine", "Ask", "Maybe", "Perhaps", "War", "King", "Queen", "Crown", "Winter", "Summer", "Spring", "Autumn", "Steward",
        "Levy", "Church", "Saints", "Square", "Nobody", "Everyone", "Once", "When", "Before", "After", "Years", "Then", "Now", "Your", "Our", "Their", "His", "Her",
        "Old", "New", "North", "South", "East", "West", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Twenty", "Thirty", "Fifty", "Hundred"}


def unknown_names(text: str, roster: set[str]) -> list[str]:
    toks = text.replace("—", " ").split()
    out = []
    for i, w in enumerate(toks):
        if i == 0 or toks[i - 1][-1:] in ".!?\"'":
            continue
        c = w.strip(".,!?;:'\"()")
        if c[:1].isupper() and c not in roster and c not in STOP and "'" not in c and c not in out:
            out.append(c)
    return out


# ------------------------------------------------------------------ applying and gating

def apply_bio(skel: dict, out: dict) -> dict:
    past = out.get("someone_from_your_past") or {}
    pname = (past.get("name") or "none").strip()
    return {"origin": out["origin"].strip(), "years": skel["years"], "origin_kind": skel["origin"], "origin_place": skel["origin_place"], "want": out["want"].strip(), "fear": out["fear"].strip(),
            "secret": {"text": out["secret"].strip(), "kind": skel["secret"]["kind"], "about": skel["secret"].get("about"), "gate": skel["secret"]["gate"], "told": None},
            "opinions": {o["of"]: o["text"].strip() for o in out.get("opinions", [])},
            "remember": (out.get("you_remember") or "").strip() or None,
            "absent": ({"name": pname, "who": past.get("who", "")} if pname.lower() != "none" else None)}


def secret_open(n: dict, favors: int) -> bool:
    """The rules' gate: trust is relationship points plus two per favour done. Serious secrets need more."""
    b = n.get("bio")
    if not b or b["secret"]["told"] is not None:
        return False
    return n["rel_player"] + 2 * favors >= b["secret"]["gate"]


def confide_said(reply: str, secret: str) -> bool:
    """Did the reply actually tell the secret? At least three content words of it must appear."""
    stop = {"the", "a", "an", "and", "you", "your", "to", "of", "in", "it", "is", "that", "this", "have", "has", "for", "with", "on", "at", "but", "not", "no", "are", "was",
            "were", "be", "as", "by", "my", "me", "i", "we", "they", "he", "she", "them", "his", "her", "from", "or", "so", "one", "all", "than", "then", "there"}
    sw = {w for w in re.findall(r"[a-z']+", secret.lower()) if w not in stop and len(w) > 2}
    rw = set(re.findall(r"[a-z']+", reply.lower()))
    return len(sw & rw) >= 3
