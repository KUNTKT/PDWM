"""Offline checks of the infinite-world machinery (no LLM): python tests.py"""
import collections
import copy

import atlas as A
import game as G
import gen
import macro
import world as W
from llm import LLMClient


def test_spec_deterministic():
    M = macro.Macro(5)
    a = gen.make_spec(5, (2, -3), M.region((2, -3)))
    b = gen.make_spec(5, (2, -3), M.region((2, -3)))
    assert a == b and a["name"] and len(a["npcs"]) >= 4


def test_roads_symmetric():
    M = macro.Macro(1)
    for c in [(0, 0), (1, 0), (-2, 3)]:
        for r in gen.roads(1, c, M.terrain_of):
            back = gen.roads(1, r["to"], M.terrain_of)
            assert any(tuple(x["to"]) == c and x["days"] == r["days"] for x in back)


def test_macro_pure():
    M = macro.Macro(0)
    assert [M.region_params("r0_0", d) for d in (0, 100, 400)] == [M.region_params("r0_0", d) for d in (0, 100, 400)]
    assert all(set(M.wars(m)) >= set() for m in range(24))


def test_catch_up_deterministic_and_bounded():
    for seed in (0, 1, 2):
        At = A.Atlas(seed); At.ensure((0, 0)); At.set_hot((0, 0)); At.hibernate((0, 0)); At.day = 200
        e1 = At.wake((0, 0))
        At2 = A.Atlas(seed); At2.ensure((0, 0)); At2.set_hot((0, 0)); At2.hibernate((0, 0)); At2.day = 200
        e2 = At2.wake((0, 0))
        assert [(e["type"], e["day"]) for e in e1] == [(e["type"], e["day"]) for e in e2]
        assert sum(1 for e in e1 if not e["silent"]) <= A.NARRATE_MAX
        w = At.world((0, 0))
        assert all(n["money"] >= 0 for n in w["npcs"].values())


def test_compress_restore_roundtrip():
    w = W.new_world(0); w["time"] = {"day": 1, "hour": 8}
    for _ in range(12):
        W.advance_day(w)
    s = W.compress(w)
    r = W.restore(0, w["spec"], s, 13)
    for nid in w["npcs"]:
        for k in ("occupation", "workplace", "money", "alive", "away"):
            assert r["npcs"][nid][k] == w["npcs"][nid][k], (nid, k)
    for lid in w["locations"]:
        assert r["locations"][lid]["open_state"] == w["locations"][lid]["open_state"]


def test_game_mock_travel_roundtrip():
    script = ["/travel south", "/sleep", "/travel west"] + ["/sleep"] * 20 + ["/travel east", "/travel north", "/journal"]
    def run():
        g = G.Game(LLMClient("x", mock=True), seed=3, quiet=True)
        tiers = []
        g.act("/move " + W.scheduled_location(g.world, "hal", g.day, g.hour))   # wherever Hal is after the pre-rolled history
        g.act("/threaten hal")
        for s in script:
            g.act(s)
            tiers.append({e["spec"]["name"]: e["tier"] for e in g.atlas.s.values()})
        return g, tiers
    g1, t1 = run(); g2, t2 = run()
    assert sorted(g1.facts) == sorted(g2.facts)
    assert any("cold" in t.values() for t in t1), "origin never went cold"
    assert g1.world["npcs"]["hal"]["rel_player"] < 0, "hal forgot the threat"  # (mock patch returns no impressions)
    assert any(f.get("place") == "0,0" and f["day"] > 10 for f in g1.facts.values()), "no catch-up facts at the origin"
    assert len(g1.atlas.s) >= 3 and g1.spec["name"] == "Harrowmere"


def test_lore_skeleton_deterministic_and_fallback():
    import lore as LO
    g = G.Game(LLMClient("x", mock=True), seed=4, quiet=True)
    assert g.world.get("lore") and g.world["lore"]["history"] and g.world["lore"]["landmark_place"] in g.spec["locations"]
    neighbours = [g.atlas.spec(r["to"])["name"] for r in g.atlas.roads(g.here)]
    nid = next(iter(g.world["npcs"]))
    a = LO.npc_skeleton(4, g.world, nid, neighbours, "the Far Reach")
    b = LO.npc_skeleton(4, g.world, nid, neighbours, "the Far Reach")
    assert a == b and a["secret"]["kind"] in LO.SECRET_KINDS and a["opinions"]
    loc = W.scheduled_location(g.world, nid, g.day, 9)
    g.act(f"/move {loc}"); g.act(f"/talk {nid} hello")
    bio = g.world["npcs"][nid]["bio"]
    assert bio and bio["secret"]["text"] and bio["want"] and not LO.validate_npc(
        {"origin": bio["origin"], "want": bio["want"], "fear": bio["fear"], "secret": bio["secret"]["text"], "opinions": [{"of": k, "text": v} for k, v in bio["opinions"].items()],
         "someone_from_your_past": {"name": "none", "who": "none"}, "you_remember": bio.get("remember") or ""}, a if a["history_tie"] is None else dict(a, history_tie=None), g.world, g.lore_roster()), "template bio fails its own validator"
    # the gate: no secret at rel 0, open after favours/relationship
    n = g.world["npcs"][nid]
    assert not LO.secret_open(n, 0)
    n["rel_player"] = 10
    assert LO.secret_open(n, 0)
    # survives hibernation
    s = W.compress(g.world)
    r = W.restore(4, g.world["spec"], s, g.day + 30)
    assert r["lore"] == g.world["lore"] and r["npcs"][nid]["bio"]["secret"]["text"] == bio["secret"]["text"]


def test_secret_followup_effects():
    import quests as Q
    g = G.Game(LLMClient("x", mock=True), seed=4, quiet=True)
    w = g.world
    # force a grudge secret between two living people and mend it through the follow-up
    a = next(iter(w["npcs"]))
    b = next(o for o in w["npcs"] if o != a)
    w["npcs"][a]["relationships"][b] = -4; w["npcs"][b]["relationships"][a] = -4
    g.ensure_bio(a)
    w["npcs"][a]["bio"]["secret"] = {"text": "x", "kind": "grudge_reason", "about": b, "gate": 4, "told": g.day}
    q = Q.followup_secret(g, a)
    assert q and q["type"] == "message" and q["effect"] == "mend_feud" and q["fact"] in g.facts
    g.player["quests"].append(q)
    done = Q.check_progress(g, b)
    assert done and w["npcs"][a]["relationships"][b] >= 1 and w["npcs"][b]["relationships"][a] >= 1
    assert any(f["type"] == "peace" for f in g.facts.values())
    # a planned departure really happens, and survives hibernation
    c = next(o for o in w["npcs"] if o not in (a, b))
    w.setdefault("departures", {})[c] = {"day": g.day + 2, "to": "Elsewhere"}
    for _ in range(3):
        for _h in range(24):
            W.tick_hour(w)
        evs = W.settle_day(w)
    assert w["npcs"][c]["away"] and any(e["type"] == "leaves" for e in w["events"])
    s = W.compress(w)
    r = W.restore(4, w["spec"], s, g.day + 40)
    assert r["npcs"][c]["away"]


def test_env_deterministic_and_fallback():
    import env as EV
    g = G.Game(LLMClient("x", mock=True), seed=6, quiet=True)
    lid = g.player["location"]
    a = EV.place_skeleton(6, g.spec, lid, g.world.get("lore")); b = EV.place_skeleton(6, g.spec, lid, g.world.get("lore"))
    assert a == b and len(a["fixtures"]) == 2 and a["fixtures"][0] != a["fixtures"][1]
    fb = EV.place_fallback(a, "kept up")
    assert not EV.validate_place(fb, a, {x["name"].split()[0] for x in g.world["npcs"].values()})
    e = g.ensure_env(lid)
    assert e["look"] and g.last_visual["prompt"] and lid in g.world["env"]
    v = g.last_visual["spec"]
    assert v["season"] in ("spring", "summer", "autumn", "winter") and v["fixtures"] == a["fixtures"]
    s = W.compress(g.world); r = W.restore(6, g.world["spec"], s, g.day + 20)
    assert r["env"][lid]["look"] == e["look"]


# ------------------------------------------------------------------ the 2D layer: layout.py, the target hint, the server's view

def _walk_from(start, ok):
    """Every tile reachable from start in four directions over tiles for which ok(tile) holds."""
    seen, todo = {start}, [start]
    while todo:
        x, y = todo.pop()
        for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if q not in seen and ok(q):
                seen.add(q); todo.append(q)
    return seen


def _check_layout(L, spec, dirs, seed):
    """Invariants of the town map: shape, places, footprints, connectivity, exits, and room to move when every spot is taken."""
    import json
    import layout as LY
    w, h, g = L["w"], L["h"], L["ground"]
    assert LY.make_layout(spec, dirs, seed) == L and json.loads(json.dumps(L)) == L, "not deterministic or not plain JSON"
    assert (L["v"], L["key"], L["name"], L["size"], L["terrain"]) == (1, spec["key"], spec["name"], spec["size"], spec["terrain"])
    assert w >= 30 and h >= 20 and len(g) == h and all(len(row) == w for row in g) and set("".join(g)) <= set(LY.LEGEND)
    walk = lambda p: 0 <= p[0] < w and 0 <= p[1] < h and g[p[1]][p[0]] in LY.WALKABLE
    inside = lambda p, z: z[0] <= p[0] < z[0] + z[2] and z[1] <= p[1] < z[1] + z[3]
    assert set(L["places"]) == set(spec["locations"])
    covered, spots, zones = {}, set(), []
    for lid, P in L["places"].items():
        info, z = spec["locations"][lid], P["zone"]
        assert (P["kind"], P["type"], P["name"]) == (lid, info["type"], info["name"]) and isinstance(P["outdoor"], bool)
        assert z[0] >= 0 and z[1] >= 0 and z[0] + z[2] <= w and z[1] + z[3] <= h and walk(P["door"]), (lid, z, P["door"])
        assert len(P["label"]) == 2 and all(isinstance(v, (int, float)) for v in P["label"])
        big = lid == spec["square"] or lid in LY.HOME_LANES or lid in LY.PLOTS
        assert len(P["spots"]) >= (10 if big else 6), (lid, len(P["spots"]))
        for sp in P["spots"]:
            assert walk(sp) and inside(sp, z) and tuple(sp) not in spots, (lid, sp)
            spots.add(tuple(sp))
        if lid in LY.PLOTS:
            assert P["rect"] is None and sum(walk((x, y)) for x in range(z[0], z[0] + z[2]) for y in range(z[1], z[1] + z[3])) >= 12
        if P["rect"]:    # a building faces south: door tile under the middle of its bottom edge, forecourt 5 x 2 centred on it
            x, y, bw, bh = P["rect"]
            assert P["door"] == [x + bw // 2, y + bh] == P["spots"][0] and z == [x - 1, y + bh, 5, 2], (lid, P["rect"], P["door"], z)
        if lid == "shrine":
            assert P["rect"] is None and [p["kind"] for p in P["props"]] == ["shrine_tree", "shrine_stone"]
        zones.append((lid, z))
        assert all(p["ground"] in LY.LEGEND and p["ground"] != "#" for p in P["props"]), lid       # what each prop stands on
        prints = ([("building", P["rect"], 0)] if P["rect"] else []) + [(p["kind"], [p["x"], p["y"], p["w"], p["h"]], p["variant"]) for p in P["props"]]
        for kind, (x0, y0, pw, ph), variant in prints:    # footprints: the closed vocabulary, on the map, '#', not on one another
            assert kind == "building" or (kind in LY.PROP_SIZE and (pw, ph) == LY.PROP_SIZE[kind] and isinstance(variant, int)), (lid, kind)
            for x in range(x0, x0 + pw):
                for y in range(y0, y0 + ph):
                    assert 0 <= x < w and 0 <= y < h and (x, y) not in covered, (lid, kind, x, y, covered.get((x, y)))
                    covered[(x, y)] = (lid, kind)
                    assert g[y][x] == ("~" if kind in LY.NONBLOCKING else "#"), (lid, kind, x, y, g[y][x])     # a boat lies on water
    assert all(g[y][x] != "#" or (x, y) in covered for y in range(h) for x in range(w)), "a '#' that belongs to nothing"
    for i, (la, za) in enumerate(zones):
        for lb, zb in zones[i + 1:]:
            assert za[0] + za[2] <= zb[0] or zb[0] + zb[2] <= za[0] or za[1] + za[3] <= zb[1] or zb[1] + zb[3] <= za[1], (la, za, lb, zb)
    assert set(L["exits"]) == set(dirs)
    reach = [tuple(L["spawn"])] + [tuple(P["door"]) for P in L["places"].values()] + sorted(spots)
    for d, e in L["exits"].items():
        assert len(e["tiles"]) == 2 and all(walk(t) and (t[0] in (0, w - 1) or t[1] in (0, h - 1)) for t in e["tiles"]) and walk(e["spawn"]), (d, e)
        reach += [tuple(t) for t in e["tiles"]] + [tuple(e["spawn"])]
    assert not set(reach) & set(covered), "a prop or a building on a door, a spot or an exit"
    assert walk(L["spawn"]) and (spec["square"] not in L["places"] or inside(L["spawn"], L["places"][spec["square"]]["zone"]))
    seen = _walk_from(tuple(L["spawn"]), walk)    # everything that matters can be walked to from the spawn
    assert all(p in seen for p in reach), [p for p in reach if p not in seen][:5]
    # the client lets people block the tile they stand on: with someone on every spot one can still get next to each of
    # them, into every zone, to every door (or next to it) and out by every road
    free = _walk_from(tuple(L["spawn"]), lambda q: walk(q) and q not in spots)
    near = lambda p: any(q in free for q in ((p[0] + 1, p[1]), (p[0] - 1, p[1]), (p[0], p[1] + 1), (p[0], p[1] - 1)))
    assert tuple(L["spawn"]) not in spots and all(near(sp) for sp in spots), [sp for sp in spots if not near(sp)][:5]
    for lid, P in L["places"].items():
        z = P["zone"]
        assert (tuple(P["door"]) in free or near(P["door"])) and any((x, y) in free for x in range(z[0], z[0] + z[2]) for y in range(z[1], z[1] + z[3])), lid
    assert all(tuple(t) in free for e in L["exits"].values() for t in e["tiles"] + [e["spawn"]])


def test_layout_invariants():
    import layout as LY
    for kind, (rows, props, spots) in LY.PLOTS.items():    # the plot templates: 8 x 8, and both entrances lead next to every spot
        g = [list(row) for row in rows]
        for pk, i, r in props:
            for x in range(i, i + LY.PROP_SIZE[pk][0]):
                for y in range(r, r + LY.PROP_SIZE[pk][1]):
                    assert g[y][x] != "#" and (pk not in LY.NONBLOCKING or g[y][x] == "~"), (kind, pk)
                    g[y][x] = "~" if pk in LY.NONBLOCKING else "#"
        ok = lambda q: 0 <= q[0] < 8 and 0 <= q[1] < 8 and g[q[1]][q[0]] in LY.WALKABLE
        assert len(rows) == 8 and all(len(row) == 8 for row in rows) and len(set(spots)) == len(spots) >= 10 and all(ok(sp) for sp in spots), kind
        for entrance in ((6, 0), (6, 7)):
            free = _walk_from(entrance, lambda q: ok(q) and q not in spots)
            assert ok(entrance) and entrance not in spots and {(6, 0), (6, 7)} <= free, (kind, entrance)
            assert all(any(q in free for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1))) for x, y in spots), (kind, entrance)
    sizes, terrains, kinds, n = set(), set(), set(), 0
    for seed in (0, 1, 2, 3):    # generated settlements: a grid of coordinates under several seeds, with their real roads
        M = macro.Macro(seed)
        for x in range(-3, 4):
            for y in range(-3, 4):
                spec = gen.make_spec(seed, (x, y), M.region((x, y)))
                dirs = [r["dir"] for r in gen.roads(seed, (x, y), M.terrain_of)]
                frozen = copy.deepcopy(spec)
                L = LY.make_layout(spec, dirs, seed)
                assert spec == frozen, "make_layout changed the spec"
                _check_layout(L, spec, dirs, seed)
                sizes.add(spec["size"]); terrains.add(spec["terrain"]); kinds |= set(L["places"]); n += 1
    assert n >= 150 and sizes == {"hamlet", "village", "town"} and terrains == set(gen.TERRAINS), (n, sizes, terrains)
    all_dirs = [[], list(LY.DIRS), ["west"], ["north", "east"], ["south"]]
    origin = W.harrowmere_spec()    # the hand-written town a default game starts in
    for dirs in all_dirs:
        _check_layout(LY.make_layout(origin, dirs, 0), origin, dirs, 0)
    assert LY.ascii(LY.make_layout(origin, ["north", "south"], 0)).count("\n") > 27
    # synthetic specs: every id of the catalogue is laid out, in every terrain and with different exits
    by_type = {t: [l for l, v in gen.CATALOG.items() if v[0] == t] for t in ("public", "shop", "work", "home")}
    cases = [(by_type["public"] + by_type["shop"] + by_type["home"], "town"), (list(gen.CATALOG), "town")]     # all slots in one town; everything at once
    cases += [([wk], "hamlet") for wk in by_type["work"]] + [([wk, "tavern", "chapel", "south_houses"], "village") for wk in by_type["work"]]
    synthetic = set()
    for i, (wanted, size) in enumerate(cases):
        for terrain in gen.TERRAINS:
            spec = gen.make_spec_with(i, (0, 0), dict(macro.Macro(i).region((0, 0)), terrain=terrain), wanted, size)
            for dirs in all_dirs:
                L = LY.make_layout(spec, dirs, i)
                _check_layout(L, spec, dirs, i)
                synthetic |= set(L["places"])
    assert synthetic == set(gen.CATALOG) and len(synthetic) == 23, set(gen.CATALOG) - synthetic
    # place ids the layout has never heard of become slot buildings, whatever their type
    spec = gen.make_spec_with(0, (0, 0), macro.Macro(0).region((0, 0)), ["tavern", "chapel", "farm"], "village")
    spec["locations"]["library"] = {"type": "public", "name": "the library"}
    spec["locations"]["glassworks"] = {"type": "work", "name": "the glassworks"}
    L = LY.make_layout(spec, ["south"], 0)
    _check_layout(L, spec, ["south"], 0)
    assert L["places"]["library"]["rect"] and L["places"]["glassworks"]["rect"]
    # the switch that keeps the road at the exact centre of the map
    LY.CENTRE_ROAD = True
    try:
        for x in range(-3, 4):
            spec = gen.make_spec(0, (x, 1), macro.Macro(0).region((x, 1)))
            L = LY.make_layout(spec, list(LY.DIRS), 0)
            _check_layout(L, spec, list(LY.DIRS), 0)
            assert L["w"] % 2 == 0 and L["spawn"][0] == L["w"] // 2 - 1
    finally:
        LY.CENTRE_ROAD = False


def _crowd(g):
    """Take a mock game to a place where at least two people are present; returns who is there."""
    if len(g.present()) < 2:
        nxt = (g.day, g.hour + 1) if g.hour < 23 else (g.day + 1, 0)    # a /move takes one hour
        g.act("/move " + next(l for l in g.spec["locations"] if len(W.present_at(g.world, l, *nxt)) >= 2))
    assert len(g.present()) >= 2
    return g.present()


def test_act_target_hint():
    g = G.Game(LLMClient("x", mock=True), seed=0, quiet=True)
    first, second = _crowd(g)[:2]

    def answered(text, **kw):    # who replied to this input
        n0 = len(g.transcript)
        g.act(text, **kw)
        return [t["npc"] for t in g.transcript[n0:] if t["kind"] == "npc"]
    assert answered("How are you today?", target=second) == [second]      # a question typed while facing someone is put to them
    assert answered("look around", target=second) == []                   # not a question: still a look
    assert answered("How are you today?") == []                           # as before: the mock parser says 'look', nobody is singled out
    away = next(nid for nid in g.world["npcs"] if nid not in g.present())
    assert answered("How are you today?", target=away) == []              # someone who is not here is no target
    assert answered("/look", target=second) == []                         # slash commands are left alone
    parse = g.parse                                                       # the mock parser only ever says 'look': fake a parsed 'talk'
    g.parse = lambda text: dict(parse(text), verb="talk", target_npc=first, speech=text)
    assert answered("Good morning.", target=second) == [second]           # the faced person wins over the parser's pick
    assert answered("Good morning.") == [first]
    g.parse = lambda text: dict(parse(text), verb="unknown")
    assert answered("Hrm, well.", target=second) == [second]              # words the parser could not type are said to the faced person
    assert answered("Hrm, well.") == []


def test_server_view_2d_fields():
    import json
    import server
    server.STATE["client"] = LLMClient("x", mock=True)
    server.new_game(0)
    g = server.STATE["game"]
    state = lambda: (len(g.transcript), copy.deepcopy(g.player), sum(m.calls for m in g.meters.values()), len(g.meters), copy.deepcopy(g.world))
    before = state()
    v = server.view(g)
    again = server.view(g)
    assert state() == before, "view() changed the game"
    assert json.dumps(v) == json.dumps(again) and again["layout"] is v["layout"]     # the same view, and the map comes from the cache
    for old in ("day", "hour", "location", "world_name", "settlement", "roads", "atlas", "player", "locations", "rel", "quests", "main", "lore", "visual",
                "confidences", "transcript", "n_transcript", "ops"):
        assert old in v, old
    assert v["last"] is None and v["mode"] == {"mock": True, "llm": "mock"}
    assert set(v["layout"]["places"]) == set(v["locations"]) and set(v["layout"]["exits"]) == {r["dir"] for r in v["roads"]}
    for lid, L in v["locations"].items():
        assert L["condition"] and L["owner"] == g.world["locations"][lid].get("owner")
        assert all(p["occupation"] == g.world["npcs"][p["id"]]["occupation"] for p in L["present"])
    here = v["here"]
    assert set(here) == {"id", "name", "type", "open", "owner", "owner_name", "owner_present", "shop_hours", "items", "buyer", "sell", "actions",
                         "can_work", "is_inn", "room_price"}
    assert here["id"] == v["location"] and here["name"] == g.loc_name(here["id"]) and here["open"] == v["locations"][here["id"]]["open"]
    assert here["is_inn"] == (here["id"] == g.spec["inn"]) and here["room_price"] == g.price("room") and here["shop_hours"] is True
    assert here["items"] == [{"item": it, "price": g.price(it)} for it in g.items_here()] and isinstance(here["owner_present"], bool)
    assert {a["id"] for a in here["actions"]} == set(g.affordances_here()) and all(isinstance(a["unusual"], bool) and isinstance(a["needs"], list) for a in here["actions"])
    # can_work follows what do_work checks
    site = next(l for l, L in g.world["locations"].items() if L["type"] == "work" and L["open_state"] == "open")
    g.act("/move " + site)
    assert server.view(g)["here"]["can_work"] is True and server.view(g)["here"]["room_price"] == g.price("room")
    g.act("/work")
    assert server.view(g)["here"]["can_work"] is False and g.player["worked_today"]
    # what a call cost: the difference of the meters
    marks = server.meter_marks(g)
    g.act("look around")
    last = server.last_call(g, marks, 0.25)
    assert last["wall_s"] == 0.25 and [o["op"] for o in last["ops"]][0] == "parse" and all(o["calls"] > 0 and set(o) == {"op", "calls", "seconds", "retries", "fallbacks", "violations"} for o in last["ops"])
    assert server.last_call(g, server.meter_marks(g), 0.0) == {"wall_s": 0.0, "ops": []}
    json.dumps(server.view(g))


def test_server_routes_target_and_last():
    import io
    import json
    import os
    import server
    server.STATE["client"] = LLMClient("x", mock=True)
    server.new_game(0)

    def request(method, path, body=None):    # drive the handler without a socket
        raw = json.dumps(body).encode() if body is not None else b""
        h = server.H.__new__(server.H)
        h.path, h.command, h.request_version, h.requestline, h.client_address = path, method, "HTTP/1.1", f"{method} {path} HTTP/1.1", ("127.0.0.1", 0)
        h.headers, h.rfile, h.wfile = {"Content-Length": str(len(raw))}, io.BytesIO(raw), io.BytesIO()
        getattr(h, "do_" + method)()
        head, _, payload = h.wfile.getvalue().partition(b"\r\n\r\n")
        return int(head.split()[1]), payload
    code, page = request("GET", "/")
    assert code == 200 and b"PDWM" in page                                # the text UI is still at /
    built = os.path.isfile(os.path.join(server.STATIC, "town2d.html"))
    for path in ("/2d", "/2d/", "/town2d.html", "/2d?x=1"):
        assert request("GET", path)[0] == (200 if built else 404), path
    assert request("GET", "/2d/../server.py")[0] == 404 and request("GET", "/static/town2d.html")[0] == 404      # fixed routes only
    assert json.loads(request("GET", "/api/state")[1])["last"] is None
    second = _crowd(server.STATE["game"])[1]
    said = lambda v: [t["npc"] for t in v["transcript"] if t["kind"] == "npc"]
    code, payload = request("POST", "/api/act", {"text": "How are you today?", "target": second})
    v = json.loads(payload)
    assert code == 200 and said(v) == [second] and v["transcript"][0]["kind"] == "input"
    assert v["last"]["wall_s"] > 0 and {"parse", "reply"} <= {o["op"] for o in v["last"]["ops"]}
    for body in ({"text": "How are you today?"}, {"text": "How are you today?", "target": "nobody_of_that_id"}, {"text": "How are you today?", "target": 7}):
        code, payload = request("POST", "/api/act", body)
        assert code == 200 and said(json.loads(payload)) == [], body       # no target, an unknown id, not a string: as before
    assert request("POST", "/api/act", {"text": "  "})[0] == 400
    v = json.loads(request("POST", "/api/reset", {"seed": 1})[1])
    assert v["last"]["ops"] and v["last"]["wall_s"] > 0 and set(v["layout"]["places"]) == set(v["locations"]) and v["here"]["id"] == v["location"]


def test_client_covers_vocabulary():
    """The 2D client names every prop kind, every place id of the catalogue and every operator the server can send, each as a
    whole word: a kind added to the server later cannot be silently missing from the client."""
    import os
    import re
    import layout as LY
    import server
    with open(os.path.join(server.STATIC, "town2d.html"), encoding="utf-8") as f:
        page = f.read()
    for word in list(LY.PROP_SIZE) + list(gen.CATALOG) + list(server.OP_ORDER):
        assert re.search(r"(?<![A-Za-z0-9_])" + re.escape(word) + r"(?![A-Za-z0-9_])", page), word


# ---------------------------------------------------------------- turn updates (docs/turn_update_spec.md, section 10)

class _Scripted:
    """A fake model for the turn operators: chosen `turn` / `react` outputs per person id (merged into a carry-on answer);
    every other operator is answered by the mock client. mock = False, so the phases go through the thread pool."""
    mock = False
    base_url = "scripted"

    def __init__(self, turn=None, react=None):
        self.inner = LLMClient("x", mock=True)
        self.turn, self.react, self.asked = dict(turn or {}), dict(react or {}), []

    def chat(self, system, user, schema, max_tokens=700, temperature=0.7, extra=None):
        import json
        import turns as T
        props = (schema or {}).get("properties", {})
        kind = "turn" if "deed" in props else "react" if "reactions" in props else None
        if kind is None:
            return self.inner._mock(schema, user)
        view = json.JSONDecoder().raw_decode(user)[0]          # a retry appends the rejection reasons after the view
        nid = view["you"]["id"]
        self.asked.append((kind, nid, view, schema))
        out = T.turn_fallback(view) if kind == "turn" else {"mood": view["you"]["mood"], "reactions": []}
        out.update(getattr(self, kind).get(nid, {}))
        return {"text": json.dumps(out), "usage": {"prompt_tokens": 400, "completion_tokens": 60}, "latency": 0.0, "schema_valid": True, "parsed": out}


def _turn_game(**script):
    c = _Scripted(**script)
    return G.Game(c, seed=0, quiet=True, flags={"flesh": False}, turns=True), c


def _pair(g):
    """Two people who will be at the same place (not the player's) when the next turn update runs; the hour of that update."""
    import turns as T
    h = T.next_boundary(g.hour)
    assert W.is_turn_hour(h), h
    for l in g.spec["locations"]:
        here = [x for x in W.present_at(g.world, l, g.day, h) if T.in_scope(g.world, x, g.day)]
        if len(here) >= 2 and l != g.player["location"]:
            return l, here[0], here[1]
    raise AssertionError("no two people together")


def _deed(g, nid):
    """What the last turn update recorded for this person."""
    last = [t for t in g.transcript if t["kind"] == "turn"][-1]
    return next(d for d in last["deeds"] if d["npc"] == nid)


def test_turns_off_no_calls():
    g = G.Game(LLMClient("x", mock=True), seed=0, quiet=True)
    g.act("/rest 2")
    g.act("/endturn")
    assert g.turns is False and g.turn_no == 0 and "turn" not in g.meters and "react" not in g.meters
    assert not any(t["kind"] in ("turn", "npc_act") for t in g.transcript)
    assert g.transcript[-1]["text"].startswith("You are not sure how to do that") and g.hour == 6     # /endturn is no command without turns
    assert not any("intent" in n or "log" in n or "notes" in n for n in g.world["npcs"].values()) and "moves" not in g.world


def test_turns_schedule_and_endturn():
    g, c = _turn_game()
    d0 = g.day
    assert g.hour == 8 and g.turn_no == 0
    g.act("/sleep")                      # 08:00 -> 06:00 of the next day: asleep, so only the 06:00 update runs
    g.act("/rest 1")                     # one full day: 06:00 -> 06:00, again only the 06:00 update
    ran = [(t["day"], t["hour"]) for t in g.transcript if t["kind"] == "turn"]
    assert ran == [(d0 + 1, 6), (d0 + 2, 6)], ran
    assert g.turn_no == len(ran) == 2 and [t["turn"] for t in g.transcript if t["kind"] == "turn"] == [1, 2]
    g.act("/endturn")
    assert (g.day, g.hour, g.turn_no) == (d0 + 2, 9, 3)
    g.act("/wait"); g.act("/endturn")    # 10:00 -> 12:00, two hours
    assert (g.hour, g.turn_no) == (12, 4) and "(2 hours)" in g.transcript[-1]["text"]
    for want in (15, 18, 21):
        g.act("/endturn")
        assert g.hour == want
    awake = [t["hour"] for t in g.transcript if t["kind"] == "turn" and t["day"] == d0 + 2]
    assert awake == [6, 9, 12, 15, 18, 21], awake      # six per waking day
    n = g.turn_no
    g.act("/endturn"); assert (g.day, g.hour, g.turn_no) == (d0 + 3, 0, n)       # the night is rules only
    g.act("/endturn"); assert (g.hour, g.turn_no) == (3, n)
    g.act("/endturn"); assert (g.hour, g.turn_no) == (6, n + 1)
    asked = collections.Counter(k for k, *_ in c.asked)
    assert asked["turn"] == g.meters["turn"].calls >= g.turn_no * 4 and asked["react"] == 0      # the meters lose no call in the thread pool


def test_turn_give_coins():
    import turns as T
    g, c = _turn_game()
    for have, ask, moved in ((4, 9, 4), (50, 10, 10), (50, 25, 10), (0, 3, 0)):      # capped by what the giver has, and by ten
        loc, a, b = _pair(g)
        A, B = g.world["npcs"][a], g.world["npcs"][b]
        A["money"] = have
        c.turn = {a: {"target": b, "effect": "give_coins", "amount": ask, "deed": f"{A['name']} pressed some coins into the hand of {B['name']}."}}
        total, b0 = T.total_coins(g), B["money"]
        g.act("/endturn")
        assert (A["money"], B["money"]) == (have - moved, b0 + moved) and T.total_coins(g) == total, (have, ask)
        assert _deed(g, a)["applied"] is (moved > 0) and _deed(g, a)["effect"] == "give_coins"
        assert g.last_turn["coins_before"] == g.last_turn["coins_after"]
    logs = " ".join(line for n in g.world["npcs"].values() for line in n.get("log", []))
    assert "gave four coins to" in logs and "gave you ten coins" in logs and not any(ch.isdigit() for ch in logs)      # sums in words
    facts = [f for f in g.facts.values() if f["type"] == "doing"]
    assert len(facts) == 3 and all(f["text"] == f["rumor"] and len(f["npcs"]) >= 2 for f in facts)
    assert all(f["id"] in g.world["npcs"][x]["knows"] for f in facts for x in f["npcs"])                           # giver, receiver, onlookers
    assert all(len(n.get("log", [])) <= 8 for n in g.world["npcs"].values())


def test_turn_ask_coins():
    import turns as T
    g, c = _turn_game()
    for react, moved in ((None, 0), ({"accept": False, "say": "Not today.", "feeling": -1}, 0), ({"accept": True, "say": "Take it.", "feeling": 0}, 3),
                         ({"accept": True, "say": "", "feeling": 0}, 2)):
        loc, a, b = _pair(g)
        A, B = g.world["npcs"][a], g.world["npcs"][b]
        A["money"], B["money"] = 20, (2 if moved == 2 else 20)       # last case: the target has only two coins
        c.turn = {a: {"target": b, "effect": "ask_coins", "amount": 3, "deed": f"{A['name']} asked {B['name']} for a few coins."}}
        c.react = {b: {"reactions": [dict(react, to=a)]}} if react else {}
        total, rel = T.total_coins(g), B["relationships"].get(a, 0)
        g.act("/endturn")
        assert (A["money"], B["money"]) == (20 + moved, (2 if moved == 2 else 20) - moved) and T.total_coins(g) == total, react
        d = _deed(g, a)
        assert d["applied"] is (moved > 0) and (d["reaction"] is None) == (react is None)
        assert B["relationships"].get(a, 0) == max(-5, rel + (react or {}).get("feeling", 0))
        assert ("react", b) in [(k, n) for k, n, *_ in c.asked]         # the person asked always gets their call
        if not moved:
            assert "refused" in A["log"][-1] and "refused" in " ".join(B["log"][-2:]) and d.get("fact") in g.facts        # a refusal is talked about
    asks = [v for k, n, v, _ in c.asked if k == "react"]
    assert asks[-1]["aimed_at_you"][0]["asks_you_for_coins"] == 3 and asks[-1]["aimed_at_you"][0]["from"] == a


def test_turn_tell_fact():
    import llm
    import turns as T
    g, c = _turn_game()
    loc, a, b = _pair(g)
    A, B = g.world["npcs"][a], g.world["npcs"][b]
    other = next(x for x in g.world["npcs"] if x not in (a, b))
    g.add_fact("t_known", "The mill wheel cracked in the night and nobody has mended it.", "They say the mill wheel cracked.", loc, [a], "windfall")
    g.add_fact("t_secret", "A chest of silver lies under the chapel floor.", "", loc, [other], "windfall")
    enum = llm.turn_schema(T.turn_view(g, a))["properties"]["fact"]["enum"]
    assert enum[0] == "none" and "t_known" in enum and "t_secret" not in enum        # only what the teller knows can be chosen
    c.turn = {a: {"target": b, "effect": "tell_fact", "fact": "t_known", "deed": f"{A['name']} leaned over and told {B['name']} the news."}}
    g.act("/endturn")
    assert "t_known" in B["knows"] and _deed(g, a)["applied"] is True
    loc, a2, b2 = _pair(g)
    assert (a2, b2) == (a, b)
    c.turn[a]["fact"] = "t_secret"                                                    # forced past the schema: the rules drop it
    g.act("/endturn")
    assert "t_secret" not in B["knows"] and "t_secret" not in A["knows"] and _deed(g, a)["applied"] is False


def test_turn_go_to():
    import turns as T
    g, c = _turn_game()
    loc, a, b = _pair(g)
    A = g.world["npcs"][a]
    h = T.next_boundary(g.hour)
    dest = next(l for l, L in g.world["locations"].items() if L["open_state"] == "open" and l not in (loc, A["workplace"], A["home"]))
    c.turn = {a: {"effect": "go_to", "place": dest, "deed": f"{A['name']} put down the work and walked off."}}
    g.act("/endturn")
    assert g.hour == h and _deed(g, a)["applied"] is True and g.world["moves"][a] == [{"day": g.day, "from": h, "to": h + 3, "loc": dest}]
    for hour in (h, h + 1, h + 2):
        assert a in W.present_at(g.world, dest, g.day, hour) and a not in W.present_at(g.world, loc, g.day, hour)
    assert a in g.present(dest) and A["location"] == dest
    plain = copy.deepcopy(g.world); plain.pop("moves")
    assert W.scheduled_location(g.world, a, g.day, h + 3) == W.scheduled_location(plain, a, g.day, h + 3) == loc     # back on schedule
    c.turn = {}
    g.act("/endturn")
    assert a in g.present(loc) and len(g.world["moves"][a]) == 1
    closed = next(l for l, L in g.world["locations"].items() if l not in (loc, dest, A["workplace"], A["home"]) and L["type"] == "home")
    g.world["locations"][closed]["open_state"] = "closed"
    for place in (closed, "no_such_place", None):                                     # shut, unknown, or where they already are: dropped
        place = place or W.scheduled_location(g.world, a, g.day, T.next_boundary(g.hour))
        c.turn = {a: {"effect": "go_to", "place": place, "deed": f"{A['name']} made for the door."}}
        g.act("/endturn")
        assert _deed(g, a)["applied"] is False and len(g.world["moves"][a]) == 1, place
    assert closed not in [p["id"] for p in T.turn_view(g, a)["places_you_could_go"]]
    g.world["moves"][a][0]["day"] -= 3                                                # old intervals are pruned at the next update
    c.turn, n = {}, g.turn_no
    while g.turn_no == n:
        g.act("/endturn")
    assert "moves" not in W.compress(g.world) and a not in g.world["moves"]


def test_turn_view_is_private():
    import json
    import turns as T
    g = G.Game(LLMClient("x", mock=True), seed=0, quiet=True, turns=True)
    for _ in range(5):
        g.act("/endturn")                                                             # logs, notes and bios exist by now
    names = {nid: n["name"] for nid, n in g.world["npcs"].items()}
    checked = 0
    for nid, n in g.world["npcs"].items():
        if not T.in_scope(g.world, nid, g.day):
            continue
        v = T.turn_view(g, nid)
        loc = v["place"]["id"]
        there = set(W.present_at(g.world, loc, g.day, g.hour)) - {nid}
        assert {o["id"] for o in v["others_here"]} == there and loc == W.scheduled_location(g.world, nid, g.day, g.hour)
        assert ("traveler_here" in v) == (loc == g.player["location"])
        assert len(v["what_you_know"]) <= 6 and all(f["id"] in n["knows"] for f in v["what_you_know"]) and len(v["your_log"]) <= 4
        dump = json.dumps(v)
        known_texts = {g.facts[f]["text"] for f in n["knows"] if f in g.facts}
        for f in g.facts.values():
            if f["id"] not in n["knows"] and f["text"] and f["text"] not in known_texts:
                assert f["text"] not in dump, (nid, f["id"])
                checked += 1
        now = json.dumps({k: v.get(k) for k in ("place", "others_here", "traveler_here", "places_you_could_go")})   # the present moment of the view
        assert not any(names[o] in now for o in names if o != nid and o not in there), nid
        assert all(g.world["locations"][p["id"]]["open_state"] == "open" and p["id"] != loc for p in v["places_you_could_go"])
    assert checked > 50


def test_turn_invalid_twice_is_fallback():
    g, c = _turn_game()
    loc, a, b = _pair(g)
    A, B = g.world["npcs"][a], g.world["npcs"][b]
    c.turn = {a: {"deed": "Nope.", "target": b, "effect": "give_coins", "amount": 5, "mood": "angry", "intent": "Take everything.",
                  "regard": [{"of": b, "change": -2}]}}
    drop = lambda n: {k: v for k, v in n.items() if k != "location"}                  # the clock moves everyone's location field
    before = copy.deepcopy((drop(A), B["money"], B["relationships"], B["knows"]))
    g.act("/endturn")
    assert (drop(A), B["money"], B["relationships"], B["knows"]) == before, "the fallback changed something"
    assert not any(k in A for k in ("intent", "log", "notes")) and B["log"] == [f"You got on with your day at {g.loc_name(loc)}."]
    m = g.meters["turn"]
    assert m.fallbacks == 1 and m.retries == 1 and m.violations["bad_deed_length"] == 2 and m.violations["deed_must_name_you"] == 2
    assert _deed(g, a)["accepted"] is False and _deed(g, a)["applied"] is False and "react" not in g.meters
    assert sum(1 for k, n, *_ in c.asked if (k, n) == ("turn", a)) == 2 and [t["op"] for t in g.transcript if t["kind"] == "fallback" and t["op"] in ("turn", "react")] == ["turn"]
    others = [d for d in [t for t in g.transcript if t["kind"] == "turn"][-1]["deeds"] if d["npc"] != a]
    assert others and all(d["accepted"] for d in others)


def test_turn_soft_state():
    g, c = _turn_game()
    loc, a, b = _pair(g)
    A, B = g.world["npcs"][a], g.world["npcs"][b]
    A["relationships"][b], B["relationships"][a] = 4, -4
    c.turn = {a: {"mood": "angry", "intent": "Have it out with the neighbours before nightfall.", "target": b, "say": "We need to talk.",
                  "deed": f"{A['name']} squared up to {B['name']}.", "regard": [{"of": b, "change": 2}, {"of": "nobody_here", "change": 2}]}}
    c.react = {b: {"mood": "sad", "reactions": [{"to": a, "accept": False, "say": "Leave me be.", "feeling": -2}]}}
    g.act("/endturn")
    assert A["mood"] == "angry" and A["intent"] == "Have it out with the neighbours before nightfall." and B["mood"] == "sad"
    assert A["relationships"][b] == 5 and B["relationships"][a] == -5 and "nobody_here" not in A["relationships"]     # clamped to [-5, 5]
    assert _deed(g, a)["reaction"] == {"accept": False, "say": "Leave me be.", "feeling": -2}
    fid = _deed(g, a)["fact"]                                                         # a feeling of two is notable: a fact, and a note on each side
    assert g.facts[fid]["type"] == "doing" and g.facts[fid]["text"] == f"{A['name']} squared up to {B['name']}." and (fid, "") in g.rumor_queue
    assert A["notes"][b] and B["notes"][a] and "spoke to" in A["log"][-1] and A["name"] + " spoke to you" in " ".join(B["log"][-2:])
    kept = W.compress(g.world)["npcs"][a]
    assert kept["intent"] == A["intent"] and kept["log"] == A["log"] and kept["notes"] == A["notes"]
    # the person's intent and what they did reach the reply operator when the player talks to them
    g.act("/move " + W.scheduled_location(g.world, a, g.day, g.hour + 1))
    g.act("/talk " + a + " Good day to you.")
    said = [t for t in g.transcript if t["kind"] == "npc" and t["npc"] == a][-1]
    assert said["ctx"]["you"]["your_intent"] == A["intent"] and said["ctx"]["you"]["what_you_did_lately"] == A["log"][-3:]


def test_turn_mock_three_days():
    import turns as T
    g = G.Game(LLMClient("x", mock=True), seed=0, quiet=True, turns=True)
    seen, orig = [], T.turn_update

    def counted(game):
        before = T.total_coins(game)
        orig(game)
        seen.append((before, T.total_coins(game)))
    T.turn_update = counted
    try:
        for _ in range(24):                                                           # three days, awake, eight turns of the clock a day
            g.act("/endturn")
    finally:
        T.turn_update = orig
    assert len(seen) == g.turn_no == 18 and all(b == a for b, a in seen), seen        # the turn update itself never makes or loses a coin
    deeds = [d for t in g.transcript if t["kind"] == "turn" for d in t["deeds"]]
    assert g.meters["turn"].calls == len(deeds) and g.meters["turn"].fallbacks == 0 and all(d["accepted"] for d in deeds)
    aimed = [d for d in deeds if d["target"] != "none"]
    assert aimed and g.meters["react"].calls > 0 and all(d["effect"] == "none" and d["reaction"] is None for d in aimed)    # the mock: a spoken deed now and then
    assert sum(1 for n in g.world["npcs"].values() if n.get("bio")) >= 8 and g.meters["bio"].calls > 0                 # at most two bios a turn
    assert not [t for t in g.transcript if t["kind"] == "fallback" and t["op"] in ("turn", "react")]


def test_server_turns():
    import io
    import json
    import os
    import server
    assert server.STATE["turns"] is True and server.OP_ORDER[-2:] == ["turn", "react"]         # on by default in the server
    server.STATE["client"] = LLMClient("x", mock=True)
    server.new_game(0)

    def post(path, body):
        raw = json.dumps(body).encode()
        h = server.H.__new__(server.H)
        h.path, h.command, h.request_version, h.requestline, h.client_address = path, "POST", "HTTP/1.1", f"POST {path} HTTP/1.1", ("127.0.0.1", 0)
        h.headers, h.rfile, h.wfile = {"Content-Length": str(len(raw))}, io.BytesIO(raw), io.BytesIO()
        h.do_POST()
        return json.loads(h.wfile.getvalue().partition(b"\r\n\r\n")[2])
    g = server.STATE["game"]
    assert server.view(g)["turn"] == {"on": True, "n": 0, "hours": 3, "next_hour": 9} and server.view(g)["last"] is None
    v = post("/api/act", {"text": "/look"})
    assert v["last"]["turn_log"] == [] and v["turn"]["n"] == 0                         # no boundary crossed
    v = post("/api/act", {"text": "/endturn"})
    log = v["last"]["turn_log"]
    assert v["turn"] == {"on": True, "n": 1, "hours": 3, "next_hour": 12} and v["hour"] == 9 and {"turn"} <= {o["op"] for o in v["last"]["ops"]}
    assert len(log) == sum(1 for n in g.world["npcs"].values() if n["alive"] and not n["away"] and n["ill_until"] < g.day)
    for d in log:
        assert {"npc", "name", "place", "place_name", "thought", "deed", "say", "target", "target_name", "effect", "applied", "reaction"} <= set(d)
        assert d["turn"] == 1 and d["name"] == g.npc_name(d["npc"]) and d["name"].split()[0] in d["deed"]
    for _ in range(12):
        v = post("/api/act", {"text": "/endturn"})
    acts = [t for t in g.transcript if t["kind"] == "npc_act"]
    assert acts and all(t in server.view(g)["transcript"] for t in acts)                # the deeds the player saw are in the story stream
    v = post("/api/reset", {"seed": 0})
    assert v["last"]["turn_log"] == [] and v["turn"]["n"] == 0
    server.STATE["turns"] = False
    try:
        server.new_game(0)
        v = post("/api/act", {"text": "/endturn"})
        assert v["turn"]["on"] is False and v["turn"]["n"] == 0 and v["last"]["turn_log"] == [] and v["hour"] == 8
    finally:
        server.STATE["turns"] = True
    with open(os.path.join(server.STATIC, "town2d.html"), encoding="utf-8") as f:
        page = f.read()
    for word in ("turn", "react", "npc_act", 'data-key="endturn"', "结束回合", "这一回合每个人做了什么", "turn_log", "to_player"):
        assert word in page, word


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
