"""Turn updates: every three game hours each person of the player's settlement acts in character.

  phase A  operator `turn`   one call per person, on that person's own view (turn_view): thought, deed, words, and
                             at most one hard effect the deed asks for (give_coins, ask_coins, tell_fact, go_to)
  phase B  operator `react`  one call per person who was the target of a deed: accept or not, words, feeling
  phase C  the rules         adjudicate the hard effects (coins, knowledge, place) and write the soft state (mood,
                             intent, regard) as given; log lines, facts for notable deeds, what the player reads

The calls of a phase do not depend on each other (a thread pool with a real client, serial with the mock). State is
changed only in phase C, on the main thread, in sorted id order. Spec: docs/turn_update_spec.md.
"""
from __future__ import annotations

import concurrent.futures
import json
import sys

import world as W
from llm import SYSTEM_REACT, SYSTEM_TURN, react_schema, turn_schema

TURN_HOURS = W.TURN_HOURS
WORKERS = 8
BIOS_PER_TURN = 2
LOG_KEEP = 8
MAX_COINS = 10
SHOWN_PER_TURN = 3
NUM_WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]


def coins_in_words(a: int) -> str:
    """Sums in the log are written in words, never digits (the reply validator rejects figures it was not given)."""
    return f"{NUM_WORDS[max(0, min(MAX_COINS, a))]} coin" + ("" if a == 1 else "s")


def regard_word(v: int) -> str:
    return "feud" if v <= -4 else "dislike" if v <= -2 else "cool" if v < 0 else "neutral" if v == 0 else "friendly" if v < 3 else "close"


def next_boundary(hour: int) -> int:
    """The next hour that is a multiple of three (3..24)."""
    return (hour // TURN_HOURS + 1) * TURN_HOURS


def in_scope(world: dict, nid: str, day: int) -> bool:
    n = world["npcs"][nid]
    return n["alive"] and not n["away"] and n["ill_until"] < day


def player_there(g, loc: str) -> bool:
    return not g.asleep and g.player["location"] == loc


def total_coins(g) -> int:
    return sum(n["money"] for n in g.world["npcs"].values()) + g.player["money"]


def _clamp(v, lo: int, hi: int) -> int:
    return max(lo, min(hi, v)) if isinstance(v, int) and not isinstance(v, bool) else 0


def _line(s) -> str:
    return " ".join(str(s or "").split())


# ------------------------------------------------------------------ views

def turn_view(g, nid: str) -> dict:
    """What one person is given for their turn: only who they are, where they are, who is there with them, what THEY
    know, what they meant to do and did, and where they could go. A pure read of the game."""
    w = g.world
    n = w["npcs"][nid]
    day, hour = g.day, g.hour
    loc = W.scheduled_location(w, nid, day, hour) or n["home"]
    you = {"id": nid, "name": n["name"], "occupation": n["occupation"], "workplace": g.loc_name(n["workplace"]) if n["workplace"] else None,
           "coins": n["money"], "mood": n["mood"]}
    bio = n.get("bio")
    if bio:
        you.update({"what_you_want": bio["want"], "what_you_fear": bio["fear"], "your_secret": bio["secret"]["text"]})
    others = []
    for o in W.present_at(w, loc, day, hour):
        if o == nid:
            continue
        x = w["npcs"][o]
        d = {"id": o, "name": x["name"], "occupation": x["occupation"], "your_regard": regard_word(n["relationships"].get(o, 0))}
        if n.get("notes", {}).get(o):
            d["your_note"] = n["notes"][o]
        others.append(d)
    view = {"you": you, "day": day, "hour": f"{hour:02d}:00", "place": {"id": loc, "name": g.loc_name(loc)}, "others_here": others}
    if player_there(g, loc):
        rel_label = sys.modules[type(g).__module__].rel_label
        view["traveler_here"] = {"relationship": rel_label(n["rel_player"]), "what_you_remember_of_them": n["player_memory"][-3:] or ["you have never met"]}
    known = [g.facts[f] for f in n["knows"] if f in g.facts and g.facts[f]["type"] != "secret"]   # a confidence is worded for the player
    newest = sorted(enumerate(known), key=lambda x: (-x[1]["day"], -x[0]))[:6]
    view["what_you_know"] = [{"id": f["id"], "day": f["day"], "fact": f["text"]} for _, f in newest]
    view["your_intent"] = n.get("intent", "")
    view["your_log"] = list(n.get("log", [])[-4:])
    view["places_you_could_go"] = [{"id": lid, "name": g.loc_name(lid)} for lid in g.spec["locations"]
                                   if lid != loc and w["locations"][lid]["open_state"] == "open"]
    return view


def react_view(g, nid: str, deeds: list[tuple[str, dict]]) -> dict:
    """The person's own view plus the deeds aimed at them in this turn: who, the deed, the words, the sum asked for."""
    view = turn_view(g, nid)
    aimed = []
    for actor, out in deeds:
        d = {"from": actor, "name": g.npc_name(actor), "deed": _line(out.get("deed")), "says": _line(out.get("say"))}
        if out.get("effect") == "ask_coins":
            d["asks_you_for_coins"] = _clamp(out.get("amount"), 0, MAX_COINS)
        aimed.append(d)
    view["aimed_at_you"] = aimed
    return view


# ------------------------------------------------------------------ phases A and B: the calls

def turn_fallback(view: dict) -> dict:
    """Carry on with nothing changed."""
    return {"thought": "", "deed": f"{view['you']['name']} got on with the day.", "say": "", "target": "none", "effect": "none", "amount": 0,
            "fact": "none", "place": "none", "mood": view["you"]["mood"], "intent": view.get("your_intent", ""), "regard": []}


def _ask_turn(g, system: str, view: dict):
    return g.call("turn", system, json.dumps(view), turn_schema(view), lambda o: W.check_turn(view, o), lambda: turn_fallback(view),
                  max_tokens=350, retries=1)


def _ask_react(g, system: str, view: dict):
    return g.call("react", system, json.dumps(view), react_schema(view), lambda o: W.check_react(view, o),
                  lambda: {"mood": view["you"]["mood"], "reactions": []}, max_tokens=300, retries=1)


def _run(g, jobs: list) -> list:
    """The calls of one phase: serial with the mock client (deterministic), through a thread pool with a real one."""
    if getattr(g.client, "mock", False) or len(jobs) < 2:
        return [j() for j in jobs]
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        return list(ex.map(lambda j: j(), jobs))


def _bios(g, ids: list[str]) -> None:
    """In-character play is better with a bio: at most two missing ones per turn, people at the player's place first."""
    if not g.flags.get("flesh"):
        return
    here = set(g.present())
    missing = [nid for nid in ids if not g.world["npcs"][nid].get("bio")]
    for nid in sorted(missing, key=lambda i: (i not in here, -abs(g.world["npcs"][i]["rel_player"]), i))[:BIOS_PER_TURN]:
        g.ensure_bio(nid)


# ------------------------------------------------------------------ phase C: the rules

def _log(n: dict, line: str) -> None:
    log = n.setdefault("log", [])
    if not log or log[-1] != line:      # the same quiet line is not written twice in a row
        log.append(line)
    del log[:-LOG_KEEP]


def _regard(n: dict, other: str, change: int) -> None:
    if change:
        n["relationships"][other] = max(-5, min(5, n["relationships"].get(other, 0) + change))


def turn_update(g) -> None:
    w = g.world
    day, hour = g.day, g.hour
    g.turn_no += 1
    for nid, mvs in list(w.get("moves", {}).items()):       # go_to intervals older than two days are of no use to anyone
        keep = [m for m in mvs if m["day"] >= day - 2]
        if keep:
            w["moves"][nid] = keep
        else:
            del w["moves"][nid]
    ids = sorted(nid for nid in w["npcs"] if in_scope(w, nid, day))
    _bios(g, ids)

    # phase A: every person, on their own view
    views = {nid: turn_view(g, nid) for nid in ids}
    system = g.system(SYSTEM_TURN)
    acts = dict(zip(ids, _run(g, [lambda v=views[nid]: _ask_turn(g, system, v) for nid in ids])))

    # phase B: every person a deed was aimed at
    aimed: dict[str, list[str]] = {}
    for nid in ids:
        out, ok = acts[nid]
        if ok and out.get("target") in w["npcs"] and out["target"] != nid:
            aimed.setdefault(out["target"], []).append(nid)
    rviews = {t: react_view(g, t, [(a, acts[a][0]) for a in aimed[t]]) for t in sorted(aimed)}
    system = g.system(SYSTEM_REACT)
    reactions: dict[tuple[str, str], dict] = {}      # (target, actor) -> {accept, say, feeling}
    react_mood: dict[str, str] = {}
    for t, (out, ok) in zip(rviews, _run(g, [lambda v=v: _ask_react(g, system, v) for v in rviews.values()])):
        if not ok:
            continue
        react_mood[t] = out.get("mood")
        for r in out.get("reactions", []):
            reactions.setdefault((t, r["to"]), {"accept": r["accept"] is True, "say": _line(r.get("say")), "feeling": _clamp(r.get("feeling"), -2, 2)})

    # phase C: the rules, in sorted id order
    before = total_coins(g)
    entries, seen, moved = [], [], False
    for nid in ids:
        out, ok = acts[nid]
        view = views[nid]
        n = w["npcs"][nid]
        loc = view["place"]["id"]
        place = view["place"]["name"]
        target, effect = out.get("target", "none"), out.get("effect", "none")
        to_player = target == "traveler"
        tn = w["npcs"].get(target) if target != nid else None
        tname = "the traveler" if to_player else tn["name"] if tn else None
        deed, say = _line(out.get("deed")), _line(out.get("say"))
        r = reactions.get((target, nid)) if tn else None
        entry = {"turn": g.turn_no, "day": day, "hour": hour, "npc": nid, "name": n["name"], "place": loc, "place_name": place,
                 "thought": _line(out.get("thought")), "deed": deed, "say": say, "target": target if (tn or to_player) else "none",
                 "target_name": tname, "effect": effect, "applied": False, "reaction": dict(r) if r else None, "accepted": ok}
        entries.append(entry)
        if not ok:      # the fallback: this person carries on, nothing about them changes
            continue
        # soft state, as written
        if out.get("mood") in W.MOODS:
            n["mood"] = out["mood"]
        n["intent"] = _line(out.get("intent"))
        present = {o["id"] for o in view["others_here"]}
        for x in (out.get("regard") or [])[:2]:
            if isinstance(x, dict) and x.get("of") in present:
                _regard(n, x["of"], _clamp(x.get("change"), -2, 2))
        # hard effects: the deed asks, the rules decide
        amount = _clamp(out.get("amount"), 0, MAX_COINS)
        applied = notable = False
        mine = theirs = None            # the log lines of the actor and of the target
        note_mine = note_theirs = None  # what each keeps in mind about the other after a notable deed
        told = None
        if effect == "give_coins":
            a = min(amount, n["money"]) if tn else 0
            if a >= 1:
                n["money"] -= a
                tn["money"] += a
                applied = notable = True
                mine, theirs = f"You gave {coins_in_words(a)} to {tname} at {place}.", f"{n['name']} gave you {coins_in_words(a)} at {place}."
                note_mine, note_theirs = f"you gave them {coins_in_words(a)}", f"they gave you {coins_in_words(a)}"
            else:
                mine = f"You meant to give {tname or 'someone'} coins at {place}, but nothing changed hands."
        elif effect == "ask_coins":
            if not tn:
                mine = f"You thought of asking {tname or 'someone'} for coins at {place} and let it be."
            elif r and r["accept"]:
                a = min(amount, tn["money"])
                if a >= 1:
                    tn["money"] -= a
                    n["money"] += a
                    applied = notable = True
                    mine = f"You asked {tname} to give you {coins_in_words(amount)} at {place}, and they gave you {coins_in_words(a)}."
                    theirs = f"{n['name']} asked you to give them {coins_in_words(amount)} at {place}, and you gave {coins_in_words(a)}."
                    note_mine, note_theirs = f"they gave you {coins_in_words(a)} when you asked", f"they asked you for coins and you gave {coins_in_words(a)}"
                else:
                    mine = f"You asked {tname} to give you {coins_in_words(amount)} at {place}, but they had none to give."
                    theirs = f"{n['name']} asked you to give them {coins_in_words(amount)} at {place}, but you had none to give."
            else:       # refused, or no reaction at all
                notable = True
                mine = f"You asked {tname} to give you {coins_in_words(amount)} at {place}, and they refused."
                theirs = f"{n['name']} asked you to give them {coins_in_words(amount)} at {place}, and you refused."
                note_mine, note_theirs = "they refused you coins when you asked", "they asked you for coins and you refused"
        elif effect == "tell_fact":
            fid = out.get("fact")
            if (tn or to_player) and fid in n["knows"] and fid in g.facts:
                applied = True
                if to_player:
                    told = fid
                else:
                    g.learn(target, fid)
                mine, theirs = f"You told {tname} a piece of news at {place}.", f"{n['name']} told you a piece of news at {place}."
            else:
                mine = f"You meant to tell {tname or 'someone'} something at {place}, but it came to nothing."
        elif effect == "go_to":
            dest = out.get("place")
            if dest in w["locations"] and dest != loc and w["locations"][dest]["open_state"] == "open":
                w.setdefault("moves", {}).setdefault(nid, []).append({"day": day, "from": hour, "to": next_boundary(hour), "loc": dest})
                applied = moved = True
                mine = f"You left {place} and went to {g.loc_name(dest)}."
            else:
                mine = f"You meant to leave {place}, but stayed."
        if tn or to_player:
            went = "" if not r else ", and they went along with it" if r["accept"] else ", and they did not go along with it"
            went_you = "" if not r else ", and you went along with it" if r["accept"] else ", and you did not go along with it"
            verb = "spoke to" if say else "turned to"
            if effect in ("none", "go_to"):
                first = f"You {verb} {tname} at {place}{went}."
                mine = first if mine is None else first + " " + mine
                theirs = f"{n['name']} {verb} you at {place}{went_you}."
        if r and tn:
            _regard(tn, nid, r["feeling"])
            if abs(r["feeling"]) == 2:
                notable = True
                note_mine = note_mine or ("they took something you did very well" if r["feeling"] > 0 else "they took something you did very badly")
                note_theirs = note_theirs or ("you warmed to them over something they did" if r["feeling"] > 0 else "you took offence at something they did")
        _log(n, mine or f"You got on with your day at {place}.")
        if tn and theirs:
            _log(tn, theirs)
        if tn and note_mine:
            n.setdefault("notes", {})[target] = note_mine
            tn.setdefault("notes", {})[nid] = note_theirs
        entry["applied"] = applied
        witness = player_there(g, loc)
        if notable and tn:      # a fact: the two people and everyone at that place at that hour know it; then the rumor rules
            fid = f"doing_{g.key}_{day}_{hour:02d}_{nid}"
            g.add_fact(fid, deed, deed, loc, list(dict.fromkeys([nid, target] + sorted(present))), "doing")
            g.facts[fid]["hour"] = hour
            if witness:
                g.learn("player", fid)
            else:
                g.rumor_queue.append((fid, ""))
            entry["fact"] = fid
        if witness and (tn or to_player or effect != "none"):
            seen.append((entry, notable, told))

    for t, mood in react_mood.items():
        if mood in W.MOODS:
            w["npcs"][t]["mood"] = mood
    after = total_coins(g)
    assert before == after, f"turn update {g.turn_no} changed the total of coins: {before} -> {after}"
    if moved:
        g.sync_locations()
    g.last_turn = {"n": g.turn_no, "day": day, "hour": hour, "people": len(ids), "reacted": len(rviews), "coins_before": before, "coins_after": after}
    g.transcript.append({"day": day, "hour": hour, "kind": "turn", "turn": g.turn_no, "place": g.key, "deeds": entries})

    # what the player reads: deeds aimed at the traveler always, of the others at this place at most three (notable ones first)
    rest = [x for x in seen if x[0]["target"] != "traveler"]
    keep = {id(x[0]) for x in sorted(rest, key=lambda x: not x[1])[:SHOWN_PER_TURN]}
    for entry, notable, told in seen:
        mine = entry["target"] == "traveler"
        if not mine and id(entry) not in keep:
            continue
        text = entry["deed"] + (f' "{entry["say"]}"' if entry["say"] else "")
        if entry["reaction"] and entry["reaction"]["say"]:
            text += f' {entry["target_name"]}: "{entry["reaction"]["say"]}"'
        extra = {}
        if told:
            g.learn("player", told)
            text += f" [You learn] {g.facts[told]['text']}"
            extra["fact"] = told
        g.out("npc_act", text, npc=entry["npc"], to_player=mine, turn=g.turn_no, **extra)
