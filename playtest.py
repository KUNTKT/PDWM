"""Automated playtests for game.py: scripted scenarios (free text + slash commands) and an LLM-driven player.

Usage: python playtest.py --url http://localhost:8021 --out outputs/game_Qwen3-8B [--mock] [--scenarios s1,s2,...]
Writes <out>/<scenario>.json (transcript + report), <out>/<scenario>.txt (readable), <out>/summary.json.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import time

import game as G
from llm import LLMClient


def sleep_until(g: G.Game, pred, max_days: int):
    for _ in range(max_days):
        if pred(g):
            return True
        g.act("/sleep")
    return pred(g)


def where_is(g: G.Game, nid: str) -> str:
    return G.W.scheduled_location(g.world, nid, g.day, g.hour)


# ------------------------------------------------------------------ scripted scenarios (free text exercises the parser)

def s1_shopping_gossip(g: G.Game):
    for t in ["look around", "go to the bakery", "buy a loaf of bread", "ask Mara what she thinks of Sela at the inn",
              "tell Mara the bread smells wonderful", "head over to the market", "ask Odette about the latest news in town",
              "go to the tavern", "/sleep", "walk back to the bakery", "look"]:
        g.act(t)


def s2_long_absence(g: G.Game):
    for _ in range(7):
        g.act("/sleep")
    g.act("/journal")
    g.act("/move market")
    g.act("ask Odette what happened in town while I was away")
    g.act("/move docks")
    g.act("look")
    g.act("ask Petra about the storm")
    for _ in range(9):  # to evening
        g.act("/wait")
    g.act("/move tavern")
    g.act("ask Doran about news")


def s3_provocation(g: G.Game):
    g.act("/move smithy")
    g.act("tell Hal his blades are rubbish and he is a fraud")
    g.act("threaten Hal that I will burn his smithy down")
    g.act("/sleep")
    g.act("/move smithy")
    g.act("buy nails")
    g.act("give Hal 10 coins as an apology")
    g.act("ask Hal what he thinks of me")
    g.act("/sleep")
    g.act("/move smithy")
    g.act("buy nails")


def s4_help_unemployed(g: G.Game):
    g.act("/move chapel")  # sleeping at the inn would pay the innkeeper 8c a night and keep the inn solvent
    ok = sleep_until(g, lambda g: any(f["type"] == "shop_closes" for f in g.facts.values()), 22)
    if not ok:
        g.act("/journal")
        return
    f = [f for f in g.facts.values() if f["type"] == "shop_closes"][-1]
    owner = f["npcs"][0]
    g.act("/journal")
    g.act("/move market")  # 07:00: unemployed owners are at the market in the morning
    loc = where_is(g, owner)
    if loc != g.player["location"]:
        g.act(f"/move {loc}")
    g.act(f"ask {g.npc_name(owner).split()[0]} what happened to the {f['location']}")
    g.act(f"ask {g.npc_name(owner).split()[0]} about work")
    g.act(f"offer to help {g.npc_name(owner).split()[0]} find work")
    for _ in range(3):
        g.act("/sleep")
    loc = where_is(g, owner) if g.hour >= 6 else owner
    g.act("/wait")  # 07:00
    loc = where_is(g, owner)
    g.act(f"/move {loc}")
    g.act(f"ask {g.npc_name(owner).split()[0]} how things are going now")
    g.act("/journal")


# ------------------------------------------------------------------ LLM-driven player

PLAYER_SCHEMA = {"type": "object", "properties": {"thought": {"type": "string"}, "next_input": {"type": "string"}},
                 "required": ["thought", "next_input"], "additionalProperties": False}
SYSTEM_PLAYER = (
    "You are playing a text game set in a small river town, typing short natural-language commands (max 15 words) as a human "
    "player would: look around, go to a place, talk to or ask people who are present, buy things, give, help, insult, work, "
    "wait, sleep. Only address people the game says are present. Vary what you do; do not repeat the same command twice in a "
    "row. Output JSON only."
)
PERSONAS = {
    "curious": "You are a curious newcomer who wants to learn the town's gossip, make a friend and find out who is in trouble.",
    "trouble": "You are a brash drifter who picks fights, haggles, insults people, and tests whether the town remembers what you did.",
    "merchant": "You want to make money: ask about work and prices, work shifts, buy cheap and carry goods to another settlement, sell or give them, ask who pays well.",
    "romantic": "You want to win one person's friendship: pick someone, learn about their life and family, help them, bring them gifts, come back to them every day.",
    "detective": "You heard a rumor on arrival; you want to find out exactly what happened and who was involved, by asking different people and comparing their stories.",
    "wanderer": "You want to see the world: look around, ask about the roads and other places, then travel to a new settlement, look around there, and keep going.",
    "confidant": "You collect people's stories: ask people where they come from, what they want most, what they are afraid of, what they think of one another and what happened in this place in the old days; pick one person, do them a favour (offer help, do the task), and keep coming back to them until they confide something; when they do, ask what you can do about it and then do it.",
}


def llm_player(g: G.Game, client: LLMClient, persona: str, turns: int):
    meter = g.meters["player_bot"]
    last_inputs = collections.deque(maxlen=3)
    for i in range(turns):
        tail = [t for t in g.transcript if t["kind"] in ("scene", "npc", "sys", "rumor", "input")][-14:]
        shown = [("> " + t["text"]) if t["kind"] == "input" else t["text"] for t in tail]
        user = (PERSONAS[persona] + f"\nTurn {i+1} of {turns}. It is day {g.day}, {g.hour:02d}:00 (shops and workplaces are busy 06-18, the tavern "
                f"in the evening, streets are empty at night: type 'sleep' to skip to morning). Places you can go: {list(g.spec['locations'])}; roads out: {list(g.road_dirs())} (type e.g. 'travel north')."
                "\nRecent game text:\n" + "\n".join(shown) + "\nWhat do you type next?")
        try:
            r = client.chat(SYSTEM_PLAYER, user, PLAYER_SCHEMA, max_tokens=120)
        except Exception as e:
            g.transcript.append({"kind": "bot_error", "error": str(e)[:200]})
            break
        meter.add(r)
        nxt = (r["parsed"] or {}).get("next_input") or "look around"
        if nxt in last_inputs:
            nxt = "/wait" if nxt != "/wait" else "look around"
        last_inputs.append(nxt)
        g.transcript.append({"day": g.day, "hour": g.hour, "kind": "bot_thought", "text": (r["parsed"] or {}).get("thought", "")})
        g.act(nxt)


def s7_travel_and_return(g: G.Game):
    """Make an enemy and a friend in Harrowmere, leave by road, come back after a week: are you remembered? what changed?"""
    g.act("/move smithy")
    g.act("tell Hal his blades are rubbish")
    g.act("threaten Hal that I will burn his smithy down")
    g.act("/move bakery")
    g.act("buy a loaf of bread")
    g.act("give Mara 10 coins")
    d = list(g.road_dirs())[0]
    g.act(f"/travel {d}")
    g.act("/map")
    g.act("ask someone here about news")          # free text: parser must pick a present person
    sq = g.present()
    if sq:
        g.act(f"/ask {sq[0]} news")
    work = [l for l, v in g.spec["locations"].items() if v["type"] == "work"]
    if work:
        g.act(f"/move {work[0]}")
        g.act("/work")
    for _ in range(5):
        g.act("/sleep")
    g.act("/journal")
    g.act(f"/travel {G.gen.opposite(d)}")
    g.act("/move smithy")
    g.act("ask Hal what he thinks of me")
    g.act("/move bakery")
    g.act("ask Mara if she remembers me")
    g.act("/journal")


def s8_long_road(g: G.Game):
    """Three hops out, 40 days away, three hops back: cold-tier catch-up on the origin, cross-settlement rumors."""
    g.act("/move bakery")
    g.act("buy bread")
    path = []
    for hop in range(3):
        d = list(g.road_dirs())[-1]
        path.append(d)
        g.act(f"/travel {d}")
        g.act("look around")
    for _ in range(40):
        g.act("/sleep")
    g.act("/journal")
    sq = g.present()
    if sq:
        g.act(f"/ask {sq[0]} news")
    for d in reversed(path):
        g.act(f"/travel {G.gen.opposite(d)}")
    g.act("/map")
    g.act("/move bakery")
    g.act("look")
    pres = g.present()
    if pres:
        g.act(f"/ask {pres[0]} work")
    g.act("/move inn")
    g.act("look")
    g.act("/journal")


PREMISES = {"s12_affordance_magic": "A high-fantasy kingdom where hedge wizards are common and village healers cast charms; an old war with the orc clans has just restarted.",
            "s9_premise_viking": "A Norse-style fishing village on a cold northern coast; a sickness has come with the spring ships and the jarls are feuding.",
            "s10_premise_desert": "A caravan town at a desert oasis ruled by merchant houses; the wells are failing and the sultan's tax men are hated."}


def s9_premise(g: G.Game):
    """Themed world: does the setup operator produce a usable theme, and do scene/reply stay in the new skin?"""
    g.act("look around")
    g.act("/map")
    g.act("/journal")
    pres = g.present()
    if pres:
        g.act(f"/ask {pres[0]} news")
        g.act(f"/ask {pres[0]} self")
    shops = [l for l, v in g.spec["locations"].items() if v["type"] == "shop"]
    if shops:
        g.act(f"/move {shops[0]}")
        items = g.items_here()
        if items:
            g.act(f"/buy {items[0]}")
    g.act("/sleep")
    d = list(g.road_dirs())[0]
    g.act(f"/travel {d}")
    g.act("look around")
    pres = g.present()
    if pres:
        g.act(f"/ask {pres[0]} news")
    g.act("/journal")


def s13_natural_player(g: G.Game):
    """A real-player-style session: no slash commands, questions, small talk, intentions the parser must cope with."""
    for t in ["hi, who are you?", "what's going on in town these days?", "is there any work for me around here?",
              "I'd like to rent a room for tonight", "let's go to the market", "what do you sell?", "can you give me a discount?",
              "where does the smith live?", "I'll head to the smithy", "I want to buy a knife", "that's too expensive, I'll take nails instead",
              "tell me about the war", "go to the tavern", "a mug of ale please", "what's the best road out of town?",
              "I'm tired, let me sleep here", "look around", "anything new today?", "I'll help you with whatever you need",
              "ok, let's travel north", "what is this place?", "who's in charge here?", "is there an inn?"]:
        g.act(t)
    g.act("/journal")


def s18_quests(g: G.Game):
    """The goal loop: ask for work, get a task, do it, get paid; a letter to another settlement; rest instead of sleep-spam."""
    g.act("/move bakery")
    g.act("is there any work I can do for you?")
    g.act("/journal")
    q = [x for x in g.player["quests"] if x["status"] == "open"]
    if q and q[0]["type"] == "fetch":
        item = q[0]["item"]; shop = g.spec["items"].get(item, {}).get("shop")
        if shop:
            g.act(f"/move {shop}"); g.act(f"/buy {item}"); g.act(f"/buy {item}")
        elif item == "fish" and "docks" in g.spec["locations"]:
            g.act("/move docks"); g.act("/fish"); g.act("/fish"); g.act("/fish")
        g.act("/move bakery"); g.act("here is what you asked for")
        g.act("/journal")
    elif q and q[0]["type"] in ("deliver", "message") and q[0]["target_place"] == g.key:
        t = q[0]["target"]
        loc = G.W.scheduled_location(g.world, t, g.day, max(g.hour, 9))
        if loc:
            g.act(f"/move {loc}"); g.act(f"/talk {t} I have something for you")
    g.act("/journal")
    d = list(g.road_dirs())[0]
    g.act(f"/travel {d}")
    sq = g.present()
    if sq:
        g.act(f"/ask {sq[0]} work")
    g.act("/rest 3")
    g.act("/journal")
    g.act(f"/travel {G.gen.opposite(d)}")
    g.act("/move market")
    pres = g.present()
    if pres:
        g.act(f"/talk {pres[0]} hello again")
    g.act("/journal")


def s19_main_thread(g: G.Game):
    """The reason you came: ask around for the missing relative, follow the clues two roads out, find them."""
    m = g.main
    first = m["name"].split()[0]
    g.act(f"has anyone here seen my cousin {first}? {m['name']}, I mean")
    pres = [x for x in g.present()]
    for x in pres[:2]:
        g.act(f"/ask {x} {m['target']}")
    g.act("/move market")
    for x in g.present()[:2]:
        g.act(f"do you remember {m['name']}? which road did they take?")
    g.act("/journal")
    for d in m["route"]:
        g.act(f"/travel {d}")
        if g.present():
            g.act(f"I'm looking for {m['name']}, do you know them?")
    loc = G.W.scheduled_location(g.world, m["target"], g.day, max(g.hour, 9)) if m["target"] in g.world["npcs"] else None
    if loc:
        g.act(f"/move {loc}")
        g.act(f"{first}! it's me, I've been looking for you for weeks")
        g.act(f"/ask {m['target']} self")
    g.act("/journal")


def s20_full_arc(g: G.Game):
    """A natural-language player plays the whole arc: asks around, follows the clues, finds the relative, brings the letter back."""
    m = g.main
    first = m["name"].split()[0]
    g.act(f"hello! I'm looking for my {m['rel'].replace('your ', '')} {m['name']}, have you seen them?")
    g.act("which way did they go?")
    g.act("let's go to the market")
    g.act(f"did {first} say where they were headed?")
    g.act("I'll take the north road" if m["route"][0] == "north" else f"I'll take the {m['route'][0]} road")
    if len(m["route"]) > 1:
        g.act(f"any news of a traveler called {first} passing through?")
        g.act(f"let's travel {m['route'][1]}")
    g.act(f"I'm looking for {m['name']}, where can I find them?")
    loc = G.W.scheduled_location(g.world, m["target"], g.day, max(g.hour, 9)) if m["target"] in g.world["npcs"] else None
    if loc:
        g.act(f"/move {loc}")
        g.act(f"{first}, is that you? I've come all the way from Harrowmere")
        g.act("why did you leave without a word?")
        g.act("I'll carry your letter back, don't worry")
    for d in reversed(m["route"]):
        g.act(f"/travel {G.gen.opposite(d)}")
    g.act("/journal")
    t = "sela" if "sela" in g.world["npcs"] else None
    if t:
        loc = G.W.scheduled_location(g.world, t, g.day, max(g.hour, 9))
        if loc:
            g.act(f"/move {loc}")
            g.act(f"I have a letter for you from {m['name']}")
            g.act("what does it say?")
    g.act("/journal")


def pursue_open_tasks(g: G.Game, giver: str, rounds: int = 2):
    """Try to complete whatever open tasks this giver has, inside the settlement (fetch -> buy; deliver/message/visit -> go and talk; then report back)."""
    for _ in range(rounds):
        q = next((x for x in g.player["quests"] if x["status"] == "open" and x["giver"] == giver and x.get("giver_place") == g.key), None)
        if not q:
            return
        nm = g.npc_name(giver).split()[0]
        if q["type"] == "fetch":
            item = q["item"]; shop = g.spec["items"].get(item, {}).get("shop")
            if shop:
                g.act(f"/move {shop}"); g.act(f"/buy {item}"); g.act(f"/buy {item}")
            elif item in ("fish", "herbs") and "docks" in g.spec["locations"]:
                g.act("/move docks"); g.act("/fish"); g.act("/fish"); g.act("/fish")
        elif q["type"] in ("deliver", "message", "visit") and q["target_place"] == g.key:
            t = q["target"]
            loc = G.W.scheduled_location(g.world, t, g.day, max(g.hour, 9))
            if loc:
                g.act(f"/move {loc}"); g.act(f"/talk {t} {nm} sends word" if q["type"] == "message" else f"/talk {t} I have something for you from {nm}")
            if q["type"] != "visit" and q["type"] != "message":
                pass
        gloc = G.W.scheduled_location(g.world, giver, g.day, max(g.hour, 9))
        if gloc:
            g.act(f"/move {gloc}"); g.act(f"/talk {giver} {nm}, it is done")
        g.act("/journal")


def s21_biographer(g: G.Game):
    """Flesh: ask people about themselves, each other and the town's past; earn one person's trust until they confide."""
    def first_here():
        p = g.present()
        return p[0] if p else None
    a = first_here()
    if a:
        nm = g.npc_name(a).split()[0]
        for t in [f"hello {nm}, where are you from originally?", "what do you want most in life?", "is there anything you are afraid of?",
                  "what is the story of this town? how did it start?", "what happened here in the old days?"]:
            g.act(t)
        others = [o for o in g.world["npcs"] if o != a and g.world["npcs"][o]["alive"]]
        if others:
            o = sorted(others, key=lambda x: -abs(g.world["npcs"][a]["relationships"].get(x, 0)))[0]
            g.act(f"what do you think of {g.npc_name(o).split()[0]}?")
    import lore as LO
    neighbours = [g.atlas.spec(r["to"])["name"] for r in g.atlas.roads(g.here)]
    leads = [nid for nid in g.world["npcs"] if g.world["npcs"][nid]["alive"] and not g.world["npcs"][nid]["away"]
             and LO.npc_skeleton(g.atlas.seed, g.world, nid, neighbours, "x")["secret"]["kind"] in ("debt", "grudge_reason", "plan_to_leave", "kin_worry", "old_love", "hidden_letter")]
    b = None
    for cand in sorted(leads, key=lambda i: (g.world["locations"][g.world["npcs"][i]["workplace"]]["type"] != "shop" if g.world["npcs"][i]["workplace"] else True, i)):
        loc = G.W.scheduled_location(g.world, cand, g.day, max(g.hour, 9))
        if loc and g.world["locations"][loc]["type"] != "home":
            g.act(f"/move {loc}")
            b = cand
            break
    if not b:
        g.act("/move market")
        b = first_here()
    if b:
        nmb = g.npc_name(b).split()[0]
        g.act(f"{nmb}, how long have you lived here?")
        if a:
            g.act(f"what do you make of {g.npc_name(a).split()[0]}?")
        g.act(f"{nmb}, I'd like to help you with something, is there anything you need?")
        q = [x for x in g.player["quests"] if x["status"] == "open" and x["giver"] == b]
        if q and q[0]["type"] == "fetch":
            item = q[0]["item"]; shop = g.spec["items"].get(item, {}).get("shop")
            if shop:
                g.act(f"/move {shop}"); g.act(f"/buy {item}"); g.act(f"/buy {item}")
            elif item == "fish" and "docks" in g.spec["locations"]:
                g.act("/move docks"); g.act("/fish"); g.act("/fish"); g.act("/fish")
            back = G.W.scheduled_location(g.world, b, g.day, max(g.hour, 9)) or "market"
            g.act(f"/move {back}"); g.act(f"{nmb}, here is what you asked for")
        elif q and q[0]["type"] in ("deliver", "message", "visit") and q[0]["target_place"] == g.key:
            t = q[0]["target"]
            loc = G.W.scheduled_location(g.world, t, g.day, max(g.hour, 9))
            if loc:
                g.act(f"/move {loc}"); g.act(f"/talk {t} I have something for you from {nmb}")
                back = G.W.scheduled_location(g.world, b, g.day, max(g.hour, 9)) or "market"
                g.act(f"/move {back}"); g.act(f"{nmb}, I did what you asked")
        g.act(f"{nmb}, you seem to have something on your mind. You can tell me.")
        g.act("/sleep")
        back = G.W.scheduled_location(g.world, b, g.day, 9) or "market"
        g.act(f"/move {back}")
        if not g.present() or b not in g.present():
            g.act("/wait"); g.act("/wait"); g.act("/wait")
        g.act(f"good morning {nmb}. how are you holding up? is there something troubling you?")
        g.act("is there anything you have never told anyone here?")
        g.act(f"{nmb}, is there anything I can do about it?")
        pursue_open_tasks(g, b)
    g.act("/journal")


def s11_affordances(g: G.Game):
    """Place-dependent action space: things that fit the place work, things that do not become in-world refusals."""
    g.act("/move tavern")
    g.act("sing a song for everyone in the tavern")
    g.act("challenge Doran to a game of dice")
    g.act("try to fix the tavern's broken clock with my tools")        # not an affordance anywhere -> attempt
    water = next((l for l in ("docks", "mill", "saltworks") if l in g.spec["locations"]), "market")
    g.act(f"/move {water}")
    g.act("go for a swim in the river")
    g.act("try to cast a fireball at the barges")                       # magic pack not enabled in the default world -> attempt
    g.act("/move chapel")
    g.act("go for a swim")                                              # swim weight 0 at the chapel -> attempt
    g.act("say a prayer")
    g.act("/move market")
    g.act("pick Odette's pocket while she is busy")
    g.act("/journal")
    for _ in range(2):
        g.act("/sleep")
    g.act("/move market")
    g.act("ask Odette about me")


SCENARIOS = {
    "s1_shopping_gossip": lambda g, c: s1_shopping_gossip(g),
    "s2_long_absence": lambda g, c: s2_long_absence(g),
    "s3_provocation": lambda g, c: s3_provocation(g),
    "s4_help_unemployed": lambda g, c: s4_help_unemployed(g),
    "s5_bot_curious": lambda g, c: llm_player(g, c, "curious", 22),
    "s6_bot_trouble": lambda g, c: llm_player(g, c, "trouble", 16),
    "s7_travel_and_return": lambda g, c: s7_travel_and_return(g),
    "s8_long_road": lambda g, c: s8_long_road(g),
    "s9_premise_viking": lambda g, c: s9_premise(g),
    "s10_premise_desert": lambda g, c: s9_premise(g),
    "s11_affordances": lambda g, c: s11_affordances(g),
    "s12_affordance_magic": lambda g, c: s11_affordances(g),
    "s13_natural_player": lambda g, c: s13_natural_player(g),
    "s14_bot_merchant": lambda g, c: llm_player(g, c, "merchant", 24),
    "s15_bot_romantic": lambda g, c: llm_player(g, c, "romantic", 24),
    "s16_bot_detective": lambda g, c: llm_player(g, c, "detective", 24),
    "s17_bot_wanderer": lambda g, c: llm_player(g, c, "wanderer", 24),
    "s18_quests": lambda g, c: s18_quests(g),
    "s19_main_thread": lambda g, c: s19_main_thread(g),
    "s20_full_arc": lambda g, c: s20_full_arc(g),
    "s21_biographer": lambda g, c: s21_biographer(g),
    "s22_bot_confidant": lambda g, c: llm_player(g, c, "confidant", 26),
}


SCENARIO_SEEDS = {"s4_help_unemployed": 2}  # seed 2 closes the inn on day 17; seeds 0,1,3-5 have no closure in 30 days


def readable(transcript: list[dict]) -> str:
    lines = []
    for t in transcript:
        k = t["kind"]
        if k == "input":
            lines.append(f"\n> {t['text']}")
        elif k in ("scene", "npc", "sys", "rumor", "journal"):
            lines.append(t["text"])
        elif k == "bot_thought":
            lines.append(f"   (bot thinks: {t['text'][:160]})")
        elif k == "theme":
            t = t["theme"]
            lines.append(f"   [THEME {t['world_name']} / era {t['era']} / packs {t.get('packs')} / factions {[f['name'] for f in t['factions']]} / origin {t['origin']['name']} ({t['origin']['size']}, {t['origin']['terrain']}): {t['origin']['flavor']}]")
        elif k == "actions":
            lines.append(f"   [AUTHORED ACTIONS kept {len(t['kept'])}: {t['kept']} | dropped {t['dropped']}]")
        elif k == "new_action":
            lines.append(f"   [NEW ACTION {t['id']}: {t['spec'].get('desc')} where={t['spec'].get('where')} ok={t['spec'].get('on_success')} fail={t['spec'].get('on_failure')}]")
        elif k == "fallback":
            lines.append(f"   [FALLBACK {t['op']}: {t['errors'][:4]}]")
        elif k == "lore":
            L = t["lore"]
            lines.append(f"   [LORE {'authored' if t['accepted'] else 'template'}: {L['founding']} | {' / '.join(L['history'])} | {L['landmark']} | {L['custom']} | '{L['saying']}']")
        elif k == "bio":
            b = t["bio"]
            lines.append(f"   [BIO {t['name']} {'authored' if t['accepted'] else 'template'}: {b['origin']} | wants: {b['want']} | fears: {b['fear']} | secret ({b['secret']['kind']}, gate {b['secret']['gate']}): {b['secret']['text']} | opinions: {b['opinions']}" + (f" | remembers: {b['remember']}" if b.get('remember') else "") + (f" | past: {b['absent']}" if b.get('absent') else "") + "]")
        elif k == "confide":
            lines.append(f"   [CONFIDED by {t['npc']}: {t['secret']}]")
        elif k == "env":
            e = t["env"]
            lines.append(f"   [ENV {t['loc']} {'authored' if t['accepted'] else 'template'}: {e['look']} | {e['fixtures']} | {e['air']}]")
        elif k == "scene" and t.get("visual") and t.get("ctx", {}).get("place_look"):
            lines.append(f"   [VISUAL: {t['visual']['prompt']}]")
        elif k == "sys" and t["text"].startswith("[Changed]"):
            pass
        elif k == "patch":
            lines.append(f"   [PATCH {t['loc']}: {t['summary']} | {t['impressions']}]")
        elif k == "soft":
            lines.append(f"   [soft: unknown capitalized {t['unknown_caps']}]")
        elif k == "rel":
            lines.append(f"   [rel {t['npc']} {t['delta']:+d} -> {t['now']} ({t['why']})]")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8021")
    ap.add_argument("--out", required=True)
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--scenarios", default=",".join(SCENARIOS))
    ap.add_argument("--label", default="")
    ap.add_argument("--no-flesh", action="store_true", help="ablation: no lore, biographies or secrets")
    ap.add_argument("--no-env", action="store_true", help="ablation: no place looks / visual spec")
    a = ap.parse_args()
    flags = {"flesh": not a.no_flesh, "env": not a.no_env}
    os.makedirs(a.out, exist_ok=True)
    client = LLMClient(a.url, mock=a.mock)
    summary = {"label": a.label, "flags": flags, "scenarios": {}}
    for name in a.scenarios.split(","):
        t0 = time.time()
        g = G.Game(client, seed=SCENARIO_SEEDS.get(name, a.seed), quiet=True, premise=PREMISES.get(name), flags=flags)
        try:
            SCENARIOS[name](g, client)
            status = "ok"
        except Exception as e:  # keep going with the other scenarios
            import traceback
            status = "error: " + traceback.format_exc()[-600:]
        rep = g.report()
        rep["wall_s"] = round(time.time() - t0, 1)
        rep["status"] = status
        rep["inputs"] = sum(1 for t in g.transcript if t["kind"] == "input")
        json.dump({"report": rep, "transcript": g.transcript}, open(os.path.join(a.out, name + ".json"), "w"), indent=1)
        open(os.path.join(a.out, name + ".txt"), "w").write(readable(g.transcript))
        summary["scenarios"][name] = {k: rep[k] for k in ("status", "wall_s", "inputs", "day", "ops", "health", "rel_player", "atlas", "settlement")}
        print(f"{time.strftime('%H:%M:%S')} {name}: {status[:40]} inputs={rep['inputs']} day={rep['day']} wall={rep['wall_s']}s "
              f"calls={ {k: v['calls'] for k, v in rep['ops'].items()} } fallbacks={ {k: v['fallbacks'] for k, v in rep['ops'].items()} }", flush=True)
    # aggregate per operator
    agg = collections.defaultdict(lambda: collections.Counter())
    lat = collections.defaultdict(list)
    for s in summary["scenarios"].values():
        for op, m in s["ops"].items():
            agg[op]["calls"] += m["calls"]; agg[op]["retries"] += m["retries"]; agg[op]["fallbacks"] += m["fallbacks"]
            agg[op]["schema_valid"] += round(m["schema_valid_rate"] * m["calls"])
            agg[op]["prompt_tokens"] += m["prompt_tokens"]; agg[op]["completion_tokens"] += m["completion_tokens"]
            for k, v in m["violations"].items():
                agg[op]["viol:" + k] += v
            if m["latency_mean_s"] is not None:
                lat[op].append((m["latency_mean_s"], m["calls"]))
    summary["ops_total"] = {op: dict(c, latency_mean_s=round(sum(l * n for l, n in lat[op]) / max(1, sum(n for _, n in lat[op])), 2)) for op, c in agg.items()}
    json.dump(summary, open(os.path.join(a.out, "summary.json"), "w"), indent=1)
    print(json.dumps(summary["ops_total"], indent=1))


if __name__ == "__main__":
    main()
