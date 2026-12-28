# Evolve GHQ policies

`play-ghq evolve` trains a population of standalone Python bots. The trainer
uses the existing GHQ referee and keeps the website bot unchanged. Codex
authors write Python code. The trainer also saves [GHQNet-compatible game
replays](play-ghq.md#collect-training-examples) for separate neural experiments.

For a population with seven policies on one pinned planner, see
[the shared search experiment](shared-search.md). That mode can import
historical opponents, test a planner change and compare finalist clocks.

## Start a run

From the GHQ checkout on macOS or Linux, use Python 3.10+, a running local
Docker daemon and a signed-in Codex CLI supporting structured output with
`exec`, `exec resume` and `exec fork`. The trainer uses the Python standard library.
The first match downloads a pinned Python 3.13 slim image if needed.

```sh
source .venv-neural/bin/activate
export PATH="$PWD:$PATH"
docker info
codex login status
play-ghq evolve --start-policy bots/cpu.py --generations 10 --dry-run
```

A dry run checks the options and starting source, prints the scheduled workload
as JSON and exits without writing an experiment, running Docker or calling
Codex. **The default ten-generation run schedules up to 3,696 matches and
about 182 Codex turns.** The game count includes both tournaments, archive
qualification, held-out matches and title games. It drops when the archive is
small or no challenger qualifies. The author estimate assumes two parents
are available after generation one. Each turn may use multiple model requests.
Retries, strategy checks, missing parents and smoke tests can add work.
Check your usage limits before training.

Start training when ready.

```sh
play-ghq evolve --start-policy bots/cpu.py --generations 10
```

For a small first experiment, use three policies, one parent and one generation.
This schedules up to 44 games and six author turns.

```sh
play-ghq evolve --start-policy bots/random_bot.py --generations 1 \
  --population 3 --elites 1 --output .data/evolution/pilot
```

The starting file must implement the [Python bot interface](play-ghq.md#write-a-bot)
and work with only the standard library and the shared GHQ modules. External
checkpoints, PyTorch and companion files are unavailable in the match container.
`--params '{"time_ms":300}'` fixes one JSON object for the seed and every descendant.
Keep credentials and sensitive data out of the policy and parameters. Source,
game reports and diagnostics are sent to the configured Codex model.

## Resume or extend

The default directory is the first available `.data/evolution/run-NNN`. Progress
goes to stderr. Stdout contains one JSON summary per completed generation.
While waiting for policies, the trainer prints author activity every 30 seconds
without a completion. To inspect a run from another terminal, use
`play-ghq status .data/evolution/run-001 --watch`. Omit the directory to see the
most recently updated run, or omit `--watch` for a single snapshot. The status
command never starts Codex, runs games or modifies checkpoints.

Use the directory printed at startup. Keep the run and Codex session history
on the same machine and use the same Codex home.

```sh
# Resume an interrupted run with its original target.
play-ghq evolve --resume .data/evolution/run-001

# Override the saved author model and effort when resuming an older run.
play-ghq evolve --resume .data/evolution/run-001 --model gpt-6.3-astra --codex-effort xhigh

# Train five generations from the last completed generation.
play-ghq evolve --resume .data/evolution/run-001 --generations 5
```

Ctrl-C pauses the experiment. A generation already in progress counts toward
an explicit new target. A resume reuses saved policies, completed author
answers and committed games. An interrupted in-flight request can incur usage
even when its answer could not be saved. Dry-run totals cover the entire
pending generations before checkpoint reuse. You can override `--game-workers`,
`--codex-workers`, `--model` and `--codex-effort` when resuming. These settings
persist for future work. Completed policies stay intact. New runs use
GPT-6.3-Astra with extra-high reasoning. An existing configured model and effort
are preserved unless you override them. Changes to game settings or the shared
match code require a new run.

When an older experiment resumes, the new selection rules start at the first
generation without incompatible committed work. Copied elites and empty
interrupted requests are safe to reuse. A tournament already under way or
completed work in a new independent slot keeps that generation under its
original rules. The dry run shows the first upgraded generation in
`config.evaluation_from`. Completed standings, titles and Elo history are
preserved. Older title matches required more than five points in ten games.

If a candidate fails to compile, load, make legal moves or differ from the other
policies, its author gets up to two retries with diagnostics. After three
rejected revisions the initial version stays in play. A missing valid initial
policy, an authentication problem, unavailable sessions or a container failure
pauses training. Check the indicated attempt logs and resume after resolving
the problem. Only one trainer can write a run at a time.

On macOS and Linux, if the host sleeps for at least one second during a
match, the trainer replays that fixture with the same policies and seeds
before saving a result. This avoids charging wake-up delays to either
player. The replay header records the interruptions in
`sleep_retries_seconds`. Ordinary bot timeouts still count as forfeits.
Already committed games stay intact.

## Track Elo

Run the viewer in another terminal, including during an existing experiment.
It reads saved games without starting matches, calling Codex or modifying the
trainer's checkpoints. Omit the directory to use the most recently updated run.
`play-ghq status` also includes the champion's current Elo and field leaders.

```sh
play-ghq elo --watch
play-ghq elo .data/evolution/run-001 --generation 2
play-ghq elo .data/evolution/run-001 --serve
```

Open [the live dashboard](http://127.0.0.1:8787/) after starting `--serve`.
It refreshes every ten seconds. Select a generation, then select a bot to see
its game-by-game rating through both tournaments. Tap the chart or use the
arrow keys to inspect a result. The parent link jumps to the previous
generation's policy. The server listens only on this computer. Pass
`--serve 9000` to use a different port. Ctrl-C stops the viewer and leaves
training running. The terminal's `--watch` mode refreshes every five seconds
until training pauses or completes.

Save an interactive snapshot as `elo.html` inside the run, or export the full
rating history for analysis.

```sh
play-ghq elo .data/evolution/run-001 --html
play-ghq elo .data/evolution/run-001 --json | jq '.generations[] | {number, champion}'
```

**Across generations** the seed stays at 1,000. An unchanged policy keeps its
rating by source hash, even if it moves to another bot number. A new fork
starts at 1,000 so copying the winners into many new variants cannot award
rating gains by itself. `vs Parent` compares the bot's tournament rating to
the parent's rating at the previous generation's close. The champion column
records the title holder after each challenge. The current champion's Elo can
move again when its code competes in a later generation.

**Within a generation** a new revision starts at its author's first tournament
finish. `Rev Δ` measures the change during the second tournament. `Net Δ` covers
both tournaments. The archive, held-out comparisons and champion challenge
are separate stages. Their games count in Elo and the history chart records
the champion at the end of the full evaluation. The challenge W-D-L is from
the challenger's perspective. Game points decide who advances independently of Elo.

The viewer uses [GHQ's Elo formula](../src/game/elo.ts) with K = 32, a
400-point scale and rounding after each game. It scores a win as 1, a draw
as ½ and a loss as 0. Forfeits count as losses. Unfinished games and games
between identical policies are recorded but excluded from ratings and W-D-L.
The viewer replays saved results in scheduled order. A late game can change
provisional ratings until the tournament closes. Each run has its own rating
pool. Short tournaments and changing opponents make Elo a noisy estimate of
strength, so a title change can coincide with a lower rating.

## How one generation works

1. Start ten Codex sessions in parallel. Later generations normally keep two
   parents unchanged for the first tournament, fork five children from their
   sessions and start three independent authors from scratch. Each author has
   a separate session. Syntax checks and syntax-tree comparisons reject invalid
   code and duplicates hidden by formatting, comments or docstrings.
2. Play 45 pairings with both colors for 90 games. Each pair shares a sampled
   opening. Each policy gets 18 games. A win earns one point and a draw earns
   half a point. Forfeits lose. Repetition and turn-limit cutoffs award zero
   to both sides and retain their unfinished status.
3. Resume each original author's session with its source, strategy, standings,
   results by opponent and color, replay paths, diagnostics and sample endings.
   Save an independent revised version. Play 90 more games on fresh openings.
4. Freeze revisions and [qualify against earlier opponents](#historical-qualification).
   Use the top qualifying policies as the next parents. Give one finalist a
   separate [test for promotion](#promotion).

### Independent strategies

In a ten-bot run, slots 08–10 get fresh sessions without a parent's source,
prior author conversation or previous feedback. The three assignments draw
from simulation, tactical planning and positional play. Each family rotates
its algorithm across generations. Revisions retain their assignment. Smaller
populations normally reserve two slots, limited by available non-elite places.
The seed is the rating baseline for these new authors.

The trainer rejects direct use of the stock CPU planner in independent slots.
It then plays one full turn from six common positions in Docker. Each
independent policy must produce a different final board in at least four of
six positions against each reference policy and each other independent
strategy. References include the seed, incumbent and carried parents.
The tests run again after revision. The resulting boards capture behavior
even when a policy changes action order. This is a sample of behavior, so it
cannot establish that two algorithms are different in every position.

### Historical qualification

Once all revisions are fixed, each bot plays four games against each of up to
three earlier high finishers from recent, middle and early generations.
Every bot faces the same openings and opponent seeds, with colors reversed
for the second game of a pair. The first generation uses the original policy
as its only reference. Later panels exclude duplicates, the incumbent and
current policies when selecting past opponents.

New parents need at least 50% of available points in **both** the revised
tournament and the archive, at least 25% against each archive opponent, and
no forfeits in either stage. Unfinished games count as zero. Rank eligible
policies by the mean of the two score percentages. Ties follow revised points,
head-to-head points, fewer forfeits, more outright wins and stable bot ID.
The incumbent and prior parents can fill vacant places. When none are available,
new authors start from the seed. If no distinct candidate passes, the champion
stays and the trainer skips the remaining matches.

### Promotion

Only the highest-ranked eligible challenger distinct from the incumbent
gets a title shot. Both play eight games apiece against each of up to four
held-out opponents on identical fresh openings. The panel includes the original
CPU and earlier champions when available, plus rotating past finalists.
It shares no policy with the qualification archive. The trainer withholds
these results from author feedback and never substitutes a runner-up after
seeing the results.

The challenger must match or beat the incumbent's aggregate score, score
at least 50% against every held-out opponent, and score **at least 12/20**
directly against the incumbent. A forfeit in either test blocks promotion.
If there are no distinct held-out opponents, only the direct test follows
qualification. These checks reduce the risk of exploiting the current field.
They cannot guarantee improvement against every future opponent.

### Settings

`--seed` fixes schedules, openings and bot random seeds. Timed searches and
model output can vary. Use `play-ghq evolve --help` for all options.

| Option | Default | Effect |
| --- | ---: | --- |
| `--population` | 10 | Policies per generation |
| `--elites` | 2 | Parents, at least one and fewer than the population |
| `--games-per-pair` | 2 | Even number of games per tournament matchup |
| `--opening-turns` | 2 | Sampled player turns before play, zero for standard start |
| `--turn-ms` | 1000 | Total time per player turn including communication |
| `--max-turns` | 150 | Player turns before an unfinished result |
| `--game-workers` | 5 | Simultaneous scheduled matches |
| `--codex-workers` | 10 | Simultaneous author tasks. Lower this if you encounter rate limits. |
| `--model` | gpt-6.3-astra | Codex model for all author calls |
| `--codex-effort` | xhigh | Reasoning effort for initial, revised and forked policies |
| `--seed` | 42 | Scheduling seed |

## Compare champions on the same opponents

After training, use a separate benchmark to compare champions across
generations without feeding its games into author prompts, selection or Elo.

```sh
play-ghq benchmark .data/evolution/run-001 --dry-run
play-ghq benchmark .data/evolution/run-001
play-ghq benchmark .data/evolution/run-001 --panel independent
```

The seed and each distinct champion play the same earlier opponents, with
four opening pairs per opponent. The panel takes the highest-ranked eligible
initial policy from each of the first four completed generations. The optional
`--panel independent` comparison takes the highest-ranked eligible policy
written from scratch in each of the first four generations with an available
independent opponent. It excludes the early panel and uses separate openings.
Both panels exclude policies that forfeited, duplicates, the seed and any source
used as a revision. These initial policies played in their original tournament, so the
comparison measures performance against a common historical panel. It cannot
guarantee generalization to unrelated strategies.

The dry run lists the exact sources and game count. The benchmark uses the
same Docker referee, clocks, workers and opening settings as the experiment.
It makes no Codex calls. The results, individual replays, scores and
`report.md` go in `benchmarks/through-NNNN/` or
`benchmarks/independent-through-NNNN/` within the run. Repeating a panel for
the same number of completed generations reuses committed games.

### Compare challengers even when the title stays put

The defending champion can remain unchanged for many generations. To compare
every distinct challenger chosen under the qualification rules, add
`--include-challengers`. The field also includes the seed and every champion.

```sh
play-ghq benchmark .data/evolution/run-003 --include-challengers
play-ghq benchmark .data/evolution/run-003 --include-challengers --panel independent
```

Each full panel adds 32 games per distinct candidate. A `g` row identifies
a promoted champion and a `c` row identifies an unpromoted challenger. The
two panels use separate openings. Look under `benchmarks/finalists/` for
their schedules and reports. Once four opponents are available, the panel
uses the experiment's target generation for its opening seeds. You can run
it while authors write, interrupt it with Ctrl-C and invoke the same command
after later generations. The comparison keeps its opponents, settings,
worker count and earlier results, then plays only missing matches. Smaller
panels use the current completed generation as their schedule number.
Keep these results separate from author prompts and promotion decisions.

## Inspect and play

```sh
run=.data/evolution/run-001
cat "$run/champion.py"
cat "$run/generation-0001/summary.md"
cat "$run/generation-0001/bots/bot-01/feedback.md"
jq '{generation, champion, promoted, usage}' "$run/history.jsonl"
jq '{generation, eligible, challenger, retained_because, holdout}' "$run/history.jsonl"
jq '{seats, winner_bot, reason, turns}' "$run/generation-0001/tournament-02/results.jsonl"
```

Each bot directory contains `initial/` and `revised/` snapshots, a
`lineage.json` linking to its parent and session, both rounds' feedback and
`codex/` attempt logs. Each tournament and challenge has a replay file per
game. The result's `seats` map translates `winner_bot` (A or B) to the policy ID.
The leaderboard's `change` is the points difference across two different
tournaments. The root `champion.json` identifies the retained source and params.

Each upgraded generation freezes the assignments in `rules.json`, records
the minimum position differences in `diversity-initial.json` and
`diversity-revised.json`, and saves opponent identities in `opponents.json`.
The board in `leaderboard.json` includes historical scores and disqualification
reasons. `selection.json` commits the challenger before any held-out games.
The `archive/`, `holdout/` and `champion-challenge/` directories contain the
same replay checkpoints as the tournaments. Resuming reuses committed games
and checks the saved evaluation plan.

During evolution, Codex uses a read-only shell sandbox. Docker runs each match
as an unprivileged user with networking disabled, a read-only runtime and
policy files, and temporary replay storage. Both players and the referee share
one container. The trainer saves the replay from the container's output.
Treat generated source as untrusted. **Review the champion before playing
locally** because `play-ghq run` grants bots your local permissions.

```sh
play-ghq run "$run/champion.py" "$(jq -c .params "$run/champion.json")" bots/cpu.py '{}' --live
```

## Verify the trainer

The offline tests simulate authors. The opt-in Docker tests run real matches
and check isolation without consuming Codex usage.

```sh
python -m pytest -q tests/test_elo.py tests/test_evolution.py tests/test_play_ghq.py
GHQ_TEST_DOCKER=1 python -m pytest -q tests/test_evolution_docker.py
```
