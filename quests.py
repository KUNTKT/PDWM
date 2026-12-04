"""Rule-generated tasks (the goal loop). The rules decide who needs what, track completion and pay; the LLM only phrases
the offer and the thanks inside the NPC's normal reply.

  deliver  carry a letter from the giver to a named person (in another settlement when one is known, else elsewhere here)
  fetch    bring the giver N of an item sold or found somewhere else in the settlement
  message  tell a named person something the giver knows and they do not
"""
from __future__ import annotations

DEADLINE_DAYS = 12
FOUND_ITEMS = ["fish", "herbs"]


def make_quest(g, giver: str) -> dict | None:
    """Pick a task the giver plausibly needs. Deterministic in (seed, giver, day)."""
    import world as W
    w, spec = g.world, g.spec
    n = w["npcs"][giver]
    day = g.day
    if any(q["giver"] == giver and q["status"] == "open" for q in g.player["quests"]):
        return None
    qid = f"q{len(g.player['quests']) + 1}"
    h = W._h(g.atlas.seed, "quest", giver, day)
    others = [x for x in w["npcs"].values() if x["id"] != giver and x["alive"] and not x["away"]]
    wp = n["workplace"]
    owns = wp and w["locations"][wp].get("owner") == giver
    # 1. a keeper wants stock from elsewhere in town, or something found (fish, herbs); any keeper, more often when short of cash
    if owns and (w["locations"][wp].get("cash", 999) < 80 or h < 0.7):
        cands = [it for it, v in spec["items"].items() if v["shop"] != wp and it != "room"] + [f for f in FOUND_ITEMS
                 if any(l in spec["locations"] for l in ("docks", "mill", "saltworks", "farm", "orchard", "lumber_camp"))]
        if cands:
            item = cands[int(W._h(g.atlas.seed, "qitem", giver, day) * len(cands))]
            price = sum(v["price"] for it, v in spec["items"].items() if it == item) or 4
            return {"id": qid, "type": "fetch", "giver": giver, "giver_place": g.key, "target": None, "target_place": g.key, "item": item, "count": 2,
                    "fact": None, "reward": 6 + 2 * price, "status": "open", "day": day, "deadline": day + DEADLINE_DAYS,
                    "text": f"bring {n['name']} 2 {item}" + (" (the shop is short of stock)" if w["locations"][wp].get("cash", 999) < 80 else "")}
    # 1b. a worker wants a hand: do a shift beside them
    if not owns and wp and w["locations"][wp]["type"] == "work" and h < 0.5:
        return {"id": qid, "type": "shift", "giver": giver, "giver_place": g.key, "target": None, "target_place": g.key, "item": None, "count": 1,
                "fact": None, "reward": 5, "status": "open", "day": day, "deadline": day + 4, "where": wp,
                "text": f"work a shift at {W.loc_name(w, wp)} beside {n['name']} (they are short-handed)"}
    # 2. a letter to someone in another known settlement
    far = [e for e in g.atlas.s.values() if e["key"] != g.key and e["key"] in g.visited]
    if far and n["sociability"] >= 0.45 and h < 0.7:
        e = far[int(h * len(far))]
        ew = e["world"] if e["world"] else None
        people = sorted((x for x in (ew["npcs"].values() if ew else []) if x["alive"] and not x["away"]), key=lambda x: -x["sociability"])
        if not people and e["summary"]:
            people = [{"id": k, "name": next((r[1] for r in e["spec"]["npcs"] if r[0] == k), k)} for k in list(e["summary"]["npcs"])[:3]]
        if people:
            t = people[0]
            item = f"letter for {t['name']}"
            g.player["inventory"][item] += 1
            return {"id": qid, "type": "deliver", "giver": giver, "giver_place": g.key, "target": t["id"], "target_place": e["key"], "item": item, "count": 1,
                    "fact": None, "reward": 20, "status": "open", "day": day, "deadline": day + DEADLINE_DAYS,
                    "text": f"carry a letter from {n['name']} to {t['name']} in {e['spec']['name']}"}
    # 3. pass a message to a friend or relative here who does not know it yet
    known = [g.facts[f] for f in n["knows"] if f in g.facts and g.facts[f]["type"] not in ("plan", "news", "letter", "hearsay", "doing") and not g.facts[f]["type"].startswith("deed_")
             and "traveler" not in g.facts[f]["text"].lower()]
    friends = [x for x in others if n["relationships"].get(x["id"], 0) >= 2 or any(k == x["id"] for k, _ in W.kin_of(w, giver))]
    for f in sorted(known, key=lambda f: -f["day"]):
        for t in friends:
            if f["id"] not in t["knows"]:
                return {"id": qid, "type": "message", "giver": giver, "giver_place": g.key, "target": t["id"], "target_place": g.key, "item": None, "count": 0,
                        "fact": f["id"], "reward": 6, "status": "open", "day": day, "deadline": day + DEADLINE_DAYS,
                        "text": f"tell {t['name']} what {n['name']} knows: {f['rumor'] or f['text']}"}
    # 3b. go and see how someone is doing (visit), report back
    if others and h > 0.8:
        t = sorted(others, key=lambda x: (x["home"] == n["home"], -abs(n["relationships"].get(x["id"], 0))))[0]
        return {"id": qid, "type": "visit", "giver": giver, "giver_place": g.key, "target": t["id"], "target_place": g.key, "item": None, "count": 0,
                "fact": None, "reward": 5, "status": "open", "day": day, "deadline": day + DEADLINE_DAYS, "seen": False,
                "text": f"go and see how {t['name']} ({t['occupation']}) is doing, then come back and tell {n['name']}"}
    # 4. a letter to someone else in this settlement
    if others:
        t = sorted(others, key=lambda x: (x["home"] == n["home"], -n["relationships"].get(x["id"], 0)))[0]
        item = f"letter for {t['name']}"
        g.player["inventory"][item] += 1
        return {"id": qid, "type": "deliver", "giver": giver, "giver_place": g.key, "target": t["id"], "target_place": g.key, "item": item, "count": 1,
                "fact": None, "reward": 8, "status": "open", "day": day, "deadline": day + DEADLINE_DAYS,
                "text": f"carry a letter from {n['name']} to {t['name']} ({t['occupation']})"}
    return None


def check_progress(g, nid: str) -> list[dict]:
    """Called when the player talks to nid: complete any open task that this conversation fulfils. Returns completed quests."""
    done = []
    for q in g.player["quests"]:
        if q["status"] != "open":
            continue
        if q["type"] == "deliver" and q["target"] == nid and q["target_place"] == g.key and g.player["inventory"].get(q["item"], 0) > 0:
            g.player["inventory"][q["item"]] -= 1
            fid = f"{q['id']}_letter"
            giver_name = next((r[1] for r in g.atlas.s[q["giver_place"]]["spec"]["npcs"] if r[0] == q["giver"]), q["giver"])
            what = "purse" if q["item"].startswith("purse") else "letter"
            g.add_fact(fid, f"{g.npc_name(nid)} received a {what} from {giver_name}, carried by a traveler.", f"A traveler brought {g.npc_name(nid)} a {what} from {giver_name}.",
                       g.player["location"], [nid], "letter")
            done.append(q)
        elif q["type"] == "fetch" and q["giver"] == nid and q["giver_place"] == g.key and g.player["inventory"].get(q["item"], 0) + q.get("got", 0) >= q["count"]:
            g.player["inventory"][q["item"]] -= q["count"] - q.get("got", 0)
            q["got"] = q["count"]
            done.append(q)
        elif q["type"] == "message" and q["target"] == nid and q["target_place"] == g.key:
            g.learn(nid, q["fact"])
            done.append(q)
        elif q["type"] == "visit" and q["target"] == nid and q["target_place"] == g.key and not q.get("seen"):
            q["seen"] = True
            q["report"] = f"{g.npc_name(nid)} is {g.world['npcs'][nid]['mood']}" + (f"; {g.on_your_mind(nid)}" if g.on_your_mind(nid) else "")
        elif q["type"] == "visit" and q["giver"] == nid and q["giver_place"] == g.key and q.get("seen"):
            done.append(q)
        elif q["type"] == "shift" and q["giver"] == nid and q["giver_place"] == g.key and q.get("worked"):
            done.append(q)
    for q in done:
        q["status"] = "done"
        q["done_day"] = g.day
        if q["type"] in ("deliver", "message"):
            g._rel(nid, 2, "task for " + q["giver"])
            g.player["money"] += q["reward"]        # the recipient pays the bearer (keeps it one visit)
        else:
            g._rel(nid, 2, "task done")
            g.player["money"] += q["reward"]
        if q.get("effect"):
            apply_effect(g, q, nid)
    return done


# ================================================================== secrets lead somewhere
#
# A confided secret opens one follow-up task whose completion changes the numbers: a debt settled (two people closer),
# a grudge mended (feud value up, no quarrels for a while, "they made peace" in the rumor mill), a departure cancelled
# (otherwise the person really leaves in a fortnight), a worried relative visited, a letter carried.

def followup_secret(g, nid: str) -> dict | None:
    import world as W
    w = g.world
    n = w["npcs"][nid]
    sec = (n.get("bio") or {}).get("secret") or {}
    kind, about = sec.get("kind"), sec.get("about")
    if any(q.get("secret_of") == nid for q in g.player["quests"]):
        return None
    qid = f"q{len(g.player['quests']) + 1}"
    day = g.day
    base = {"id": qid, "giver": nid, "giver_place": g.key, "target_place": g.key, "count": 1, "status": "open", "day": day, "deadline": day + 8, "secret_of": nid}
    other = w["npcs"].get(about) if about else None
    if other and (not other["alive"] or other["away"]):
        other = None
    if kind == "debt" and other:
        item = f"purse for {other['name']}"
        g.player["inventory"][item] += 1
        return dict(base, type="deliver", target=about, item=item, fact=None, reward=8, effect="settle_debt",
                    text=f"carry {n['name']}'s sealed purse to {other['name']} to settle what is owed, without saying what it is")
    if kind == "grudge_reason" and other:
        fid = f"mend_{nid}_{about}_{day}"
        g.add_fact(fid, f"{n['name']} regrets the bad blood with {other['name']} and would mend it.", f"{n['name']} would make peace with {other['name']}.",
                   g.player["location"], [nid], "mend")
        return dict(base, type="message", target=about, item=None, fact=fid, reward=10, effect="mend_feud",
                    text=f"tell {other['name']} that {n['name']} regrets the bad blood and would mend it")
    if kind == "plan_to_leave":
        kin = [k for k, _ in W.kin_of(w, nid) if w["npcs"][k]["alive"] and not w["npcs"][k]["away"]]
        friends = sorted((o for o, v in n["relationships"].items() if v >= 2 and w["npcs"][o]["alive"] and not w["npcs"][o]["away"]), key=lambda o: -n["relationships"][o])
        t = (kin or friends or [None])[0]
        plan = w.setdefault("departures", {}).get(nid)
        if not t or not plan:
            return None
        fid = f"leaving_{nid}_{day}"
        g.add_fact(fid, f"{n['name']} means to leave {g.spec['name']} for {plan['to']} within days and has told no one.", f"{n['name']} is about to leave for {plan['to']}.",
                   g.player["location"], [nid], "plan_leave")
        return dict(base, type="message", target=t, item=None, fact=fid, reward=6, effect="cancel_leaving", deadline=min(day + 8, plan["day"] - 1),
                    text=f"tell {w['npcs'][t]['name']} that {n['name']} means to leave, before they are gone")
    if kind == "kin_worry" and other:
        return dict(base, type="visit", target=about, item=None, fact=None, reward=5, effect="kin_checked", seen=False,
                    text=f"go and see how {other['name']} is really doing, then come back and tell {n['name']}")
    if kind in ("old_love", "hidden_letter") and other:
        item = f"letter for {other['name']}"
        g.player["inventory"][item] += 1
        return dict(base, type="deliver", target=about, item=item, fact=None, reward=8, effect="love_letter",
                    text=f"carry a letter from {n['name']} to {other['name']}, quietly")
    return None


def apply_effect(g, q: dict, nid: str) -> None:
    """The numbers move when a secret's follow-up is done."""
    w = g.world
    a, b = q["giver"], q.get("target")
    na, nb = w["npcs"].get(a), w["npcs"].get(b) if b else None
    if q["effect"] == "settle_debt" and na and nb:
        na["relationships"][b] = min(4, na["relationships"].get(b, 0) + 2)
        nb["relationships"][a] = min(4, nb["relationships"].get(a, 0) + 2)
        g.add_fact(f"debt_settled_{a}_{g.day}", f"{na['name']} paid {nb['name']} what was owed, through a traveler.", f"{na['name']} has squared things with {nb['name']}.",
                   g.player["location"], [a, b], "settled")
        g.out("sys", f"[Changed] {nb['name']} and {na['name']} are square now.")
    elif q["effect"] == "mend_feud" and na and nb:
        na["relationships"][b] = max(1, na["relationships"].get(b, 0) + 3)
        nb["relationships"][a] = max(1, nb["relationships"].get(a, 0) + 3)
        w.setdefault("cooldown", {})[f"{min(a, b)}|{max(a, b)}"] = g.day + 30
        g.add_fact(f"peace_{a}_{b}_{g.day}", f"{na['name']} and {nb['name']} made peace on day {g.day}, after a traveler carried word between them.",
                   f"{na['name']} and {nb['name']} have made up, people say.", g.player["location"], [a, b], "peace")
        g.out("sys", f"[Changed] {na['name']} and {nb['name']} are no longer at odds.")
    elif q["effect"] == "cancel_leaving" and na:
        plan = w.get("departures", {}).pop(a, None)
        g.add_fact(f"stays_{a}_{g.day}", f"{na['name']} has decided to stay in {g.spec['name']} after all.", f"{na['name']} is staying after all.",
                   g.player["location"], [a] + ([b] if b else []), "stays")
        g.out("sys", f"[Changed] {na['name']} will stay" + (f"; the road to {plan['to']} can wait." if plan else "."))
    elif q["effect"] == "kin_checked" and na and nb:
        g.add_fact(f"kin_checked_{a}_{g.day}", f"{na['name']} knows now how {nb['name']} is doing, from a traveler who went to see.", "", g.player["location"], [a], "settled")
    elif q["effect"] == "love_letter" and na and nb:
        nb["relationships"][a] = min(4, nb["relationships"].get(a, 0) + 2)
        g.out("sys", f"[Changed] {nb['name']} keeps the letter; something between them has shifted.")


def note_shift(g, loc: str):
    """Called when the player works a shift: fulfils a 'shift' task at that workplace (paid when they talk to the giver)."""
    for q in g.player["quests"]:
        if q["status"] == "open" and q["type"] == "shift" and q["giver_place"] == g.key and q.get("where") == loc:
            q["worked"] = True


def expire(g):
    for q in g.player["quests"]:
        if q["status"] == "open" and g.day > q["deadline"]:
            q["status"] = "failed"
            if q["giver_place"] == g.key:
                g._rel(q["giver"], -1, "task failed")


def active(g) -> list[dict]:
    return [q for q in g.player["quests"] if q["status"] == "open"]


# ================================================================== the main thread: why the traveler came
#
# Rule-built, LLM-phrased. At the start the player is looking for someone who left the origin for a settlement two
# roads away. Two people at the origin know which road they took; the person exists (as a resident) in the far
# settlement, with a fact about their arrival. Talking to them closes the thread and opens the world a little more.

def setup_main(g) -> dict | None:
    import gen
    import world as W
    seed = g.atlas.seed
    here = g.here
    roads = g.atlas.roads(here)
    if not roads:
        return None
    r1 = roads[int(W._h(seed, "main_r1") * len(roads))]
    mid = tuple(r1["to"])
    roads2 = [r for r in g.atlas.roads(mid) if tuple(r["to"]) != tuple(here)]
    r2 = roads2[int(W._h(seed, "main_r2") * len(roads2))] if roads2 else None
    far = tuple(r2["to"]) if r2 else mid
    e = g.atlas.ensure(far)          # materialise the far settlement now so the person really lives there
    far_spec = e["spec"]
    homes = [l for l, v in far_spec["locations"].items() if v["type"] == "home"]
    work = [l for l, v in far_spec["locations"].items() if v["type"] == "work"]
    row = gen.new_npc(seed, far_spec, "sought", "worker" if work else "unemployed", work[0] if work else None, homes[0])
    nid, name, occ, wp, home, money, soc = row
    rel = ["your cousin", "your brother", "your sister", "an old friend", "your former master"][int(W._h(seed, "main_rel") * 5)]
    far_spec["npcs"].append(list(row))
    if e["world"] is not None:
        e["world"]["npcs"][nid] = W.npc_runtime({"id": nid, "name": name, "occupation": occ, "workplace": wp, "home": home, "money": money,
                                                   "mood": "calm", "alive": True, "location": home, "sociability": soc, "relationships": {}})
    main = {"id": "main", "type": "find", "giver": None, "giver_place": g.key, "target": nid, "target_place": gen.key(far), "item": None, "count": 0,
            "fact": None, "reward": 30, "status": "open", "day": g.day, "deadline": g.day + 90, "rel": rel, "name": name,
            "route": [r1["dir"]] + ([r2["dir"]] if r2 else []), "far_name": far_spec["name"], "mid_name": g.atlas.spec(mid)["name"],
            "text": f"find {name}, {rel}, who wrote last from {g.spec['name']} and has not been heard of since"}
    g.player["quests"].append(main)
    # the settlement in between saw them pass: its stall keeper or innkeeper remembers a stranger heading on
    if r2:
        em = g.atlas.ensure(mid)
        mw = em["world"]
        keeper = mw["locations"].get(em["spec"]["square"], {}).get("owner") or (mw["locations"].get(em["spec"]["inn"], {}).get("owner") if em["spec"].get("inn") else None)
        if keeper:
            g.add_fact("main_clue_mid", f"A stranger called {name}, from {g.spec['name']}, passed through {em['spec']['name']} some weeks ago and went on by the {r2['dir']} road.",
                       f"A stranger called {name} passed through here heading {r2['dir']}.", em["spec"]["square"], [keeper], "clue", mw, g.day - 15)
    # clues: everyone remembers the stranger; the innkeeper knows which road they took; the square's merchant knows where they were headed
    everyone = [i for i, n in g.world["npcs"].items() if n["alive"] and not n["away"]]
    inn_owner = g.world["locations"].get(g.spec["inn"], {}).get("owner") if g.spec.get("inn") else None
    merchant = g.world["locations"].get(g.spec["square"], {}).get("owner")
    bys = sorted(g.world["npcs"], key=lambda i: -g.world["npcs"][i]["sociability"])
    c1 = inn_owner or bys[0]
    c2 = merchant if merchant and merchant != c1 else next(b for b in bys if b != c1)
    knowers = list(dict.fromkeys([c1, c2] + bys[:max(2, len(bys) // 3)]))
    g.add_fact("main_clue0", f"A stranger called {name} stayed in {g.spec['name']} for some days last month, asking about work and the roads.",
               f"A stranger called {name} was in {g.spec['name']} last month.", g.spec["square"], knowers, "clue", g.world, g.day - 20)
    g.add_fact("main_clue1", f"{name} left {g.spec['name']} by the {r1['dir']} road some weeks ago, on foot, with a small pack.",
               f"{name} left {g.spec['name']} by the {r1['dir']} road a few weeks back.", g.spec["square"], [c1], "clue", g.world, g.day - 20)
    g.add_fact("main_clue2", f"{name} talked of finding work in {far_spec['name']}" + (f", beyond {g.atlas.spec(mid)['name']}" if r2 else "") + ".",
               f"{name} was asking about the way to {far_spec['name']}.", g.spec["square"], [c2], "clue", g.world, g.day - 20)
    return main


def main_arrival_fact(g):
    """When the far settlement is first materialised, the sought person has an arrival fact its people know."""
    m = next((q for q in g.player["quests"] if q["id"] == "main"), None)
    if not m or m["status"] != "open" or g.key != m["target_place"] or m.get("placed"):
        return
    w = g.world
    if m["target"] not in w["npcs"]:
        import gen
        import world as W
        row = next((r for r in g.spec["npcs"] if r[0] == m["target"]), None)
        if row:
            nid, name, occ, wp, home, money, soc = row
            w["npcs"][nid] = W.npc_runtime({"id": nid, "name": name, "occupation": occ, "workplace": wp, "home": home, "money": money,
                                            "mood": "calm", "alive": True, "location": home, "sociability": soc, "relationships": {}})
    m["placed"] = True
    everyone = [i for i, n in w["npcs"].items() if n["alive"] and not n["away"]]
    g.add_fact("main_arrival", f"{m['name']} arrived in {g.spec['name']} some weeks ago, a stranger from {g.atlas.origin_spec['name']}, and found work here.",
               f"{m['name']} came here from {g.atlas.origin_spec['name']} not long ago.", g.spec["square"], everyone, "clue", w, g.day - 10)


def check_main(g, nid: str) -> dict | None:
    m = next((q for q in g.player["quests"] if q["id"] == "main"), None)
    if m and m["status"] == "open" and m["target"] == nid and g.key == m["target_place"]:
        m["status"] = "done"
        m["done_day"] = g.day
        g.player["money"] += m["reward"]
        g._rel(nid, 3, "found at last")
        return m
    return None


def followup_letter(g, nid: str) -> dict | None:
    """After the reunion: carry a letter back to the origin's innkeeper (closes the loop and gives a reason to return)."""
    o = g.atlas.entry((0, 0))
    spec = g.atlas.origin_spec
    inn = spec.get("inn")
    owner = None
    if o and o["world"] is not None and inn:
        owner = o["world"]["locations"].get(inn, {}).get("owner")
    elif o and o["summary"] and inn:
        owner = o["summary"]["locations"].get(inn, {}).get("owner") or spec["locations"][inn].get("owner")
    if not owner:
        return None
    oname = next((r[1] for r in spec["npcs"] if r[0] == owner), owner)
    item = f"letter for {oname}"
    g.player["inventory"][item] += 1
    qd = {"id": f"q{len(g.player['quests']) + 1}", "type": "deliver", "giver": nid, "giver_place": g.key, "target": owner, "target_place": "0,0", "item": item, "count": 1,
          "fact": None, "reward": 15, "status": "open", "day": g.day, "deadline": g.day + 30,
          "text": f"carry {g.npc_name(nid)}'s letter back to {oname} in {spec['name']}, to say they are alive and settled"}
    g.player["quests"].append(qd)
    return qd
