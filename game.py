"""PDWM playable loop: a first-person text game on an infinite, sparsely simulated world.

Front stage (while the player is inside a node = one location of one settlement):
  scene      render what the player perceives from the node's structured state (+ what changed since the last visit)
  parse      turn free text into a typed action (verb/target/item/destination/direction/topic/speech) -- rules resolve it
  reply      an NPC answers; it may only cite facts it actually knows; tone -> relationship delta (rule-capped)
  patch      when the player leaves after talking, the session is compressed into impressions NPCs keep of the player
Back stage: at midnight the hot settlement settles (world.settle_day under the macro layer's pressure) and the
instantiate operator narrates the events; warm settlements settle numerically with template facts; cold ones are
compressed, and on return atlas.catch_up samples the whole absence in closed form. Rumors cross settlements with
the player. Everything the LLM returns is validated; on failure we retry once and then fall back to a template.
The LLM never changes a number.
"""
from __future__ import annotations

import argparse
import collections
import copy
import json
import math
import re
import statistics
import sys
import threading
import time

import affordances as AF
import env as EV
import gen
import lore as LO
import quests as Q
import setup as S
import turns as T
import world as W
from atlas import Atlas
from llm import LLMClient, instantiate_schema, instantiate_user, system_instantiate

# ------------------------------------------------------------------ static game data

VERBS = ["look", "move", "travel", "map", "talk", "ask", "buy", "sell", "give", "help", "insult", "threaten", "work", "wait", "sleep", "rest", "journal", "unknown"]
TONES = ["warm", "neutral", "cold", "hostile"]
TONE_DELTA = {"warm": 1, "neutral": 0, "cold": 0, "hostile": -1}
VERB_DELTA = {"give": 2, "help": 2, "insult": -2, "threaten": -3, "buy": 0, "talk": 0, "ask": 0}
MINUTES = {"look": 0, "move": 0, "travel": 0, "map": 0, "talk": 15, "ask": 15, "buy": 10, "sell": 10, "give": 10, "help": 20, "insult": 5, "threaten": 5,
           "work": 240, "wait": 0, "sleep": 0, "rest": 0, "journal": 0, "unknown": 0}
REL_LABELS = [(-6, "hates you"), (-3, "dislikes you"), (-1, "is wary of you"), (1, "is neutral to you"), (4, "likes you"), (99, "is fond of you")]
MAX_RUMORS_PER_DAY = 2
RUMOR_SPREAD_P = 0.3
RUMOR_MAX_AGE = 5
FOOD_PER_DAY = 2
STOP_WORDS = ("I", "You", "The", "A", "It", "No", "Yes", "Aye", "Well", "Traveler", "Day", "Not", "My", "We", "They", "He", "She", "If", "But", "And",
              "That", "This", "There", "What", "Why", "How", "Go", "Come", "Just", "So", "Oh", "Hm", "Hmm", "Ah", "God", "Lord", "Father", "River",
              "Market", "Town", "Nothing", "Much", "Keep", "Best", "Good", "Fine", "Ask", "Maybe", "Perhaps", "War", "King", "Queen", "Crown")


def npc_rel_label(v: int) -> str:
    return ("you are feuding with them" if v <= -5 else "you dislike them" if v <= -3 else "you are cool toward them" if v < 0
            else "you barely know them" if v == 0 else "you are on friendly terms" if v < 3 else "you are close")


def rel_label(v: int) -> str:
    for th, lab in REL_LABELS:
        if v < th:
            return lab
    return REL_LABELS[-1][1]


def words(s) -> int:
    return len(str(s).split())


MALE_KIN = {"brother", "son", "father", "husband", "uncle", "nephew", "grandfather", "grandson"}
FEMALE_KIN = {"sister", "daughter", "mother", "wife", "aunt", "niece", "grandmother", "granddaughter"}


def kin_term_errors(text: str, pairs: list[tuple[str, str, str]]) -> list[str]:
    """pairs = (first name, what that person is to the other, the other's first name). A relative called by a term of the
    other gender ('Jory Lind, her sister' when Jory is the brother) is a contradiction the rules can see. When both relatives
    are named in the same stretch the term may belong to either, so it is not flagged ('Petra and Jory, her brother')."""
    errs = []
    for first, rel, other in pairs:
        wrong = FEMALE_KIN if rel in MALE_KIN else MALE_KIN if rel in FEMALE_KIN else None
        if not wrong:
            continue
        alt = "|".join(sorted(wrong))
        for m in re.finditer(r"\b" + re.escape(first) + r"\b[^.!?]{0,40}\b(" + alt + r")\b|\b(" + alt + r")\b[^.!?]{0,40}\b" + re.escape(first) + r"\b", text, re.I):
            if other and re.search(r"\b" + re.escape(other) + r"\b", m.group(0)):
                continue
            errs.append(f"kin_term_wrong:{first}")
            break
    return errs


class Meter:
    def __init__(self):
        self.calls = 0; self.lat = []; self.prompt_tok = 0; self.compl_tok = 0; self.schema_valid = 0
        self.violations = collections.Counter(); self.retries = 0; self.fallbacks = 0

    def add(self, r):
        self.calls += 1; self.lat.append(r["latency"])
        u = r.get("usage") or {}
        self.prompt_tok += u.get("prompt_tokens", 0); self.compl_tok += u.get("completion_tokens", 0)
        self.schema_valid += 1 if r["schema_valid"] else 0

    def summary(self):
        return {"calls": self.calls, "schema_valid_rate": round(self.schema_valid / max(1, self.calls), 4),
                "latency_mean_s": round(statistics.mean(self.lat), 2) if self.lat else None,
                "latency_p95_s": round(sorted(self.lat)[int(0.95 * (len(self.lat) - 1))], 2) if self.lat else None,
                "prompt_tokens": self.prompt_tok, "completion_tokens": self.compl_tok,
                "retries": self.retries, "fallbacks": self.fallbacks, "violations": dict(self.violations)}


# ------------------------------------------------------------------ schemas + prompts of the front-stage operators

def scene_schema(present_ids: list[str]) -> dict:
    props = {"description": {"type": "string"}}
    req = ["description"]
    if present_ids:
        props["hooks"] = {"type": "array", "items": {"type": "string", "enum": present_ids}}
        req.append("hooks")
    return {"type": "object", "properties": props, "required": req, "additionalProperties": False}


SYSTEM_SCENE = (
    "You narrate what a traveler perceives on entering a place in a small settlement, in second person, present tense. "
    "Everything that is true is given to you as structured facts; you only turn them into 40-110 words of concrete sensory "
    "description. Mention by name only people listed as present, and show their listed mood. If 'changes since your last "
    "visit' are given, make them noticeable. Do not invent events, rumors, quarrels, history, family ties or prices: if it is "
    "not in the facts, it did not happen. Never say that something is absent, unchanged or 'as usual'; never mention the "
    "weather or a festival unless given. place_look, fixtures, air, condition, light, weather and season are the fixed and current look "
    "of the place: draw on them (name a fixture as given, show the light and weather in one touch) and invent no other furnishings; on a return "
    "visit (no place_look given) do not re-describe the building, mention at most one fixture, and spend the words on who is here and what changed. "
    "Output JSON only.\n\nWorld: "
)


def scene_user(ctx: dict) -> str:
    return "Facts:\n" + json.dumps(ctx) + "\nReturn description, and hooks = ids of up to 3 present people worth approaching."


def parse_schema(present_ids: list[str], items: list[str], topics: list[str], places: list[str], dirs: list[str], extra_verbs: list[str]) -> dict:
    return {"type": "object", "properties": {
        "verb": {"type": "string", "enum": VERBS + extra_verbs + ["attempt"]},
        "target_npc": {"type": "string", "enum": present_ids + ["none"]},
        "destination": {"type": "string", "enum": places + ["none"]},
        "direction": {"type": "string", "enum": dirs + ["none"]},
        "item": {"type": "string", "enum": items + ["coins", "none"]},
        "amount": {"type": "integer", "minimum": 0, "maximum": 200},
        "topic": {"type": "string", "enum": topics + ["none"]},
        "speech": {"type": "string"}},
        "required": ["verb", "target_npc", "destination", "direction", "item", "amount", "topic", "speech"], "additionalProperties": False}


SYSTEM_PARSE = (
    "You convert a player's free-text command in a text game into one typed action. Verbs: look (observe), move (go to a "
    "place inside this settlement; set destination), travel (ONLY when the player states they are leaving by road now, e.g. "
    "'let's go north', 'take the east road'; set direction), map (questions about roads out of the settlement, distances or "
    "OTHER settlements; questions about people or places INSIDE this settlement, like where someone lives or works, are ask "
    "with that person's id or the place as topic), talk (say something to a present person; put the words in speech), ask (ask a present person about a topic; "
    "topic must be one of the given topics; questions like 'is there any work?', 'do you need help?' are ask with topic work; "
    "questions about rumors, gossip, disputes, quarrels or what happened are ask with topic news; a person is the topic only "
    "when the player names that person; "
    "'what do you sell?' is ask with topic wares; questions about a person are ask with that person's id as topic), buy (an "
    "item sold here), sell (an item the player carries, to the shopkeeper here), give (an item or coins with amount to a "
    "present person), help (offer help to a present person), insult, threaten, "
    "work (labor here for wages: only when the player wants to do a shift themselves), wait (an hour), sleep (until morning), rest (stay several days; amount = days), journal (recall what you know and your tasks). Besides these, a "
    "list of actions possible at THIS place in THIS world is given ('Actions possible here'); use their ids as the verb when "
    "the player tries one of them (set target_npc if it involves a present person); when the player's words match one of "
    "those actions, prefer it over move or look. If the player tries anything else (something not in the basic verbs and not "
    "in the list), use verb 'attempt'. Use 'none' for fields that do not apply. Resolve names AND roles (the bartender, the "
    "smith, the farmer, the priest, the merchant) to the ids of present people using their occupations; if the player speaks "
    "to someone without naming them and people are present, pick the most fitting present person. If the player names someone not "
    "present, use verb unknown. Output JSON only."
)


def parse_user(text: str, present: list[dict], items: list[str], topics: list[str], loc: str, places: list[str], roads: list[str], actions: list[str], hour: int) -> str:
    return (f"Location: {loc}, {hour:02d}:00. Present people: {json.dumps(present)}. Items sold here: {items}. Places here: {places}. "
            f"Roads out: {roads}. Topics: {topics}.\nActions possible here: {actions}.\nPlayer typed: {json.dumps(text)}")


def reply_schema(fact_ids: list[str], confide: bool = False) -> dict:
    props = {"reply": {"type": "string"}, "tone": {"type": "string", "enum": TONES}}
    req = ["reply", "tone"]
    if confide:
        props["confided"] = {"type": "boolean"}
        req.append("confided")
    if fact_ids:
        props["mentions_facts"] = {"type": "array", "items": {"type": "string", "enum": fact_ids}}
        req.append("mentions_facts")
    return {"type": "object", "properties": props, "required": req, "additionalProperties": False}


SYSTEM_REPLY = (
    "You voice one local person answering a traveler, in first person, 1-3 sentences (max 70 words), plain spoken. Stay in "
    "character: your mood, your job situation and how you feel about the traveler are given and must show. You know ONLY the "
    "facts listed under 'what you know' and the given details about people mentioned; if asked about something not there, say "
    "you do not know or deflect. Never invent names, shops, prices, events, family ties or history. Do not repeat a line from "
    "the conversation so far. 'tone' is how you treat the traveler. 'mentions_facts' lists ids of the known facts you actually "
    "used. Background items marked (background) are things you know but only bring up if the traveler asks about that person or "
    "about trouble. You know everyone in your settlement (people_in_town: name, trade, where they work and live) and every place "
    "(places_in_town) and the neighbouring settlements by road (nearby_settlements): answer questions about them from those lists, never say you do "
    "not know a neighbour's name; places inside the settlement are not 'settlements'. small_things_about_you are "
    "true details of your life you may bring into small talk when they fit (at most one, and never twice in a conversation). The 'you' fields "
    "(job, family, home, mood) are true: never deny or contradict your listed family ties; answer questions about yourself from them. "
    "If already_greeted is true you have met the traveler in this conversation: do not greet or introduce yourself again, just answer. "
    "When asked for news or what happened, cite a specific item from what_you_know with who and where (or say plainly that nothing has happened); "
    "Never promise discounts, deals, jobs or favours of your own invention: the only thing you may ask the traveler to do is the task in "
    "you_ask_the_traveler_to, and the only prices are those in your_wares. "
    "Every answer carries at least one concrete particular from what you were given (a named person, a place, a thing, a sum, an event); never pad with "
    "feelings about the rhythm of the town or the weather. "
    "Mention what is on your mind at most once per conversation and never let it replace an answer to what was asked. Do not ask "
    "the traveler where they are from, and do not end every reply with a question. "
    "Do not invent place names, regions, factions, legends or titles. If 'on_your_mind' is given and the traveler makes small talk or asks for news, mention it concretely. If "
    "'you_ask_the_traveler_to' is given, ask them to do exactly that task for that pay (its 'because' is your real reason: say it). If 'the_traveler_just_did_for_you' is "
    "given, thank them and pay. your_story (where you come from, what you want, what you fear) is true: draw on it when asked about "
    "yourself, your past, your plans or your worries, and let it colour how you answer other things, one detail at a time, in your own words. "
    "your_opinion under a mentioned person is what you really think of them: when asked about that person, give it, not a bland description. "
    "you_remember is something you saw with your own eyes; use it when the talk turns to the past of this place. town is what everyone here knows "
    "of this place's past: use it when asked about the place, its history or its customs. If 'you_could_confide' is given you have come to trust "
    "the traveler: when the talk is personal, or they ask about you, your troubles or the person it concerns, tell them the secret in your own "
    "words, plainly, and set confided to true; if you do not tell it this time, set confided to false and do not hint at it. Output JSON only.\n\nWorld: "
)


def patch_schema(npc_ids: list[str]) -> dict:
    return {"type": "object", "properties": {
        "summary": {"type": "string"},
        "impressions": {"type": "array", "items": {"type": "object", "properties": {
            "npc": {"type": "string", "enum": npc_ids}, "impression": {"type": "string"}},
            "required": ["npc", "impression"], "additionalProperties": False}}},
        "required": ["summary", "impressions"], "additionalProperties": False}


SYSTEM_PATCH = (
    "You compress a short visit in a text game into memory. Given the dialogue a traveler had at one place, write a one-"
    "sentence summary and, for each listed local person who spoke, one impression (max 20 words) they will keep of the traveler, "
    "written from that person's point of view. Only use what was said. Output JSON only."
)


def template_text(world: dict, ev: dict) -> tuple[str, str]:
    """Rule-written narration + rumor for events that are not worth an LLM call (warm settlements, minor catch-up)."""
    nm = lambda i: world["npcs"][i]["name"]
    L = lambda l: W.loc_name(world, l)
    t, d, loc, ns = ev["type"], ev["day"], ev["location"], ev["npcs"]
    if t == "shop_closes":
        return f"{L(loc)} closed its doors on day {d}; {nm(ns[0])} is out of work.", f"{L(loc)} has shut and {nm(ns[0])} is looking for work."
    if t == "shop_reopens":
        return f"{L(loc)} reopened on day {d} under {nm(ns[0])}.", f"{nm(ns[0])} has taken over {L(loc)}."
    if t == "finds_work":
        return f"{nm(ns[0])} started work at {L(loc)} on day {d}.", f"{nm(ns[0])} found work at {L(loc)}."
    if t == "public_quarrel":
        return f"{nm(ns[0])} and {nm(ns[1])} quarreled loudly at {L(loc)} on day {d}.", f"{nm(ns[0])} and {nm(ns[1])} had a shouting match at {L(loc)}."
    if t == "windfall":
        return f"{nm(ns[0])} came into some money on day {d}.", f"{nm(ns[0])} has come into money, people say."
    if t == "falls_ill":
        return f"{nm(ns[0])} fell ill on day {d} and is keeping to bed.", f"{nm(ns[0])} is sick in bed."
    if t == "recovers":
        return f"{nm(ns[0])} is back on their feet as of day {d}.", f"{nm(ns[0])} is up and about again."
    if t == "dies":
        return f"{nm(ns[0])} died on day {d}.", f"{nm(ns[0])} is dead; the household is in mourning."
    if t == "conscripted":
        return f"{nm(ns[0])} was taken for the war on day {d} and has left.", f"{nm(ns[0])} was marched off with the levy."
    if t == "refugee_arrives":
        return f"{nm(ns[0])}, a refugee from the fighting, arrived on day {d} and is looking for work.", f"A refugee called {nm(ns[0])} has turned up looking for work."
    if t == "prices_rise":
        return f"Prices rose sharply at {L(loc)} around day {d}.", "Everything at the market costs more these days."
    if t == "storm":
        return f"A storm on day {d} closed {L(loc)} for the day.", f"A storm shut {L(loc)} for a day."
    if t == "festival":
        return f"Market festival was held at {L(loc)} on day {d}.", f"There was music and dancing at {L(loc)}."
    if t == "leaves":
        to = ev.get("effects", {}).get("left_for", "the road")
        return f"{nm(ns[0])} left {world['spec']['name']} for good on day {d}, bound for {to}.", f"{nm(ns[0])} has gone for good, to {to}, they say."
    return f"On day {d} there was a {t.replace('_', ' ')} at {L(loc)}.", f"People say something happened at {L(loc)} the other day."


# ------------------------------------------------------------------ the game

class Game:
    def __init__(self, client: LLMClient, seed: int = 0, player_name: str = "the traveler", quiet: bool = False, premise: str | None = None, flags: dict | None = None,
                 turns: bool = False):
        self.client = client
        self.turns = turns          # turn updates (turns.py): every person acts in character every three game hours
        self.turn_no = 0
        self.asleep = False         # the player sleeps or rests: only the 06:00 turn update runs, the player neither sees nor is spoken to
        self._meter_lock = threading.Lock()   # the calls of one turn phase run in a thread pool; the meters are shared
        self.flags = {"flesh": True, "env": True, **(flags or {})}   # ablation switches: flesh = lore + biographies + secrets; env = place looks + visual spec
        self.meters = collections.defaultdict(Meter)
        self.transcript: list[dict] = []
        self.quiet = quiet
        self.theme = self.opening_setup(premise, seed)
        if self.theme["origin"]:
            macro0 = __import__("macro").Macro(seed, era=S.era_pressure_patch(self.theme["era"]))
            origin = S.origin_spec_from_theme(seed, self.theme, macro0.region((0, 0)))
            self.atlas = Atlas(seed, origin_spec=origin, era=S.era_pressure_patch(self.theme["era"]))
        else:
            self.atlas = Atlas(seed)
        self.here = (0, 0)
        self.atlas.ensure(self.here)
        self.atlas.set_hot(self.here)
        self.init_worlds = {}
        self.player = {"id": "player", "name": player_name, "money": 60, "location": "inn", "inventory": collections.Counter(),
                       "known_facts": [], "room_day": -1, "worked_today": False, "deeds": [], "quests": []}
        self.facts: dict[str, dict] = {}
        self.snapshots: dict[str, dict] = {}
        self.rumor_queue: list[tuple[str, str]] = []   # (fact id, prefix)
        self.rumors_today = 0
        self.minutes = 0
        self.session = None
        self.scene_cache = {}
        self.last_scene: dict = {}
        self.visited: dict[str, int] = {}   # settlement key -> first day seen
        self.news_seen_month = 0
        # the town has a past: five quiet days settle before the player arrives (template facts, no LLM), so people have things to talk about
        self.world["time"] = {"day": 1, "hour": 0}
        for _ in range(12):
            for _h in range(24):
                W.tick_hour(self.world)
            evs = W.settle_day(self.world, self.atlas.pressure(self.here, self.day), newcomer=self.atlas.newcomer(self.here))
            for ev in evs:
                ev["silent"] = True
            self.instantiate_events(evs)
            self.diffuse_rumors()
        self.atlas.day = self.day
        self.world["time"]["hour"] = 8
        self.sync_locations()
        # start somewhere open with people in it: the inn if it is open, else the busiest open shop or the square
        def lively(l):
            L = self.world["locations"][l]
            return L["open_state"] == "open" and len(self.present(l)) > 0
        start = self.player["location"]
        if start not in self.spec["locations"] or not lively(start):
            cands = [l for l in self.spec["locations"] if lively(l) and self.world["locations"][l]["type"] in ("shop", "public")]
            start = sorted(cands, key=lambda l: (self.world["locations"][l]["type"] != "shop", -len(self.present(l))))[0] if cands else self.spec["square"]
            self.player["location"] = start
        self.day0 = self.day
        self.init_worlds[self.key] = copy.deepcopy(self.world)
        self.visited[self.key] = self.day
        self.ensure_lore()
        self.main = Q.setup_main(self)
        why = f" You came looking for {self.main['name']}, {self.main['rel']}, whose last letter was sent from here." if self.main else ""
        self.out("sys", f"It is day {self.day} of the year in {self.spec['name']}; you arrived last night.{why} Ask people for work, news or wares; /map shows the roads; /journal your tasks.")
        self.enter(self.player["location"], first=True)

    def opening_setup(self, premise: str | None, seed: int) -> dict:
        """The setup operator: premise -> theme (labels only). Always resets the name pools first (one game per process)."""
        S.apply_theme(S.default_theme())
        if not premise or not premise.strip():
            return S.default_theme()
        out, ok = self.call("setup", S.SYSTEM_SETUP, S.setup_user(premise.strip()), S.theme_schema(), S.validate_theme,
                            S.default_theme, max_tokens=1800, retries=1, extra={"repetition_penalty": 1.05})
        if ok:
            S.apply_theme(out)
            self.transcript.append({"day": 0, "hour": 0, "kind": "theme", "theme": out, "premise": premise})
            self.theme = out
            self.author_actions()
        else:
            self.transcript.append({"day": 0, "hour": 0, "kind": "sys", "text": "The setup could not be used; starting in the default world.", "place": "0,0"})
        return out if ok else S.default_theme()

    # ---------------------------------------------------------- helpers
    @property
    def world(self) -> dict:
        return self.atlas.world(self.here)

    @property
    def spec(self) -> dict:
        return self.world["spec"]

    @property
    def key(self) -> str:
        return self.atlas.key(self.here)

    @property
    def day(self):
        return self.world["time"]["day"]

    @property
    def hour(self):
        return self.world["time"]["hour"]

    def sync_locations(self):
        for nid in self.world["npcs"]:
            self.world["npcs"][nid]["location"] = W.scheduled_location(self.world, nid, self.day, self.hour)

    def out(self, kind: str, text: str, **extra):
        rec = {"day": self.day, "hour": self.hour, "kind": kind, "text": text, "place": self.key, **extra}
        self.transcript.append(rec)
        if not self.quiet:
            print(text)

    def present(self, loc=None) -> list[str]:
        return W.present_at(self.world, loc or self.player["location"], self.day, self.hour)

    def npc_name(self, nid):
        return self.world["npcs"][nid]["name"]

    def loc_name(self, lid):
        return W.loc_name(self.world, lid)

    def price(self, item) -> int:
        base = self.spec["items"][item]["price"]
        return max(1, int(round(base * gen.local_price_factor(self.atlas.seed, self.spec, item) * self.world["pressure"]["price"])))

    def sell_price(self, item) -> int:
        base = gen.BASE_PRICE.get(item, self.spec["items"].get(item, {}).get("price", 0))
        if item.startswith("letter"):
            return 0
        return max(0, int(round(base * gen.local_price_factor(self.atlas.seed, self.spec, item) * self.world["pressure"]["price"] * 0.85)))

    def buyer_here(self):
        """Who buys goods at this location: the stall merchant takes anything, a shop owner takes their own line of goods."""
        loc = self.player["location"]
        L = self.world["locations"][loc]
        owner = L.get("owner")
        if not owner or owner not in self.present() or not 6 <= self.hour < 18 or L["open_state"] != "open":
            return None, []
        if loc == self.spec["square"]:
            return owner, [it for it, n in self.player["inventory"].items() if n > 0 and self.sell_price(it) > 0]
        return owner, [it for it, n in self.player["inventory"].items() if n > 0 and self.spec["items"].get(it, {}).get("shop") == loc and self.sell_price(it) > 0]

    def items_here(self, loc=None) -> list[str]:
        loc = loc or self.player["location"]
        return [k for k, v in self.spec["items"].items() if v["shop"] == loc]

    def system(self, base: str) -> str:
        laws = (" " + self.theme["laws_flavor"]) if self.theme.get("laws_flavor") else ""
        return base + f"{self.theme['world_name']}. " + self.spec["flavor"] + laws + " Region: " + self.atlas.macro.describe(self.spec["region"], self.atlas.day)

    def call(self, op: str, system: str, user: str, schema: dict, validate, fallback, max_tokens=400, retries=1, extra=None):
        """Guided LLM call + validation + retry + fallback. Returns (out, accepted: bool)."""
        with self._meter_lock:
            meter = self.meters[op]
        errs = []
        last_text = ""
        last_tok = None
        for attempt in range(retries + 1):
            hint = {"repeated_line": " (you already said that: answer THIS question with different words and add one new concrete detail from what you know, the people in town or your own situation)",
                    "bad_reply_length": " (5 to 70 words)", "task_not_asked": " (you must actually ask the traveler to do the task in you_ask_the_traveler_to, naming what you need)",
                    "origin_tic": " (do not ask or remark where the traveler is from)", "echo": " (you repeated the traveler's own words: answer them instead)",
                    "made_up_number": " (only use prices, days and sums given to you; otherwise say it in words without a figure)",
                    "third_person": " (speak as yourself in the first person, never describe yourself by name)",
                    "ctx_leak": " (you repeated your private notes word for word: say it in your own words, shorter, and add one concrete detail that is not in the notes)", "fact_recital": " (say what you know in your own words, as part of an answer)",
                    "confide_not_said": " (you set confided to true but the reply does not actually tell the secret: either tell it in plain words or set confided to false)",
                    "task_item_wrong": " (thank them for what they actually brought, named in the_traveler_just_did_for_you, not something else)",
                    "invented_task": " (you have no task to give: do not offer work, errands, pay or favours; say you have nothing to ask of them)",
                    "kin_term_wrong": " (use the family relation exactly as given in the notes: a brother is not a sister, a daughter is not a son)",
                    "repeated_sentence": " (one of your sentences is one you already said word for word: drop it and say something new instead)",
                    "secret_names_nobody": " (the secret must name the given person)", "unknown_name": " (you used a name that is not in the notes: use only the people and places given)",
                    "digits": " (no digits anywhere: write sums and years in words)", "history_place_missing": " (each history sentence must name its given place)",
                    "opinions_mismatch": " (give exactly one opinion for each listed person, with their id in 'of')", "kin_contradiction": " (do not call anyone a relative unless the notes say so)",
                    "secret_wrong_kind": " (the secret must be of the given kind: say the specific thing)", "past_person_is_a_neighbour": " (someone_from_your_past must not be anyone in the lists; use 'none')",
                    "deed_must_name_you": " (the deed is told in the third person and must contain your own name)", "bad_deed_length": " (the deed is one sentence of 4 to 30 words)",
                    "effect_needs_target": " (this effect needs a target from the list; otherwise set effect to none)", "bad_amount": " (a coin effect needs an amount of at least 1)",
                    "fact_missing": " (tell_fact needs the id of one of what_you_know in 'fact')", "place_missing": " (go_to needs the id of a place in 'place')"}
            u = user if not errs else user + "\nYour previous answer was rejected for: " + ", ".join(e + hint.get(e.split(":")[0], "") for e in errs) + ". Fix exactly those problems."
            try:
                r = self.client.chat(system, u, schema, max_tokens=max_tokens, temperature=0.7 if attempt == 0 else 1.0, extra=extra)
            except Exception as e:  # server trouble: fall back, do not crash the game
                with self._meter_lock:
                    meter.calls += 1
                    meter.violations["transport_error"] += 1
                errs = [f"transport:{str(e)[:80]}"]
                break
            out = r["parsed"]
            last_text = (r.get("text") or "")[:240]
            self._last_raw = r.get("text") or ""
            last_tok = (r.get("usage") or {}).get("completion_tokens")
            errs = validate(out) if isinstance(out, dict) else ["unparseable"]
            with self._meter_lock:
                meter.add(r)
                for e in errs:
                    meter.violations[e.split(":")[0]] += 1
                if errs and attempt == retries and errs == ["repeated_line"]:
                    meter.fallbacks += 1
                    meter.violations["repeated_final"] += 1
                elif errs and attempt < retries:
                    meter.retries += 1
            if not errs:
                return out, True
            if attempt == retries and errs == ["repeated_line"]:
                return fallback(), False
        with self._meter_lock:
            meter.fallbacks += 1
        d, h = (self.day, self.hour) if hasattr(self, "atlas") else (0, 0)
        self.transcript.append({"day": d, "hour": h, "kind": "fallback", "op": op, "errors": errs, "text": last_text, "completion_tokens": last_tok})
        return fallback(), False

    # ---------------------------------------------------------- facts and knowledge
    def add_fact(self, fid: str, text: str, rumor: str, loc: str, npcs: list[str], ftype: str, world: dict | None = None, day: int | None = None):
        world = world or self.world
        self.facts[fid] = {"id": fid, "day": self.day if day is None else day, "location": loc, "place": world["spec"]["key"],
                           "place_name": world["spec"]["name"], "npcs": npcs, "type": ftype, "text": text, "rumor": rumor}
        for nid in npcs:
            self.learn(nid, fid, world)

    def learn(self, nid: str, fid: str, world: dict | None = None):
        if nid == "player":
            if fid not in self.player["known_facts"]:
                self.player["known_facts"].append(fid)
            return
        world = world or self.world
        if nid in world["npcs"] and fid not in world["npcs"][nid]["knows"]:
            world["npcs"][nid]["knows"].append(fid)

    def facts_known_by(self, nid: str, topic: str | None = None) -> list[dict]:
        fs = [self.facts[f] for f in self.world["npcs"][nid]["knows"] if f in self.facts]
        if topic and topic not in ("news", "none", "self", "work"):
            fs = [f for f in fs if topic in f["npcs"] or topic == f["location"] or topic.lower() in f["text"].lower()]
        if topic == "self":
            fs = [f for f in fs if nid in f["npcs"]]
        if topic == "work":
            fs = [f for f in fs if f["type"] in ("shop_closes", "finds_work", "shop_reopens", "conscripted")]
        if topic == "news":
            fs = sorted(fs, key=lambda f: (f["type"] != "news", -f["day"]))
        return sorted(fs, key=lambda f: -f["day"])[:5] if topic != "news" else fs[:5]

    def standing_facts(self, nid: str) -> list[dict]:
        """Things an NPC knows without any event: their feuds/friendships and the state of their own shop."""
        n = self.world["npcs"][nid]
        out = []
        for other, v in sorted(n["relationships"].items(), key=lambda kv: abs(kv[1]), reverse=True)[:3]:
            o = self.world["npcs"][other]
            if v <= -3:
                out.append({"id": f"rel_{other}", "fact": f"(background) You have a long-running grudge against {o['name']} ({o['occupation']})."})
            elif v >= 3:
                out.append({"id": f"rel_{other}", "fact": f"(background) {o['name']} ({o['occupation']}) is a close friend of yours."})
        wp = n["workplace"]
        if wp and self.world["locations"][wp].get("owner") == nid and n["occupation"] != "unemployed" and "cash" in self.world["locations"][wp]:
            cash = self.world["locations"][wp]["cash"]
            if cash < 0:
                out.append({"id": "shop_money", "fact": "(background) Your shop is losing money; if it stays in debt a few more days you will have to close."})
            elif cash < 30:
                out.append({"id": "shop_money", "fact": "(background) Your shop is barely breaking even lately."})
            elif cash > 200:
                out.append({"id": "shop_money", "fact": "(background) Your shop has had a good run and the till is full."})
        P = self.world["pressure"]
        if P["price"] >= 1.3:
            out.append({"id": "prices", "fact": "(background) Prices are high this season; bread and goods cost more than they used to."})
        if P["war"]:
            out.append({"id": "war", "fact": "(background) The region is on a war border; the levy takes young men and the roads are unsafe."})
        return out

    def diffuse_rumors(self):
        """Cheap numeric rumor spread: knowers tell people they share a workplace or home with."""
        for fid, f in self.facts.items():
            if self.day - f["day"] > RUMOR_MAX_AGE or f["place"] != self.key:
                continue
            knowers = [nid for nid, n in self.world["npcs"].items() if fid in n["knows"]]
            for k in knowers:
                kn = self.world["npcs"][k]
                for nid, n in self.world["npcs"].items():
                    if nid != k and fid not in n["knows"] and (n["workplace"] == kn["workplace"] or n["home"] == kn["home"]) \
                            and W._h(self.world["seed"], "rumor", fid, k, nid, self.day) < RUMOR_SPREAD_P:
                        n["knows"].append(fid)

    # ---------------------------------------------------------- back stage
    def instantiate_events(self, events: list[dict], world: dict | None = None):
        """Turn symbolic events into facts. Events flagged silent get template text (no LLM); the rest are narrated."""
        world = world or self.world
        for ev in events:
            everyone = [nid for nid, n in world["npcs"].items() if n["alive"] and not n["away"]]
            if ev["type"] in ("festival", "storm"):
                continue   # the scene operator shows weather and festival days directly; no fact, no LLM call
            if ev.get("silent") and ev["type"] in ("recovers", "prices_rise", "windfall"):
                continue   # not worth a fact when nobody was there to see it
            if ev.get("silent"):
                text, rumor = template_text(world, ev)
                knowers = ev["npcs"] + everyone if ev.get("catchup") else ev["npcs"] + [x for x in everyone if W._h(world["seed"], "wit", ev["id"], x) < 0.4]
                self.add_fact(ev["id"], text, rumor, ev["location"], list(dict.fromkeys(knowers)), ev["type"], world, ev["day"])
                continue
            presence = {h: W.present_at(world, ev["location"], ev["day"], h) for h in (7, 9, 12, 15, 17, 19, 21)}
            candidates = sorted({x for v in presence.values() for x in v} | set(ev["npcs"]))
            involved = [W.npc_brief(world, n) for n in ev["npcs"]]
            schema = instantiate_schema(ev["type"], candidates)

            def fb(ev=ev, world=world):
                text, rumor = template_text(world, ev)
                return {"when_hour": 12, "witnesses": [], "mood_changes": [], "narration": text, "rumor": rumor}
            out, ok = self.call("instantiate", system_instantiate(world), instantiate_user(ev, involved, presence, None, world), schema,
                                lambda o, ev=ev, world=world: W.check_instantiation(world, ev, o), fb, max_tokens=500, retries=2)
            for mc in out.get("mood_changes", []):
                world["npcs"][mc["npc"]]["mood"] = mc["mood"]
            knowers = list(dict.fromkeys(ev["npcs"] + list(out.get("witnesses", [])) + (everyone if ev.get("catchup") else [])))
            self.add_fact(ev["id"], out["narration"], out["rumor"], ev["location"], knowers, ev["type"], world, ev["day"])
            self.facts[ev["id"]]["hour"] = out.get("when_hour", 12)
            if ev["type"] == "shop_closes" and out.get("owner_plan"):
                pid = ev["id"] + "_plan"
                self.add_fact(pid, f"{world['npcs'][ev['npcs'][0]]['name']} plans to {out['owner_plan'].replace('_', ' ')} after the closure.",
                              "", ev["location"], ev["npcs"], "plan", world, ev["day"])
            if world is self.world and self.player["location"] != ev["location"] and out.get("rumor") and ev["type"] not in ("storm", "festival"):
                self.rumor_queue.append((ev["id"], ""))

    def macro_news(self, world: dict, month_from: int, month_to: int):
        """Chronicle lines of the macro layer become 'news' facts known by the talkative people of a settlement."""
        rid = world["spec"]["region"]
        for i, n in enumerate(self.atlas.macro.news(rid, month_from, month_to)):
            fid = f"news:{rid}:{n['month']}:{n['kind']}"
            if fid in self.facts:
                for nid, x in world["npcs"].items():
                    if x["sociability"] >= 0.6:
                        self.learn(nid, fid, world)
                continue
            talkers = [nid for nid, x in world["npcs"].items() if x["sociability"] >= 0.6 and x["alive"] and not x["away"]]
            self.add_fact(fid, n["text"], n["text"], world["spec"]["square"], talkers, "news", world, n["month"] * 30)
            if world is self.world:
                self.rumor_queue.append((fid, "News from the road: "))

    def advance_minutes(self, m: int):
        self.minutes += m
        while self.minutes >= 60:
            self.minutes -= 60
            self.advance_hour()

    def advance_hour(self):
        W.tick_hour(self.world)
        if self.hour == 0:  # midnight: the day settles
            self.new_day()
        # every three hours of the day each person acts in character; while the player sleeps or rests only the 06:00 update runs
        # (one per night or rested day: a long /rest would otherwise mean thousands of model calls nobody reads)
        if self.turns and W.is_turn_hour(self.hour) and (not self.asleep or self.hour == 6):
            T.turn_update(self)

    def new_day(self):
        self.atlas.day = self.day
        events = W.settle_day(self.world, self.atlas.pressure(self.here, self.day), newcomer=self.atlas.newcomer(self.here))
        self.instantiate_events(events)
        self.diffuse_rumors()
        warm = self.atlas.new_day(self.key)
        for k, evs in warm.items():
            self.instantiate_events(evs, self.atlas.s[k]["world"])
        self.check_news(self.world)
        Q.expire(self)
        self.rumors_today = 0
        self.player["worked_today"] = False
        for n in self.world["npcs"].values():
            n["rel_player_today"] = 0

    def check_news(self, world: dict):
        month = self.atlas.day // 30
        if month > self.news_seen_month:
            self.macro_news(world, self.news_seen_month, month)
            self.news_seen_month = month

    def deliver_rumor(self):
        if not self.rumor_queue or self.rumors_today >= MAX_RUMORS_PER_DAY:
            return
        loc = self.world["locations"][self.player["location"]]
        if loc["type"] not in ("public", "shop") or not self.present():
            return
        fid, prefix = self.rumor_queue.pop(0)
        if fid in self.player["known_facts"] or fid not in self.facts:
            return
        self.rumors_today += 1
        self.learn("player", fid)
        self.out("rumor", f"[You overhear] {prefix}{self.facts[fid]['rumor']}", fact=fid)

    # ---------------------------------------------------------- node enter / leave
    def snap_key(self, loc: str) -> str:
        return f"{self.key}/{loc}"

    def changes_since(self, loc: str) -> list[str]:
        snap = self.snapshots.get(self.snap_key(loc))
        L = self.world["locations"][loc]
        ch = []
        if snap:
            if snap["open_state"] != L["open_state"]:
                ch.append(f"{self.loc_name(loc)} is now {L['open_state']} (it was {snap['open_state']} when you were last here on day {snap['day']}).")
            if L.get("owner") and snap.get("owner") and snap["owner"] != L["owner"]:
                ch.append(f"{self.loc_name(loc)} is now run by {self.npc_name(L['owner'])}, not {self.npc_name(snap['owner'])}.")
            for nid, occ in snap["occupations"].items():
                n = self.world["npcs"][nid]
                if not n["alive"]:
                    ch.append(f"{n['name']} has died since you were last here.")
                elif n["away"]:
                    ch.append(f"{n['name']} is gone from the settlement ({n['occupation']}).")
                elif n["occupation"] != occ:
                    ch.append(f"{n['name']} is no longer a {occ}; now: {n['occupation']}" + (f" at {self.loc_name(n['workplace'])}." if n["workplace"] else "."))
            for nid in self.present(loc):
                n = self.world["npcs"][nid]
                if nid in snap["moods"] and snap["moods"][nid] != n["mood"] and n["mood"] != "calm":
                    ch.append(f"{n['name']} looks {n['mood']}.")
            for nid in self.present(loc):
                if nid not in snap["occupations"] and nid not in snap["moods"]:
                    ch.append(f"{self.npc_name(nid)} ({self.world['npcs'][nid]['occupation']}) is here today; they were not on your last visit.")
        # facts that happened here since the last visit and that the player does not know yet are perceived directly
        since = snap["day"] if snap else -1
        for f in self.facts.values():
            if f["place"] == self.key and f["location"] == loc and f["day"] >= since and f["id"] not in self.player["known_facts"] and f["type"] not in ("plan", "news"):
                ch.append(f"You learn: {f['text']}")
                self.learn("player", f["id"])
                self.rumor_queue = [(x, p) for x, p in self.rumor_queue if x != f["id"]]
        return ch[:6]

    def snapshot(self, loc: str):
        attached = [n for n in self.world["npcs"].values() if n["workplace"] == loc or n["home"] == loc]
        self.snapshots[self.snap_key(loc)] = {"day": self.day, "hour": self.hour, "open_state": self.world["locations"][loc]["open_state"],
                                              "owner": self.world["locations"][loc].get("owner"),
                                              "occupations": {n["id"]: n["occupation"] for n in attached},
                                              "moods": {nid: self.world["npcs"][nid]["mood"] for nid in self.present(loc)}}

    def enter(self, loc: str, first: bool = False):
        self.player["location"] = loc
        self.session = {"loc": loc, "day": self.day, "dialogue": collections.defaultdict(list), "spoke_with": []}
        changes = self.changes_since(loc)
        self.render_scene(changes, first)
        self.snapshot(loc)
        self.deliver_rumor()

    def leave(self):
        """Compress the visit into NPC impressions (the State Patch) if anyone was spoken to."""
        s = self.session
        self.snapshot(s["loc"])
        if not s or not s["spoke_with"]:
            return
        ids = list(dict.fromkeys(s["spoke_with"]))
        for nid in ids:
            pa = self.world["npcs"][nid].get("pending_ask")
            if pa:
                q = next((x for x in self.player["quests"] if x["id"] == pa and x["status"] == "open"), None)
                self.world["npcs"][nid]["pending_ask"] = None
                if q:
                    self.out("sys", f"As you go, {self.npc_name(nid)} asks a favour: [Task] {q['text']}; reward {q['reward']}c, by day {q['deadline']}." + (f" You now carry: {q['item']}." if q.get("item") else ""))
        transcript = {nid: s["dialogue"][nid][-8:] for nid in ids}
        ctx = {"place": self.loc_name(s["loc"]), "day": self.day, "people": [{"id": n, "name": self.npc_name(n)} for n in ids], "dialogue": transcript}

        def validate(o):
            errs = []
            if words(o.get("summary", "")) > 45 or words(o.get("summary", "")) < 3:
                errs.append("bad_summary_length")
            for imp in o.get("impressions", []):
                if imp.get("npc") not in ids:
                    errs.append(f"unknown_entity:{imp.get('npc')}")
                if words(imp.get("impression", "")) > 28:
                    errs.append("bad_impression_length")
            return errs

        def fb():
            return {"summary": f"The traveler visited {self.loc_name(s['loc'])} on day {self.day}.",
                    "impressions": [{"npc": n, "impression": f"A traveler spoke with me at {self.loc_name(s['loc'])} on day {self.day}."} for n in ids]}
        out, ok = self.call("patch", SYSTEM_PATCH, json.dumps(ctx), patch_schema(ids), validate, fb, max_tokens=300)
        for imp in out.get("impressions", []):
            mem = self.world["npcs"][imp["npc"]]["player_memory"]
            mem.append(f"day {self.day}: {imp['impression']}")
            del mem[:-3]
        self.transcript.append({"day": self.day, "hour": self.hour, "kind": "patch", "loc": s["loc"], "summary": out.get("summary"),
                                "impressions": out.get("impressions")})

    def render_scene(self, changes: list[str], first: bool = False):
        loc = self.player["location"]
        L = self.world["locations"][loc]
        present_ids = self.present()
        present = [{"id": n, "name": self.npc_name(n), "occupation": self.world["npcs"][n]["occupation"], "mood": self.world["npcs"][n]["mood"]}
                   for n in present_ids]
        ctx = {"settlement": f"{self.spec['name']} ({self.spec['size']})", "place": self.loc_name(loc), "what_it_is": self.spec["locations"][loc]["flavor"],
               "day": self.day, "hour": f"{self.hour:02d}:00", "open_state": L["open_state"], "present_people": present}
        if changes:
            ctx["changes_since_your_last_visit"] = changes
        env = self.ensure_env(loc)
        storm = self.day <= self.world["global_flags"]["storm_until_day"]
        weather = EV.weather_of(self.atlas.seed, self.key, self.day, storm)
        if env:
            ctx["season"], ctx["light"] = EV.season_of(self.day), EV.light_of(self.hour, weather)
            ctx["condition"] = EV.condition_of(self.world, loc)
            if not self.snapshots.get(self.snap_key(loc)):
                ctx["place_look"], ctx["fixtures"], ctx["air"] = env["look"], env["fixtures"], env["air"]
            else:
                ctx["fixtures"] = env["skeleton"]["fixtures"]
            if env["skeleton"]["outdoor"] or weather in ("storm", "snow falling", "rain", "sleet", "showers"):
                ctx["weather"] = weather
        if storm and self.spec["outdoor"]:
            ctx["weather"] = "a storm is blowing; " + " and ".join(self.loc_name(x) for x in self.spec["outdoor"]) + " are closed"
        vis = EV.scene_visual(self.world, env, loc, self.day, self.hour, present, ctx.get("weather", weather), changes) if env else None
        self.last_visual = {"spec": vis, "prompt": EV.visual_prompt(vis)} if vis else None
        if self.day % 7 == 6:
            ctx["today"] = "market festival day"
        P = self.world["pressure"]
        if L["type"] in ("shop", "public") and P["price"] >= 1.3:
            ctx["prices"] = "goods are dear this season"
        kin = [W.kin_sentence(self.world, a, b) for a in present_ids for b, _ in W.kin_of(self.world, a) if b in present_ids and a < b]
        if kin:
            ctx["family_ties_among_those_present"] = kin
        known_here = [self.facts[f]["text"] for f in self.player["known_facts"][-12:] if self.facts[f]["place"] == self.key and self.facts[f]["location"] == loc and self.facts[f]["type"] not in ("plan", "news")]
        if known_here:
            ctx["what_you_already_know_happened_here"] = known_here[-2:]
        if L.get("owner"):
            ctx["owner"] = self.npc_name(L["owner"])
            ctx["for_sale"] = self.items_here(loc) if L["open_state"] == "open" else []
        if first:
            ctx["note"] = "This is the traveler's first morning here." + (" They rented a room here last night." if loc == self.spec["inn"] else "")
        if self.visited.get(self.key) == self.day and not first and not self.snapshots.get(self.snap_key(loc)):
            ctx["note"] = "The traveler has just arrived in this settlement by road; it is new to them."
        lore = self.world.get("lore")
        if lore and lore.get("landmark_place") == loc and not self.snapshots.get(self.snap_key(loc)):
            ctx["landmark_here"] = lore["landmark"]
        key = (self.key, loc, self.day, self.hour, tuple(present_ids), tuple(changes))
        if not present_ids:   # empty places are rendered by rules: cheaper, and the small models ramble about emptiness
            text = f"[Day {self.day}, {self.hour:02d}:00 - {self.spec['name']}, {loc}] " + self.empty_scene(loc, L) + (" " + " ".join(changes) if changes else "")
            where = self.people_about(loc)
            if where and where != getattr(self, "_last_about", None):
                self._last_about = where
                text += "\n  " + where
            self.scene_cache[key] = text
            self.out("scene", text, changes=changes, accepted=True, template=True, visual=self.last_visual)
            return
        if key in self.scene_cache:
            self.out("scene", self.scene_cache[key])
            return
        last = self.last_scene.get((self.key, loc))
        if last and not changes and not first and (self.day * 24 + self.hour) - last["t"] <= 26 and set(last["present"]) == set(present_ids) and not ctx.get("weather") and not ctx.get("today"):
            who = ", ".join(f"{p['name']} ({p['occupation']}, {p['mood']})" for p in present) or "nobody"
            again = ["Back at {p}.", "{P} again.", "You return to {p}.", "{P}, a little later."][int(W._h(self.atlas.seed, "again", self.key, loc, self.day, self.hour) * 4)]
            text = f"[Day {self.day}, {self.hour:02d}:00 - {self.spec['name']}, {loc}] " + again.format(p=self.loc_name(loc), P=self.loc_name(loc)[0].upper() + self.loc_name(loc)[1:]) + f" Here: {who}."
            if ctx.get("for_sale"):
                text += "\n  For sale: " + ", ".join(f"{i} {self.price(i)}c" for i in ctx["for_sale"])
            self.scene_cache[key] = text
            self.out("scene", text, changes=changes, accepted=True, short=True)
            return
        if last:
            ctx["your_previous_description_of_this_place"] = last["text"][:300]
            ctx["note2"] = "Do not reuse the previous description's phrasing; describe what is different now (hour, who is here, moods)."
        firsts = collections.Counter(n["name"].split()[0] for n in self.world["npcs"].values())
        absent_names = [n["name"] for nid, n in self.world["npcs"].items() if nid not in present_ids
                        and not any(n["name"] in c for c in changes)]
        absent_firsts = [nm.split()[0] for nm in absent_names if firsts[nm.split()[0]] == 1]

        def validate(o):
            errs = []
            d = o.get("description", "")
            if words(d) < 20 or words(d) > 140:
                errs.append("bad_description_length")
            for nm in absent_names:
                if nm in d or (nm.split()[0] in absent_firsts and re.search(r"\b" + re.escape(nm.split()[0]) + r"\b", d)):
                    errs.append(f"mentions_absent:{nm}")
            for h in o.get("hooks", []):
                if h not in present_ids:
                    errs.append(f"unknown_entity:{h}")
            errs += kin_term_errors(d, [(self.npc_name(b).split()[0], rel, self.npc_name(a).split()[0]) for a in present_ids for b, rel in W.kin_of(self.world, a) if b in present_ids])
            return errs

        def fb():
            who = ", ".join(p["name"] + f" ({p['occupation']}, {p['mood']})" for p in present) or "nobody"
            m = re.search(r'"description":\s*"((?:[^"\\]|\\.)*)', getattr(self, "_last_raw", "") or "")
            if m:   # truncated JSON: keep the whole sentences that fit the length limit and pass the absence check
                sents = re.split(r"(?<=[.!?])\s+", m.group(1).replace("\\n", " "))
                keep = []
                for s_ in sents:
                    if words(" ".join(keep + [s_])) > 100 or not re.search(r"[.!?]$", s_):
                        break
                    keep.append(s_)
                text = " ".join(keep)
                if words(text) >= 20 and not any(nm in text or nm.split()[0] + " " in text + " " for nm in absent_names):
                    return {"description": text + (" " + " ".join(changes) if changes and not any(c[:30] in text for c in changes) else ""), "hooks": present_ids[:3]}
            return {"description": f"You are at {self.spec['locations'][loc]['flavor']}. It is {L['open_state']}. Here: {who}. " + " ".join(changes), "hooks": present_ids[:3]}
        out, ok = self.call("scene", self.system(SYSTEM_SCENE), scene_user(ctx), scene_schema(present_ids), validate, fb,
                            max_tokens=300 if not present_ids else 500, extra={"repetition_penalty": 1.05})
        header = f"[Day {self.day}, {self.hour:02d}:00 - {self.spec['name']}, {loc}] "
        text = header + out["description"]
        if present:
            text += "\n  People here: " + ", ".join(f"{p['name']} ({p['occupation']})" for p in present)
        if ctx.get("for_sale"):
            text += "\n  For sale: " + ", ".join(f"{i} {self.price(i)}c" for i in ctx["for_sale"])
            buyer, sellable = self.buyer_here()
            if sellable:
                text += "  |  They buy: " + ", ".join(f"{i} {self.sell_price(i)}c" for i in sellable)
        self.scene_cache[key] = text
        self.last_scene[(self.key, loc)] = {"t": self.day * 24 + self.hour, "present": list(present_ids), "text": out["description"]}
        self.out("scene", text, changes=changes, accepted=ok, ctx=ctx, description=out["description"], visual=self.last_visual)

    # ---------------------------------------------------------- actions
    EMPTY_HOUR = {0: "Night. ", 1: "Night. ", 2: "Night. ", 3: "Night. ", 4: "Night. ", 5: "First light. ", 6: "Early morning. ", 7: "Morning. ", 8: "Morning. ",
                  9: "Mid-morning. ", 10: "Late morning. ", 11: "Noon approaching. ", 12: "Noon. ", 13: "Afternoon. ", 14: "Afternoon. ", 15: "Late afternoon. ",
                  16: "Late afternoon. ", 17: "Evening coming on. ", 18: "Evening. ", 19: "Evening. ", 20: "Dusk. ", 21: "Night. ", 22: "Night. ", 23: "Night. "}
    EMPTY_LINES = ["Nobody is about.", "You are alone here.", "No one is here just now.", "The place is deserted at this hour."]

    def empty_scene(self, loc: str, L: dict) -> str:
        flavor = self.spec["locations"][loc]["flavor"]
        state = "" if L["open_state"] == "open" else " It is closed."
        pick = self.EMPTY_LINES[int(W._h(self.atlas.seed, "empty", self.key, loc, self.day, self.hour) * len(self.EMPTY_LINES))]
        lore = self.world.get("lore")
        lm = (" " + lore["landmark"]) if lore and lore.get("landmark_place") == loc and not self.snapshots.get(self.snap_key(loc)) else ""
        env = self.ensure_env(loc)
        if not env:
            return f"{self.EMPTY_HOUR[self.hour]}You are at {flavor}.{state}{lm} {pick}"
        fx_words = [w for f in env["skeleton"]["fixtures"] for w in re.findall(r"[a-z]+", f) if len(w) > 4][:4]
        fx = "" if sum(w in env["look"].lower() for w in fx_words) >= 2 else " " + env["fixtures"]   # the look may already name the fixtures
        look = (" " + env["look"] + fx) if not self.snapshots.get(self.snap_key(loc)) else f" {env['skeleton']['fixtures'][0][0].upper() + env['skeleton']['fixtures'][0][1:]}."
        storm = self.day <= self.world["global_flags"]["storm_until_day"]
        wx = EV.weather_of(self.atlas.seed, self.key, self.day, storm)
        wline = f" Outside: {wx}, {EV.light_of(self.hour, wx)}." if env["skeleton"]["outdoor"] or wx in ("storm", "snow falling", "rain", "sleet") else ""
        return f"{self.EMPTY_HOUR[self.hour]}You are at {flavor}.{state}{look}{lm}{wline} {pick}"

    def people_about(self, loc: str) -> str:
        """Where the people of the settlement are right now (what you would see and hear from here)."""
        counts = {}
        for nid, n in self.world["npcs"].items():
            where = W.scheduled_location(self.world, nid, self.day, self.hour)
            if where and where != loc and self.world["locations"][where]["type"] != "home":
                counts[where] = counts.get(where, 0) + 1
        if not counts:
            return "Everyone seems to be at home." if 20 <= self.hour or self.hour < 6 else ""
        return "Elsewhere: " + ", ".join(f"{c} at {self.loc_name(l)}" for l, c in sorted(counts.items(), key=lambda kv: -kv[1])[:4]) + "."

    def road_dirs(self) -> dict:
        return {r["dir"]: r for r in self.atlas.roads(self.here)}

    def parse(self, text: str) -> dict:
        """Slash commands bypass the LLM; anything else is typed by the parse operator."""
        present_ids = self.present()
        loc = self.player["location"]
        items = (self.items_here(loc) if self.world["locations"][loc]["open_state"] == "open" else []) + [k for k, v in self.player["inventory"].items() if v > 0]
        items = list(dict.fromkeys(items))
        places = list(self.spec["locations"])
        topics = list(self.world["npcs"]) + places + ["news", "work", "self", "wares", "roads", "family"]
        dirs = list(self.road_dirs())
        avail = self.affordances_here()
        base = {"verb": "unknown", "target_npc": "none", "destination": "none", "direction": "none", "item": "none", "amount": 0, "topic": "none", "speech": ""}
        t = text.strip()
        if t.startswith("/"):
            parts = t[1:].split(None, 1)
            v = parts[0].lower()
            rest = parts[1] if len(parts) > 1 else ""
            a = dict(base, verb=v if v in VERBS or v in avail or (v == "endturn" and self.turns) else "unknown")
            if v in avail:
                m = re.match(r"(\S+)\s*(.*)", rest)
                if m:
                    a["target_npc"], a["speech"] = m.group(1), m.group(2)
            elif v == "move":
                a["destination"] = rest.strip()
            elif v == "travel":
                a["direction"] = rest.strip().lower()
            elif v == "rest":
                a["amount"] = int(rest.strip() or 1) if rest.strip().isdigit() else 1
            elif v in ("talk", "insult", "threaten", "help"):
                m = re.match(r"(\S+)\s*(.*)", rest)
                if m:
                    a["target_npc"], a["speech"] = m.group(1), m.group(2)
            elif v == "ask":
                m = re.match(r"(\S+)\s+(?:about\s+)?(\S+)\s*(.*)", rest)
                if m:
                    a["target_npc"], a["topic"], a["speech"] = m.group(1), m.group(2), m.group(3)
            elif v in ("buy", "sell"):
                m = re.match(r"(.*?)\s*(\d+)?\s*$", rest.strip())
                a["item"], a["amount"] = (m.group(1).strip() if m else rest.strip()), int(m.group(2) or 1) if m and m.group(2) else 1
            elif v == "give":
                m = re.match(r"(\S+)\s+(\d+)?\s*(\S+)?", rest)
                if m:
                    a["target_npc"] = m.group(1); a["amount"] = int(m.group(2) or 0); a["item"] = m.group(3) or ("coins" if a["amount"] else "none")
            return a
        present = [{"id": n, "name": self.npc_name(n), "role": self.world["npcs"][n]["occupation"]} for n in present_ids]
        roads = [f"{d}: {r['days']} day(s) to " + (self.atlas.spec(r['to'])['name'] if self.atlas.key(r['to']) in self.visited else "unknown country") for d, r in self.road_dirs().items()]

        def validate(o):
            errs = [] if o.get("verb") in VERBS or o.get("verb") in avail or o.get("verb") == "attempt" else ["bad_enum:verb"]
            return errs
        out, ok = self.call("parse", SYSTEM_PARSE, parse_user(text, present, items, topics, loc, places, roads, AF.describe_for_parser(avail), self.hour),
                            parse_schema(present_ids, items, topics, places, dirs, list(avail)), validate, lambda: dict(base), max_tokens=300, retries=1)
        a = {**base, **out}
        if (a["verb"] in ("talk", "ask", "help", "insult", "threaten", "give", "buy", "attempt") or a["verb"] in avail) and not a.get("speech"):
            a["speech"] = text.strip()
        amt = int(a.get("amount") or 0)
        if amt and re.search(r"\b" + str(amt) + r"\s*c\b", text.lower()):   # '9c' is a price the player echoed, not a quantity
            a["amount"] = 1
        tp = a.get("topic", "none")
        if a["verb"] == "ask" and tp in self.world["npcs"] and not any(w.lower() in text.lower() for w in self.world["npcs"][tp]["name"].split()):
            a["topic"] = "news"   # the model picked a person the player never named: treat as a question about recent events
        return a

    def quick_answer(self, text: str) -> bool:
        """Deterministic answers for questions the rules can settle without the LLM: is there a X here, where is X / where does X live."""
        t = text.lower().strip(" ?!.")
        m = re.match(r"(?:is|are) there (?:(?:any|an|a|the)\s+)?([a-z' ]+?)(?: here| in town| around here| nearby| in this (?:town|village|place))?$", t)
        if m:
            word = m.group(1).strip()
            for lid, v in self.spec["locations"].items():
                if word in v["words"] or word == lid.replace("_", " ") or word in v["name"]:
                    L = self.world["locations"][lid]
                    who = f", run by {self.npc_name(L['owner'])}" if L.get("owner") else ""
                    self.out("sys", f"Yes: {v['name']} ({L['open_state']}{who}). Use /move {lid} to go there.")
                    return True
        m = re.match(r"where (?:is|does|do|can i find) (?:the )?([a-z' ]+?)(?: live| work| be found)?$", t)
        if m:
            word = m.group(1).strip()
            for lid, v in self.spec["locations"].items():
                if word in v["words"] or word == lid.replace("_", " "):
                    self.out("sys", f"{v['name'][0].upper() + v['name'][1:]} is here in {self.spec['name']}: /move {lid}.")
                    return True
            for nid, n in self.world["npcs"].items():
                parts = n["name"].lower().split()
                roles = self.ROLE_WORDS.get(word, ())
                if word in parts or word == n["name"].lower() or n["occupation"] in roles:
                    where = W.scheduled_location(self.world, nid, self.day, self.hour)
                    self.out("sys", f"{n['name']} ({n['occupation']}) lives at {self.loc_name(n['home'])}" + (f" and works at {self.loc_name(n['workplace'])}" if n["workplace"] else "") +
                             (f"; right now they are at {self.loc_name(where)}." if where else "; they are not in the settlement."))
                    return True
        return False

    def act(self, text: str, target: str | None = None) -> None:
        """One player input. target: the id of the person the player is facing (a spatial client knows that; words typed
        there are meant for that person). It only matters for free text and only while that person is present."""
        self.transcript.append({"day": self.day, "hour": self.hour, "kind": "input", "text": text, "place": self.key})
        if not text.startswith("/") and self.quick_answer(text):
            return
        a = self.parse(text)
        if target is not None and not text.startswith("/") and target in self.present():
            aff = self.affordances_here().get(a["verb"])
            if a["verb"] in ("talk", "ask", "help", "insult", "threaten", "give") or (aff and "target" in aff.get("needs", [])):
                a["target_npc"] = target
            elif a["verb"] == "unknown" or (a["verb"] in ("look", "wait") and (text.strip().endswith("?") or re.match(
                    r"\s*(who|what|where|when|why|how|do|does|did|have|has|is|are|can|could|would|any|i'm looking|i am looking)\b", text, re.I))):
                a = dict(a, verb="talk", target_npc=target, speech=text.strip())   # said to the person the player faces
        # handing something over to a person involved in an open task is a conversation, not a new kind of action
        if "letter" in text.lower() and a["verb"] in ("talk", "ask", "give", "attempt", "unknown"):
            for q in Q.active(self):
                if q["type"] == "deliver" and self.player["inventory"].get(q["item"], 0) > 0:
                    if q["target_place"] == self.key and q["target"] in self.present():
                        a = dict(a, verb="talk", target_npc=q["target"], speech=text.strip()); break
                    if q["giver_place"] == self.key and q["giver"] in self.present():
                        a = dict(a, verb="talk", target_npc=q["giver"], speech=text.strip()); break
        if (a["verb"] in ("attempt", "unknown") or (a["verb"] == "give" and a.get("item") in ("none", None, ""))) and re.search(r"\b(here is|here's|here you go|hand|deliver|brought|i have (?:something|the|your|a)|take this|what you asked|as you asked)\b", text.lower()):
            involved = [q["giver"] if q["giver_place"] == self.key else None for q in Q.active(self)] + [q["target"] if q["target_place"] == self.key else None for q in Q.active(self)]
            present = [x for x in self.present() if x in involved]
            if present:
                a = dict(a, verb="talk", target_npc=present[0], speech=text.strip())
        if a["verb"] in ("look", "unknown", "wait") and not text.startswith("/") and len(self.present()) == 1 and \
                (text.strip().endswith("?") or re.match(r"\s*(who|what|where|when|why|how|do|does|did|have|has|is|are|can|could|would|any|i'm looking|i am looking)\b", text, re.I)):
            a = dict(a, verb="talk", target_npc=self.present()[0], speech=text.strip())   # a question asked with one person here is asked of them
        if a["verb"] == "unknown":
            low = text.lower()
            for nid, n in self.world["npcs"].items():
                if n["name"].split()[0].lower() in low.split() and nid not in self.present():
                    where = W.scheduled_location(self.world, nid, self.day, self.hour)
                    self.out("sys", f"{n['name']} is not here" + (f"; at this hour they are at {self.loc_name(where)}." if where else "; they are away from the settlement."))
                    return
            for e in self.atlas.s.values():
                if e["key"] != self.key:
                    for row in e["spec"]["npcs"]:
                        if row[1].split()[0].lower() in low.split():
                            self.out("sys", f"{row[1]} is in {e['spec']['name']}, not here.")
                            return
        self.transcript.append({"day": self.day, "hour": self.hour, "kind": "action", "action": a})
        v = a["verb"]
        avail = self.affordances_here()
        if v in avail:
            self.do_affordance(v, avail[v], a)
            return
        if v == "attempt":
            spec, info = self.propose_action(text)
            if spec:
                avail = self.affordances_here()
                if info in avail:
                    self.out("sys", f"(new here: {spec['desc']})")
                    self.do_affordance(info, avail[info], a)
                    return
                self.out("sys", f"That is not something anyone does at {self.loc_name(self.player['location'])}.")
                self.advance_minutes(10)
                return
            self.out("sys", (info or "You consider it, but there is no way to do that here.").strip())
            self.advance_minutes(10)
            return
        handler = getattr(self, "do_" + v, None) if v in VERBS or (v == "endturn" and self.turns) else None
        if handler is None:
            self.out("sys", "You are not sure how to do that here. Try talking to someone, buying something, or going somewhere.")
            return
        handler(a)
        if v in MINUTES:
            self.advance_minutes(MINUTES[v])

    # ---------------------------------------------------------- affordances: the place- and world-dependent action space
    def affordances_here(self) -> dict:
        loc = self.player["location"]
        ltype = self.world["locations"][loc]["type"]
        out = AF.available_from(self.theme.get("actions", {}), loc, ltype)
        if not self.theme.get("actions"):   # no authored actions (no premise, or the author op failed): built-in packs
            out = AF.available(self.theme.get("packs", AF.DEFAULT_PACKS), self.theme.get("era", "peace"), loc, ltype)
        return out

    def author_actions(self, n: int = 16):
        """At setup: the LLM proposes a batch of actions that fit the world; each one is validated separately."""
        place_ids = sorted(gen.CATALOG)
        def validate(o):
            acts = o.get("actions", [])
            if len(acts) < 4:
                return ["too_few_actions"]
            good = [a for a in acts if not AF.validate_action(a, self.theme, place_ids)]
            return [] if len(good) >= 4 else ["too_few_valid:" + ",".join(e for a in acts for e in AF.validate_action(a, self.theme, place_ids))[:120]]
        out, ok = self.call("author", AF.SYSTEM_AUTHOR, AF.author_user(self.theme, place_ids, n), AF.batch_schema(place_ids), validate,
                            lambda: {"actions": []}, max_tokens=2500, retries=1, extra={"repetition_penalty": 1.05})
        kept, dropped = {}, []
        for a in out.get("actions", []):
            errs = AF.validate_action(a, self.theme, place_ids)
            if errs or a["id"] in kept:
                dropped.append((a.get("id"), errs))
            else:
                kept[a["id"]] = AF.to_runtime(a)
        self.theme["actions"] = kept
        self.transcript.append({"day": 0, "hour": 0, "kind": "actions", "kept": {k: v["desc"] for k, v in kept.items()}, "dropped": dropped})

    def propose_action(self, text: str) -> tuple[dict | None, str]:
        """On demand: the player tried something unlisted. The LLM either defines it as an action (validated, cached) or refuses in-world."""
        loc = self.player["location"]
        ltype = self.world["locations"][loc]["type"]
        place_ids = sorted(gen.CATALOG)
        known = list(self.theme.get("actions", {})) or list(self.affordances_here())
        def validate(o):
            errs = []
            if not 4 <= words(o.get("outcome", "")) <= 45:
                errs.append("bad_outcome_length")
            if o.get("possible"):
                errs += AF.validate_action(o.get("action", {}), self.theme, place_ids)
            return errs
        out, ok = self.call("propose", AF.SYSTEM_AUTHOR, AF.propose_user(self.theme, text, loc, ltype, self.hour, [self.npc_name(x) for x in self.present()], known),
                            AF.propose_schema(place_ids), validate, lambda: {"possible": False, "outcome": "You consider it, but there is no way to do that here.", "action": {}},
                            max_tokens=700, retries=1)
        if ok and out.get("possible"):
            spec = AF.to_runtime(out["action"])
            self.theme.setdefault("actions", {})
            if not self.theme["actions"]:   # first authored action in a pack-based world: seed the authored set with the packs so nothing is lost
                self.theme["actions"] = {aid: dict(a) for p in self.theme.get("packs", AF.DEFAULT_PACKS) for aid, a in AF.PACKS.get(p, {}).items()}
            self.theme["actions"][out["action"]["id"]] = spec
            self.transcript.append({"day": self.day, "hour": self.hour, "kind": "new_action", "id": out["action"]["id"], "spec": out["action"]})
            return spec, out["action"]["id"]
        return None, out.get("outcome", "")

    DEED_TEXT = {
        "boast": ("A traveler stood at {place} boasting of great deeds.", "A stranger at {place} has been telling tall tales about themselves."),
        "theft": ("A traveler was caught trying to pick {target}'s pocket at {place}.", "A stranger tried to rob {target} at {place}."),
        "brawl": ("A traveler and {target} came to blows at {place}.", "A stranger got into a fist fight with {target} at {place}."),
        "arson": ("Someone set a fire at {place} in the night; a traveler was seen nearby.", "There was a fire at {place}; people blame a stranger."),
        "healing": ("A traveler laid hands on {target} at {place} and the sickness eased.", "A stranger worked a healing charm on {target}."),
        "curse": ("A traveler cursed {target} at {place}.", "A stranger laid a curse on {target}; people are frightened."),
        "duel": ("A traveler fought a duel with {target} at {place}.", "A stranger and {target} fought a duel at {place}."),
        "murder": ("{target} was killed by a traveler at {place}.", "A stranger killed {target} at {place}."),
        "assault": ("A traveler attacked {target} at {place} and was beaten off.", "A stranger went for {target} with a blade at {place}."),
        "recruiting": ("A traveler was trying to recruit {target} to some cause at {place}.", "A stranger is recruiting people at {place}."),
    }

    def do_affordance(self, aid: str, act: dict, a: dict):
        """Generic executor: check needs, roll success (scaled by how usual the action is here), apply bounded effects."""
        loc = self.player["location"]
        present = self.present()
        target = None
        needs = act["needs"]
        if "target" in needs or (a.get("target_npc") not in (None, "none") and "someone_present" in needs):
            target = self._target(a)
            if not target:
                return
        if "someone_present" in needs and not present:
            self.out("sys", "There is nobody here for that.")
            return
        if "daylight" in needs and not 6 <= self.hour < 18:
            self.out("sys", "It is too dark for that now.")
            return
        if "night" in needs and 5 <= self.hour < 20:
            self.out("sys", "Not in broad daylight.")
            return
        for n in needs:
            if n.startswith("coins:") and self.player["money"] < int(n[6:]):
                self.out("sys", "You do not have the coin for that.")
                return
            if n.startswith("item:") and self.player["inventory"][n[5:]] <= 0:
                self.out("sys", f"You would need a {n[5:]} for that.")
                return
        self.aff_count = getattr(self, "aff_count", 0) + 1
        p = act["p"] * (0.5 + 0.5 * act["w"])
        success = W._h(self.atlas.seed, "aff", aid, self.day, self.hour, self.aff_count) < p
        effects = act["ok"] if success else act["fail"]
        notes = []
        for eff in effects:
            kind = eff[0]
            if kind == "rel" and target:
                self._rel(target, eff[1], aid); notes.append(f"{self.npc_name(target)} {'warms to you' if eff[1] > 0 else 'is annoyed' if eff[1] < 0 else 'shrugs'}")
            elif kind == "rel_all":
                for nid in present:
                    if nid != target:
                        self._rel(nid, eff[1], aid)
                if present:
                    notes.append(("people here warm to you" if eff[1] > 0 else "people here are annoyed") if eff[1] else "nobody minds")
            elif kind == "mood" and target:
                self.world["npcs"][target]["mood"] = eff[1]
            elif kind == "coins":
                self.player["money"] = max(0, self.player["money"] + eff[1]); notes.append(f"{eff[1]:+d} coins")
            elif kind == "coins_from" and target:
                take = min(eff[1], self.world["npcs"][target]["money"])
                self.world["npcs"][target]["money"] -= take; self.player["money"] += take; notes.append(f"+{take} coins")
            elif kind == "item":
                self.player["inventory"][eff[1]] += eff[2]; notes.append(f"+{eff[2]} {eff[1]}")
            elif kind == "heal" and target:
                self.world["npcs"][target]["ill_until"] = -1; self.world["npcs"][target]["mood"] = "calm"
            elif kind == "injure" and target:
                self.world["npcs"][target]["ill_until"] = self.day + 3; self.world["npcs"][target]["mood"] = "sad"; notes.append(f"{self.npc_name(target)} is hurt")
            elif kind == "injure_self":
                self.player["injured_until"] = self.day + 2; notes.append("you are hurt")
            elif kind == "close_place":
                L = self.world["locations"][loc]
                if L["open_state"] == "open":
                    L["open_state"] = "closed"; L["closed_days"] = 0; notes.append(f"{self.loc_name(loc)} burns")
                    if L.get("owner"):
                        self.world["npcs"][L["owner"]]["mood"] = "angry"
            elif kind == "kill" and target:
                n = self.world["npcs"][target]; n["alive"] = False; n["mood"] = "sad"; notes.append(f"{n['name']} is dead")
                for o in n["relationships"]:
                    self.world["npcs"][o]["mood"] = "sad"
            elif kind == "reveal_rumor":
                far = [f for f in self.facts.values() if f["place"] != self.key and f["rumor"] and f["id"] not in self.player["known_facts"]]
                if far:
                    f = far[-1]; self.learn("player", f["id"]); notes.append(f"a vision of {f['place_name']}: {f['rumor']}")
        verb_text = AF.verb_phrase(act["desc"])
        self.out("sys", f"You try to {verb_text}" + (f" ({self.npc_name(target)})" if target else "") + (": it works." if success else ": it goes badly.") + ((" " + "; ".join(notes) + ".") if notes else ""),
                 affordance=aid, success=success, weight=act["w"])
        kind = act.get("fact")
        unnoticed = act.get("stealth") and success          # a successful stealthy deed leaves no witnesses
        if kind and not unnoticed and (present or kind in ("arson",)):
            fill = {"place": self.loc_name(loc), "target": self.npc_name(target) if target else "someone"}
            if act.get("authored"):
                tmpl = (f"A traveler {'' if success else 'tried to '}{verb_text} at {{place}}" + ("" if success else " and failed") + ".",
                        f"A stranger {'' if success else 'tried to '}{verb_text} at {{place}}.")
            else:
                tmpl = self.DEED_TEXT.get(kind, ("A traveler did something at {place}.", "A stranger did something at {place}."))
            fid = f"deed_{kind}_{self.key}_{self.day}_{self.aff_count}"
            self.add_fact(fid, tmpl[0].format(**fill), tmpl[1].format(**fill), loc, list(present), "deed_" + kind)
            self.learn("player", fid)
            self.player["deeds"].append(fid)
        if target and self.world["npcs"][target]["alive"]:
            if unnoticed:
                self.npc_reply(target, "talk", "(brushes past you)", None)
            else:
                self.npc_reply(target, aid, a.get("speech") or f"({verb_text})", None)
        self.advance_minutes(act["time"])

    ROLE_WORDS = {"bartender": ("innkeeper",), "barkeep": ("innkeeper",), "innkeeper": ("innkeeper",), "landlord": ("innkeeper",), "smith": ("smith",),
                  "blacksmith": ("smith",), "baker": ("baker",), "farmer": ("farmer",), "priest": ("priest",), "father": ("priest",), "merchant": ("merchant",),
                  "trader": ("merchant",), "clerk": ("clerk",), "miller": ("miller",), "worker": ("worker",), "dockworker": ("dockworker",), "miner": ("miner",),
                  "apothecary": ("apothecary",), "chandler": ("chandler",), "tanner": ("tanner",), "quarryman": ("quarryman",), "woodcutter": ("woodcutter",),
                  "shopkeeper": ("baker", "innkeeper", "smith", "apothecary", "tanner", "chandler", "merchant")}

    def _target(self, a) -> str | None:
        t = (a.get("target_npc") or "none").strip()
        present = self.present()
        if t == "none" or t not in self.world["npcs"]:
            tl = t.lower().replace("the ", "").strip()
            if tl.endswith("s") and tl[:-1] in self.ROLE_WORDS:
                tl = tl[:-1]
            for nid, n in self.world["npcs"].items():
                parts = n["name"].lower().split()
                if tl and (tl == nid or tl == n["name"].lower() or tl in parts):
                    t = nid
                    break
            else:
                roles = self.ROLE_WORDS.get(tl, ())
                cands = [nid for nid in present if self.world["npcs"][nid]["occupation"] in roles]
                anywhere = [nid for nid, n in self.world["npcs"].items() if n["occupation"] in roles and n["alive"] and not n["away"]]
                if cands:
                    t = cands[0]
                elif anywhere:
                    t = anywhere[0]
                elif present and (t == "none" or not tl or tl in ("someone", "anyone", "people", "them", "everyone", "locals", "folk")):
                    t = sorted(present, key=lambda i: -self.world["npcs"][i]["sociability"])[0]   # unnamed addressee: the most sociable person here
                    if len(present) > 1:
                        self.out("sys", f"(You turn to {self.npc_name(t)}.)")
        sp = (a.get("speech") or "").lower()
        m = re.search(r"\b(?:think|make|opinion|say|feel|know) (?:of|about) (?:the )?([a-z]+)", sp)
        last = (self.session or {}).get("last_npc")
        if m and t in self.world["npcs"] and self.npc_name(t).split()[0].lower() == m.group(1) and last and last != t and last in present:
            a["topic"] = t
            t = last
        if t in self.world["npcs"] and t not in present:
            where = W.scheduled_location(self.world, t, self.day, self.hour)
            self.out("sys", f"{self.npc_name(t)} is not here" + (f"; at this hour they are at {self.loc_name(where)}." if where else "; they are away from the settlement."))
            return None
        if t not in self.world["npcs"]:
            if not present:
                self.out("sys", "Nobody is here to talk to. " + (self.people_about(self.player["location"]) or ""))
            else:
                self.out("sys", "There is no one like that here. Here: " + ", ".join(self.npc_name(x) + " (" + self.world["npcs"][x]["occupation"] + ")" for x in present) + ".")
            return None
        return t

    def do_look(self, a):
        self.render_scene(self.changes_since(self.player["location"]))
        self.deliver_rumor()

    def do_journal(self, a):
        p = self.player
        inv = {k: v for k, v in p["inventory"].items() if v > 0}
        lines = [f"Money: {p['money']}c. Inventory: {inv or 'nothing'}. Day {self.day}, {self.hour:02d}:00, {self.spec['name']}."]
        lines.append("  " + self.atlas.macro.describe(self.spec["region"], self.day))
        known = set(p["known_facts"])
        shown = [fid for fid in p["known_facts"] if not (self.facts[fid]["type"] == "hearsay" and fid.split("@")[0] in known) and self.facts[fid]["type"] != "secret"]
        for fid in shown[-8:]:
            f = self.facts[fid]
            when = f"day {f['day']}" if f["day"] >= getattr(self, "day0", 1) else "before you came"
            lines.append(f"  {when} @ {f['place_name']}/{f['location']}: {f['text']}")
        rels = [(self.npc_name(n), v["rel_player"]) for n, v in self.world["npcs"].items() if v["rel_player"] != 0]
        if rels:
            lines.append("  People here: " + ", ".join(f"{nm} {rel_label(v)}" for nm, v in rels))
        secrets = [self.facts[f] for f in p["known_facts"] if self.facts[f]["type"] == "secret"]
        if secrets:
            lines.append("  Confided to you: " + " | ".join(f["text"].replace(" confided to you: ", ": ") for f in secrets[-4:]))
        if self.world.get("lore"):
            lines.append(f"  This place: {self.world['lore']['founding']} People say: {self.world['lore']['saying']}")
        act = [q for q in Q.active(self) if q["id"] != "main"]
        m = getattr(self, "main", None)
        if m and m["status"] == "open":
            clues = [self.facts[f]["text"] for f in p["known_facts"] if self.facts[f]["type"] == "clue"]
            lines.append(f"  Why you are here: {m['text']}." + (" Clues: " + " | ".join(clues) if clues else " Ask around: someone here may remember them."))
        if act:
            lines.append("  Tasks: " + "; ".join(f"{q['text']} (reward {q['reward']}c, by day {q['deadline']})" for q in act))
        self.out("journal", "\n".join(lines))

    def do_map(self, a):
        lines = [f"You are in {self.spec['name']}, a {self.spec['size']} of {self.atlas.region_of(self.here)['name']}."]
        for d, r in self.road_dirs().items():
            k = self.atlas.key(r["to"])
            known = self.atlas.spec(r["to"])["name"] if k in self.visited else f"unknown {r['through']} country"
            lines.append(f"  {d}: {r['days']} day(s) on the road to {known}")
        lines.append("  Places you have seen: " + ", ".join(f"{self.atlas.spec(e['coords'])['name']} ({e['tier']})" for e in self.atlas.s.values() if e['key'] in self.visited))
        self.out("journal", "\n".join(lines))

    def do_move(self, a):
        dest = a.get("destination", "none")
        if dest not in self.spec["locations"]:
            self.out("sys", "Go where? Places: " + ", ".join(self.spec["locations"]) + ". To leave the settlement, use /travel <direction>.")
            return
        if dest == self.player["location"]:
            named = [self.npc_name(x) for x in self.present() if self.npc_name(x).split()[0].lower() in a.get("speech", "").lower().split() or self.npc_name(x).split()[0].lower() in self.transcript[-2].get("text", "").lower().split()]
            self.out("sys", (f"{named[0]} is right here; just talk to them." if named else "You are already here."))
            return
        self.leave()
        self.advance_minutes(60)
        self.out("sys", f"You walk to {self.loc_name(dest)}.")
        self.enter(dest)

    def do_travel(self, a):
        d = (a.get("direction") or "none").lower()
        roads = self.road_dirs()
        if d not in roads:
            # maybe a known settlement name
            for dd, r in roads.items():
                if self.atlas.key(r["to"]) in self.visited and self.atlas.spec(r["to"])["name"].lower() == d:
                    d = dd
            if d not in roads:
                self.out("sys", "Travel where? Roads: " + ", ".join(f"{k} ({r['days']}d)" for k, r in roads.items()))
                return
        road = roads[d]
        self.leave()
        origin = self.here
        origin_name, origin_world = self.spec["name"], self.world
        self.atlas.leave(origin)
        self.out("sys", f"You take the {d} road out of {origin_name}: {road['days']} day(s) through {road['through']} country.")
        # the days on the road: global time passes, every known settlement (the origin included) settles as warm tier,
        # i.e. numerically with template facts; nothing is narrated because nobody perceives it
        for i in range(road["days"]):
            self.atlas.day += 1
            self.player["money"] = max(0, self.player["money"] - FOOD_PER_DAY)
            warm = self.atlas.new_day(None)
            for k, evs in warm.items():
                self.instantiate_events(evs, self.atlas.s[k]["world"])
            self.check_news(origin_world)
            day = self.atlas.day
            safety = self.atlas.pressure(origin, day)["road_safety"]
            if W._h(self.atlas.seed, "robbed", self.key, day) < (1 - safety) * 0.4 and self.player["money"] > 5:
                lost = self.player["money"] // 3
                self.player["money"] -= lost
                self.out("sys", f"Day {day}: armed men stop you on the road and take {lost} coins.")
                fid = f"robbed_{day}"
                self.add_fact(fid, f"A traveler was robbed on the {d} road out of {origin_name} on day {day}.", f"The {d} road out of {origin_name} has robbers on it.", origin_world["spec"]["square"], [], "robbery", origin_world, day)
                self.learn("player", fid)
        # arrive
        dest = tuple(road["to"])
        first_time = self.atlas.key(dest) not in self.visited
        self.atlas.ensure(dest)
        away_days = self.atlas.day - self.atlas.entry(dest)["last_visit_day"]
        catch = self.atlas.wake(dest) if self.atlas.entry(dest)["world"] is None else []
        self.here = dest
        self.atlas.set_hot(dest)
        self.world["time"] = {"day": self.atlas.day, "hour": 8}
        self.sync_locations()
        self.player["worked_today"] = False
        self.rumors_today = 0
        if first_time:
            self.visited[self.key] = self.day
            self.init_worlds[self.key] = copy.deepcopy(self.world)
        self.ensure_lore()
        Q.main_arrival_fact(self)
        self.instantiate_events(catch)   # narrated ones use the LLM; the rest are template facts; everyone here knows them
        self.macro_news(self.world, self.atlas.entry(dest)["news_month"], self.day // 30)
        self.atlas.entry(dest)["news_month"] = self.day // 30
        self.carry_rumors(origin_world, origin_name)
        reg = self.atlas.region_of(dest)
        self.out("sys", f"--- Day {self.day}, 08:00. You arrive in {self.spec['name']}, a {self.spec['size']} of {reg['name']}" +
                 (f", after {away_days} days away." if not first_time else "."))
        self.enter(self.spec["square"])
        about = self.people_about(self.spec["square"])
        if about and not self.transcript[-1]["text"].endswith(about):
            self._last_about = about
            self.out("sys", about)

    ROAD_LINES = ["rain for most of a day, then clear skies.", "you share a fire with a tinker who talks of prices and little else.",
                  "the road is empty but for crows.", "a wheel-rutted track, a ford, a night in a barn.", "cold nights; you walk fast to keep warm.",
                  "you pass a shrine with fresh flowers on it.", "a shepherd sells you bread at twice the town price."]

    def carry_rumors(self, origin_world: dict, origin_name: str):
        """The player is the channel between settlements: the loudest recent facts of the place they left travel with
        them as rumors, and their own deeds precede them when they are notorious."""
        recent = sorted((f for f in self.facts.values() if f["place"] == origin_world["spec"]["key"] and f["rumor"] and f["type"] not in ("plan", "news", "festival", "storm", "hearsay", "robbery", "letter")
                         and not f["type"].startswith("deed_") and "traveler" not in f["text"].lower()
                         and self.day - f["day"] <= 20), key=lambda f: (-{"dies": 6, "shop_closes": 5, "shop_reopens": 5, "conscripted": 4, "doing": 0}.get(f["type"], 1), -f["day"]))
        talkers = sorted((nid for nid, x in self.world["npcs"].items() if x["alive"] and not x["away"]), key=lambda i: -self.world["npcs"][i]["sociability"])[:2]
        for f in recent[:2]:
            hid = f"{f['id']}@{self.key}"
            if hid not in self.facts:
                self.facts[hid] = {"id": hid, "day": self.day, "location": self.spec["square"], "place": self.key, "place_name": self.spec["name"],
                                   "npcs": [], "type": "hearsay", "text": f"Hearsay from travelers, about {origin_name}: {f['rumor']}",
                                   "rumor": f"Travelers from {origin_name} say: {f['rumor']}"}
            for nid in talkers:
                self.learn(nid, hid)
            self.rumor_queue.append((hid, ""))
        # the road itself: one line per journey so days on the road are not a blank
        far = [f for f in self.facts.values() if f["type"] == "hearsay" and f["place"] == self.key]
        roadline = self.ROAD_LINES[int(W._h(self.atlas.seed, "road", self.key, self.day) * len(self.ROAD_LINES))]
        if far:
            roadline += f" A carter heading the other way tells you that in {origin_name}, {far[-1]['text'].split(': ', 1)[-1]}"
        if W._h(self.atlas.seed, "forage", self.key, self.day) < 0.3:
            self.player["inventory"]["herbs"] += 1
            roadline += " You gather a bundle of herbs by the wayside (+1 herbs)."
        self.out("sys", "On the road: " + roadline)
        deeds = [f for f in self.facts.values() if (f["type"] == "player_threat" or f["type"].startswith("deed_")) and self.day - f["day"] <= 30]
        for f in deeds[-2:]:
            for nid in talkers[:1]:
                self.learn(nid, f["id"])

    def do_wait(self, a):
        before = set(self.present())
        self.advance_minutes(60)
        self.minutes = 0
        after = set(self.present())
        came = [self.npc_name(x) for x in after - before]
        left = [self.npc_name(x) for x in before - after]
        bits = []
        if came:
            bits.append(", ".join(came) + (" arrive" if len(came) > 1 else " arrives"))
        if left:
            bits.append(", ".join(left) + (" leave" if len(left) > 1 else " leaves"))
        self.out("sys", f"An hour passes ({self.hour:02d}:00)." + ((" " + "; ".join(bits) + ".") if bits else (" " + self.EMPTY_LINES[0] if not after else "")))

    def do_endturn(self, a):
        """End the turn on purpose: time runs to the next hour that is a multiple of three (one to three hours)."""
        before = set(self.present())
        n = 0
        while n == 0 or self.hour % T.TURN_HOURS:
            self.advance_hour(); n += 1
        self.minutes = 0
        after = set(self.present())
        came = [self.npc_name(x) for x in after - before]
        left = [self.npc_name(x) for x in before - after]
        bits = []
        if came:
            bits.append(", ".join(came) + (" arrive" if len(came) > 1 else " arrives"))
        if left:
            bits.append(", ".join(left) + (" leave" if len(left) > 1 else " leaves"))
        self.out("sys", f"You let the time pass until {self.hour:02d}:00 ({n} hour{'s' if n > 1 else ''})." + ((" " + "; ".join(bits) + ".") if bits else ""))

    def do_work(self, a):
        loc = self.player["location"]
        L = self.world["locations"][loc]
        if L["type"] != "work" or L["open_state"] != "open" or not 6 <= self.hour < 15:
            self.out("sys", "There is no work to be had here now.")
            return
        if self.player["worked_today"]:
            self.out("sys", "You have already done a shift today.")
            return
        if self.player.get("injured_until", -1) >= self.day:
            self.out("sys", "You are too hurt to work today.")
            return
        self.player["money"] += 6
        self.player["worked_today"] = True
        Q.note_shift(self, loc)
        self.out("sys", f"You labor at {self.loc_name(loc)} for four hours and earn 6 coins.")
        for nid in self.present():
            self._rel(nid, 1, "worked alongside")

    def do_sleep(self, a):
        loc = self.player["location"]
        inn = self.spec["inn"]
        if inn and loc == inn and self.player["room_day"] != self.day and self.world["locations"][inn]["open_state"] == "open":
            if self.player["money"] >= self.price("room"):
                self._pay("room")
            else:
                self.out("sys", "You cannot afford a room and doze in the common room instead.")
        elif loc != inn:
            L = self.world["locations"][loc]
            if L["type"] in ("public", "work") and self.player["money"] > 6 and W._h(self.atlas.seed, "nightthief", self.key, loc, self.day) < 0.08 * (2 - self.world["pressure"]["road_safety"]):
                lost = max(2, self.player["money"] // 4)
                self.player["money"] -= lost
                self.out("sys", f"You find a corner at {self.loc_name(loc)} and sleep badly. In the morning your purse is lighter by {lost}c: someone went through it while you slept.")
            else:
                lines = ["You find a corner at {p} and sleep badly.", "You doze at {p}, waking at every noise.", "A cold night at {p}; you sleep in snatches.", "You bed down at {p} with your pack for a pillow."]
                self.out("sys", lines[int(W._h(self.atlas.seed, "sleepline", self.key, self.day) * len(lines))].format(p=self.loc_name(loc)))
        self.leave()
        n = 0
        self.asleep = True
        try:
            while not (self.hour == 6 and n > 0) and n < 30:
                self.advance_hour(); n += 1
        finally:
            self.asleep = False
        self.minutes = 0
        self.out("sys", f"--- Day {self.day}, 06:00. You wake. ---")
        self.enter(loc)

    def do_rest(self, a):
        days = max(1, min(30, int(a.get("amount") or 1)))
        loc = self.player["location"]
        before = set(self.player["known_facts"])
        self.leave()
        for i in range(days):
            n = 0
            self.asleep = True
            try:
                while not (self.hour == 6 and n > 0) and n < 30:
                    self.advance_hour(); n += 1
            finally:
                self.asleep = False
            self.minutes = 0
            self.changes_since(loc)   # perceive what happened here while resting (facts land in the journal)
        heard = []
        while self.rumor_queue and len(heard) < 2:
            fid, prefix = self.rumor_queue.pop(0)
            if fid in self.facts and fid not in self.player["known_facts"]:
                self.learn("player", fid); heard.append(prefix + self.facts[fid]["rumor"])
        learned = [self.facts[f] for f in self.player["known_facts"] if f not in before and f["id"] not in [] ] if False else [self.facts[f] for f in self.player["known_facts"] if f not in before]
        self.out("sys", f"--- You rest {days} day(s) at {self.loc_name(loc)}. Day {self.day}, 06:00. ---" +
                 ("".join(f"\n  day {f['day']}: {f['text']}" for f in learned[-6:] if f["rumor"] not in heard) if learned else "") +
                 ("".join(f"\n  You hear: {h}" for h in heard)) + ("" if learned or heard else "\n  Quiet days; nothing you noticed happened here."))
        self.enter(loc)

    def _pay(self, item, quiet: bool = False) -> bool:
        price = self.price(item)
        shop = self.spec["items"][item]["shop"]
        if self.player["money"] < price:
            if not quiet:
                self.out("sys", f"You cannot afford the {item} ({price}c).")
            return False
        self.player["money"] -= price
        if "cash" in self.world["locations"][shop]:
            self.world["locations"][shop]["cash"] += price
        elif self.world["locations"][shop].get("owner"):
            self.world["npcs"][self.world["locations"][shop]["owner"]]["money"] += price
        if item == "room":
            self.player["room_day"] = self.day
        else:
            self.player["inventory"][item] += 1
        if not quiet:
            self.out("sys", f"You pay {price}c for the {item}. You have {self.player['money']}c left.")
        return True

    def do_sell(self, a):
        item = (a.get("item") or "none").strip()
        buyer, sellable = self.buyer_here()
        if not buyer:
            self.out("sys", "Nobody here is buying right now." if not self.world["locations"][self.player["location"]].get("owner") else "The keeper is not at the counter.")
            return
        if item not in sellable:
            self.out("sys", (f"{self.npc_name(buyer)} buys: " + ", ".join(f"{it} {self.sell_price(it)}c" for it in sellable) + ".") if sellable else f"{self.npc_name(buyer)} has no use for what you carry.")
            return
        p = self.sell_price(item)
        n_sell = max(1, min(int(a.get("amount") or 1), self.player["inventory"][item]))
        self.player["inventory"][item] -= n_sell
        self.player["money"] += p * n_sell
        self.world["npcs"][buyer]["money"] = max(0, self.world["npcs"][buyer]["money"] - p * n_sell)
        self.out("sys", f"You sell {n_sell} {item} for {p * n_sell}c. You have {self.player['money']}c.")
        self.trade_line(buyer, "sell", item, n_sell)

    def do_buy(self, a):
        item = (a.get("item") or "none").strip()
        loc = self.player["location"]
        L = self.world["locations"][loc]
        here = self.items_here(loc)
        if item not in self.spec["items"] or self.spec["items"][item]["shop"] != loc:
            shops = sorted({v["shop"] for v in self.spec["items"].values()})
            self.out("sys", (f"For sale here: " + ", ".join(f"{i} {self.price(i)}c" for i in here) + ".") if here else
                     "Nothing is sold at this spot. Goods are sold at: " + ", ".join(self.loc_name(s) for s in shops) + ".")
            if here and L.get("owner") in self.present():
                self.npc_reply(L["owner"], "ask", a.get("speech") or "(asks what is for sale)", "wares")
            return
        if L["open_state"] != "open" or not 6 <= self.hour < 18:
            self.out("sys", f"{self.loc_name(loc)} is closed.")
            return
        owner = L.get("owner")
        if not owner:
            self.out("sys", "There is no stall keeper here.")
            return
        if owner not in self.present():
            self.out("sys", f"Nobody is minding the counter; {self.npc_name(owner)} is not here.")
            return
        if self.world["npcs"][owner]["rel_player"] <= -4:
            self.out("sys", f"{self.npc_name(owner)} refuses to serve you.")
            self.trade_line(owner, "refuse", item, 0)
            return
        n_buy = 1 if item == "room" else max(1, min(10, int(a.get("amount") or 1)))
        bought = 0
        for _ in range(n_buy):
            if not self._pay(item, quiet=bought > 0):
                break
            bought += 1
        if bought > 1:
            self.out("sys", f"You buy {bought} {item} in all. You have {self.player['money']}c left.")
        last = getattr(self, "_last_buy", None)
        if bought and last != (owner, self.day, self.hour):   # one keeper's line per visit, not one per item
            self._last_buy = (owner, self.day, self.hour)
            self.trade_line(owner, "buy", item, bought)

    TRADE_LINES = {
        "buy": ["{name} wraps the {item} and takes your coin without a word.", "{name} counts your coppers twice, then hands over the {item}.",
                "{name} nods and passes you the {item}. \"Anything else?\"", "{name} takes your coin. \"Fair price, that.\""],
        "sell": ["{name} turns the {item} over once and pays you.", "{name} pays without haggling and sets the {item} behind the counter.",
                 "{name} weighs the {item} in one hand and counts out your coin."],
        "refuse": ["{name} looks at you and says nothing; the {item} stays where it is.", "{name} folds both arms. \"Not to you.\""],
    }

    def trade_line(self, nid: str, kind: str, item: str, n: int) -> None:
        """A purchase is a transaction the rules already settled: the keeper's line is a template, not an LLM call
        (the model used to muddle prices, tasks and rooms in these one-liners)."""
        pool = self.TRADE_LINES[kind]
        what = item if n <= 1 else f"{n} {item}"
        line = pool[int(W._h(self.atlas.seed, "trade", self.key, nid, self.day, self.hour, item) * len(pool))].format(name=self.npc_name(nid), item=what)
        self.out("npc", line, npc=nid, tone="neutral", template=True)

    def do_give(self, a):
        t = self._target(a)
        if not t:
            return
        item, amt = (a.get("item") or "none").strip(), int(a.get("amount") or 0)
        n = self.world["npcs"][t]
        if item != "coins" and self.player["inventory"].get(item, 0) <= 0:   # 'letter' -> 'letter for X', prefer one addressed to this person
            cands = [k for k, v in self.player["inventory"].items() if v > 0 and item.lower() in k.lower()]
            cands.sort(key=lambda k: n["name"].lower() not in k.lower())
            if cands:
                item = cands[0]
        if item.startswith("letter for"):
            if any(q["status"] == "open" and q["type"] == "deliver" and q["target"] == t and q["target_place"] == self.key and q["item"] == item for q in self.player["quests"]):
                self.out("sys", f"You hand {n['name']} the {item}.")
                self.npc_reply(t, "give", a.get("speech") or "(hands over the letter)", None)   # the task check inside the reply pays out
                return
            self.out("sys", f"That {item} is not for {n['name']}; you keep it.")
            return
        if item == "coins" and amt > 0:
            if self.player["money"] < amt:
                self.out("sys", "You do not have that much.")
                return
            self.player["money"] -= amt; n["money"] += amt
            self.out("sys", f"You give {amt} coins to {n['name']}.")
            self._rel(t, 2 if amt >= 5 else 1, "gift of coins")
        elif self.player["inventory"].get(item, 0) > 0:
            fetch = next((q for q in self.player["quests"] if q["status"] == "open" and q["type"] == "fetch" and q["giver"] == t and q["giver_place"] == self.key and q["item"] == item), None)
            if fetch:   # part of a task: hand over as many as they asked for
                k = min(fetch["count"] - fetch.get("got", 0), self.player["inventory"][item])
                self.player["inventory"][item] -= k
                fetch["got"] = fetch.get("got", 0) + k
                self.out("sys", f"You hand {n['name']} {k} {item}" + (f" ({fetch['got']}/{fetch['count']} so far)." if fetch["got"] < fetch["count"] else "."))
                self._handover = f"{k} {item} toward the {fetch['count']} you asked for ({fetch['got']}/{fetch['count']} received)" if fetch["got"] < fetch["count"] else None
                self.npc_reply(t, "give", a.get("speech") or f"(hands over {item})", None)
                self._handover = None
                return
            self.player["inventory"][item] -= 1
            self.out("sys", f"You give {n['name']} " + ("some " if item.endswith("s") else "a ") + f"{item}.")
            self._rel(t, VERB_DELTA["give"], f"gift of {item}")
        else:
            self.out("sys", "You have nothing like that to give.")
            return
        if n["mood"] in ("sad", "anxious", "angry"):
            n["mood"] = "calm"
        self.npc_reply(t, "give", a.get("speech") or f"(gives {item if item != 'coins' else str(amt) + ' coins'})", None)

    def do_help(self, a):
        t = self._target(a)
        if not t:
            return
        n = self.world["npcs"][t]
        self._rel(t, VERB_DELTA["help"], "offered help")
        effect = ""
        if n["occupation"] == "unemployed":
            for th in self.world["threads"]:
                if th["type"] == "seeks_work" and th["npc"] == t and th["status"] == "open":
                    th["opened_day"] -= 2
                    effect = " Your word will help in the search for work."
        self.out("sys", f"You offer {n['name']} your help.{effect}")
        self.npc_reply(t, "help", a.get("speech") or "(offers help)", None)

    def do_insult(self, a):
        self._provoke(a, "insult")

    def do_threaten(self, a):
        self._provoke(a, "threaten")

    def _provoke(self, a, verb):
        t = self._target(a)
        if not t:
            return
        n = self.world["npcs"][t]
        self._rel(t, VERB_DELTA[verb], verb)
        n["mood"] = "angry"
        for w in self.present():
            if w != t:
                self._rel(w, -1, f"witnessed {verb}")
        self.out("sys", f"You {verb} {n['name']}. " + ("Others here take note." if len(self.present()) > 1 else ""))
        if verb == "threaten" and n["rel_player"] <= -5:
            fid = f"threat_{t}_{self.day}"
            self.add_fact(fid, f"A traveler threatened {n['name']} at {self.loc_name(self.player['location'])} in {self.spec['name']} on day {self.day}.",
                          f"A stranger has been threatening {n['name']} over in {self.spec['name']}.", self.player["location"], [t] + [w for w in self.present() if w != t], "player_threat")
            self.learn("player", fid)
            self.player["deeds"].append(fid)
        self.npc_reply(t, verb, a.get("speech") or f"({verb}s you)", None)

    def do_talk(self, a):
        t = self._target(a)
        if not t:
            return
        if a.get("topic") in self.world["npcs"]:
            self.npc_reply(t, "ask", a.get("speech") or f"(asks about {a['topic']})", a["topic"])
            return
        self.npc_reply(t, "talk", a.get("speech") or "(greets you)", None)

    def do_ask(self, a):
        t = self._target(a)
        if not t:
            return
        topic = a.get("topic", "none")
        self.npc_reply(t, "ask", a.get("speech") or f"(asks about {topic})", topic)

    def _rel(self, nid: str, delta: int, why: str):
        n = self.world["npcs"][nid]
        cap = 3
        room = cap - abs(n["rel_player_today"]) if (delta > 0) == (n["rel_player_today"] >= 0) else cap
        d = max(-room, min(room, delta))
        n["rel_player"] = max(-10, min(10, n["rel_player"] + d))
        n["rel_player_today"] += d
        self.transcript.append({"day": self.day, "hour": self.hour, "kind": "rel", "npc": nid, "delta": d, "why": why, "now": n["rel_player"]})

    # ---------------------------------------------------------- the flesh layer: lore and biographies
    def lore_roster(self) -> set[str]:
        roster = {x["name"] for x in self.world["npcs"].values()} | {x["name"].split()[0] for x in self.world["npcs"].values()} | {x["name"].split()[-1] for x in self.world["npcs"].values()}
        roster |= {self.spec["name"]} | {w for v in self.spec["locations"].values() for w in v["name"].title().split()}
        roster |= {w for f in self.atlas.macro.factions for w in f["name"].title().split()} | {w for w in self.atlas.region_of(self.here)["name"].title().split()}
        roster |= {w for r in self.atlas.roads(self.here) for w in self.atlas.spec(r["to"])["name"].split()} | {w for e in self.atlas.s.values() for w in e["spec"]["name"].split()}
        roster |= {w for x in self.world["npcs"].values() if x.get("bio") and x["bio"].get("absent") for w in x["bio"]["absent"]["name"].split()}
        roster |= {w for w in self.atlas.region_of(self.here).get("faith", "").title().split()} | {self.theme["world_name"]} | set(self.theme["world_name"].split())
        roster |= {w for r in gen.REGION_A for w in r.title().split()}   # a far origin is always one of the world's region names
        return roster

    def ensure_lore(self):
        """A settlement's remembered past: rule skeleton, phrased once by the LLM on first perception, validated, kept."""
        if self.world.get("lore") or not self.flags["flesh"]:
            return
        skel = LO.settlement_skeleton(self.atlas.seed, self.spec, self.atlas.region_of(self.here))
        roster = self.lore_roster()
        out, ok = self.call("lore", self.system(LO.SYSTEM_LORE), LO.settlement_user(skel, self.spec), LO.settlement_schema(skel),
                            lambda o: LO.validate_settlement(o, skel, self.spec, roster), lambda: LO.settlement_fallback(skel, self.spec), max_tokens=500, retries=1)
        self.world["lore"] = {"founding": out["founding"].strip(), "history": LO.history_of(out, skel), "landmark": out["landmark"].strip(), "oldest": (skel["history"][-1]["ago"] if skel["history"] else "twelve years ago"),
                              "landmark_place": skel["landmark"]["place"], "custom": out["custom"].strip(), "saying": out["saying"].strip(), "authored": ok}
        self.transcript.append({"day": self.day, "hour": self.hour, "kind": "lore", "place": self.key, "lore": self.world["lore"], "accepted": ok})

    def ensure_bio(self, nid: str):
        """A person's story: skeleton from the rules (origin, want, fear, secret bound to real neighbours, opinions with the
        relationships' sign), phrased once by the LLM the first time the player talks to them."""
        n = self.world["npcs"][nid]
        if n.get("bio") or not self.flags["flesh"]:
            return
        self.ensure_lore()
        neighbours = [self.atlas.spec(r["to"])["name"] for r in self.atlas.roads(self.here)]
        local = self.atlas.region_of(self.here)["name"]
        pool = [r for r in gen.REGION_A if r != local] or ["a far country"]
        far = pool[int(W._h(self.atlas.seed, "farregion", self.key, nid) * len(pool))]
        over = None
        m = getattr(self, "main", None)
        if m and nid == m["target"]:
            over = {"origin": "neighbour", "origin_place": self.atlas.origin_spec["name"], "years": "since last month"}
        skel = LO.npc_skeleton(self.atlas.seed, self.world, nid, neighbours, far, over)
        other = None
        ab = skel["secret"].get("about")
        if ab and self.world["npcs"][ab].get("bio"):
            ob = self.world["npcs"][ab]["bio"]
            other = ob["opinions"].get(nid) or (ob["secret"]["text"] if ob["secret"].get("about") == nid else None)
        roster = self.lore_roster()
        out, ok = self.call("bio", self.system(LO.SYSTEM_BIO), LO.npc_user(skel, self.world, self.world["lore"], gen.quirks_of(self.atlas.seed, self.key, nid), other),
                            LO.npc_schema(skel), lambda o: LO.validate_npc(o, skel, self.world, roster), lambda: LO.npc_fallback(skel, self.world, self.world["lore"]),
                            max_tokens=450, retries=2)
        n["bio"] = LO.apply_bio(skel, out)
        n["bio"]["authored"] = ok
        if n["bio"]["secret"]["kind"] == "plan_to_leave" and nid not in self.world.setdefault("departures", {}):
            to = neighbours[int(W._h(self.atlas.seed, "leaveto", self.key, nid) * len(neighbours))] if neighbours else far
            self.world["departures"][nid] = {"day": self.day + 14, "to": to}
        self.transcript.append({"day": self.day, "hour": self.hour, "kind": "bio", "npc": nid, "name": n["name"], "bio": n["bio"], "accepted": ok})

    def rule_opinion(self, nid: str, o: str) -> str:
        """A one-line stance from the numbers when nobody authored an opinion: relationship value, kinship, shared workplace or home."""
        n, x = self.world["npcs"][nid], self.world["npcs"][o]
        v = n["relationships"].get(o, 0)
        kin = next((rel for k, rel in W.kin_of(self.world, nid) if k == o), None)
        if kin:
            return f"they are {kin}; family comes first"
        if v <= -3:
            return f"you have a grudge against them and say so when asked"
        if v >= 3:
            return f"a close friend; you speak well of them"
        if n["workplace"] and n["workplace"] == x["workplace"]:
            return f"you work beside them every day at {self.loc_name(n['workplace'])}; you know their habits well"
        if n["home"] == x["home"]:
            return f"a neighbour from your own lane; you see them most days"
        return f"you know them as the {x['occupation']}; nothing between you beyond nods and trade, but you have a view of their work" if x["workplace"] else f"you know them by sight; you have a view of how they carry themselves"

    def ensure_env(self, lid: str) -> dict:
        """A place's fixed look: rule skeleton (material, age, fixtures, air), phrased once by the LLM on first sight, kept."""
        if not self.flags.get("env", True):
            return None
        envs = self.world.setdefault("env", {})
        if lid in envs:
            return envs[lid]
        sk = EV.place_skeleton(self.atlas.seed, self.spec, lid, self.world.get("lore"))
        sk["flavor"] = self.spec["locations"][lid]["flavor"]
        cond = EV.condition_of(self.world, lid)
        roster = {x["name"].split()[0] for x in self.world["npcs"].values()} | {x["name"].split()[-1] for x in self.world["npcs"].values()}
        out, ok = self.call("place", self.system(EV.SYSTEM_PLACE), EV.place_user(sk, cond), EV.place_schema(), lambda o: EV.validate_place(o, sk, roster),
                            lambda: EV.place_fallback(sk, cond), max_tokens=220, retries=1)
        fx = out["fixtures"].strip()
        fx = (fx[:1].upper() + fx[1:]).rstrip(".,;") + "." if fx else fx
        envs[lid] = {"skeleton": sk, "look": out["look"].strip(), "fixtures": fx, "air": out["air"].strip(), "authored": ok}
        self.transcript.append({"day": self.day, "hour": self.hour, "kind": "env", "place": self.key, "loc": lid, "env": envs[lid], "accepted": ok})
        return envs[lid]

    def favors_for(self, nid: str) -> int:
        return sum(1 for q in self.player["quests"] if q.get("giver") == nid and q["status"] == "done")

    # ---------------------------------------------------------- NPC dialogue operator
    def npc_reply(self, nid: str, verb: str, speech: str, topic: str | None, refused: bool = False):
        n = self.world["npcs"][nid]
        self.ensure_bio(nid)
        bio = n.get("bio")
        s = self.session
        s["spoke_with"].append(nid)
        s["dialogue"][nid].append(["traveler", f"[{verb}] {speech}"])
        facts = self.facts_known_by(nid, topic) if verb == "ask" else self.facts_known_by(nid)[:3]
        m0 = getattr(self, "main", None)
        if m0 and m0["status"] == "open" and (m0["name"].split()[0].lower() in (speech or "").lower() or topic == m0["target"]):
            clues = [self.facts[f] for f in n["knows"] if f in self.facts and self.facts[f]["type"] == "clue"]
            facts = clues + [f for f in facts if f["type"] != "clue"]
            if not clues:
                facts = facts[:2]
        completed = Q.check_progress(self, nid)
        found = Q.check_main(self, nid)
        offered = None
        wants_work = verb == "help" or (verb == "ask" and topic == "work") or any(k in speech.lower() for k in ("work for", "any work", "job", "task", "errand", "need help", "help you", "can i help"))
        if wants_work and not completed:
            offered = Q.make_quest(self, nid)
            if offered:
                self.player["quests"].append(offered)
        if not offered and n.get("pending_ask"):
            offered = next((q for q in self.player["quests"] if q["id"] == n["pending_ask"] and q["status"] == "open"), None)
            n["pending_ask"] = None
        wp = n["workplace"]
        owned_now = [l for l, info in self.spec["locations"].items() if info.get("owner") == nid]
        if n["occupation"] == "unemployed":
            job = "out of work" + (f"; you used to run {self.loc_name(wp)}, which went broke and closed" if wp and self.world["locations"][wp]["type"] == "shop" else "")
        elif owned_now and wp == owned_now[0]:
            job = f"owner of {self.loc_name(wp)}" if self.world["locations"][wp]["type"] == "shop" else f"{n['occupation']} with a stall at {self.loc_name(wp)}"
        elif wp:
            job = f"{n['occupation']} at {self.loc_name(wp)}"
        else:
            job = n["occupation"]
        kin_desc = "; ".join(f"{self.npc_name(k)} is {rel}" for k, rel in W.kin_of(self.world, nid))
        ctx = {"you": {"name": n["name"], "job": job, "mood": n["mood"], "money": "poor" if n["money"] < 60 else "comfortable" if n["money"] < 150 else "well off",
                       "home": self.loc_name(n["home"]), "who_you_are": {"name": n["name"], "trade": job, "family": kin_desc or "none here", "home": self.loc_name(n["home"])}},
               "place": f"{self.loc_name(self.player['location'])} in {self.spec['name']}", "day": self.day, "hour": f"{self.hour:02d}:00",
               "the_traveler": {"relationship": rel_label(n["rel_player"]), "what_you_remember_of_them": n["player_memory"][-3:] or ["you have never met"]},
               "others_present": [self.npc_name(x) for x in self.present() if x != nid],
               "what_you_know": [{"id": f["id"], "day": f["day"], "fact": f["text"]} for f in facts] + self.standing_facts(nid),
               "conversation_so_far": s["dialogue"][nid][-7:-1],
               "the_traveler_now": {"does": verb, "says": speech, "asks_about": (self.topic_name(topic) if verb == "ask" else None)}}
        did_lately = [str(x) for x in n.get("log", [])[-3:]]     # written by the turn updates (turns.py); absent without them
        if n.get("intent"):
            ctx["you"]["your_intent"] = n["intent"]
        if did_lately:
            ctx["you"]["what_you_did_lately"] = did_lately
        sp = (speech or "").lower()
        personal = verb == "talk" or topic in ("self", "family", "none", None) or re.search(r"\b(you|your|yourself|worr|troubl|secret|past|story|life|dream|want|afraid|fear|hope)\b", sp)
        if bio:
            said_story = s.setdefault("story_said", {}).setdefault(nid, set())
            story = {k: bio[k] for k in ("origin", "want", "fear") if k not in said_story}
            if story:
                ctx["you"]["your_story"] = story
            if bio.get("remember") and (re.search(r"\b(past|history|old days|remember|years ago|happened here|story of|founded|how long)\b", sp) or topic == "news"):
                ctx["you"]["you_remember"] = bio["remember"]
        lore = self.world.get("lore")
        if lore and (topic in self.spec["locations"] or re.search(r"\b(town|village|hamlet|place|here|history|old days|story|founded|custom|landmark|saying)\b", sp)) and verb in ("ask", "talk"):
            ctx["town"] = {"founding": lore["founding"], "past": lore["history"], "landmark": lore["landmark"], "custom": lore["custom"], "saying": lore["saying"]}
        mentioned = set()
        if topic in self.world["npcs"] and topic != nid:
            mentioned.add(topic)
        for oid, o in self.world["npcs"].items():
            if oid != nid and o["name"].split()[0].lower() in speech.lower().split():
                mentioned.add(oid)
        if mentioned:
            ctx["people_mentioned"] = [{"name": self.npc_name(o),
                                       "who": (f"{self.world['npcs'][o]['occupation']} at {self.loc_name(self.world['npcs'][o]['workplace'])}" if self.world['npcs'][o]['workplace'] else self.world['npcs'][o]['occupation'])
                                              + ("; they have died" if not self.world['npcs'][o]['alive'] else "; they have left the settlement" if self.world['npcs'][o]['away'] else ""),
                                       "how_you_feel_about_them": npc_rel_label(n["relationships"].get(o, 0)),
                                       "your_opinion": (bio or {}).get("opinions", {}).get(o) or self.rule_opinion(nid, o),
                                       "family": next((f"they are {rel}" for k, rel in W.kin_of(self.world, nid) if k == o), "none")} for o in sorted(mentioned)]
        fam = [f"{self.npc_name(k)} is {rel}" + ("" if self.world["npcs"][k]["alive"] else " (dead)") for k, rel in W.kin_of(self.world, nid)]
        if fam:
            ctx["you"]["family"] = fam
        if refused:
            ctx["you"]["note"] = "You refuse to serve this traveler because of how they have treated you."
        mind = self.on_your_mind(nid)
        first_reply = not s["dialogue"][nid][:-1]
        said_mind = s.setdefault("mind_said", set())
        if mind and nid not in said_mind and (first_reply or (verb == "ask" and topic in ("news", "self", "none", None)) or verb == "talk"):
            ctx["you"]["on_your_mind"] = mind
            said_mind.add(nid)
        if first_reply or (verb == "ask" and topic == "self"):
            ctx["you"]["small_things_about_you"] = gen.quirks_of(self.atlas.seed, self.key, nid)
        confide = None
        if bio and not first_reply and verb in ("talk", "ask") and LO.secret_open(n, self.favors_for(nid)) and (personal or topic == bio["secret"].get("about") or any(k in mentioned for k in [bio["secret"].get("about")])):
            confide = bio["secret"]["text"]
            ctx["you_could_confide"] = confide
        ctx["people_in_town"] = [f"{x['name']}, {x['occupation']}" + (f" at {self.loc_name(x['workplace'])}" if x["workplace"] else "") + f", lives at {self.loc_name(x['home'])}"
                                 for oid, x in self.world["npcs"].items() if oid != nid and x["alive"] and not x["away"]][:18]
        ctx["places_in_town"] = [v["name"] for v in self.spec["locations"].values()]
        ctx["nearby_settlements"] = [f"{self.atlas.spec(r['to'])['name']} ({self.atlas.spec(r['to'])['size']}): {r['days']} day(s) {d} by road through {r['through']} country" for d, r in self.road_dirs().items()]
        if topic == "wares" or (verb == "buy"):
            ctx["your_wares"] = [f"{it} {self.price(it)}c" for it in self.items_here(self.player["location"])] or ["nothing"]
        if topic == "roads":
            ctx["roads_out"] = [f"{d}: {r['days']} days through {r['through']} country" for d, r in self.road_dirs().items()]
        if s["dialogue"][nid][:-1]:
            ctx["you"]["already_greeted"] = True
        if verb in ("buy", "sell"):
            ctx["the_traveler_now"]["note"] = "a purchase: answer in one short sentence about the goods or the coin, nothing else"
        if offered:
            ctx["you_ask_the_traveler_to"] = {"task": offered["text"], "you_will_pay": f"{offered['reward']} coins", "by_day": offered["deadline"]}
            if offered.get("type") == "message" and offered.get("target") in self.world["npcs"]:
                ctx["you_ask_the_traveler_to"]["because"] = f"{self.npc_name(offered['target'])} ought to hear it, and you cannot leave your work to carry it yourself"
            elif bio:
                ctx["you_ask_the_traveler_to"]["because"] = bio["want"]
        if completed:
            ctx["the_traveler_just_did_for_you"] = [q["text"] + (f" (they report: {q['report']})" if q.get("report") else "") for q in completed]
        if getattr(self, "_handover", None):
            ctx["the_traveler_just_gave_you"] = self._handover
        if found:
            ctx["you"]["note"] = f"The traveler is {found['rel'].replace('your ', 'your own ')} from {self.atlas.origin_spec['name']} who has come all this way to find you: you are astonished and glad; say why you left and what your life here is like."
        m = getattr(self, "main", None)
        if m and m["status"] == "open" and self.key == m["target_place"] and nid != m["target"] and any(k in (speech or "").lower() for k in (m["name"].split()[0].lower(), "looking for", "stranger")):
            ctx["you_know_this"] = f"{m['name']} lives here now; they work at {self.loc_name(self.world['npcs'][m['target']]['workplace']) if self.world['npcs'].get(m['target'], {}).get('workplace') else 'odd jobs'} and live at {self.loc_name(self.world['npcs'][m['target']]['home'])}."
        seen_now = [q for q in self.player["quests"] if q["status"] == "open" and q["type"] == "visit" and q["target"] == nid and q.get("seen") and q.get("report")]
        if seen_now and verb in ("talk", "ask"):
            ctx["the_traveler_was_sent_by"] = next((self.npc_name(q["giver"]) for q in seen_now if q["giver"] in self.world["npcs"]), None)
        fact_ids = [f["id"] for f in facts] + [f["id"] for f in self.standing_facts(nid)]
        earlier_lines = {line for who, line in s["dialogue"][nid] if who != "traveler"}
        roster = {x["name"] for x in self.world["npcs"].values()} | {x["name"].split()[0] for x in self.world["npcs"].values()} | {x["name"].split()[-1] for x in self.world["npcs"].values()}
        roster |= {self.spec["name"]} | {w for v in self.spec["locations"].values() for w in v["name"].title().split()}
        roster |= {w for f in self.atlas.macro.factions for w in f["name"].title().split()} | {w for w in self.atlas.region_of(self.here)["name"].title().split()}
        if getattr(self, "main", None):
            roster |= set(self.main["name"].split()) | {self.main["far_name"], self.main["mid_name"]}
        roster |= {e["spec"]["name"] for e in self.atlas.s.values()} | {self.atlas.spec(r["to"])["name"] for r in self.atlas.roads(self.here)}
        roster |= self.lore_roster()

        def validate(o):
            errs = []
            r = o.get("reply", "")
            if words(r) < 5 or words(r) > 85:
                errs.append("bad_reply_length")
            toks_r = set(re.findall(r"[a-z']+", r.lower()))
            earlier_sents = [set(re.findall(r"[a-z']+", x.lower())) for e in earlier_lines for x in re.split(r"(?<=[.!?])\s+", e) if len(x.split()) >= 6]
            for sent in re.split(r"(?<=[.!?])\s+", r):
                ts = set(re.findall(r"[a-z']+", sent.lower()))
                if len(sent.split()) >= 6 and any(len(ts & es) / max(1, len(ts | es)) >= 0.8 for es in earlier_sents):
                    errs.append("repeated_sentence")
                    break
            if r.strip() in earlier_lines or any(len(toks_r & set(re.findall(r"[a-z']+", e.lower()))) / max(1, len(toks_r | set(re.findall(r"[a-z']+", e.lower())))) >= 0.6 for e in earlier_lines):
                errs.append("repeated_line")
            if offered:
                words_needed = [w for w in ((offered.get("item") or "").split() + [(self.npc_name(offered["target"]).split()[0] if offered.get("target") and offered["target"] in self.world["npcs"] else "")]) if w]
                if not any(re.search(r"\b" + re.escape(w) + r"\b", r, re.I) for w in words_needed + ["letter", "bring", "fetch", "carry", "see how", "shift", "errand", "task", "favor", "favour"]):
                    errs.append("task_not_asked")
            if re.search(r"not from (around |round )?here", r, re.I):
                errs.append("origin_tic")
            if (re.match(r"\s*" + re.escape(n["name"]) + r"\s*,", r) or re.match(r"\s*" + re.escape(n["name"]) + r"\b[^:]{0,60}\b(is|says|replies|answers|lives|works|has|gives)\b", r)) and not re.match(r"\s*" + re.escape(n["name"]) + r"\s*:", r):
                errs.append("third_person")
            if "you live at" in r.lower() or re.search(r"\b(trade|family|home)\s*:", r.lower()):
                errs.append("ctx_leak")
            elif bio:   # reciting the private notes word for word instead of speaking from them
                for note in (bio["origin"], bio["want"], bio["fear"]):
                    tn = {w for w in re.findall(r"[a-z']+", note.lower()) if len(w) > 3 and w not in ("your", "you", "have", "that", "this", "with", "from", "about", "because", "would", "which", "been", "were", "than", "them", "they", "what", "when", "will")}
                    if len(tn) >= 8 and len(toks_r & tn) / len(tn) >= 0.8:
                        errs.append("ctx_leak")
                        break
            for f in facts:   # citing a fact is fine, reciting it word for word is not
                tf = set(re.findall(r"[a-z']+", (f["rumor"] or f["text"]).lower()))
                if len(tf) >= 5 and len(toks_r & tf) / max(1, len(tf)) >= 0.85:
                    errs.append("fact_recital")
                    break
            allowed_nums = {str(self.price(it)) for it in self.items_here(self.player["location"])} | {str(self.sell_price(it)) for it in self.player["inventory"] if self.player["inventory"][it] > 0}
            allowed_nums |= {str(r["days"]) for r in self.atlas.roads(self.here)} | {str(self.day), str(self.hour)} | {"1", "2", "3", "4", "5", "6", "7", "10", "12", "20", "30", "100"}
            if offered:
                allowed_nums |= {str(offered["reward"]), str(offered["deadline"]), str(offered["count"])}
            for q in Q.active(self):
                allowed_nums |= {str(q["reward"]), str(q["deadline"]), str(q["count"])}
            allowed_nums |= {str(f["day"]) for f in facts}
            allowed_nums |= set(re.findall(r"\b\d+\b", " ".join(did_lately + [str(n.get("intent") or "")])))   # figures the turn notes gave them
            bad_nums = [x for x in re.findall(r"\b\d+\b", r) if x not in allowed_nums]
            if bad_nums:
                errs.append(f"made_up_number:{bad_nums[0]}")
            toks_s = set(re.findall(r"[a-z']+", (speech or "").lower()))
            if len(toks_s) >= 4 and len(toks_r & toks_s) / max(1, len(toks_r | toks_s)) >= 0.6:
                errs.append("echo")
            outsiders = {w.split()[0] for e in self.atlas.s.values() if e["key"] != self.key for w in [row[1] for row in e["spec"]["npcs"]]}
            if getattr(self, "main", None):
                outsiders.add(self.main["name"].split()[0])
            for oid, o in self.world["npcs"].items():   # claiming not to know a neighbour contradicts people_in_town ("don't know X well" is fine)
                first, last = o["name"].split()[0], o["name"].split()[-1]
                m_d = re.search(r"\b(don'?t|do not|never) (really )?(know|knew|heard of) (who |of |no |any |anyone (called |named )?|no one (called |named )?)?" + re.escape(first) + r"\b( [A-Z][a-z]+)?(?!\s+(very |that |too |so |all that )?well)", r, re.I)
                if oid != nid and m_d:
                    sur = (m_d.group(6) or "").strip()
                    if sur and sur != last:
                        continue   # someone else with the same first name
                    if not sur and first in outsiders:
                        continue   # ambiguous: a known outsider shares the first name (e.g. the person the traveler is looking for)
                    errs.append(f"denies_neighbour:{oid}")
                    break
            for k, rel in W.kin_of(self.world, nid):   # a relative described as a friend/neighbour/stranger is a contradiction
                first = self.npc_name(k).split()[0]
                if re.search(r"\b" + re.escape(first) + r"\b[^.!?]{0,40}\b(friend|neighbou?r|stranger|acquaintance)\b|\b(friend|neighbou?r|stranger|acquaintance)\b[^.!?]{0,40}\b" + re.escape(first) + r"\b", r, re.I):
                    errs.append(f"kin_as_friend:{k}")
            errs += kin_term_errors(r, [(self.npc_name(k).split()[0], rel, n["name"].split()[0]) for k, rel in W.kin_of(self.world, nid)])
            for fid in o.get("mentions_facts", []):
                if fid not in fact_ids:
                    errs.append(f"unknown_fact:{fid}")
            if confide and o.get("confided") and not LO.confide_said(r, confide):
                errs.append("confide_not_said")
            r_task = r   # coins that changed hands in a turn update ("asked Mara for five coins") are history, not an offer of work
            if any("coin" in x for x in did_lately):
                r_task = re.sub(r"\bfor (a few|some|ten|five|twenty) coins\b", "for coins", r, flags=re.I)
            if not offered and not completed and verb != "buy" and re.search(
                    r"\bI('ll| will| can| could)? (pay you|offer you (work|a job|an errand|coin|coins|\d))\b|\b(could|can|would) you (fetch|bring|carry|deliver|find|take|collect|gather) (me |us )?(some|a|an|the|two|three|\d)\b|"
                    r"\b(I|we) (need|want|could use) (someone|somebody)( \w+)? (to|who)\b|\b(I|we) (need|want|could use) (a hand|help) (to|with)\b|\bfor (a few|some|ten|five|twenty) coins\b|\b(there's|there is) (work|a job|a task|an errand) (for you|if you)\b|"
                    r"\bI('d| would) pay (you )?(well|handsomely|good coin)\b|\byou could help me (find|with|by|get|bring)\b|\bI can offer (you )?a (good |fair )?deal if\b", r_task, re.I):
                errs.append("invented_task")
            for q in completed:
                if q.get("item") and not re.search(r"\b" + re.escape(q["item"].split()[0]) + r"s?\b", r, re.I) and any(re.search(r"\b" + re.escape(it) + r"s?\b", r, re.I) for it in self.spec["items"] if it != q["item"] and it not in q["item"]):
                    errs.append(f"task_item_wrong:{q['item']}")
            toks = r.replace("—", " ").split()
            caps = set()
            for i, w in enumerate(toks):
                if i == 0 or toks[i - 1][-1:] in ".!?\"'" or "'" in w or "’" in w:
                    continue
                if w[:1].isupper():
                    caps.add(w.strip(".,!?;:'\""))
            unknown = [c for c in caps if c and c not in roster and c.lower() not in self.spec["locations"] and c not in STOP_WORDS]
            if unknown:
                self.meters["reply"].violations["unknown_proper_noun_soft"] += 1
                self.transcript.append({"day": self.day, "hour": self.hour, "kind": "soft", "npc": nid, "unknown_caps": unknown, "reply": r})
            return errs

        def fb():
            if found:
                qk = gen.quirks_of(self.atlas.seed, self.key, nid)[0]
                return {"reply": f"{self.player['name'].title()}... it is you. I never thought anyone would come all this way. I left because the work here was steady and I meant to write once I had my feet under me; "
                                 f"now I {('work at ' + self.loc_name(n['workplace'])) if n['workplace'] else 'take what work there is'} and I {qk}. Sit down, tell me about home.", "tone": "warm", "mentions_facts": []}
            terse = {"buy": f"{n['name']} takes your coin with a nod.", "sell": f"{n['name']} counts out the coins without a word.",
                     "give": f"{n['name']} accepts it with a short thanks.", "ask": f"{n['name']} has nothing to add to what they said.",
                     "talk": f"{n['name']} nods; they have said their piece for now."}
            return {"reply": terse.get(verb, f"{n['name']} gives you a {n['mood']} look and says little."), "tone": "neutral", "mentions_facts": []}
        out, ok = self.call("reply", self.system(SYSTEM_REPLY), json.dumps(ctx), reply_schema(fact_ids, confide=bool(confide)), validate, fb, max_tokens=220, retries=2)
        tone = out.get("tone", "neutral")
        if bio:   # remember which notes this reply drew on, so the next reply moves on
            rw = set(re.findall(r"[a-z']+", out.get("reply", "").lower()))
            for k in ("origin", "want", "fear"):
                nw = {w for w in re.findall(r"[a-z']+", bio[k].lower()) if len(w) > 3 and w not in ("your", "you", "have", "that", "this", "with", "from", "about", "because", "would", "which", "been", "were", "than", "them", "they", "what", "when", "will")}
                if len(nw) >= 3 and len(rw & nw) / len(nw) >= 0.5:
                    s.setdefault("story_said", {}).setdefault(nid, set()).add(k)
        if tone == "hostile" and verb not in ("insult", "threaten") and n["rel_player"] >= 0 and n["mood"] not in ("angry",):
            tone = "cold"   # a civil question never costs the traveler standing; hostility needs a cause the rules know of
        if tone in ("hostile", "cold") and verb in ("help", "give") and n["rel_player"] >= 0:
            tone = "neutral"   # an offer of help is not met coldly by someone with nothing against the traveler
        s["last_npc"] = nid
        if confide and ok and (out.get("confided") or LO.confide_said(out.get("reply", ""), confide)):
            bio["secret"]["told"] = self.day
            fid = f"secret_{self.key}_{nid}"
            about = bio["secret"].get("about")
            self.add_fact(fid, f"{n['name']} confided to you: {confide}", "", self.player["location"], [nid] + ([about] if about else []), "secret")
            self.learn("player", fid)
            self.transcript.append({"day": self.day, "hour": self.hour, "kind": "confide", "npc": nid, "secret": confide})
            self._rel(nid, 1, "confided")
            fq = Q.followup_secret(self, nid)
            if fq:
                self.player["quests"].append(fq)
                n["pending_ask"] = fq["id"]
        out["reply"] = re.sub(r"^\s*" + re.escape(n["name"]) + r"(,[^:]{0,60})?\s*(says|replies|answers)?\s*:\s*['\"]?", "", out["reply"]).strip().strip("'\"")
        self._rel(nid, TONE_DELTA.get(tone, 0), f"tone:{tone}")
        if tone == "hostile" and n["mood"] in ("calm", "happy"):
            n["mood"] = "angry"
        for fid in out.get("mentions_facts", []):
            if fid in self.facts:
                self.learn("player", fid)
        s["dialogue"][nid].append([n["name"], out["reply"]])
        self.out("npc", f"{n['name']} ({tone}): {out['reply']}", npc=nid, tone=tone, facts=out.get("mentions_facts", []), accepted=ok, world=self.system(""),
                 ctx=ctx, reply=out["reply"])
        if offered:
            how = {"deliver": "find them and talk to them with the letter in your pack", "fetch": f"get the goods, then talk to {n['name']} with them in your pack",
                   "message": "find them and talk to them", "visit": f"talk to them, then come back and talk to {n['name']}", "shift": f"use work there, then talk to {n['name']}"}[offered["type"]]
            self.out("sys", f"[Task] {offered['text']}; reward {offered['reward']}c, by day {offered['deadline']}. How: {how}." + (f" You now carry: {offered['item']}." if offered["type"] == "deliver" else ""))
        for q in completed:
            self.out("sys", f"[Task done] {q['text']}: +{q['reward']}c. You have {self.player['money']}c.")
        if found:
            self.out("sys", f"[Found] {found['name']}, {found['rel']}: the reason you came. They press {found['reward']}c on you for the road. You have {self.player['money']}c.")
            back = Q.followup_letter(self, nid)
            if back:
                self.out("sys", f"[Task] {back['text']}; reward {back['reward']}c, by day {back['deadline']}. You now carry: {back['item']}.")
        self.deliver_rumor()

    def topic_name(self, topic):
        """Topics are ids for the parser; people get their display names before the reply model sees them."""
        if not topic or topic == "none":
            return None
        if topic in self.world["npcs"]:
            return self.npc_name(topic)
        for e in self.atlas.s.values():
            for row in e["spec"]["npcs"]:
                if row[0] == topic:
                    return row[1] + f" (someone from {e['spec']['name']})"
        if topic in self.spec["locations"]:
            return self.loc_name(topic)
        return topic

    def on_your_mind(self, nid: str) -> str | None:
        """One concrete, current thing the rules say this person is preoccupied with (so small talk has content)."""
        n = self.world["npcs"][nid]
        wp = n["workplace"]
        if n["occupation"] == "unemployed":
            return "you have no work and the money is running out"
        if wp and self.world["locations"][wp].get("owner") == nid and self.world["locations"][wp].get("cash", 999) < 40:
            return f"{self.loc_name(wp)} is short of cash and stock this week"
        for k, rel in W.kin_of(self.world, nid):
            kn = self.world["npcs"][k]
            if not kn["alive"]:
                return f"{kn['name']} ({rel}) died recently"
            if kn["away"]:
                return f"{kn['name']} ({rel}) was taken by the levy and you have had no word"
            if kn["ill_until"] >= self.day:
                return f"{kn['name']} ({rel}) is sick in bed"
        cands = []
        feud = [o for o, v in n["relationships"].items() if v <= -4 and self.world["npcs"][o]["alive"]]
        if feud:
            cands.append(f"you are on bad terms with {self.npc_name(feud[0])} (do not go on about it; one remark at most)")
        recent = [self.facts[f] for f in n["knows"] if f in self.facts and self.day - self.facts[f]["day"] <= 4 and self.facts[f]["type"] not in ("plan", "letter")]
        if recent:
            cands.append(f"what happened lately: {recent[-1]['rumor'] or recent[-1]['text']}")
        present_now = set(self.present())
        friends = [o for o, v in n["relationships"].items() if v >= 3 and self.world["npcs"][o]["alive"] and o not in present_now and o != nid]
        if friends and W._h(self.atlas.seed, "friendmind", nid, self.day) < 0.4:
            cands.append(f"you have not seen your friend {self.npc_name(friends[0])} for a few days")
        if n["mood"] == "happy":
            cands.append("things have gone well for you lately")
        if n.get("bio") and W._h(self.atlas.seed, "wantmind", nid, self.day) < 0.35:
            cands.append(f"what you want most: {n['bio']['want']}")
        if cands:
            return cands[int(W._h(self.atlas.seed, "mind", nid, self.day) * len(cands))]
        P = self.world["pressure"]
        if P["war"]:
            return "the war on the border and the levy"
        if P["price"] >= 1.3:
            return "how dear everything has become"
        return None

    # ---------------------------------------------------------- reporting
    def report(self) -> dict:
        tiers = collections.Counter(e["tier"] for e in self.atlas.s.values())
        return {"day": self.day, "hour": self.hour, "settlement": self.spec["name"], "coords": list(self.here),
                "player": {k: (dict(v) if isinstance(v, collections.Counter) else v) for k, v in self.player.items()},
                "ops": {k: m.summary() for k, m in self.meters.items()},
                "facts": len(self.facts), "rumors_pending": len(self.rumor_queue),
                "health": W.world_health(self.world, self.init_worlds.get(self.key, self.world)),
                "atlas": {"settlements": len(self.atlas.s), "tiers": dict(tiers), "visited": list(self.visited)},
                "rel_player": {nid: n["rel_player"] for nid, n in self.world["npcs"].items() if n["rel_player"]},
                "npc_memories": {nid: n["player_memory"] for nid, n in self.world["npcs"].items() if n["player_memory"]}}


# ------------------------------------------------------------------ CLI

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8021")
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--script", help="file with one input per line (non-interactive)")
    ap.add_argument("--premise", default=None, help="free-text setting; the setup operator turns it into a theme")
    ap.add_argument("--no-turns", action="store_true", help="switch the turn updates off (every person acting in character every three game hours)")
    a = ap.parse_args()
    g = Game(LLMClient(a.url, mock=a.mock), seed=a.seed, premise=a.premise, turns=not a.no_turns)
    print("Commands: free text, or /move <place>, /travel <north|south|east|west>, /map, /talk <id> <words>, /ask <id> <topic>, /buy <item>, "
          "/give <id> <n> coins, /help <id>, /work, /wait, /endturn, /sleep, /look, /journal, /quit")
    lines = open(a.script).read().splitlines() if a.script else None
    while True:
        try:
            text = lines.pop(0) if lines is not None else input("> ")
        except (EOFError, IndexError):
            break
        if not text.strip():
            continue
        if text.strip() in ("/quit", "quit", "exit"):
            break
        if lines is not None:
            print("> " + text)
        g.act(text)
    print(json.dumps(g.report(), indent=1))


if __name__ == "__main__":
    main()
