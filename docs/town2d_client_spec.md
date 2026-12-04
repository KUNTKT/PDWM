# PDWM town, 2D client: specification (phase 2)

Written 2026-11-27 by the lead. The client is one self-contained file, `static/town2d.html`, served by `server.py` at `/2d`.
It draws the settlement from the `layout` the server sends, lets the player walk, and turns what the player does into calls
to the existing API. It holds NO game rules: every number, every sentence and every change of the world comes from the server.

## 0. Ground rules
- One file, inline CSS and JS, no external requests of any kind (no CDN, no web fonts): it must work offline. System fonts.
- Vector drawing on one `<canvas>` (no image files). Reuse the drawing approach of the earlier mock,
  `docs/qingyan_demo_2026-11-20.html` (functions `tile`, `building`, `person`, `pill`, the tile-step movement with a tween,
  the dialogue box styles). Read that file first.
- The interface text (buttons, hints, panels) is Chinese. Everything the world says (scene text, people's lines, system
  lines, names) is English and is shown as the server sent it. A small gloss table (section 9) translates fixed vocabulary
  (place kinds, trades, moods, items, operator names); anything missing from the table is shown in English. Never translate
  or rewrite server text.
- Never throw on unknown data: an unknown place kind draws as a generic building, an unknown prop as a crate, an unknown
  ground character as grass. Wrap the frame loop and every handler so one error cannot freeze the page; record errors (10).
- Escape everything that comes from the server before it goes into HTML (use `textContent` or an escape function).

## 1. Server contract (already implemented in phase 1; read `server.py`)
- `GET /api/state` -> state S. `POST /api/act {"text", "target"?}` -> S whose `transcript` holds only the new entries and
  whose `last` describes the model calls of this action. `POST /api/reset {"seed", "premise"?}` -> S of a new game.
- Slash commands bypass the language model's parser and are exact: `/move <place id>`, `/travel <dir>`, `/look`, `/wait`,
  `/work`, `/sleep`, `/rest <days>`, `/journal`, `/map`, `/talk <npc id> <words>`, `/ask <npc id> <topic> <words>` (topics:
  `news work self wares roads family`, a place id or an npc id), `/buy <item> <n>`, `/sell <item> <n>`,
  `/give <npc id> <n> coins`, `/help <npc id>`, `/<action id> [<npc id>]` for the actions listed in `S.here.actions`.
- Free text (no leading slash) goes through the model's parser. When the player is in a conversation the client sends
  `target` = that person's id, so the words are taken as said to that person.
- Fields used: `S.day`, `S.hour`, `S.location` (the place the server considers the player to be at), `S.world_name`,
  `S.settlement {name,size,coords,region,macro,pressure}`, `S.roads [{dir,days,through,known,name}]`, `S.atlas`,
  `S.player {money,inventory,known_facts}`, `S.locations {lid: {open,type,name,visited,present:[{id,name,mood,occupation}],
  condition,owner}}`, `S.rel {person name: label}`, `S.quests`, `S.main`, `S.confidences`, `S.lore`, `S.visual`
  (`S.visual.spec.season`, `.weather`, `.light` when present), `S.transcript` (entries with `kind` in
  `scene npc sys rumor journal input`), `S.ops` (cumulative model calls), `S.layout` (section 2), `S.here` (section 6),
  `S.mode {mock, llm}`, `S.last {wall_s, ops:[{op,calls,seconds,retries,fallbacks,violations}]}`.
- Transcript entries: `npc` entries carry `npc` (id), `tone`, `reply` (the bare line) and `accepted` (false = the model's
  line was rejected and a template was used); their `text` is `"<Name> (<tone>): <line>"`. A fixed trade line has
  `template: true`, no `reply`, and a bare sentence as `text` (for example `Sela Marrow takes your coin. "Fair price, that."`).
  `scene` entries carry `description` (the prose alone) and `changes`. A new task arrives as a `sys` line that starts with
  `[Task]`.
- A default game starts on day 13 at 08:00 in Harrowmere (a river town, 47 x 27 tiles, exits north and south) with the
  player at the inn; only the inn counts as visited, so every other place shows no people until the player enters it.

## 2. The map
`S.layout = {v, key, name, size, terrain, w, h, ground:[rows], places:{lid:{kind,type,name,outdoor,rect,door,zone,spots,
label,props}}, exits:{dir:{tiles,spawn}}, spawn}`. Ground legend, walkable: `.` grass, `f` flowers, `r` road, `p` plaza,
`c` crops, `s` sand, `b` planks; blocked: `~` water, `T` tree, `R` rock, `#` footprint of a building or prop.
The layout module's docstring (`layout.py`) is the authority on the fields; `python3 layout.py 0 --origin` prints the start town.
Each prop also carries `ground`: the ground character to draw under it (the ground row itself says `#` there).
Rebuild everything when the layout changes: compare a signature (name, w, h and the ground rows joined), not the key, because
a new game keeps the key `0,0`. `S.layout` can be null if the server failed to build it: then show a message and a link to
the text version instead of the map.

- Tile size 32 CSS pixels, canvas backing store scaled by `devicePixelRatio` (cap 2). The canvas fills its column; a camera
  follows the player and is clamped to the map; if the map is smaller than the view, centre it.
- Ground: procedural detail per tile as in the mock (grass tufts, road specks, plaza slabs, furrows, planks, animated water
  ripples, trees, rocks). `#` draws as grass; the building or prop on top covers it. Palette follows `terrain` (river, plain,
  hills, coast, forest) and the season in `S.visual.spec.season` (spring fresh green, summer deep green, autumn ochre grass
  and orange trees, winter pale grass and bare grey-white trees); with no `visual`, use summer.
- Buildings (`rect` not null): walls and roof by kind, wall material by terrain (river timber and stone, coast bleached
  planks, plain cob and thatch, hills grey stone, forest dark logs), a door at the bottom centre, and a small emblem per kind
  (bakery loaf, tavern mug, smithy anvil, inn bed, apothecary mortar, tannery hide, chandler candle, chapel bell, town_hall
  flag). When `S.locations[lid].open != "open"` draw the shutters down and a board across the door.
- Props: one small routine per kind of the closed vocabulary: `house stall well notice shrine_tree shrine_stone scarecrow
  haystack fruit_tree millhouse wheel boat crate net saltpan boilhouse minemouth cart rockface stoneblock logpile stump
  sawpit mound hut bench barrel`. `mound` smokes (a few rising puffs), `wheel` turns, `boat` bobs. `house` door colour by
  `variant`.
- Name tags: one per place at `label`, drawn in screen space with a fixed 12px font (the Chinese gloss of the kind). The
  place the server has the player at gets an accent outline; places never visited are dimmer and end with `?`.
- People: `S.locations[lid].present` lists who is known to be at each place (the server sends it only for the current place
  and for places already visited). Put each person on a spot of that place: a stable choice (hash of the id modulo the number
  of spots, then the next free one), the place's `owner` on `spots[0]` (for a building that is the tile in front of its door). A forecourt
  has only 7 spots and a full tavern has more people than that: the extra ones share tiles with a small offset. Spots are
  laid out so that people standing on all of them never wall anything in. When a person's place changes between two states, glide the sprite to the new spot over about 0.8 s; people who
  vanish fade out, new ones fade in. Sprite as in the mock: robe colour from a fixed palette by hash of the id, a mood dot
  above the head (happy yellow, anxious blue, angry red, sad grey, calm none). Show the name tag when the player is within
  3 tiles or is talking to them.
- The player: the mock's sprite in a distinct colour, facing the last direction.
- Hour and weather: tint the whole view by `S.hour` (21-4 night: dark blue 45%; 5-6 dawn: pale blue 15%; 18-20 dusk: warm
  20%; else none). From `S.visual.spec.weather` (a string): rain, showers, sleet, storm or thunder -> falling streaks;
  snow -> flakes and a white wash; fog or haze -> a pale wash; otherwise nothing.
- Minimap in a corner of the canvas (about 170px wide): ground in flat colours, place zones, the player and known people as
  dots, the current place outlined.
- When the player stands inside the zone of a place that is not `S.location`, outline that zone with a dashed line.

## 3. Moving
- Arrow keys or WASD: tile steps with a tween (about 130 ms per tile), continuous while held. Blocked by blocked ground and
  by tiles a person stands on. Keys are ignored while an input field has focus and while a request is running.
- Click or tap on the canvas: a walkable tile -> walk there along the shortest path (breadth-first search, 4 directions);
  a person -> walk next to them, then open the conversation; a building or a name tag -> walk to that place's `door`,
  or to the nearest free tile beside it when someone stands on it.
- On-screen direction pad and an action button for touch screens, as in the mock.
- The server does not know the player's tile. After loading, after a new game and after travel, put the player on a free
  walkable tile in the zone of `S.location`, next to its `door` when possible.

## 4. The action key (E, Space or Enter when no field has focus; the pad's button)
In this order:
1. A person on an adjacent tile (prefer the one faced): start a conversation with them. If that person's place is not
   `S.location`, first send `/move <that place>`, then open the conversation if they are still listed there.
2. The player stands in the zone of a place X that is not `S.location`: send `/move X`.
3. The player stands in the zone of `S.location`: open the place panel (section 6).
4. Otherwise a short toast: this is the street; walk to a place and press E.
Also: walking into a building's door from its `door` tile counts as case 2 or 3.
Entering is deliberate on purpose: every `/move` costs an hour of game time and (with a real model) a second or two.

Stepping on an exit tile opens the travel confirmation (section 7).

## 5. Conversation box (overlay at the bottom of the play area, or at the top when the player is in the lower half)
- Header: name, trade (gloss), mood (gloss), how they regard you (`S.rel[name]` gloss, else 陌生).
- Body: the lines of this conversation, scrollable, newest at the bottom: what the player sent (for a quick button, the
  English words that were sent), the person's lines (strip the `Name (tone): ` prefix, show the tone gloss as a small tag, and
  a tag saying who wrote it: 模型 when `accepted` is true and `template` is not set, 模板 otherwise), and the `sys` and
  `rumor` lines the action produced.
- Quick buttons (each has `data-key`); every one sends a slash command, so no parser call is spent:
  `hello` 打招呼 -> `/talk <id> Hello.`
  `news` 有什么消息 -> `/ask <id> news Any news around here?`
  `work` 有活干吗 -> `/ask <id> work Is there any work I could do?`
  `self` 聊聊你自己 -> `/ask <id> self Tell me about yourself.`
  `family` 问家里人 -> `/ask <id> family Do you have family here?`
  `roads` 问路 -> `/ask <id> roads Where do the roads lead from here?`
  `wares` 你卖什么 (only if this person is `S.here.owner` and `S.here.items` is not empty) -> `/ask <id> wares What do you sell?`
  `help` 帮把手 -> `/help <id>`
  `give5` 送 5 钱 (only with at least 5 coins) -> `/give <id> 5 coins`
  `buy:<item>` 买 <item> <price>c (only if this person is the owner, the owner is present, `shop_hours` and the place is open)
     -> `/buy <item> 1`
  `sell:<item>` 卖 <item> <price>c (only if this person is `S.here.buyer`) -> `/sell <item> 1`
  `act:<action id>` for every entry of `S.here.actions` whose `needs` contains `target` -> `/<action id> <id>`; put these
     behind a "更多" toggle, label = gloss or the English `desc`.
  `bye` 告辞 closes the box (Esc too).
- A text field: "直接对 TA 说（用英文）". Enter sends the text with `target` = this person's id. This is the path that uses
  the model's parser.
- While a request runs: buttons and field disabled, a line "后台结算中，模型在写台词…" with the seconds elapsed.
- After each action re-read the state: if the person is no longer at `S.location`, add a line saying they have left and
  leave only 告辞 enabled.

## 6. Place panel (action key inside the current place's zone with nobody adjacent)
Title: gloss and the English name, open or closed, `condition`. Then buttons (`data-key`):
`look` 环顾四周 -> `/look`; `wait` 等一小时 -> `/wait`; `workshift` 干一班活，挣 6 钱 (only if `S.here.can_work`) -> `/work`;
`sleep` 睡到天亮 (label 住店 <room_price>c when `S.here.is_inn`) -> `/sleep`; `rest3` 歇三天 -> `/rest 3`;
`buy:<item>` and `sell:<item>` under the same conditions as in section 5; `act:<id>` for every action whose `needs` does not
contain `target` -> `/<id>`; `close` 关上.
The panel stays open after an action and shows what the action returned (the same narration lines as section 8).

## 7. Leaving the settlement
On an exit tile: a confirmation with the direction (gloss), the days, where it leads (`name` if `known`, else
"未知的 <through> 地带"), and a note that days will pass. `go` 出发 -> `/travel <dir>`; `stay` 留下 -> step back to the
exit's `spawn`. After travel the layout changes: rebuild and place the player as in section 3.

## 8. What the player reads
- Narration box at the top of the play area: after every action the new entries of kind `scene` (show `description`, then
  the `changes` as separate lines), `sys`, `rumor` (italic) and `journal` (monospace, pre-wrapped). It stays until the next
  action; click or Esc hides it. When a conversation or the place panel is open, these lines go into that box instead.
- Side panel with three tabs:
  - 经过: the whole visible transcript in order, styled by kind, with `> ` before the player's inputs.
  - 幕后: one block per action, newest first: the command or text that was sent (and the target), the wall time, then one
    row per operator from `S.last.ops`: gloss, calls, seconds, rewrites (`retries`), template fallbacks, and the names of the
    violations that caused them. If an action used no operator, say that the rules handled it alone. At the top, a sentence
    explaining the panel (players of a real game would not see it; it shows where the model was used) and the running
    totals from `S.ops`.
  - 人物: coins, inventory, why you are here (`S.main`: text, status, clues), tasks (`S.quests`), people and how they regard
    you (`S.rel`), what was confided (`S.confidences`), settlements seen (`S.atlas`), roads out (`S.roads`).
- Header: world name, settlement name and size, day and hour, the current place, coins, and a badge for the model:
  "假模型（台词是占位句）" when `S.mode.mock`, else "模型：" + `S.mode.llm`. Buttons: 日志 (J) -> `/journal`, 道路 (M) -> `/map`,
  新游戏 (a small form: seed, optional premise; warn that a premise needs a real model and takes about a minute),
  文字版 (link to `/`).
- Under the play area: a free-text field "说点什么或做点什么（用英文），比如 ask about work, buy bread" (`/` or T focuses it) and
  a one-line key hint.

## 9. Gloss table (extend freely; fall back to the English)
Places: market 集市, chapel 礼拜堂, town_hall 镇公所, shrine 路边神龛, bakery 面包房, tavern 酒馆, smithy 铁匠铺, inn 客栈,
apothecary 药铺, tannery 制革坊, chandler 杂货铺, farm 田地, mill 磨坊, docks 码头, mine 矿井, quarry 采石场, orchard 果园,
saltworks 盐场, lumber_camp 伐木场, charcoal_pits 炭窑, north_houses 北巷, south_houses 南巷, east_houses 东巷.
Trades: baker 面包师, innkeeper 店主, smith 铁匠, apothecary 药师, tanner 制革匠, chandler 杂货商, farmer 农夫, miller 磨坊主,
dockworker 码头工, miner 矿工, quarryman 采石工, orchard hand 果园工, salt worker 盐工, woodcutter 樵夫,
charcoal burner 烧炭工, worker 帮工, priest 牧师, clerk 书记, merchant 商人, unemployed 没有活计.
Moods: calm 平静, happy 高兴, anxious 不安, angry 生气, sad 难过. Tones: warm 热络, neutral 平常, cold 冷淡, hostile 敌意.
Regard: hates you 恨你, dislikes you 讨厌你, is wary of you 提防你, is neutral to you 平常, likes you 有好感, is fond of you 很亲近.
Items: bread 面包, pie 馅饼, ale 麦酒, meal 饭菜, knife 小刀, nails 钉子, room 客房, tonic 药剂, boots 靴子, candle 蜡烛,
rope 绳子, salt 盐, cloth 布, lamp oil 灯油, fish 鱼, herbs 草药, letter 信.
Sizes: hamlet 小村, village 村子, town 镇子. Directions: north 北, south 南, east 东, west 西.
Operators: parse 听懂玩家的话, reply 写台词, scene 写场景, place 写地点外观（首次到访）, bio 写人物身世（首次交谈）,
lore 写聚落的来历（首次到访）, patch 把这次交谈压成对方的印象, instantiate 叙述发生的事件, propose 裁定表外行动,
author 编写这个世界的行动表, setup 从一句设定生成世界.
Actions: sing 唱歌, pray 祈祷, fish 钓鱼, swim 游泳, forage 采集, gamble 掷骰赌钱, chores 帮忙干杂活, write 写信, boast 吹牛,
pickpocket 扒窃, brawl 打架, arson 纵火, heal 治疗术, curse 诅咒, scry 占卜, duel 决斗, kill 行凶, recruit 招募.

## 10. Test hook (needed for automated checks; keep it in the shipped file)
- Collect `error` and `unhandledrejection` events into a hidden `<pre id="errlog">`.
- `?auto=<cmd>;<cmd>;...` runs after the first state has loaded, one command after the other, each waiting for its request:
  `reset:<seed>`, `goto:<place id>` (put the player on that place's door, no request), `enter` (the action key),
  `talk:<n>` (start a conversation with the n-th person present at `S.location`, placing the player next to them),
  `btn:<data-key>`, `say:<text>` (free text; with `target` if a conversation is open), `key:<e|esc|j|m>`,
  `tab:<story|inspect|you>`, `exit:<dir>` (step on that exit), `cmd:<text>` (send exactly this text, no target, for
  example `cmd:/wait`), `wait:<ms>`.
  The player is placed directly; the hook must not depend on animation frames.
- When the list is done set `document.body.dataset.auto = "done"` and write JSON into a hidden `<pre id="autolog">`:
  `{location, day, hour, layoutKey, player:[x,y], conversation: id|null, panel: "place"|"travel"|null,
  lines:[the texts now shown in the open box or the narration box], inspector:[the last block's rows], errors:[...]}`.

## 11. Implementation notes (2026-11-27, after the first build)
What the shipped `static/town2d.html` does beyond or unlike the text above:
- A header button 此地 (key P) opens the place panel of `S.location` even when someone stands next to the player; the action
  key still prefers the adjacent person.
- The narration box also shows `npc` lines when no box is open (a reply to free text typed in the bottom field).
- Scenes the rules wrote (an empty place, a repeated look) have no `description`: the client strips the `[Day ...]` stamp and
  the `People here` / `For sale` lines from their `text`.
- Letter keys fall back to the physical key (`event.code`) when an input method reports them as `Process`.
- In a crowd only the six nearest name tags are drawn; place tags are moved clear of exit tags (the layout puts the north
  lane's label on the north road).
- Spot 0 of a place with an owner stays reserved for the owner; if a person is given the tile the player stands on, the
  player steps to the nearest free tile of that zone.
- The camera shifts so that an open box never hides the player, which can show a dark strip beyond the map edge.
- Extra canvas aids: exit tags with arrows, a prompt above the player (E 进入 / E 交谈 / E 在这里行动), corner marks around the
  current place's zone, lit windows from 18:00 to 05:00, chimney smoke.
- Hook additions: `window.__town2d = {report(), tick(ms)}`; `autolog` also carries `sent, target, money, settlement, tab,
  camera, people`; `autolog.errors` lists hook failures such as a missing button; under `?auto` nothing fades or glides.
- Checked only with headless Chrome and scripted input (18 flows, no script errors). Not yet checked: a visible browser with a
  real keyboard and mouse, and anything with a real model.
