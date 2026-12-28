# Train policies on a shared search engine

The [experiment design](shared-search-plan.md) separates scoring from search.
Seven bots use the same frozen planner and three invent their own. The
experiment runs in Python and leaves the website CPU unchanged.

Use the [evolution prerequisites](evolution.md#start-a-run). The
[`$train-ghq` skill](../training/skills/train-ghq/SKILL.md) also covers
monitoring, pause and resume. Each experiment needs its own directory.

## Start without an archive

The saved Hard bot can defend the title in a fresh experiment. The trainer
includes its planner in the seed snapshot. The first generation tests
against that seed, then later generations draw from earlier finishers.

```sh
./play-ghq evolve --start-policy bots/hard.py --generations 10 \
  --shared-search --engine-version shared-2 --seed 4243 \
  --model gpt-6.3-astra --codex-effort xhigh --codex-workers 10 --dry-run
```

Remove `--dry-run` to train. Omit both planner flags to fork full policies
from Hard. The examples below illustrate a separate experiment with a
completed prior run at `.data/evolution/run-001`, including independent
opponents and held-out replays. Substitute actual paths and generation numbers.

## Check the planner first

Run the two development profiles locally with a one-second limit.

```sh
source .venv-neural/bin/activate
export PATH="$PWD:$PATH"
play-ghq run bots/shared/attacker.py '{}' bots/shared/positional.py '{}' \
  --turn-ms 1000 --seed 42 --games 2 --replay-dir .data/shared-search/pilot
```

Use Docker for fixtures. The commands below need no author calls. Add
`--dry-run` to preview the workload, hashes and settings without playing.

```sh
play-ghq fixture --history .data/evolution/run-001 --through 8 \
  --mode baseline --pairs 8 --seed 9246 --output .data/shared-search/baseline
play-ghq fixture --history .data/evolution/run-001 --through 8 \
  --mode engine --pairs 20 --seed 9247 --output .data/shared-search/engine-test
```

The control plays the one-turn planner (`shared-1`) against itself. The
candidate (`shared-2`) searches progressively deeper complete turns.
Both use the same rules, tactical generators and evaluator interface. The
engine trial compares them with identical attacker, counterattacker and
positional hooks. Each pair swaps colors at one position. Five pairs per
style start from the standard board with different seeds. The other 15 use
distinct short, developed and tactical positions. All three styles see the
same set of boards. A separate 96 games test each version against a
historical champion and an independent bot.

Read `report.md` and `scores.json` in the fixture directory. To pass, the
candidate needs at least 55% of the 120 direct points, 50% per profile and no
forfeits. The lower endpoint of its 95% paired bootstrap interval must exceed
50%. Resampling keeps both colors and all styles together within each opening
family. Against each confirmation opponent the candidate must at least match
the previous version's score. Draws count half and cutoffs count zero. Repeated
standard starts give fewer distinct boards than the pair count suggests.

The trial saves its settings and exact jobs in `fixture.json`, standalone
players under `sources/` and atomic checkpoints under `replays/`. Repeat the
same command after an interruption to finish missing games. Use an explicit
`--through` when the prior run might advance. Keep other heavy match pools
idle during clock comparisons. The fixture reports evidence for selecting an
engine. It never publishes a release, changes a champion or updates Elo.

## Start a new ten-generation experiment

Choose the passing version with `--engine-version`. To retain the one-turn
planner, specify `shared-1`. Use a new directory when changing the engine,
rules, referee or starting policy.

```sh
play-ghq evolve --shared-search --engine-version shared-2 \
  --history .data/evolution/run-001 --start-policy .data/evolution/run-001/champion.py \
  --generations 10 --seed 4243 --model gpt-6.3-astra --codex-effort xhigh \
  --codex-workers 10 --game-workers 5 --output .data/evolution/run-003 --dry-run
```

Remove `--dry-run` to train. The limit is 3,840 scored games with a full
archive and a challenger every generation. About 182 Codex turns are expected
if two parents qualify each time. Missing parents, retries, validation and
strategy probes can increase the work. Engine trials and finalist clock tests
are separate. The one-second training clock applies to both sides.

The old champion starts as the title holder and the Elo anchor at 1000.
The trainer copies earlier opponents into `prior-*/` without altering their
code. The new ratings form their own pool. Generation 1 creates all seven
shared policies from contrasting reference hooks. Later rounds carry up to
two compatible parents, fill vacancies with new policies and fork variants
from the available parents. Slots 08–10 start fresh each generation. Both
rounds compare their resulting boards with reference bots and peers on six
positions. Each independent bot must differ on at least four of six from
every comparison. An independent champion retains its source and receives
an `engine-nomination.json` record. Only compatible shared policies can
occupy the two shared parent slots.

The trainer freezes `rules.json`, `opponents.json` and `openings.json` before
any author writes a policy. Both 90-game tournaments, the archive, the
held-out tests and the direct challenge have separate opening schedules.
Authors see tournament feedback and a historical score summary. The
[qualification and promotion criteria](evolution.md#historical-qualification)
apply to all ten entries. Every scored stage saves `by-opening.json` with
results split by color. The operator's `summary.md` shows the finalists'
results across opening families. If old replays are unavailable, the trainer
uses the remaining families and the available historical opponents.

```sh
play-ghq status .data/evolution/run-003 --watch
play-ghq elo .data/evolution/run-003 --html
play-ghq evolve --resume .data/evolution/run-003
```

Resume keeps the original target. Add `--generations N` to set a new target
of N generations after the last completed one. Preserve the pinned engine,
reference hooks, settings, copied opponents and saved openings. The trainer
rejects mismatches and reuses completed games and valid author responses.

### Adjust match throughput

Each Docker game can use one CPU. The default is five simultaneous games.
On a machine with more spare CPUs, you can pause with Ctrl-C during a
tournament and resume with more workers. For example, this command keeps
the generation target and all committed games.

```sh
play-ghq evolve --resume .data/evolution/run-003 --game-workers 8
```

Use the same worker count throughout a planner comparison. For training,
compare games per minute, search depth and timeouts before and after a
change. The turn limit measures wall time, so CPU contention can reduce
how much each bot searches. Leave room for Docker and the host. Worker
count and the ten-author concurrency limit are separate settings.

## Inspect and test a finalist

A shared policy supplies deterministic `evaluate(board, perspective)` and
`priority(board, action, perspective)` hooks. The former returns a finite
score with about 100 points per infantry. The latter ranks a legal action,
with the adjustment bounded to ±250. See [the reference
profiles](../bots/shared/) and [author contract](../ghqnet/evolution/prompts/shared.md).
The [planner](../ghqnet/shared_search.py) owns tactical checks, pruning,
per-seat caches, timekeeping and the last legal completed turn. Its depth is
selective. Use `node_budget` for reproducibility tests and keep the clock
large enough for the fixed work to finish.

Each shared snapshot contains `hooks.py`, a standalone `policy.py` and a
`manifest.json` covering the planner, rules, geometry, hooks, parameters and
combined source. Keep generated Python code in the match sandbox until
reviewed. For a qualified shared bot, point `--finalist` at the directory
containing those files. Replace the example slot with the chosen finalist.

```sh
play-ghq fixture --history .data/evolution/run-001 --through 10 \
  --mode clocks --finalist .data/evolution/run-003/generation-0010/bots/bot-01/revised \
  --pairs 4 --seed 9249 --output .data/shared-search/clock-test
play-ghq benchmark .data/evolution/run-003 --panel early --include-challengers
play-ghq benchmark .data/evolution/run-003 --panel independent --include-challengers
```

The 24-game pilot compares 250 ms, 5 s and 10 s against the same snapshot at
1 s. Both seats get each color. The report includes completed depth, nodes,
cache hits, elapsed time and fallbacks. Eight games per clock are a pilot.
Review more positions, behavior and target-device latency before assigning
public difficulty levels. The [finalist reports](evolution.md#compare-challengers-even-when-the-title-stays-put)
compare all distinct champions and challengers on common opponents. These
diagnostics stay outside training and ratings.
