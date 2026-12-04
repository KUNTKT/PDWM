"""Environment flesh: what a place looks, sounds and smells like, as a *visual spec* the rules own.

Every place gets a deterministic skeleton (building material by terrain, age from the settlement's founding, condition
from the live numbers, two fixed fixtures from a per-type catalogue, light and air by type and hour) plus a cosmetic
weather draw per day and a season from the calendar. The LLM phrases the fixed appearance once per place (validated:
the given fixtures must be named, no people, no digits); after that the scene renderer only receives the spec.

The spec is renderer-agnostic on purpose: `scene_visual()` builds one dict per scene (place, materials, fixtures,
time of day, weather, season, lighting, figures with role/mood/activity, changes) and `visual_prompt()` turns it into
a prompt string. Today the text model renders the dict; a diffusion model can take the prompt string instead without
touching the rule layer.
"""
from __future__ import annotations

import json
import re

import world as W

MATERIAL = {"river": "timber and river stone", "coast": "salt-bleached planks and shingle", "plain": "cob walls under thatch", "hills": "grey fieldstone",
            "forest": "dark logs and bark shingles"}
GROUND = {"river": "packed earth and river cobbles", "coast": "trodden shingle and sand", "plain": "beaten earth and ruts", "hills": "bare rock and thin turf",
          "forest": "roots, needles and black mud"}   # outdoor places are ground, not walls
AGE = {"two winters ago": "new-built", "five years ago": "new-built", "twelve years ago": "weathered", "a generation ago": "old", "before anyone now living was born": "ancient"}
FIXTURES = {
    "market": ["a well with a worn stone rim", "a notice post hung with faded papers", "a weighing beam under a shed roof", "stalls of grey canvas", "a stone trough for horses"],
    "chapel": ["a bell rope with no bell", "a painted saint flaking at the edges", "benches worn pale in the middle", "a box for alms with a new lock", "a row of candle stubs"],
    "town_hall": ["a ledger chained to a desk", "a notice board of tacked parchment", "a scale for tolls", "a bench for petitioners", "a map of the district gone brown"],
    "shrine": ["ribbons tied to the branches", "a bowl of rainwater and coins", "a carved post older than the tree", "stones stacked by travelers"],
    "bakery": ["a long oven mouth glowing red", "flour in the floor cracks", "a paddle hung on two nails", "loaves cooling on a rack", "a cat asleep on the warm bricks"],
    "tavern": ["a long table scarred by knives", "a hearth with a cracked lintel", "tally marks scratched by the door", "a fiddle on a peg", "barrels with chalked names"],
    "smithy": ["a trough of black water", "horseshoes nailed over the lintel", "a bellows patched with leather", "an anvil on an oak stump", "a rack of unfinished blades"],
    "inn": ["a key board behind the counter", "a staircase that creaks on the fourth step", "a map of the district on the wall", "a guest book with few names", "a bell by the door"],
    "apothecary": ["jars with handwritten labels", "bundles of drying herbs under the beams", "a brass scale", "a mortar worn smooth", "a locked cabinet for the strong things"],
    "tannery": ["hides stretched on frames", "vats sunk into the floor", "a reek that clings to clothes", "a scraping beam", "dogs waiting for scraps"],
    "chandler": ["candles hung in pairs by their wicks", "coils of rope to the ceiling", "a salt bin with a wooden scoop", "a smell of tallow", "a window clouded with wax"],
    "farm": ["a gate tied with rope", "furrows running to the hedge", "a scarecrow in a borrowed coat", "a stone wall with a gap", "crows on the fence posts"],
    "mill": ["a wheel the size of a house", "a sluice gate with an iron handle", "sacks stacked to the rafters", "flour dust in the sunlight", "a weir that never stops talking"],
    "docks": ["nets hung to dry", "barges tied two deep", "a crane of grey timber", "fish scales glittering on the boards", "a bollard worn to a shine"],
    "mine": ["carts on wooden rails", "timber props blackened by lamps", "a winding gear with a frayed rope", "a heap of spoil", "lamps hung by the mouth"],
    "quarry": ["white dust on everything", "a face of cut stone", "chisels in a wooden box", "a sledge on rollers", "a pool of milky water"],
    "orchard": ["rows of trees in low stone walls", "a ladder left against a trunk", "baskets in a stack", "windfalls in the grass", "bees in the blossom"],
    "saltworks": ["shallow pans steaming", "rakes of pale wood", "salt crusts on the stones", "a boiling house with a leaning chimney", "a smell of brine and smoke"],
    "lumber_camp": ["stacked logs taller than a man", "a saw pit", "a smell of resin", "a crane of lashed poles", "wood chips underfoot"],
    "charcoal_pits": ["smoking mounds of turf", "blackened faces", "a hut of poles and bark", "a smell that gets into bread", "ash paths between the pits"],
    "north_houses": ["doors painted different colours", "washing on a line", "a dog asleep in a doorway", "herbs in pots on the sills", "a pump at the lane's end"],
    "south_houses": ["low doors and small windows", "a cart with one wheel off", "smoke from every chimney", "a shrine niche in a wall", "children's chalk marks on the step"],
    "east_houses": ["houses leaning toward the road", "a bench where the old men sit", "geese in the yard", "a lantern hook by every door", "a gate that sings in the wind"],
}
GENERIC_FIXTURES = ["a bench worn smooth", "a door that sticks", "a lantern hook", "a water barrel", "a cat that belongs to nobody"]
LIGHT = {"night": "dark, a lamp or two", "dawn": "grey first light", "morning": "low clear light", "midday": "flat bright light", "afternoon": "warm slanting light",
         "evening": "lamps lit, blue outside", "dusk": "red light going"}
AIR_INDOOR = {"inn": "woodsmoke and bread", "tavern": "smoke, ale and wet wool", "smithy": "hot iron and coal", "bakery": "yeast and scorched flour", "apothecary": "dried herbs and vinegar",
              "chapel": "cold stone and tallow", "town_hall": "ink and damp paper", "tannery": "lime and rot", "chandler": "tallow and hemp"}
AIR_OUTDOOR = {"river": "river water and mud", "coast": "salt and weed", "plain": "cut hay and dust", "hills": "wet stone and sheep", "forest": "resin and leaf mould"}
WEATHER = {"spring": ["clear", "showers", "wind", "clear", "fog at first light"], "summer": ["clear", "hot and still", "clear", "a thunderhead building", "haze"],
           "autumn": ["clear", "rain", "wind stripping the trees", "fog", "clear and cold"], "winter": ["snow on the ground", "sleet", "clear and freezing", "snow falling", "grey and still"]}
STYLE = "medieval village, painterly, muted earth tones, natural light, no text"


def season_of(day: int) -> str:
    return ["spring", "summer", "autumn", "winter"][(day // 91) % 4]


DULL_LIGHT = {"dawn": "grey, sodden first light", "morning": "grey flat light", "midday": "dull even light", "afternoon": "dim grey light"}


def light_of(hour: int, weather: str) -> str:
    """Light follows the hour, and the weather when it is thick: no 'low clear light' through showers."""
    part = part_of_day(hour)
    if part in DULL_LIGHT and any(w in weather for w in ("rain", "showers", "sleet", "snow falling", "fog", "grey", "storm", "haze", "thunderhead")):
        return DULL_LIGHT[part]
    return LIGHT[part]


def part_of_day(hour: int) -> str:
    return "night" if hour < 5 or hour >= 21 else "dawn" if hour < 7 else "morning" if hour < 11 else "midday" if hour < 14 else "afternoon" if hour < 17 else "evening" if hour < 20 else "dusk"


def weather_of(seed: int, key: str, day: int, storm: bool) -> str:
    if storm:
        return "storm"
    opts = WEATHER[season_of(day)]
    return opts[int(W._h(seed, "weather", key, day) * len(opts))]


def place_skeleton(seed: int, spec: dict, lid: str, lore: dict | None) -> dict:
    """Pure rules: the fixed look of one place."""
    L = spec["locations"][lid]
    k = spec["key"]
    pool = FIXTURES.get(lid, GENERIC_FIXTURES)
    a = int(W._h(seed, "fixA", k, lid) * len(pool))
    b = int(W._h(seed, "fixB", k, lid) * (len(pool) - 1))
    if b >= a:
        b += 1
    age = "weathered"
    if lore and lore.get("history"):
        age = AGE.get(lore.get("oldest", "twelve years ago"), "weathered")
    outdoor = L["type"] in ("work", "home") or lid in ("market", "shrine")
    material = (GROUND if outdoor else MATERIAL).get(spec["terrain"], "trodden earth" if outdoor else "timber")
    return {"lid": lid, "name": L["name"], "material": material, "age": age, "fixtures": [pool[a], pool[b]], "outdoor": outdoor,
            "air": AIR_OUTDOOR.get(spec["terrain"], "dust") if outdoor else AIR_INDOOR.get(lid, "dust and old wood"),
            "landmark": lore["landmark"] if lore and lore.get("landmark_place") == lid else None}


def place_schema() -> dict:
    return {"type": "object", "properties": {"look": {"type": "string"}, "fixtures": {"type": "string"}, "air": {"type": "string"}},
            "required": ["look", "fixtures", "air"], "additionalProperties": False}


SYSTEM_PLACE = (
    "You describe the fixed appearance of one place in a small settlement for a text game, in plain concrete words, present "
    "tense, with NO people in it. Everything is given as notes; you only phrase them. look: two sentences on the building (indoor) or "
    "the ground and what stands on it (outdoor), its material and age and condition, as given. fixtures: one sentence that names exactly the two given fixtures. "
    "air: one short phrase of what you hear and smell, from the given note. Never add people, names, numbers, shops, signs "
    "with text, or events. Output JSON only.\n\nWorld: "
)


def place_user(sk: dict, condition: str) -> str:
    notes = {"place": sk["name"], "what_it_is": sk.get("flavor", sk["name"]), "material": sk["material"], "age": sk["age"], "condition": condition,
             "fixtures": sk["fixtures"], "air": sk["air"], "outdoor": sk["outdoor"]}
    if sk.get("landmark"):
        notes["landmark_here"] = sk["landmark"]
    return "Notes:\n" + json.dumps(notes)


def place_fallback(sk: dict, condition: str) -> dict:
    verb = "lies on" if sk["outdoor"] else "is built of"
    return {"look": f"{sk['name'][0].upper() + sk['name'][1:]} {verb} {sk['material']}, {sk['age']} and {condition}.",
            "fixtures": f"There is {sk['fixtures'][0]} and {sk['fixtures'][1]}.", "air": f"The air is {sk['air']}."}


def validate_place(out: dict, sk: dict, roster: set[str]) -> list[str]:
    errs = []
    wc = lambda s: len(str(s).split())
    if not (10 <= wc(out.get("look", "")) <= 60):
        errs.append("bad_look_length")
    if not (6 <= wc(out.get("fixtures", "")) <= 40):
        errs.append("bad_fixtures_length")
    if not (2 <= wc(out.get("air", "")) <= 20):
        errs.append("bad_air_length")
    fx = str(out.get("fixtures", "")).lower()
    for f in sk["fixtures"]:
        keys = [w for w in re.findall(r"[a-z]+", f) if len(w) > 3 and w not in ("with", "that", "than", "from", "under", "over", "every", "their", "nobody", "belongs")]
        if not any(w in fx for w in keys[:3]):
            errs.append("fixture_missing")
            break
    blob = " ".join(str(out.get(k, "")) for k in ("look", "fixtures", "air"))
    if re.search(r"\d", blob):
        errs.append("digits")
    caps = [w.strip(".,;:'\"") for w in blob.split()[1:] if w[:1].isupper()]
    if any(c in roster for c in caps):
        errs.append("names_a_person")
    return errs


def condition_of(world: dict, lid: str) -> str:
    L = world["locations"][lid]
    if L["type"] == "shop":
        if L["open_state"] != "open":
            return "shuttered, with " + ("weeds at the step" if L.get("closed_days", 0) > 10 else "the shutters down")
        cash = L.get("cash", 120)
        return "prosperous and well kept" if cash > 200 else "kept up" if cash > 40 else "patched and short of everything"
    return "well used"


# ------------------------------------------------------------------ the renderer-agnostic scene spec

ACTIVITY = {"innkeeper": "wiping the counter", "merchant": "minding the stall", "smith": "at the anvil", "baker": "at the oven", "priest": "by the altar", "clerk": "over a ledger",
            "worker": "at work", "farmer": "in the furrows", "miller": "at the sluice", "dockworker": "hauling nets", "apothecary": "among the jars", "tanner": "at the vats",
            "chandler": "dipping wicks", "unemployed": "standing about"}


def scene_visual(world: dict, env: dict, lid: str, day: int, hour: int, present: list[dict], weather: str, changes: list[str]) -> dict:
    spec = world["spec"]
    sk = env["skeleton"]
    return {"style": STYLE, "settlement": spec["name"], "place": sk["name"], "outdoor": sk["outdoor"], "material": sk["material"], "age": sk["age"],
            "condition": condition_of(world, lid), "fixtures": sk["fixtures"], "landmark": sk.get("landmark"), "season": season_of(day),
            "time": part_of_day(hour), "light": light_of(hour, weather), "weather": weather, "air": sk["air"],
            "figures": [{"role": p["occupation"], "mood": p["mood"], "activity": ACTIVITY.get(p["occupation"], "standing about")} for p in present][:5],
            "changes": changes[:2]}


def visual_prompt(v: dict) -> str:
    """What a diffusion model would receive for this scene: the same spec, flattened. Identity-locking (per-place and
    per-person reference images or seeds) belongs to the image renderer, keyed by settlement/place/npc ids."""
    figs = ", ".join(f"a {f['mood']} {f['role']} {f['activity']}" for f in v["figures"]) or "no people"
    return (f"{v['place']} in {v['settlement']}, {'exterior' if v['outdoor'] else 'interior'}, {v['material']}, {v['age']}, {v['condition']}; "
            f"{v['fixtures'][0]}, {v['fixtures'][1]}" + (f"; {v['landmark']}" if v.get("landmark") else "") +
            f"; {v['season']}, {v['time']}, {v['light']}, weather {v['weather']}; {figs}; {v['style']}")
