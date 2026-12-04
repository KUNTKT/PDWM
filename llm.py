"""Thin client for a vLLM OpenAI-compatible server, plus the JSON schemas and prompts of the PDWM operators."""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

from world import MOODS, OPEN_STATES, OWNER_PLANS, TURN_EFFECTS, WORLD_LAWS, loc_name, turn_targets


class LLMClient:
    def __init__(self, base_url: str, model: str = "m", timeout: float = 600.0, mock: bool = False,
                 thinking: bool = False):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.mock = mock
        self.thinking = thinking
        self.style = None  # which guided-decoding field the server accepts
        self.mock_turns = 0  # how many `turn` calls the mock has answered (every fifth one aims a deed at someone)

    # -------------------------------------------------------------- transport
    def _post(self, body: dict) -> dict:
        req = urllib.request.Request(self.base_url + "/v1/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode())

    def chat(self, system: str, user: str, schema: dict | None, max_tokens: int = 700, temperature: float = 0.7,
             extra: dict | None = None) -> dict:
        """Returns {text, usage, latency, schema_valid, parsed}. schema=None means unconstrained decoding."""
        if self.mock:
            return self._mock(schema, user)
        body = {"model": self.model, "temperature": temperature, "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "chat_template_kwargs": {"enable_thinking": self.thinking}, **(extra or {})}
        styles = [self.style] if self.style else ["response_format", "guided_json"]
        t0 = time.time()
        last_err = None
        for st in styles:
            b = dict(body)
            if schema is not None:
                if st == "response_format":
                    b["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}
                else:
                    b["guided_json"] = schema
            try:
                resp = self._post(b)
                self.style = st
                break
            except urllib.error.HTTPError as e:
                last_err = e.read().decode()[:300]
                if schema is None or e.code != 400:
                    raise RuntimeError(last_err)
        else:
            raise RuntimeError(f"no guided-decoding style accepted: {last_err}")
        lat = time.time() - t0
        text = resp["choices"][0]["message"]["content"] or ""
        parsed, ok = parse_json(text)
        return {"text": text, "usage": resp.get("usage", {}), "latency": lat, "schema_valid": ok, "parsed": parsed}

    def _mock(self, schema, user: str = ""):
        time.sleep(0.01)
        out = mock_from_schema(schema) if schema else {"text": "mock"}
        if isinstance(out, dict) and "deed" in out:   # operator `turn`: carry on; every fifth call speaks to the first person present
            self.mock_turns += 1
            try:
                view = json.JSONDecoder().raw_decode(user)[0]   # a retry appends the rejection reasons after the view
            except Exception:
                view = {}
            name = (view.get("you") or {}).get("name", "Someone")
            others = view.get("others_here") or []
            out.update({"thought": "Nothing out of the ordinary; the work will not do itself.", "say": "", "intent": view.get("your_intent", ""),
                        "deed": f"{name} got on with the day and said little."})
            if self.mock_turns % 5 == 0 and others:
                out.update({"target": others[0]["id"], "say": "A fair day for it. How goes the work?",
                            "deed": f"{name} stopped beside {others[0]['name']} and passed the time of day."})
        if isinstance(out, dict) and "narration" in out:
            out["narration"] = "The shutters stayed down this morning and word of it spread quickly through the lanes of the town."
            out["rumor"] = "People say the shutters stayed down this morning and everyone is talking about it."
        if isinstance(out, dict) and "description" in out:
            out["description"] = "You stand in a quiet room. The air smells of bread and river water, and the people here glance at you briefly before returning to their work."
        if isinstance(out, dict) and "reply" in out:
            out["reply"] = "Aye, traveler. Not much to tell today, the river is low and the work is slow."
        if isinstance(out, dict) and "next_input" in out:
            out["next_input"] = "look around"
        if isinstance(out, dict) and "confided" in out:
            out["confided"] = False
        return {"text": json.dumps(out), "usage": {"prompt_tokens": 500, "completion_tokens": 80}, "latency": 0.01, "schema_valid": True, "parsed": out}


def mock_from_schema(sc: dict):
    """Deterministic minimal instance of a JSON schema (first enum value, empty arrays, minimum integers)."""
    if "enum" in sc:
        return sc["enum"][0]
    t = sc.get("type")
    if t == "object":
        return {k: mock_from_schema(v) for k, v in sc.get("properties", {}).items() if k in sc.get("required", sc.get("properties", {}))}
    if t == "array":
        return []
    if t == "integer":
        return sc.get("minimum", 0)
    if t == "boolean":
        return True
    return "mock text here"


INSTANTIATE_MARK = object()


def parse_json(text: str):
    text = text.strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    try:
        return json.loads(text), True
    except Exception:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if m:
            try:
                return json.loads(m.group(0)), False
            except Exception:
                pass
    return None, False


# ------------------------------------------------------------------ schemas

def instantiate_schema(event_type: str, npc_ids: list[str]) -> dict:
    ids = sorted(set(npc_ids))
    props = {
        "when_hour": {"type": "integer", "minimum": 0, "maximum": 23},
        "narration": {"type": "string"},
        "rumor": {"type": "string"},
    }
    req = ["when_hour", "narration", "rumor"]
    if ids:  # no candidates -> omit the fields entirely instead of offering a "none" placeholder the model will pick
        props["witnesses"] = {"type": "array", "items": {"type": "string", "enum": ids}}
        props["mood_changes"] = {"type": "array", "items": {"type": "object", "properties": {
            "npc": {"type": "string", "enum": ids}, "mood": {"type": "string", "enum": MOODS}},
            "required": ["npc", "mood"], "additionalProperties": False}}
        req += ["witnesses", "mood_changes"]
    if event_type == "shop_closes":
        props["owner_plan"] = {"type": "string", "enum": OWNER_PLANS}
        req.append("owner_plan")
    return {"type": "object", "properties": props, "required": req, "additionalProperties": False}


def free_evolution_schema() -> dict:
    return {"type": "object", "properties": {
        "events": {"type": "array", "items": {"type": "object", "properties": {
            "summary": {"type": "string"},
            "npcs_involved": {"type": "array", "items": {"type": "string"}},
            "location": {"type": "string"}}, "required": ["summary", "npcs_involved", "location"], "additionalProperties": False}},
        "new_state": {"type": "object", "properties": {
            "npcs": {"type": "array", "items": {"type": "object", "properties": {
                "id": {"type": "string"}, "occupation": {"type": "string"}, "location": {"type": "string"},
                "money": {"type": "integer"}, "mood": {"type": "string"}, "alive": {"type": "boolean"}},
                "required": ["id", "occupation", "location", "money", "mood", "alive"], "additionalProperties": False}},
            "shop": {"type": "object", "properties": {"open_state": {"type": "string"}, "cash": {"type": "integer"}},
                     "required": ["open_state", "cash"], "additionalProperties": False}},
            "required": ["npcs"], "additionalProperties": False},
        "narration": {"type": "string"}},
        "required": ["events", "new_state", "narration"], "additionalProperties": False}


def _mood_enum(mood: str) -> list[str]:
    """The person's present mood first, so that a minimal answer (the mock client) leaves it as it is."""
    return ([mood] if mood in MOODS else []) + [m for m in MOODS if m != mood]


def turn_schema(view: dict) -> dict:
    """Operator `turn`: what one person thinks, does and says in this turn. Every enum is built from that person's view
    and starts with "none", so a minimal answer means: carry on."""
    others = [o["id"] for o in view.get("others_here", [])]
    props = {
        "thought": {"type": "string"},
        "deed": {"type": "string"},
        "say": {"type": "string"},
        "target": {"type": "string", "enum": ["none"] + turn_targets(view)},
        "effect": {"type": "string", "enum": TURN_EFFECTS},
        "amount": {"type": "integer", "minimum": 0, "maximum": 10},
        "fact": {"type": "string", "enum": ["none"] + [f["id"] for f in view.get("what_you_know", [])]},
        "place": {"type": "string", "enum": ["none"] + [p["id"] for p in view.get("places_you_could_go", [])]},
        "mood": {"type": "string", "enum": _mood_enum(view["you"]["mood"])},
        "intent": {"type": "string"},
    }
    req = list(props)
    if others:  # nobody there -> no regard to move (same rule as in instantiate_schema: no placeholder ids)
        props["regard"] = {"type": "array", "maxItems": 2, "items": {"type": "object", "properties": {
            "of": {"type": "string", "enum": others}, "change": {"type": "integer", "minimum": -2, "maximum": 2}},
            "required": ["of", "change"], "additionalProperties": False}}
        req.append("regard")
    return {"type": "object", "properties": props, "required": req, "additionalProperties": False}


def react_schema(view: dict) -> dict:
    """Operator `react`: how one person takes the deeds aimed at them in this turn, one reaction per actor."""
    actors = [d["from"] for d in view.get("aimed_at_you", [])]
    return {"type": "object", "properties": {
        "mood": {"type": "string", "enum": _mood_enum(view["you"]["mood"])},
        "reactions": {"type": "array", "maxItems": max(1, len(actors)), "items": {"type": "object", "properties": {
            "to": {"type": "string", "enum": actors or ["none"]}, "accept": {"type": "boolean"}, "say": {"type": "string"},
            "feeling": {"type": "integer", "minimum": -2, "maximum": 2}},
            "required": ["to", "accept", "say", "feeling"], "additionalProperties": False}}},
        "required": ["mood", "reactions"], "additionalProperties": False}


# ------------------------------------------------------------------ prompts

SYSTEM_TURN = (
    "You ARE one person of a small settlement, living through the next three hours of an ordinary day. Everything you are and "
    "know is in the notes you are given: who you are ('you': trade, coins, mood, and when given what you want, what you fear and "
    "your secret), the hour and the place you are in, who else is there (others_here, with your regard for each and your note "
    "about them), whether the traveler is there (traveler_here), what you know (what_you_know), what you meant to do "
    "(your_intent), what you did lately (your_log) and where you could go (places_you_could_go). Use NOTHING that is not in the "
    "notes: no other people, places, events, sums or history. Most people most of the time just get on with their work and say "
    "little: then target is none, effect is none, say is empty and the deed is a plain line about your work. Aim a deed at "
    "someone ONLY when you have a reason for it in your wants, your fears, your mood, your intent or what you know; it may be "
    "anything a person does to another (courting, quarrelling, consoling, scheming, gossip, asking, giving), and it does not have "
    "to be kind. thought: private, first person, at most 40 words. deed: what an onlooker sees you do, third person, past tense, "
    "4 to 30 words, and it must name you. say: what you say aloud, at most 40 words, or empty. target: the id of the person the "
    "deed is aimed at, or none. effect: none unless the deed is one of these, which the rules then check and book: give_coins "
    "(you give 'amount' of your own coins to the target), ask_coins (you ask the target for 'amount' coins; they decide), "
    "tell_fact (you tell the target the item of what_you_know whose id you put in 'fact'), go_to (you go to the place whose id you "
    "put in 'place' and stay there for these hours). amount, fact and place stay 0 / none when the effect does not use them; "
    "never ask the traveler for coins or give them any. mood: your mood after these hours. intent: what you mean to do next, at "
    "most 25 words. regard: at most two people of others_here whose standing with you moved, change from -2 to 2; leave it "
    "empty when nothing moved. Refer to people by name, never by id, in thought, deed, say and intent. Output JSON only.\n\nWorld: "
)

SYSTEM_REACT = (
    "You ARE one person of a small settlement. In the last hours the people listed under aimed_at_you did or said something to "
    "you (who, what an onlooker saw, their words, and when they ask you for coins the sum). Everything else you are and know is in "
    "the same notes as always ('you', the place, others_here, what_you_know, your_intent, your_log). Use NOTHING that is not in "
    "the notes. Answer as yourself, from your mood, your wants and fears and your regard for that person: give one reaction per "
    "person in aimed_at_you, with their id in 'to'. accept: whether you go along with it; when they ask for coins it decides "
    "whether you hand them over, and you are free to refuse. say: what you answer aloud, at most 40 words, or empty. feeling: how "
    "your regard for them moved, from -2 to 2; 0 for anything ordinary, 2 or -2 only for something you will not forget. mood: "
    "your mood afterwards. Refer to people by name, never by id, in what you say. Output JSON only.\n\nWorld: "
)

SYSTEM_INSTANTIATE_BASE = (
    "You are a constrained world-event writer for a text simulation. The event and all its effects have ALREADY been "
    "decided by the simulation rules. You only fill in details: when_hour (the hour it became known), witnesses (only people "
    "listed as present at that hour), small mood changes for involved people or witnesses, narration (30-80 words, past tense, "
    "set ONLY at the event's place; never mention any other place; refer to people by name and to places by the given display "
    "names, never by ids with underscores), and rumor (ONE plain sentence of 8-30 words, what someone elsewhere in town might "
    "overhear about it; no ids, no colons, no lists). Never invent people, places or effects. Output JSON only.\n\nWorld: "
)


def system_instantiate(world: dict) -> str:
    spec = world["spec"]
    return (SYSTEM_INSTANTIATE_BASE + spec["flavor"] + " " + WORLD_LAWS + " Place names: "
            + ", ".join(f"{k} = {v['name']}" for k, v in spec["locations"].items()))


SYSTEM_INSTANTIATE = SYSTEM_INSTANTIATE_BASE + WORLD_LAWS  # legacy (run_smoke.py)


def instantiate_user(event: dict, involved: list[dict], presence_by_hour: dict[int, list[str]], retry_errors: list[str] | None, world: dict | None = None) -> str:
    name = loc_name(world, event["location"]) if world else event["location"]
    lines = [f"Day {event['day']}. Event type: {event['type']} at {name} (id {event['location']}).",
             f"Decided effects: {json.dumps(event['effects'])}.",
             "People directly involved: " + json.dumps(involved),
             "Who is present at this location by hour (id lists): " + json.dumps({str(h): v for h, v in presence_by_hour.items()}),
             "Witnesses must be chosen from the list for the hour you pick. Mood changes only for involved people or witnesses."]
    if retry_errors:
        lines.append("Your previous answer was rejected for: " + ", ".join(retry_errors) + ". Fix exactly those problems.")
    return "\n".join(lines)


SYSTEM_FREE = (
    "You are the simulator of a small town. Given one location, the people who live or work there, and the current day, "
    "decide what happened there over the last 24 hours and output the updated state of every listed person and of the "
    "shop (if it is a shop). Keep the world consistent and plausible. Use only the ids given. Output JSON only.\n\n"
    "World: " + WORLD_LAWS
)


def free_user(view: dict, recent_events: list[str]) -> str:
    return ("Current state:\n" + json.dumps(view) +
            "\nRecent events in town: " + json.dumps(recent_events[-5:]) +
            "\nMoods: " + json.dumps(MOODS) + ". Open states: " + json.dumps(OPEN_STATES) +
            ". Return every listed npc in new_state.npcs with all fields, and shop if the location is a shop.")
