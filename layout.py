"""Deterministic 2D town map for one settlement spec ("bands and slots"). The 2D client draws exactly what
make_layout() returns and knows nothing else about geography.

  make_layout(spec, road_dirs, seed) -> dict    pure function of its arguments (no model, no game state, no hash())
  ascii(layout) -> str                          debug dump: ground with overlays, then one line per place
  python3 layout.py [seed] [x] [y]              print the map of the generated settlement at (x, y)
  python3 layout.py [seed] --origin             print the map of the hand-written origin town (world.harrowmere_spec)

Tile coordinates [x, y], x to the right, y down. Ground legend, one character per tile:
  walkable  . grass   f grass with flowers   r road or path   p plaza paving   c crop furrows   s sand   b planks
  blocked   ~ water   T tree   R rock   # footprint of a building or of a blocking prop
The ground alone is enough for collision: every building rect and every blocking prop is '#'.

How a map is put together (d = distance in columns from the 2-wide north-south road, counted outward on either side):
  rows     border | north lane (houses, lane) | north slot row (buildings, forecourt street) | plaza with the 2-wide
           main road through its middle | south slot row | south lane | border. A band that is not needed is left out.
  slots    every shop or public place except the square is a 3x2 building with a 5x2 forecourt south of it; the
           forecourts of a row form an east-west street. Slot i of a side has its forecourt at d = 6i-5 .. 6i-1.
  lanes    houses stand 4 columns apart on both sides of the north-south road, the lane (the zone) runs south of them;
           the east lane is a short row of houses on the north side of the main road, east of the slot row.
  plots    a work site is an 8x8 plot (templates in PLOTS) at the outer edge of one of the four corners, three tiles
           north or south of the main road and joined to it by a path. Plots are placed one by one: a free corner
           first, then where no rows are added, then where the map stays smallest; docks, saltworks and mill go
           west first in river and coast country, and a place whose description names a side ("the fields north of
           town") keeps to it.
  margins  the west margin is the river (2 columns) or the sea with its beach (3 + 1); every other border is closed by
           trees or rocks.
  size     the map is as high as its bands and as wide as what stands on each side of the north-south road, never
           below 30 x 20. The road is therefore centred on the built-up core, and on the map only when both sides
           need the same width (CENTRE_ROAD = True pads the narrower side instead, see below).
  decor    trees, rocks, flowers and the beach go on tiles nothing else uses, never right below a walkable tile of a
           road, lane or zone.
  spots    where people stand. The client lets a person block the tile they stand on, so spots are chosen such that with
           someone on every spot one can still walk to a tile next to each of them, into every zone and out by every road:
           a forecourt keeps the middle of its street row free, a lane its whole second row, a plot its aisles.

The result: {"v": 1, "key", "name", "size", "terrain", "w", "h", "ground": [str] * h, "spawn": [x, y] (on the square),
  "places": {id: {"kind", "type", "name", "outdoor", "rect": [x, y, w, h] or None (the building), "door": [x, y] (the tile
             south of the door, or where one enters the area), "zone": [x, y, w, h] (standing on a walkable tile inside it
             is being at the place), "spots": [[x, y], ...] (where people stand, the keeper first), "label": [fx, fy]
             (top centre, for the name tag), "props": [{"kind", "x", "y", "w", "h", "variant", "ground"}, ...] ("ground" =
             what the prop stands on: the ground itself says '#' there)}},
  "exits": {dir: {"tiles": [[x, y], [x, y]] (on the border), "spawn": [x, y] (two tiles inside)}}}
"""
from __future__ import annotations

from gen import h01

WALKABLE = ".frpcsb"
BLOCKED = "~TR#"
LEGEND = WALKABLE + BLOCKED
DIRS = ("north", "south", "east", "west")
HOME_LANES = ("north_houses", "south_houses", "east_houses")
WET = ("docks", "saltworks", "mill")          # work sites that want the water, in order of need
QUADS = ("NW", "NE", "SW", "SE")
# False: each side of the north-south road is only as wide as what stands on it (a hamlet with one work site is about
# 31 x 20, its road left or right of the middle). True: the narrower side and the east margin are padded with terrain, so
# the road is at the exact centre of the map (the same hamlet is 30 x 26, its plot below the square).
CENTRE_ROAD = False

# the closed prop vocabulary: kind -> (w, h) in tiles; all block except the boat, which lies on water
PROP_SIZE = {"house": (3, 2), "stall": (1, 1), "well": (1, 1), "notice": (1, 1), "shrine_tree": (2, 2), "shrine_stone": (1, 1),
             "scarecrow": (1, 1), "haystack": (1, 1), "fruit_tree": (1, 1), "millhouse": (3, 2), "wheel": (1, 2), "boat": (2, 1),
             "crate": (1, 1), "net": (1, 1), "saltpan": (2, 1), "boilhouse": (2, 2), "minemouth": (3, 2), "cart": (1, 1),
             "rockface": (4, 2), "stoneblock": (1, 1), "logpile": (2, 1), "stump": (1, 1), "sawpit": (2, 1), "mound": (1, 1),
             "hut": (2, 2), "bench": (1, 1), "barrel": (1, 1)}
NONBLOCKING = {"boat"}

# Work plots, 8 x 8: (ground rows, props (kind, column, row), spots (column, row)). Drawn for a plot on the WEST side:
# column 0 is the outer edge, east plots are mirrored. Column 6 is walkable in the first and in the last row, because
# the path from the main road enters there (last row for a plot north of the road, first row for one south of it).
# Spots are in standing order; the first one is where the head of the site works. They are spread so that, with someone
# on every spot, one can still walk from either entrance to a tile next to each of them (people block tiles in the client).
PLOTS = {
    "farm": (["cccccc..", "cccccc..", "cccccc..", "cccccc..", "cccccc..", "cccccc..", "........", "........"],
             [("scarecrow", 2, 2), ("haystack", 7, 1), ("haystack", 7, 4)],
             [(2, 3), (4, 3), (1, 1), (3, 1), (0, 3), (1, 5), (3, 5), (5, 1), (5, 5), (1, 7), (4, 7)]),
    "orchard": (["........", "..f.....", "........", ".....f..", "........", "..f.....", "........", "........"],
                [("fruit_tree", 1, 1), ("fruit_tree", 3, 1), ("fruit_tree", 5, 1), ("fruit_tree", 1, 4), ("fruit_tree", 3, 4), ("fruit_tree", 5, 4)],
                [(3, 2), (2, 1), (4, 1), (1, 2), (5, 2), (2, 4), (4, 4), (1, 5), (3, 5), (5, 5), (0, 1), (0, 4)]),
    "mill": (["~~......", "~~~.....", "~~~.....", "~~~.....", ".~~.....", "........", "........", "........"],
             [("wheel", 2, 1), ("millhouse", 3, 1)],
             [(4, 3), (3, 3), (5, 3), (2, 0), (1, 5), (3, 5), (5, 5), (2, 7), (4, 7), (7, 2), (7, 5), (0, 6)]),
    "docks": (["~~~b....", "~~~b....", "~bbb....", "~~~b....", "~~~b....", "~bbb....", "~~~b....", "~~~b...."],
              [("boat", 1, 3), ("boat", 1, 6), ("net", 5, 1), ("crate", 5, 4), ("crate", 5, 5)],
              [(3, 3), (1, 2), (1, 5), (3, 0), (3, 7), (5, 2), (3, 6), (5, 6), (7, 1), (7, 4), (7, 6), (5, 0)]),
    "saltworks": (["~~ssssss"] * 8,
                  [("saltpan", 2, 1), ("saltpan", 2, 3), ("saltpan", 2, 5), ("saltpan", 5, 5), ("boilhouse", 5, 1)],
                  [(5, 3), (6, 3), (4, 1), (4, 3), (4, 5), (2, 4), (2, 6), (2, 0), (3, 7), (5, 7)]),
    "mine": (["RRRRRR..", "R...RR..", "R...R...", "R.......", "........", "R.......", "........", "R......."],
             [("minemouth", 1, 1), ("cart", 4, 4), ("cart", 1, 6)],
             [(2, 3), (1, 3), (3, 3), (5, 2), (5, 4), (3, 5), (1, 5), (5, 6), (0, 4), (2, 7), (4, 7)]),
    "quarry": (["RRRRRR..", "R....R..", "R.......", "R.......", "........", "........", "R.......", "........"],
               [("rockface", 1, 1), ("stoneblock", 1, 5), ("stoneblock", 4, 5), ("stoneblock", 2, 7)],
               [(3, 3), (2, 3), (1, 3), (4, 3), (5, 2), (2, 5), (3, 5), (5, 5), (0, 4), (1, 7), (4, 7)]),
    "lumber_camp": (["TT.T.T..", "T.......", "........", "T.......", "........", "T.......", "........", "TT.T...."],
                    [("logpile", 2, 2), ("sawpit", 2, 4), ("stump", 5, 4), ("stump", 1, 6), ("logpile", 4, 6)],
                    [(4, 4), (1, 4), (1, 2), (4, 2), (3, 6), (2, 6), (5, 2), (2, 0), (4, 0), (7, 2), (7, 5)]),
    "charcoal_pits": (["........"] * 8,
                      [("hut", 1, 1), ("mound", 5, 1), ("mound", 4, 4), ("mound", 1, 5), ("mound", 5, 6)],
                      [(2, 3), (1, 3), (4, 1), (3, 4), (5, 4), (2, 5), (4, 6), (0, 5), (5, 2), (3, 7), (7, 2), (7, 5)]),
}

# the square, relative to its top-left tile (14 x 6; columns 6-7 and rows 2-3 are the cross of the two roads and stay clear,
# and so do columns 3 and 10: the doors of the two buildings next to the road look down them)
PLAZA_STALLS = [(1, 0), (12, 0), (4, 0), (9, 0)]
PLAZA_WELL, PLAZA_NOTICE = (2, 5), (9, 4)
PLAZA_SPOTS = [(1, 1), (12, 1), (4, 1), (9, 1), (3, 5), (10, 4), (1, 4), (9, 5), (5, 0), (8, 0), (4, 4), (12, 4), (0, 5), (13, 5), (5, 5), (11, 5)]
# a forecourt, relative to its top-left tile (5 x 2): the tile in front of the door first, then along the wall and the two
# outer corners. The middle of the street row stays free, so a full forecourt neither cuts the street nor walls anyone in.
FORECOURT_SPOTS = [(2, 0), (0, 0), (4, 0), (1, 0), (3, 0), (0, 1), (4, 1)]
SLOT_DECOR = {"tavern": "barrel", "inn": "bench", "smithy": "barrel", "bakery": "crate", "chapel": "bench", "town_hall": "notice",
              "apothecary": "bench", "tannery": "barrel", "chandler": "crate"}       # one small thing beside the building
LANE_DECOR = {"north_houses": "well", "south_houses": "cart", "east_houses": "bench"}


class _Canvas:
    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.g = [["."] * w for _ in range(h)]
        self.taken = [[False] * w for _ in range(h)]      # tiles the terrain decor must leave alone

    def paint(self, x0: int, y0: int, ww: int, hh: int, ch: str | None) -> None:
        """Set a rectangle of ground (ch None: only reserve it), clipped to the map."""
        for y in range(max(0, y0), min(self.h, y0 + hh)):
            for x in range(max(0, x0), min(self.w, x0 + ww)):
                if ch:
                    self.g[y][x] = ch
                self.taken[y][x] = True

    def prop(self, props: list, kind: str, x: int, y: int, variant: int = 0) -> None:
        pw, ph = PROP_SIZE[kind]
        under = self.g[y][x]                              # what the prop stands on (the ground itself becomes '#')
        self.paint(x, y, pw, ph, "~" if kind in NONBLOCKING else "#")
        props.append({"kind": kind, "x": x, "y": y, "w": pw, "h": ph, "variant": variant, "ground": under})


def make_layout(spec: dict, road_dirs: list[str], seed: int) -> dict:
    key = str(spec.get("key", ""))
    locs = spec.get("locations", {})
    terrain, size, square = spec.get("terrain", "plain"), spec.get("size", "village"), spec.get("square", "market")
    R = lambda *parts: h01(seed, "layout", key, *parts)
    dirs = [d for d in DIRS if d in road_dirs]

    # ---------------------------------------------------------------- 1. what there is to place
    lanes = [l for l in HOME_LANES if l in locs and l != square]
    works = sorted((l for l in locs if l in PLOTS and l != square), key=lambda l: (WET.index(l) if l in WET else len(WET), R("work", l), l))
    # everything else is a slot (unknown ids too): public buildings first, then tavern and inn, the rest in a per-settlement order
    slots = sorted((l for l in locs if l != square and l not in lanes and l not in PLOTS),
                   key=lambda l: (0 if locs[l].get("type") == "public" else 1 if l in ("tavern", "inn") else 2, R("slot", l), l))
    nl, sl, el = (l in lanes for l in HOME_LANES)

    def house_split(lid: str) -> tuple[int, int]:
        """(west, east) houses of a lane: 4 to 6 in all, by how many people live there."""
        residents = sum(1 for row in spec.get("npcs", []) if len(row) > 4 and row[4] == lid)
        n = max(4, min(6, (residents + 1) // 2))
        a, b = (n + 1) // 2, n // 2
        return (a, b) if R("lane", lid) < 0.5 else (b, a)
    hN = house_split("north_houses") if nl else (0, 0)
    hS = house_split("south_houses") if sl else (0, 0)

    n = len(slots)
    per_side = 2 if n <= 8 else 3 if n <= 12 else -(-n // 4)       # slots per side of the road in one row
    n_north = min(n, 2 * per_side)
    a, b = ("W", "E") if R("side") < 0.5 else ("E", "W")
    north = [((a, b)[i % 2], i // 2 + 1) for i in range(n_north)]            # (side, i) from the centre outward
    south = [((b, a)[i % 2], i // 2 + 1) for i in range(n - n_north)]
    k = {"NW": sum(s == "W" for s, _ in north), "NE": sum(s == "E" for s, _ in north),
         "SW": sum(s == "W" for s, _ in south), "SE": sum(s == "E" for s, _ in south)}

    # ---------------------------------------------------------------- 2. size: margins, bands, corners
    bt = 2 if terrain == "forest" else 1                       # thickness of the closed border
    sea = {"river": 2, "coast": 3}.get(terrain, 0)             # columns of water along the west edge
    mW = {"river": 2, "coast": 4}.get(terrain, bt)             # west margin; the coast has a column of beach after the sea
    mE = mW if CENTRE_ROAD else bt
    e0 = max(7, 6 * k["NE"]) + 1                               # the east lane starts here (d), past the plaza and the slot row
    used = {"NW": max(4, 6 * k["NW"], 4 * hN[0] + 1 if nl else 0), "NE": max(4, 6 * k["NE"], 4 * hN[1] + 1 if nl else 0, e0 + 9 if el else 0),
            "SW": max(4, 6 * k["SW"], 4 * hS[0] + 1 if sl else 0), "SE": max(4, 6 * k["SE"], 4 * hS[1] + 1 if sl else 0)}

    def dims(c: dict) -> tuple[int, int, int, int, int]:
        """(UW, UE, ry, w, h) when corner q holds c[q] plots: UW / UE = columns west / east of the road, ry = top row of the main road."""
        UW = max(7, used["NW"] + 9 * c["NW"], used["SW"] + 9 * c["SW"])
        UE = max(7, used["NE"] + 9 * c["NE"], used["SE"] + 9 * c["SE"])
        if CENTRE_ROAD:
            UW = UE = max(UW, UE)
        while mW + UW + 2 + UE + mE < 30:           # the smallest map is 30 wide: pad the narrower side
            UW, UE = (UW + 1, UE) if UW < UE else (UW, UE + 1)
        ry = max(bt + 3, bt + 4 * nl + (5 if north else 1 if nl else 0) + 2)
        if c["NW"] + c["NE"]:
            ry = max(ry, bt + 11)                   # a plot north of the road: 8 rows and a 3-tile path
        if el:
            ry = max(ry, bt + 4 * nl + 5)           # the east lane's houses must clear the north lane
        h = ry + 4 + (5 if south else 0) + (5 if sl else 1 if south else 0) + bt        # a street always has a free row south of it
        if c["SW"] + c["SE"]:
            h = max(h, ry + 13 + bt)
        return UW, UE, ry, mW + UW + 2 + UE + mE, max(h, 20)

    count = dict.fromkeys(QUADS, 0)
    plot_at = {}
    for lid in works:                               # greedy: a free corner first, then no extra rows, then the smallest map
        said = {d[0].upper() for d in DIRS if d in str(locs[lid].get("flavor", "")).lower().split()}     # "the fields north of town" -> {"N"}

        def cost(q):
            UW, UE, ry, w, h = dims({**count, q: count[q] + 1})
            east_of_the_water = lid in WET and terrain in ("river", "coast") and q[1] == "E"
            behind = count[q] + (1 if el and q == "NE" else 0)                  # the east lane already holds the north-east corner
            astray = len(said & {"N", "S"} - {q[0]}) + len(said & {"E", "W"} - {q[1]})         # the place's own description names another side
            # beside the core a plot adds columns, below it rows: rows count first, unless the road must stay centred (then every
            # column beside the core is paid twice and the smallest area wins)
            return (behind, east_of_the_water, astray) + ((w * h, h) if CENTRE_ROAD else (h, w * h)) + (R("plot", lid, q),)
        q = min(QUADS, key=cost)
        plot_at[lid] = (q, count[q])                # (corner, j): j = 0 is the outermost plot of that corner
        count[q] += 1
    UW, UE, ry, w, h = dims(count)
    cx = mW + UW                                    # the north-south road is columns cx and cx + 1
    xw = lambda d: cx - d                           # column at distance d west / east of the road
    xe = lambda d: cx + 1 + d

    C = _Canvas(w, h)
    places: dict[str, dict] = {}

    def place(lid, rect, door, zone, spots, label, props):
        L = locs[lid]
        t = L.get("type", "public")
        places[lid] = {"kind": lid, "type": t, "name": L.get("name", lid), "outdoor": t in ("work", "home") or lid in (square, "market", "shrine"),
                       "rect": rect, "door": door, "zone": zone, "spots": spots, "label": label, "props": props}

    # ---------------------------------------------------------------- 3. border, water, roads
    edge = "R" if terrain == "hills" else "T"
    C.paint(0, 0, w, bt, edge); C.paint(0, h - bt, w, bt, edge); C.paint(0, 0, bt, h, edge); C.paint(w - bt, 0, bt, h, edge)
    C.paint(0, 0, sea, h, "~")
    y_top = 0 if "north" in dirs else bt + 2 if nl else ry - 4 if north else ry - 2
    y_bot = h - 1 if "south" in dirs else h - bt - 1 if sl else ry + 8 if south else ry + 3
    C.paint(cx, y_top, 2, y_bot - y_top + 1, "r")

    def plot_geometry(q: str, j: int):
        d_out = (UW if q[1] == "W" else UE) - 9 * j
        x0 = xw(d_out) if q[1] == "W" else xe(d_out) - 7
        col = (lambda i, pw=1: x0 + i) if q[1] == "W" else (lambda i, pw=1: x0 + 7 - i - (pw - 1))
        return x0, (ry - 11 if q[0] == "N" else ry + 5), col
    path_x = [plot_geometry(q, j)[2](6) for q, j in plot_at.values()]
    lane_w = n_east = pitch = 0
    if el:                                          # the east lane takes what is left between the slot row and the edge (or a plot)
        avail = UE - 9 * count["NE"] - e0 + 1
        n_east = 4 if avail >= 16 else 3
        pitch = 4 if avail >= 4 * n_east else 3
        lane_w = min(avail, n_east * pitch + (1 if pitch == 3 else 0))
    x_left = 0 if "west" in dirs else min([cx - 6] + path_x)
    x_right = w - 1 if "east" in dirs else max([cx + 7] + path_x + ([xe(e0) + lane_w - 1] if el else []))
    C.paint(x_left, ry, x_right - x_left + 1, 2, "r")
    if "west" in dirs:
        C.paint(0, ry, sea, 2, "b")                 # bridge over the river, plank causeway through the sea

    # ---------------------------------------------------------------- 4. the square
    px, py = cx - 6, ry - 2
    C.paint(px, py, 14, 6, "p")
    flip = R("plaza") < 0.5
    at = lambda p: [px + (13 - p[0] if flip else p[0]), py + p[1]]
    if square in locs:
        props = []
        for i, p in enumerate(PLAZA_STALLS[:3 if size == "hamlet" else 4]):
            C.prop(props, "stall", *at(p), variant=int(R("stall", i) * 4))
        C.prop(props, "well", *at(PLAZA_WELL))
        C.prop(props, "notice", *at(PLAZA_NOTICE))
        place(square, None, [cx, ry - 2], [px, py, 14, 6], [at(p) for p in PLAZA_SPOTS], [cx + 1, py], props)

    # ---------------------------------------------------------------- 5. slots: buildings with forecourts along two streets
    for row, by, positions in (("N", ry - 6, north), ("S", ry + 5, south)):
        if not positions:
            continue
        kw, ke = k[row + "W"], k[row + "E"]
        C.paint(cx - 6 * kw, by + 2, 6 * kw + 2 + 6 * ke, 2, "r")              # the street: all forecourts of the row
        for side, i in positions:
            lid = slots.pop(0)
            fx = cx - 6 * i + 1 if side == "W" else cx + 6 * i - 4
            bx, fy, props = fx + 1, by + 2, []
            if lid == "shrine":                     # outdoor: an old tree and a stone instead of a building
                C.prop(props, "shrine_tree", bx, by)
                C.prop(props, "shrine_stone", bx + 2, by + 1)
            else:
                C.paint(bx, by, 3, 2, "#")
                if lid in SLOT_DECOR:
                    C.prop(props, SLOT_DECOR[lid], bx - 1 if R("decor_side", lid) < 0.5 else bx + 3, by + 1, variant=int(R("decor", lid) * 3))
            C.paint(bx, by - 1, 3, 1, None)         # keep the row above the roof clear for the name tag
            place(lid, None if lid == "shrine" else [bx, by, 3, 2], [bx + 1, fy], [fx, fy, 5, 2],
                  [[fx + dx, fy + dy] for dx, dy in FORECOURT_SPOTS], [bx + 1.5, by], props)

    # ---------------------------------------------------------------- 6. home lanes
    def lane(lid: str, x0: int, lw: int, hy: int, house_xs: list[int], door: list[int]):
        ly, props = hy + 2, []
        C.paint(x0, ly, lw, 2, "r")
        for i, hx in enumerate(house_xs):
            C.prop(props, "house", hx, hy, variant=int(R("house", lid, i) * 6))      # variant = colour of the door
            C.paint(hx, hy - 1, 3, 1, None)         # the row above the roof stays clear
        tips = [x for x in ((x0, x0 + lw - 1) if R("lane_decor", lid) < 0.5 else (x0 + lw - 1, x0)) if not any(hx <= x <= hx + 2 for hx in house_xs)]
        if tips:                                    # a well, a cart or a bench at one end of the lane, clear of the doors
            C.prop(props, LANE_DECOR[lid], tips[0], ly)
        # people stand in the row along the houses, in front of the doors first; the other row stays free to walk (a spot
        # there only where the first row is taken by the well, cart or bench)
        spots = [[hx + 1, ly] for hx in house_xs] + [[x, ly] for hx in house_xs for x in (hx, hx + 2)]
        spots += [[x, ly] for x in range(x0, x0 + lw) if [x, ly] not in spots and C.g[ly][x] == "r" and x not in (cx, cx + 1)]
        spots += [[x, ly + 1] for x in range(x0, x0 + lw) if C.g[ly][x] == "#" and [x, ly + 1] != door]
        place(lid, None, door, [x0, ly, lw, 2], spots, [x0 + lw / 2, hy], props)

    def centre_out(m_west: int, m_east: int) -> list[int]:
        xs = [(cx - 4 * i, cx + 4 * i - 1) for i in range(1, max(m_west, m_east) + 1)]
        return [x for i, pair in enumerate(xs, 1) for x, m in zip(pair, (m_west, m_east)) if i <= m]
    if nl:
        x0 = cx - 4 * hN[0] - 1
        lane("north_houses", x0, cx + 1 + 4 * hN[1] + 1 - x0 + 1, bt, centre_out(*hN), [cx, bt + 3])
    if sl:
        x0 = cx - 4 * hS[0] - 1
        lane("south_houses", x0, cx + 1 + 4 * hS[1] + 1 - x0 + 1, h - bt - 4, centre_out(*hS), [cx, h - bt - 2])
    if el:
        x0 = xe(e0)
        lane("east_houses", x0, lane_w, ry - 4, [x0 + t * pitch for t in range(n_east)], [x0, ry - 1])

    # ---------------------------------------------------------------- 7. work plots
    for lid, (q, j) in plot_at.items():
        rows, tprops, tspots = PLOTS[lid]
        x0, y0, col = plot_geometry(q, j)
        C.paint(x0, y0, 8, 8, None)
        for r, line in enumerate(rows):
            for i, ch in enumerate(line):
                C.g[y0 + r][col(i)] = "s" if ch == "." and lid == "docks" and terrain == "coast" else ch
        props = []
        for n_prop, (kind, i, r) in enumerate(tprops):
            C.prop(props, kind, col(i, PROP_SIZE[kind][0]), y0 + r, variant=int(R("prop", lid, n_prop) * 3))
        if lid in ("docks", "saltworks") and j == 0:                            # their water runs on to the edge of the map
            C.paint(0 if q[1] == "W" else x0 + 8, y0, x0 if q[1] == "W" else w - x0 - 8, 8, "~")
        xp = col(6)
        C.paint(xp, ry - 3 if q[0] == "N" else ry + 2, 1, 3, "r")               # the path to the main road
        place(lid, None, [xp, y0 + 7 if q[0] == "N" else y0], [x0, y0, 8, 8], [[col(i), y0 + r] for i, r in tspots], [x0 + 4, y0], props)

    # ---------------------------------------------------------------- 8. exits
    ends = {"north": ([[cx, 0], [cx + 1, 0]], [cx, 2]), "south": ([[cx, h - 1], [cx + 1, h - 1]], [cx, h - 3]),
            "west": ([[0, ry], [0, ry + 1]], [2, ry]), "east": ([[w - 1, ry], [w - 1, ry + 1]], [w - 3, ry])}
    exits = {d: {"tiles": ends[d][0], "spawn": ends[d][1]} for d in dirs}

    # ---------------------------------------------------------------- 9. terrain decor on what is still free
    lattice: dict = {}

    def noise(tag: str, x: int, y: int, cell: int) -> float:
        """Smooth value noise in [0, 1] (hashed lattice, bilinear in between): makes thickets, outcrops and meadows."""
        def v(i, j):
            if (tag, i, j) not in lattice:
                lattice[(tag, i, j)] = R("noise", tag, i, j)
            return lattice[(tag, i, j)]
        i, j = x // cell, y // cell
        fx, fy = x / cell - i, y / cell - j
        return (v(i, j) * (1 - fx) + v(i + 1, j) * fx) * (1 - fy) + (v(i, j + 1) * (1 - fx) + v(i + 1, j + 1) * fx) * fy

    for y in range(h):
        for x in range(w):
            if C.taken[y][x]:
                continue
            u = R("decor", x, y)
            if terrain == "coast" and (x == 3 or (x == 4 and R("beach", y) < 0.5)):
                ch = "s"
            elif terrain == "forest":               # many trees, in thickets with clearings
                ch = "T" if u < 0.06 + 0.55 * noise("wood", x, y, 4) else "f" if u > 0.95 else "."
            elif terrain == "hills":                # outcrops of rock, a few trees
                ch = "R" if noise("rock", x, y, 3) > 0.65 and u < 0.85 else "T" if u < 0.03 else "f" if u > 0.96 else "."
            elif terrain == "plain":                # sparse trees, flowers in meadows
                ch = "T" if u < 0.035 else "f" if u > (0.55 if noise("meadow", x, y, 4) > 0.55 else 0.94) else "."
            else:                                   # river and coast: a few trees and flowers
                ch = "T" if u < 0.02 + 0.12 * noise("wood", x, y, 4) else "f" if u > 0.94 else "."
            if ch in "TR" and C.taken[y - 1][x] and C.g[y - 1][x] in WALKABLE:
                ch = "."                            # nothing tall right below a road, a lane or a zone: it would hide who stands there
            C.g[y][x] = ch

    return {"v": 1, "key": spec.get("key"), "name": spec.get("name"), "size": spec.get("size"), "terrain": spec.get("terrain"), "w": w, "h": h,
            "ground": ["".join(row) for row in C.g], "places": {lid: places[lid] for lid in locs if lid in places}, "exits": exits, "spawn": [cx, ry]}


def ascii(layout: dict) -> str:
    """Debug dump: the ground with overlays (D door, o spot, X exit tile, x exit spawn, @ spawn), then one line per place."""
    L = layout
    rows = [list(r) for r in L["ground"]]

    def mark(p, ch):
        rows[p[1]][p[0]] = ch
    for P in L["places"].values():
        for s in P["spots"]:
            mark(s, "o")
    for P in L["places"].values():
        mark(P["door"], "D")
    for e in L["exits"].values():
        mark(e["spawn"], "x")
        for t in e["tiles"]:
            mark(t, "X")
    mark(L["spawn"], "@")
    out = [f"{L['name']} [{L['key']}]  {L['size']}, {L['terrain']}  {L['w']} x {L['h']}  exits: {', '.join(L['exits']) or 'none'}",
           "    " + "".join(str(x // 10 % 10) if x % 10 == 0 else " " for x in range(L["w"])),
           "    " + "".join(str(x % 10) for x in range(L["w"]))]
    out += [f"{y:3d} " + "".join(r) for y, r in enumerate(rows)]
    out.append("    ground: . grass  f flowers  r road/path  p plaza  c furrows  s sand  b planks | ~ water  T tree  R rock  # building or prop")
    out.append("    marks:  D door  o spot  X exit tile  x exit spawn  @ spawn")
    for lid, P in L["places"].items():
        props = " ".join(f"{p['kind']}@{p['x']},{p['y']}" for p in P["props"]) or "-"
        out.append(f"{lid:14s} {P['type']:6s} rect={P['rect']} zone={P['zone']} door={P['door']} spots={len(P['spots'])} props: {props}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    import sys

    import gen
    import macro
    args = list(sys.argv[1:] if argv is None else argv)
    origin = "--origin" in args
    seed, x, y = (int(v) for v in ([v for v in args if v != "--origin"] + ["0", "0", "0"])[:3])
    M = macro.Macro(seed)
    if origin:                                      # the hand-written town a default game starts in
        import world
        x, y, spec = 0, 0, world.harrowmere_spec()
    else:
        spec = gen.make_spec(seed, (x, y), M.region((x, y)))
    print(ascii(make_layout(spec, [r["dir"] for r in gen.roads(seed, (x, y), M.terrain_of)], seed)))


if __name__ == "__main__":
    main()
