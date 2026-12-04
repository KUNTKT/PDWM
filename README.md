# PDWM: Perception-Driven Sparse World Model

PDWM is a first-person interactive world driven by a small local language model. Every few game hours the model takes on each person in the world and decides what they think, say and do, while the rules keep the books: money, goods, life and death. It is a concept project. There is a playable prototype with a text client and a 2D map client.

## Core idea

The project answers two questions: how much authority a language model should have in a world that keeps running, and where an unbounded world should spend its compute. The answer is two principles.

**The model owns soft state, the rules own hard state.** A person's mood, intentions, opinion of others, and what they say and do are decided by the model playing that person. Money, items, shop ownership, life and death, where a person is, and who knows what are computed by the rules. The model may propose a change to these books, and the change takes effect only after the rules check it.

**Compute follows the player's perception.** In the settlement where the player is, the model plays every person every turn. Places further from the player update more sparsely, and places the player has never been to do not exist: they are generated the first time they are perceived.

Hard state is kept away from the model because an early version tried the opposite. When an 8B model edited the numbers directly, nearly every step had an error, and after a few game days the books no longer added up.

## Structure

```mermaid
flowchart LR
    P["Player"]
    subgraph R["Rules: hard state"]
        R1["Books: coins, items, shops, alive, location, who knows what"]
        R2["Adjudication: check each change the model proposes"]
        R3["Time: turns, daily settlement, monthly regional events"]
    end
    M["Model: soft state<br/>mood, intent, regard, deeds and words"]
    P -- "actions" --> R
    R -- "scenes, dialogue, rumors" --> P
    R -- "each person's own view" --> M
    M -- "thoughts, deeds, proposed changes" --> R
```

The player's action goes to the rules first. The rules hand the model each person's own view, the model writes back thoughts and deeds, and the rules check them before any book changes. There is no direct path between the player and the model.

## What happens in one turn

One turn is 3 game hours, six times a day from 06:00 to 21:00. At night people sleep and only the rules run.

1. **The player acts.** Walking, talking and trading all cost game time. Free text typed by the player is read by the model as one action, which the rules then carry out.
2. **The turn ends.** Either 3 hours have passed or the player ends the turn, and the background update starts.
3. **The rules prepare each person's own view.** Who they are, what they want, what they fear, their coins, their mood, where they are, who is with them, the latest things they know, their earlier intention and what they did recently. Things they do not know are left out.
4. **The model plays this person.** It writes a private thought, a deed others can see, the words spoken, who it is aimed at, the mood and intention afterwards, and any change in regard for the people nearby. If the deed should change the books, it is marked as one of four kinds: give coins, ask for coins, tell a piece of news, or go to another place.
5. **A person who was approached is played once more.** As that person, the model decides whether to accept, what to answer, and how their regard changes.
6. **The rules adjudicate.** Each marked change is checked. Valid ones are booked, invalid ones are dropped. Mood, intention and regard are stored as the model wrote them.
7. **Notable events become facts.** Coins changing hands, a refused request, and a large change in regard are recorded as facts known to the people present.
8. **The player sees only what is in front of them.** Deeds at the same place are shown directly. Anything elsewhere reaches the player later as a rumor or in conversation.

At midnight there is also a daily settlement, computed by the rules: shop profit and loss, closures, finding work, illness, people leaving.

## Who decides what

The model decides what each person wants to do. The rules decide whether it happened on the books.

| What | Decided by | Limit |
| --- | --- | --- |
| Mood, intention | Model | Stored as written |
| Regard for others | Model | At most 2 steps per turn, within -5 to +5 |
| Deeds and spoken words | Model | Free text, length limit only |
| Whether the other person accepts | Model, playing that person | None |
| Coins changing hands | Rules | At most 10 per deed, never more than the giver holds, total equal before and after each turn |
| Who knows which fact | Rules | A person can only pass on what they know |
| Where a person is | Rules | Daily schedule by default; the model may propose a destination, which must exist and be open |
| Shop profit and opening, jobs, illness, death, leaving | Rules | Settled once a day |
| War, plague, harvest | Rules | Change by month |
| Reading the player's input | Model | Must choose among the actions available here |
| Scene text, dialogue | Model | May only use the facts it was given |

Every model output is constrained by a JSON schema and then validated. A rejected output is rewritten once with the reason attached. If it fails again, a template is used, or the person simply goes about their day.

## Perception tiers

How often a place updates depends only on how recently the player was there. The world is an unbounded grid. Each coordinate deterministically generates one settlement from the seed, with 4 to 16 residents.

| What | How often | What the model does |
| --- | --- | --- |
| People and places in front of the player | Every action | Writes scenes and dialogue |
| Every person in the player's settlement | One turn every 3 hours | Plays each person once, and each approached person once more |
| The books of the player's settlement | Settled at midnight | Narrates the day's events |
| Settlements visited in the last 7 days | Settled daily | Nothing; events become facts through templates |
| Settlements not visited for more than 7 days | No updates; the whole absence is computed in one step on return | Narrates at most 3 events on return |
| Settlements never visited | Do not exist | Generated when first perceived |
| Regional war, plague, harvest | Monthly | Nothing |

While the player sleeps or rests, only the 06:00 turn update runs each day. Turn updates currently cover only the player's settlement. Recently visited settlements are not connected to them yet.

## How news reaches the player

Nothing that happens in the world is announced to the player. The player learns by seeing and by hearing.

- **Facts carry their knowers.** Every event is stored as a fact together with the list of people who know it. When the model plays a person, it only receives what that person knows, so the person cannot mention what they have not learned.
- **Rumors spread between people.** Someone who knows a fact tells the people they live or work with. During a turn update a person can also choose to tell someone.
- **The player hears at a limited rate.** The player overhears at most 2 rumors a day.
- **News travels with the player.** On leaving a settlement, its 2 loudest events travel with the player to the next one and are told with their source.
- **Changes are visible on return.** When the player comes back to a place, the rules list what changed since the last visit, such as a closed shop or a missing person.

## Where content comes from

The rules provide the skeleton. The model writes the text once. After that the text is state, and later dialogue and descriptions may only refer to it.

| Content | Fixed by the rules | Written by the model | When |
| --- | --- | --- | --- |
| A settlement's past | Terrain, size, its places and people | Origin, old events, landmarks, customs, sayings | First visit |
| A person's biography | Job, kin, feuds, the kind of secret | Background, want, fear, the content of the secret, opinions of others | First conversation, or 2 people per turn during turn updates |
| A place's look | Materials, age, condition, fixed furnishings | One paragraph | First visit |
| Available actions | 13 effect primitives with caps | Concrete actions that fit the setting | At the start, and when the player tries something not yet defined |
| Opening setting | Validation | Turns one sentence from the player into a theme: names, factions, era, magic or not | New game |

The kind of secret a person has, such as an old grudge, a debt, or a plan to leave, follows from their numbers: relationships, savings and temperament. They confide it only when the relationship is good enough, and a confided secret opens a follow-up whose outcome the rules settle. The world also has tasks and one main quest to find a missing relative.

## Two clients

The text client and the 2D client share one backend. The pages contain no rules. They draw the state and send the player's actions back.

- **Text client.** Type a sentence or a command, read scenes, dialogue and rumors.
- **2D client.** A top-down map of the settlement. The player walks around, and presses a key next to a person or a door to talk or enter. The map is generated deterministically from the settlement's data, so the same settlement always looks the same. Buttons send fixed commands that bypass the model; only free text typed in the dialogue box goes to the model.
- **Behind-the-scenes tab.** A tab in the 2D client that a real game would hide. It lists which model tasks ran at each step, how many calls, rewrites and template fallbacks there were, and for the last turn each person's thought, deed, and whether the rules let it take effect.

The model is Qwen3-8B on one A100, and the game server runs on a laptop. Without a model the game starts with a mock model: the whole flow works, but every line of dialogue is a placeholder. The world and the player's input are in English. The interface labels of the 2D page are in Chinese.

## Status

The prototype is playable, but the newest part, turn updates, has not been run with a real model yet. How well the model plays the characters is unknown.

| Part | Status |
| --- | --- |
| Rules layer, perception tiers, regional events, tasks and main quest | Done, run with a real model in the text client |
| Settlement past, biographies, secrets, place looks, action generation | Done, run with a real model in the text client |
| 2D client | Done, checked only by script under the mock model, never played by hand in a real browser |
| Turn updates, the player's settlement | Done 2026-11-29, tested only under the mock model, 25 offline tests pass |
| Turn updates, other settlements | Not built |
| Updating more important people more often | Not built, design only |
| The world growing new places and people by itself | Not built, design only |
| Combat and equipment, a Chinese-language world | Not built |

Two known issues:

- **A deed can disagree with the books.** The deed sentence is free text from the model and is stored as a fact unchanged. The model may write "handed the shop over to him" although the rules transferred no shop.
- **More people leave town.** Turn updates give every person a biography. A person whose biography holds a plan to leave departs after 14 days, which used to happen only for people the player had talked to.

## Related work

Having a model play each person is the approach of Generative Agents, and this project does not claim it as new. Two things differ: the books are adjudicated by rules and the model can only propose changes, and the scope of updates shrinks with the player's perception, so the model is not called for places nobody is looking at.

Keeping world state in code and letting the model write narration on top of it appears in Web World Models (arXiv 2512.23676). Constraining the state changes a model proposes with structural validation appears in Orchestrated Reality (arXiv 2606.16014). For both papers only the abstract was checked.

## Open questions

- **Will a small model playing a dozen people make them all alike?** Most turns may also turn out to be "an ordinary day". Only a run with a real model can tell.
- **How long does a turn take?** A town of 16 needs at least 16 calls per turn. Calls within a turn can run concurrently, but the speed has not been measured.
- **How to keep deeds and books consistent?** Only the four marked kinds of change are checked. A change slipped into the free text is not caught.
- **Which other settlements should update more often?** The idea is to rank by importance: people close to the player and places with unfinished business are played by the model first.
- **How to give the world events that matter to the player?** The idea is to let several conflicts advance in the background, with the player learning of them only by seeing and hearing.

## Running

Only the Python 3 standard library is needed. Without a model the whole flow still runs, with placeholder dialogue:

```bash
python3 server.py --mock --port 8600   # text client at http://localhost:8600 , 2D client at http://localhost:8600/2d
python3 game.py --mock                 # command-line client
python3 tests.py                       # 25 offline tests
```

For a real model, serve Qwen3-8B behind an OpenAI-compatible endpoint with vLLM, then replace `--mock` with `--url http://localhost:8021`. Commands, the file list and details of each part are in [docs/USAGE.md](docs/USAGE.md). The turn-update spec is [docs/turn_update_spec.md](docs/turn_update_spec.md) and the 2D client spec is [docs/town2d_client_spec.md](docs/town2d_client_spec.md).

## Repository layout

| Path | Content |
| --- | --- |
| `world.py`, `atlas.py`, `macro.py`, `gen.py`, `quests.py`, `affordances.py` | Rules layer: one settlement, perception tiers, regional events, settlement generation, tasks, action space |
| `turns.py` | Turn updates: each person's view, the model playing them, adjudication |
| `llm.py`, `lore.py`, `env.py`, `setup.py` | Model tasks: schemas, prompts and the mock model, plus settlement past, biographies, place looks and the opening setting |
| `game.py`, `server.py`, `layout.py`, `static/` | Game loop, web server, 2D map layout, the two pages |
| `tests.py` | Offline tests |
| `playtest.py`, `audit.py`, `claims.py`, `probe.py` and others | Earlier scripts for automated playtests and checks |
| `docs/` | Run guide and specs |
| `legacy_v1/` | The first engine from November 2025, no longer used, kept for the record |
