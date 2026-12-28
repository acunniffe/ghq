# Local Python bot matches

Run from a checkout with Python 3.10 or newer. The random and CPU bots use the
standard library. The neural bot uses the [training environment](../training/README.md#install-and-verify).
Only run trusted files. Each bot runs with your local permissions in its own
Python process, with fresh state for each game and seat.

```sh
./play-ghq run bots/cpu.py '{"time_ms":100}' bots/random_bot.py '{}' --live
./play-ghq run --help
```

You can also use `python3 -m ghqnet.play` or add the checkout to your shell's
search path with `export PATH="$PWD:$PATH"` to use `play-ghq` by name.

Use [`play-ghq evolve`](evolution.md) to train a population of Python bots
through tournaments, automated Codex revisions and selection.

## Play the Gen 3 bots

Select **Play Bot** in the browser or use the same opponents in a local
match. The picker defaults to Eliot Rosewater (Medium). The tutorial goes
straight to Billy Pilgrim (Easy). Each bot accepts `'{}'`.

| Level | CLI path | Turn budget | How it plays |
| --- | --- | ---: | --- |
| Easy | [bots/easy.py](../bots/easy.py) | 150 ms | Ranks one action at a time. Varies quiet choices among the top four. |
| Medium | [bots/medium.py](../bots/medium.py) | 250 ms | Compares complete turns, including coordinated attacks and escapes. |
| Hard | [bots/hard.py](../bots/hard.py) | 1,000 ms | Tests its candidate turns against the opponent's best replies it can find. |

```sh
./play-ghq run bots/easy.py '{}' bots/medium.py '{}' --live
./play-ghq run bots/medium.py '{}' bots/hard.py '{}' --games 2 --opening-turns 2 --seed 42
```

Hard uses the revised Bot 08 that won both generation 3 tournaments in
run-003. All three levels use the [same policy source](../public/ghq_gen3.py)
and rules. See the [96-game Elo report](gen3-bot-ratings.md) for scores and
turn times. They can finish early and will respect a shorter referee clock.
The browser plays each game in its own worker, so memory and random choices
belong to that game. Billy Pilgrim, Eliot Rosewater and Kilgore Trout (Hard)
think for at least 0.8, 1.2 and 1.6 seconds respectively. This includes worker
startup and search time. The board then shows one action every 350 ms.
This pacing applies only in the browser. See the [portrait assets and prompts](bot-portraits.md).
To test the worker locally with the installed Pyodide runtime, run
`node --import tsx scripts/test-bot-worker.ts`.

The trainer bundles the planner automatically when you select
`bots/easy.py`, `bots/medium.py` or `bots/hard.py` as `--start-policy`.
For a single file that includes the planner, use `public/ghq_gen3.py` with
`'{"difficulty":"easy"}'`, `'{"difficulty":"medium"}'` or
`'{"difficulty":"hard"}'`. It defaults to Hard. The original CPU search
remains available as `bots/cpu.py` and in the position analysis panel.

## Write a bot

Save a file such as `my_bot.py`. The runner calls `choose_move` whenever it needs
another action, including mandatory captures.

```python
from ghqnet.bot import BotContext

def choose_move(ctx: BotContext):
    captures = [move for move in ctx.legal_moves if "x" in move]
    if captures and ctx.rng.random() < ctx.params.get("capture_rate", 1.0):
        return ctx.rng.choice(captures)
    return ctx.rng.choice(ctx.legal_moves)
```

```sh
./play-ghq run my_bot.py '{"capture_rate":0.8}' my_bot.py '{"capture_rate":1.0}' --games 2 --seed 10
```

- `ctx.board` is a private `engine.BaseBoard`. You can copy it, push moves, or
  call `serialize()` for a complete position, including used pieces and pending
  captures. The runner keeps its own board.
- `ctx.legal_moves` is a sorted tuple of exact UCI strings. Return one, an
  `engine.Move`, or a nonempty list or tuple for a partial or full turn. The
  runner checks each action against the updated position and drops any remaining
  plan at a turn boundary or game end. Return `"resign"` to concede.
- `ctx.player` is `"RED"` or `"BLUE"`. `ctx.turn` starts at 1. `ctx.turn_moves`
  and `ctx.last_turn_moves` are UCI tuples. `ctx.board.turn_moves` counts only
  ordinary actions, so a turn can contain more than three records.
- `ctx.params` is that bot's JSON object. `ctx.rng` is a persistent
  `random.Random` initialized from `ctx.seed`. `ctx.time_left_ms` is the remaining
  budget at dispatch. Leave time to send the reply.

For model loading, define `create_bot(params, seed)` returning a callable that
accepts the same context. The runner calls this factory once per seat per game,
before starting the clock. It takes precedence over a module-level `choose_move`.
The returned callable can expose a string `model_id` for the match and replay.

## Clocks and results

Each game runs as quickly as the bots play. By default, `--turn-ms 5000` covers
all replies in one player turn, including communication. The runner measures
wall time with a monotonic clock and enforces deadlines from outside the bot.
Alternatively, use `--clock-ms 180000 --increment-ms 6000` for a three-minute
clock per side with six seconds added after each completed turn. The separate
`--startup-ms` limit defaults to 30000. Use `--fen 'q7/8/8/8/8/8/8/7Q - - r'`
to start from a specific position.

For asymmetric tests, `--turn-ms-a 250 --turn-ms-b 1000` gives the first bot a
quarter second and the second bot a second on each turn. Each limit follows
the bot when the colors swap. Omitted seat limits inherit `--turn-ms`. Use
per-turn limits separately from `--clock-ms`.

The result records the limits under `turn_ms_by_bot` and each player. The
common `turn_ms` is null for unequal clocks. For [shared search](shared-search.md),
each trajectory entry also includes a `search` list with one measurement per
request. It reports the planner version, policy, elapsed time, nodes, candidate
turns, cache hits, completed depth, fallback use and stopping reason. The
referee measures total elapsed time including communication independently.

Standard output contains one JSON object per game. Bot prints and `--live`
turns go to standard error. A is Red in odd-numbered games and Blue in even
ones. `--seed N` sets the first game seed, incremented for each subsequent game.
An omitted seed is generated and recorded. Timed searches can vary with load.

For variety against deterministic bots, use `--opening-turns 2` in place of
`--fen`. The runner samples two legal player turns and gives the resulting
position to both games in each color-swapped pair. The next pair gets a fresh
opening. The recorded `starting_fen` is the position where bots take over.
Opening actions consume no clock time or turn budget and produce no training rows.

| `status` | `reason` | `winner` and `winner_bot` |
| --- | --- | --- |
| `win` | `hq-capture`, `resign` | Winning color and A or B |
| `draw` | `double-skip`, `stalemate` | Both null |
| `unfinished` | `max-turns` (default 150 player turns), `repetition-cutoff` (fourth occurrence of a turn-start state) | Both null |
| `forfeit` | `timeout`, `illegal-move`, `bot-error` | Opposing color and A or B |

Each result includes the parameters, seeds and source hashes in `players`,
the timed UCI `trajectory`, starting and final FEN, serialized `final_state`
and GHQ `pgn`. Standard-start PGNs can be loaded in the web analysis board.
The PGN contains only played actions for cutoffs and bot faults. A forfeit is
a match result and the batch continues. Invalid arguments, missing files or a
bot that cannot initialize stop the command with a nonzero exit code.

## Collect training examples

This example uses two generations of the same neural bot. Replace the paths
with your checkpoints. For same-policy self-play, pass the same checkpoint and
parameters to both players.

```sh
source .venv-neural/bin/activate
./play-ghq run \
  bots/neural.py '{"checkpoint":"gen2.pt","simulations":32,"add_noise":true,"sample_turns":12}' \
  bots/neural.py '{"checkpoint":"gen1.pt","simulations":32}' \
  --games 2 --seed 42 --replay-dir .data/replays > results.jsonl
```

`--replay-dir` writes a unique GHQNet JSONL file per game. Each row after the
header captures the pre-action state, exact legal actions and a policy target.
By default this is a one-hot target for the chosen action. A bot can return
`Decision(move, policy)` from `ghqnet.bot` with a mapping from UCI strings to
probabilities summing to one. Missing entries have probability zero. The
neural bot records the search distribution and the checkpoint's SHA-256. It
uses a fixed number of simulations per action. Increase `--turn-ms` or lower
`simulations` if those searches exceed the turn budget.

To fine-tune generation 2 from its own decisions against generation 1, select
`bot:A` across both colors. This small example starts a fresh optimizer and
writes a standalone checkpoint for the next match. Use a fresh output name.

```python
import json
from ghqnet.data import read_replay
from ghqnet.model import load_checkpoint, save_checkpoint
from ghqnet.train import fit

rows = []
with open("results.jsonl") as results:
    for game in map(json.loads, results):
        if game["status"] == "forfeit":
            continue
        samples = read_replay(game["replay"])
        rows.extend(s for s in samples if s.source == "bot:A")

if rows:
    model, _ = load_checkpoint("gen2.pt")
    optimizer, report = fit(model, rows, epochs=1)
    save_checkpoint("gen3.pt", model, optimizer, generation=3)
    print(report["trained_examples"])
```

The mover's outcome is 0 for a win, 1 for a draw, and 2 for a loss. Only a
terminal rules position provides this label. Cutoffs, resignations and
forfeits leave it null. Both sides' decisions are included as `bot:A` and
`bot:B`. When both neural bots use the same source, checkpoint and search
settings, their terminal labels qualify for GHQNet's strict `selfplay` value
filter. Mixed matches and bots without GHQNet search metadata still have raw
outcomes available for ordinary training.
