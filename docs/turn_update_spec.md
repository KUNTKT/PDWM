# Turn updates: every person acts in character (spec, 2026-11-29)

Status: spec for phase 1 (the player's settlement only). Warm settlements come later and are out of scope here.

## 0. Why

Until now the background was rules only: `world.settle_day` decides one of 14 event kinds per day and the model
narrates afterwards. The owner wants the world to move every few game hours, the way a Civilization turn ends and the
world updates, with the model really taking on each character. Agreed split:

- **Soft state belongs to the model**: mood, intention, regard for other people, what a person says and does.
- **Hard state belongs to the rules**: coins, items, shop ownership, alive, where a person is, who knows which fact.
  The model may *ask* for a hard effect; the rules check it and apply it, or drop it.
- Two constraints stay: a committed fact is never contradicted, and a person is only given what that person knows.

## 1. Switch

`Game(..., turns: bool = False)`. With `False` nothing in this spec runs and behaviour is exactly as before (all
existing tests and playtests keep their meaning). `server.py` turns it ON by default and takes `--no-turns`; the
text CLI entry point gets the same pair of defaults if it has flags, otherwise leave it off there.

## 2. When

`TURN_HOURS = 3`. A turn update runs when the clock of the player's settlement reaches an hour `h` with
`h % 3 == 0` and `6 <= h <= 21` (06, 09, 12, 15, 18, 21: six per day). Hook it in `Game.advance_hour` after
`W.tick_hour` and after the midnight `new_day`. Nights are rules only: people sleep. Time passing on the road
(`do_travel`) does not run turn updates. `self.turn_no` counts updates.

New slash command `/endturn`: advance time to the next hour that is a multiple of 3 (1 to 3 hours), so the player can
end the turn on purpose. It bypasses the parser like the other slash commands.

## 3. One turn update

Scope: every person of the player's settlement who is alive, not away, and not ill in bed.

### Phase A, operator `turn`: one call per person, in character

The rules build that person's own view (`turn_view(g, nid)`), containing only:

- who they are: name, occupation, workplace, coins, mood, and from the bio (only if a bio already exists: do NOT
  generate bios here except as in section 6) what they want, what they fear, their secret;
- the hour, the place they are in now, and who else is there (name, id, occupation, their regard for that person as a
  word, their note about that person if any); whether the traveler (the player) is there, with their relation to and
  memory of the traveler;
- up to 6 recent facts **that this person knows** (`n["knows"]`), newest first;
- their current `intent` (may be empty) and the last 4 lines of their `log` (what they did, what was done to them);
- the places of the settlement they could go to (id + name, open ones only).

Output (JSON schema; enums are built from the view, each with `"none"` FIRST so the mock client carries on):

| field | type | meaning |
|---|---|---|
| `thought` | string | private, first person, at most 40 words |
| `deed` | string | what an onlooker sees, third person, past tense, 4 to 30 words, must name the person |
| `say` | string | what they say aloud, may be empty, at most 40 words |
| `target` | enum: `none`, ids present, `traveler` if the player is there | whom the deed is aimed at |
| `effect` | enum: `none`, `give_coins`, `ask_coins`, `tell_fact`, `go_to` | the hard effect the deed asks for |
| `amount` | integer 0..10 | coins, for the two coin effects |
| `fact` | enum: `none` + ids of the facts in the view | for `tell_fact` |
| `place` | enum: `none` + place ids | for `go_to` |
| `mood` | enum `world.MOODS` | their mood after this turn (soft, applied as written) |
| `intent` | string | what they mean to do next, at most 25 words (soft, applied as written) |
| `regard` | array, at most 2, of `{of: id present, change: -2..2}` | how their regard for others moved (soft) |

The deed is free: courting, quarrelling, consoling, scheming and gossip are all `effect: none` with a `target`. The
effect tags exist only for the things the rules must book.

Validation is deliberately light (one retry, then fallback = carry on with nothing changed): word limits; `deed`
names the person; `give_coins` / `ask_coins` / `tell_fact` need a `target` other than `none`, and the coin effects
need `amount >= 1`; `tell_fact` needs `fact != none`; `go_to` needs `place != none`; `ask_coins` and `give_coins`
cannot target the traveler (the deed and the words are kept, the effect is dropped, no retry).

### Phase B, operator `react`: one call per person who was targeted

Every person who was the `target` of at least one deed gets one call, in character, with their own view plus the
deeds aimed at them (who, deed, say, and for `ask_coins` the sum). Output: `mood`, and `reactions`: one object per
actor `{to: actor id, accept: boolean, say: string (may be empty, at most 40 words), feeling: -2..2}`. `accept`
decides `ask_coins`, and for anything else it records whether they went along with it. A missing reaction means
`accept: false, feeling: 0`. One retry, fallback = no reactions.

### Phase C, rules: adjudicate and commit, in sorted id order, on the main thread

| effect | rule |
|---|---|
| `give_coins` | `a = min(amount, 10, giver coins)`; if `a >= 1`, giver `-a`, target `+a` |
| `ask_coins` | only if the target accepted: `a = min(amount, 10, target coins)`; target `-a`, asker `+a` |
| `tell_fact` | the fact must be in the teller's `knows`; the target learns it (`Game.learn`); to the traveler: the player learns it and reads it |
| `go_to` | the person is at that place from now until the next turn boundary; see section 4 |
| soft | `mood`, `intent` written as given; `regard` and `feeling` added to `relationships[...]`, clamped to [-5, 5], direction = whose regard it is |

Total coins over all people and the player must be the same before and after a turn update (assert it in the code
path under test, and test it).

Every person gets a `log` line written **by the rules** (not by the model) about what they did and what came of it,
and targets get one about what was done to them; keep the last 8; write sums in words (three coins), never digits.

A **fact** is written only for notable deeds: coins actually moved, a request for coins was refused, or a reaction
with `|feeling| == 2`. Text and rumor = the `deed` sentence; type `doing`; knowers = the two people plus everyone at
that place at that hour; it then spreads by the existing rumor rules, and if the player was not there it joins the
existing rumor queue the way narrated events do. Make sure type `doing` does not break code that switches on fact
types (grep for the places that filter types).

What the **player** reads: deeds done at the player's place this turn that have a target or an effect, at most 3,
as transcript lines of kind `npc_act` (`deed`, plus the words in quotes when there are any, plus the reaction's words
when there are any); deeds aimed at the traveler always show (kind `npc_act` too, `to_player: true`). Deeds elsewhere
are not shown: the player learns of them only through facts and talk.

## 4. Where people are

`world.scheduled_location` stays the single source of truth and stays a pure function of the world. Add
`world["moves"][nid] = [{"day", "from", "to", "loc"}]`; a `go_to` appends the interval from the current hour to the
next turn boundary. `scheduled_location` returns the interval's place when one covers (day, hour) and the person is
alive, not away and not ill; otherwise the old schedule. Prune intervals older than two days in `settle_day` or at
the turn update. `go_to` to a closed shop or an unknown place is dropped.

## 5. Model calls

- Phase A calls do not depend on each other, and neither do phase B calls. With a real client send each phase
  through a thread pool (8 workers); with the mock client run serially. State is only changed in phase C.
  `Game.call` updates meters: guard those updates with a lock so counts are not lost. Check that nothing else in
  `call` is unsafe when run from several threads.
- System prompts in the style of the existing ones in `llm.py`: the model IS that person; it must not use anything
  that is not in the view; ordinary turns are ordinary (most people most of the time just get on with their work and
  say little), a turn should only bring a deed aimed at someone when the person has a reason in their wants, fears,
  mood, intent or what they know.
- `max_tokens` 350 for `turn`, 300 for `react`.
- Mock client: `LLMClient._mock` should stay deterministic. So that a mock game shows something, let every fifth
  `turn` mock call aim a harmless spoken deed at the first person present (if any) with a canned line; all others
  carry on. Arrays stay empty (no reactions).

## 6. Bios

In-character play is better with a bio, but a bio costs a call of about 2.7 s. At each turn update generate at most
2 missing bios, people at the player's place first, then by `|rel_player|`, with the existing `ensure_bio`
(only when the `flesh` flag is on). Count them under the existing `bio` operator.

## 7. Talking to the player afterwards

The reply operator's context for a person gets two new entries: their `intent` and the last 3 `log` lines, so that
what they did in the turns shows up when the player talks to them. Check the reply validators (`made_up_number`,
`unknown_name`, `ctx_leak`) against these lines and adjust so they do not misfire; sums in the log are in words for
that reason.

## 8. Hibernation

`world.compress` keeps `intent`, `log` and the per-person notes; `moves` is dropped.

## 9. Server and page

- `server.OP_ORDER` gains `turn` and `react`. `view()` gains `turn`: `{"on": bool, "n": turn_no, "hours": 3,
  "next_hour": h}`. On act/reset, `last` gains `turn_log`: the deeds of the turn updates that ran inside this
  request, ALL of them, each `{npc, name, place, place_name, thought, deed, say, target, target_name, effect,
  applied, reaction: {accept, say, feeling} | null}`. This is the behind-the-scenes view, not player knowledge.
- `static/town2d.html`: gloss for the two operators in the inspector; render `npc_act` lines in the story stream
  (distinct from narration; the ones with `to_player` stand out); a header button "结束回合" (`data-key="endturn"`,
  sends `/endturn`, disabled while busy) and a chip with the turn number; in the 幕后 tab a section "这一回合每个人
  做了什么" listing `last.turn_log` (name, place, thought, deed, words, effect and whether the rules applied it, the
  reaction), newest turn only, collapsed entries are fine. The page still holds no rules. Follow the page's existing
  code style and its test hook; the page is the source of truth (do not rebuild it from pieces).

## 10. Tests (offline, in `tests.py`, same style as the existing ones)

Use a scripted fake client (a small class with `chat()` and `mock = False`... or whatever the existing tests use)
that returns chosen outputs per person. Required:

1. `turns=False`: no `turn` calls at all over two game days.
2. Turn updates run at 06..21 only, six per day; `/endturn` lands on a multiple of 3.
3. `give_coins`: coins move, capped by 10 and by what the giver has; total coins unchanged.
4. `ask_coins`: nothing moves when refused or when there is no reaction; moves when accepted; total unchanged.
5. `tell_fact`: the target learns the fact; a fact the teller does not know cannot be chosen (schema enum) and is
   dropped if forced.
6. `go_to`: the person is present at the new place until the next boundary and back on schedule after it.
7. The view of a person contains no text of a fact that person does not know, and nobody who is not at their place.
8. Invalid output twice gives the fallback: no state change for that person.
9. Soft state: mood, intent and regard are applied; regard is clamped.
10. A mock game with `turns=True` runs three days without error and total coins change only by the amounts the
    existing rules create or destroy (compare the turn update's own before/after, not the whole day).
11. Server: `view()["turn"]`, `last.turn_log` after an act that crosses a boundary; the page covers the two new
    operator names (the existing vocabulary test will demand it).

Run the whole of `tests.py` at the end; every test must pass.
