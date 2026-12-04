"""Tiny web front end for game.py (stdlib only). Serves static/index.html (text UI), static/town2d.html (2D client)
and a JSON API.

  python server.py --url http://localhost:8021 [--mock] [--port 8600] [--seed 0] [--no-turns]

Pages
  GET  /                  -> the text UI
  GET  /2d                -> the 2D walk-around client (also /2d/ and /town2d.html); 404 until static/town2d.html exists
API
  GET  /api/state         -> player, time, location, people present per location (for the map), latest transcript
  POST /api/act {"text", "target"?} -> runs one action, returns the new transcript entries. target (optional): the id
                             of the person the player is facing; passed to Game.act only if it is a person of this settlement
  POST /api/reset {"seed"}-> new game
  GET  /api/reveal        -> which condition the current (blinded) session runs under; ends the session's log entry
One game per server process (single player); sessions are serialized with a lock.

Fields for the 2D client (all additive, all pure reads of the game: nothing here mutates state or calls the model)
  layout     the settlement's tile map from layout.make_layout (ground, places with zones / doors / spots / props, exits,
             spawn), cached per settlement; None if it could not be built (the text UI keeps working)
  locations  each place also carries "condition" (env.condition_of) and "owner" (npc id or None); each person in a
             "present" list also carries "occupation"
  here       the player's place: id, name, type, open (the same string as locations[id].open), owner, owner_name,
             owner_present, shop_hours (06-18), items [{item, price}], buyer and sell [{item, price}] (who buys what the
             player carries), actions [{id, desc, needs, unusual}] (the affordances of this place), can_work, is_inn,
             room_price (None when no inn here sells a room)
  mode       {"mock": bool, "llm": "mock" or the model URL}
  last       None on /api/state; on /api/act and /api/reset what the call cost: {"wall_s", "ops": [{op, calls, seconds,
             retries, fallbacks, violations}]}, the per-operator difference of the game's meters across the call,
             and "turn_log": every deed of the turn updates that ran inside the call (behind the scenes, not player
             knowledge): [{turn, day, hour, npc, name, place, place_name, thought, deed, say, target, target_name,
             effect, applied, reaction: {accept, say, feeling} | None, accepted}]
  turn       {"on": bool, "n": turn updates so far, "hours": 3, "next_hour": the hour /endturn lands on}. Turn updates
             (turns.py: every person acts in character every three game hours) are ON here unless --no-turns is given

Blinded self-play A/B (--ab): every new game draws a hidden condition (full flesh layer vs none), the UI looks the same,
and every input is appended to playlog.jsonl with timestamps and counters (people talked to, secrets found, tasks done,
settlements seen). Reveal only after you decide to stop: that is the one-person version of a player study.
"""
from __future__ import annotations

import argparse
import json
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import env as EV
import game as G
import layout as LY
import turns as T
from llm import LLMClient

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
LOCK = threading.Lock()
STATE = {"game": None, "client": None, "seed": 0, "ab": False, "condition": None, "session": 0, "t0": 0.0, "turns": True}
PLAYLOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "playlog.jsonl")


def new_game(seed: int, premise: str | None = None):
    import random, time
    if STATE["ab"]:
        STATE["condition"] = random.choice(["full", "no_flesh"])
        STATE["session"] += 1
        STATE["t0"] = time.time()
    flags = {"flesh": STATE["condition"] != "no_flesh", "env": STATE["condition"] != "no_flesh"} if STATE["ab"] else None
    if getattr(STATE["client"], "mock", False):
        STATE["client"].mock_turns = 0      # the mock's "every fifth turn call" starts over, so a mock game is the same after every reset
    STATE["game"] = G.Game(STATE["client"], seed=seed, quiet=True, premise=premise, flags=flags, turns=bool(STATE["turns"]))
    STATE["seed"] = seed
    if STATE["ab"]:
        _log({"event": "start", "seed": seed})


def _log(rec: dict):
    import time
    g = STATE["game"]
    rec = {"session": STATE["session"], "condition": STATE["condition"], "t": round(time.time() - STATE["t0"], 1), **rec}
    if g is not None:
        rec.update({"day": g.day, "inputs": sum(1 for t in g.transcript if t["kind"] == "input"),
                    "talked_to": len({t["npc"] for t in g.transcript if t["kind"] == "npc"}),
                    "secrets": sum(1 for t in g.transcript if t["kind"] == "confide"),
                    "tasks_done": sum(1 for q in g.player["quests"] if q["status"] == "done"),
                    "settlements": len(g.visited)})
    with open(PLAYLOG, "a") as f:
        f.write(json.dumps(rec) + "\n")


LAYOUTS: dict = {}      # (seed, settlement key, place ids, exits, name, size, terrain) -> layout.make_layout(...) or None
OP_ORDER = ["setup", "author", "lore", "parse", "propose", "place", "scene", "bio", "reply", "patch", "instantiate", "turn", "react"]


def layout_of(g: G.Game) -> dict | None:
    """The 2D map of the settlement the player is in: a pure function of the spec, the roads out and the seed, cached."""
    dirs = list(g.road_dirs())
    key = (g.atlas.seed, g.key, tuple(g.spec["locations"]), tuple(sorted(dirs)), g.spec.get("name"), g.spec.get("size"), g.spec.get("terrain"))
    if key not in LAYOUTS:
        try:
            LAYOUTS[key] = LY.make_layout(g.spec, dirs, g.atlas.seed)
        except Exception:       # a map problem must not take the text UI down with it
            traceback.print_exc()
            LAYOUTS[key] = None
    return LAYOUTS[key]


def here_view(g: G.Game) -> dict:
    """What a client needs to offer the right actions at the player's place (pure reads)."""
    loc = g.player["location"]
    L = g.world["locations"].get(loc, {})
    owner = L.get("owner")
    buyer, sellable = g.buyer_here()
    inn = g.spec.get("inn")
    sells_room = bool(inn) and g.spec.get("items", {}).get("room", {}).get("shop") == inn
    return {"id": loc, "name": g.loc_name(loc), "type": L.get("type"), "open": L.get("open_state"),
            "owner": owner, "owner_name": g.npc_name(owner) if owner in g.world["npcs"] else None, "owner_present": owner in g.present(),
            "shop_hours": 6 <= g.hour < 18,
            "items": [{"item": it, "price": g.price(it)} for it in g.items_here()],
            "buyer": buyer, "sell": [{"item": it, "price": g.sell_price(it)} for it in sellable],
            "actions": [{"id": aid, "desc": a.get("desc", aid), "needs": list(a.get("needs", [])), "unusual": a.get("w", 1.0) < 0.4}
                        for aid, a in g.affordances_here().items()],
            "can_work": (L.get("type") == "work" and L.get("open_state") == "open" and 6 <= g.hour < 15
                         and not g.player.get("worked_today") and not g.player.get("injured_until", -1) >= g.day),   # what do_work checks
            "is_inn": bool(inn) and loc == inn, "room_price": g.price("room") if sells_room else None}


def meter_marks(g: G.Game) -> dict:
    """Where every operator's meter stands now (to take the difference after a call)."""
    return {op: (m.calls, len(m.lat), m.retries, m.fallbacks, dict(m.violations)) for op, m in list(g.meters.items())}


def last_call(g: G.Game, marks: dict, wall_s: float) -> dict:
    """What one request cost: wall time and, per operator that was called, the difference of its meter since `marks`."""
    ops = []
    for op in sorted(g.meters, key=lambda o: (OP_ORDER.index(o) if o in OP_ORDER else len(OP_ORDER), o)):
        m = g.meters[op]
        calls, n_lat, retries, fallbacks, violations = marks.get(op, (0, 0, 0, 0, {}))
        if m.calls > calls:
            ops.append({"op": op, "calls": m.calls - calls, "seconds": round(sum(m.lat[n_lat:]), 3), "retries": m.retries - retries,
                        "fallbacks": m.fallbacks - fallbacks,
                        "violations": {k: v - violations.get(k, 0) for k, v in m.violations.items() if v > violations.get(k, 0)}})
    return {"wall_s": round(wall_s, 3), "ops": ops}


def turn_log(g: G.Game, since: int = 0) -> list[dict]:
    """Every deed of the turn updates recorded in the transcript from entry `since` on (the behind-the-scenes view)."""
    return [d for t in g.transcript[since:] if t["kind"] == "turn" for d in t["deeds"]]


def view(g: G.Game, since: int = 0) -> dict:
    locs = g.spec["locations"]
    present = {loc: [{"id": n, "name": g.npc_name(n), "mood": g.world["npcs"][n]["mood"], "occupation": g.world["npcs"][n]["occupation"]}
                     for n in g.present(loc)] for loc in locs}
    visible = [t for t in g.transcript[since:] if t["kind"] in ("scene", "npc", "npc_act", "sys", "rumor", "journal", "input")]
    seen = lambda loc: g.snap_key(loc) in g.snapshots
    roads = []
    for d, r in g.road_dirs().items():
        k = g.atlas.key(r["to"])
        roads.append({"dir": d, "days": r["days"], "through": r["through"], "known": k in g.visited,
                      "name": g.atlas.spec(r["to"])["name"] if k in g.visited else None})
    region = g.atlas.region_of(g.here)
    return {"day": g.day, "hour": g.hour, "location": g.player["location"], "world_name": g.theme["world_name"],
            "settlement": {"name": g.spec["name"], "size": g.spec["size"], "coords": list(g.here), "region": region["name"],
                           "macro": g.atlas.macro.describe(g.spec["region"], g.day), "pressure": g.world["pressure"]},
            "roads": roads,
            "atlas": [{"name": e["spec"]["name"], "coords": list(e["coords"]), "tier": e["tier"]} for e in g.atlas.s.values() if e["key"] in g.visited],
            "player": {"money": g.player["money"], "inventory": dict(g.player["inventory"]), "known_facts": len(g.player["known_facts"])},
            "locations": {loc: {"open": g.world["locations"][loc]["open_state"], "type": g.world["locations"][loc]["type"], "name": locs[loc]["name"],
                                "visited": seen(loc), "present": present[loc] if loc == g.player["location"] or seen(loc) else [],
                                "condition": EV.condition_of(g.world, loc), "owner": g.world["locations"][loc].get("owner")}
                          for loc in locs},
            "rel": {g.npc_name(n): G.rel_label(v["rel_player"]) for n, v in g.world["npcs"].items() if v["rel_player"]},
            "quests": [{"text": q["text"], "reward": q["reward"], "deadline": q["deadline"], "status": q["status"]} for q in g.player["quests"] if q["status"] == "open" and q["id"] != "main"],
            "main": ({"text": g.main["text"], "status": g.main["status"], "clues": [g.facts[f]["text"] for f in g.player["known_facts"] if g.facts[f]["type"] == "clue"]} if getattr(g, "main", None) else None),
            "lore": g.world.get("lore"),
            "visual": getattr(g, "last_visual", None),
            "confidences": [g.facts[f]["text"] for f in g.player["known_facts"] if g.facts[f]["type"] == "secret"],
            "transcript": visible, "n_transcript": len(g.transcript),
            "ops": {k: m.summary() for k, m in g.meters.items()},
            "layout": layout_of(g), "here": here_view(g),
            "turn": {"on": bool(g.turns), "n": g.turn_no, "hours": T.TURN_HOURS, "next_hour": T.next_boundary(g.hour) % 24},
            "mode": {"mock": bool(getattr(g.client, "mock", False)), "llm": "mock" if getattr(g.client, "mock", False) else getattr(g.client, "base_url", None)},
            "last": None}


class H(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/state":
            with LOCK:
                return self._json(view(STATE["game"]))
        if path == "/api/reveal":
            with LOCK:
                if STATE["ab"]:
                    _log({"event": "reveal"})
                return self._json({"condition": STATE["condition"], "session": STATE["session"], "ab": STATE["ab"]})
        if path in ("/", "/index.html"):
            return self._send(200, open(os.path.join(STATIC, "index.html"), "rb").read(), "text/html; charset=utf-8")
        if path in ("/2d", "/2d/", "/town2d.html"):
            page = os.path.join(STATIC, "town2d.html")
            if os.path.isfile(page):
                return self._send(200, open(page, "rb").read(), "text/html; charset=utf-8")
            return self._send(404, b"The 2D client is not built yet (static/town2d.html is missing). The text UI is at /.", "text/plain; charset=utf-8")
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api/act":
            text = str(body.get("text", "")).strip()[:300]
            if not text:
                return self._json({"error": "empty"}, 400)
            with LOCK:
                g = STATE["game"]
                since = len(g.transcript)
                target = body.get("target")
                marks, t0 = meter_marks(g), time.time()
                if isinstance(target, str) and target in g.world["npcs"]:
                    g.act(text, target=target)     # whom the player is facing in the 2D client
                else:
                    g.act(text)
                last = dict(last_call(g, marks, time.time() - t0), turn_log=turn_log(g, since))
                if STATE["ab"]:
                    _log({"event": "input", "text": text})
                return self._json(dict(view(g, since), last=last))
        if self.path == "/api/reset":
            with LOCK:
                t0 = time.time()
                new_game(int(body.get("seed", 0)), str(body.get("premise", ""))[:600] or None)
                g = STATE["game"]
                return self._json(dict(view(g), last=dict(last_call(g, {}, time.time() - t0), turn_log=turn_log(g))))
        self._send(404, b"not found", "text/plain")

    def log_message(self, *a):  # quiet
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8021")
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--port", type=int, default=8600)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--ab", action="store_true", help="blinded self-play: hidden condition per game, behavior log in playlog.jsonl")
    ap.add_argument("--no-turns", action="store_true", help="switch the turn updates off (every person acting in character every three game hours)")
    a = ap.parse_args()
    STATE["client"] = LLMClient(a.url, mock=a.mock)
    STATE["ab"] = a.ab
    STATE["turns"] = not a.no_turns
    new_game(a.seed)
    print(f"PDWM town at http://localhost:{a.port}  (LLM: {'mock' if a.mock else a.url})", flush=True)
    ThreadingHTTPServer(("0.0.0.0", a.port), H).serve_forever()


if __name__ == "__main__":
    main()
