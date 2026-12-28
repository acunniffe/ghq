---
name: train-ghq
description: "Plan, run, resume, monitor, and evaluate GHQ self-play policy evolution with play-ghq and Codex authors. Use for GHQ bot generations, historical qualification, and within-run Elo. For neural network training use the separate GHQNet workflow."
---

# Train GHQ bots

Work from the GHQ checkout containing `play-ghq`, `ghqnet/evolution/` and
`public/engine.py`. The original checkout is `~/Desktop/ghq`. Use the
requested number of generations and starting policy. For a fresh run
without a specified policy, use `bots/hard.py` (Gen 3, revised Bot 08).
Use ten generations for a planning example if the count is unspecified.
An inspection, dry run, or Elo request should leave the trainer stopped.

## Start from a clean checkout

Use Python 3.10+ and activate `.venv-neural` when present. Preview the
exact settings first. The preview reads code and prints JSON without
starting Docker, author sessions or a new experiment.

```sh
if [ -f .venv-neural/bin/activate ]; then source .venv-neural/bin/activate; fi
./play-ghq evolve --start-policy bots/hard.py --generations 10 \
  --shared-search --engine-version shared-2 --seed 4243 \
  --model gpt-6.3-astra --codex-effort xhigh --codex-workers 10 \
  --game-workers 8 --turn-ms 1000 --max-turns 150 --dry-run
```

- For a training request, report the estimated workload and run the same
  command without `--dry-run`. Verify Docker is running and the signed-in
  Codex CLI supports structured `exec`, `exec resume` and `exec fork`.
  Source and game feedback go to the configured model. Keep secrets out.
  Capture the actual run directory printed at startup. The CLI chooses an
  unused `.data/evolution/run-NNN` unless given a fresh `--output`.
- Shared search recreates the seven fixed-planner slots and three independent
  planners. Hard is the defending champion and Elo anchor. It uses its own
  planner. To evolve direct descendants of Hard instead, omit both
  `--shared-search` and `--engine-version`. The trainer bundles the three
  local difficulty entry points into individual Docker policies.
- No archived run is required. From a clean start, generation one qualifies
  against the seed. Later rounds build panels from older policies. To import
  opponents at the outset, use `--history PATH` with shared search only
  when a usable historical experiment exists. The separate engine fixture
  requires a prior run with withheld positions and an independent policy.
  See `docs/shared-search.md` for testing engine changes between runs.
- Eight match workers worked on the original Mac. Reduce parallel games
  if timeout rates rise or search depth drops. Keep author concurrency
  independent of game concurrency. Use the same load for clock comparisons.

## Verify selection

The trainer manages the author sessions and game schedule. Let it resume
each author with its own results, then play the revised policies on fresh
openings. Each round has 45 color-swapped pairs, 90 games in total.
The last three slots start from scratch with rotating simulation, tactical,
and positional strategies. Each must differ from each reference and peer
on at least four of six resulting boards in both rounds.

Check `generation-NNNN/summary.md` for qualification, promotion, forfeits
and unfinished games. A new parent needs at least 50% in both the revised
field and archive, 25% against each archive opponent and no forfeits.
Carry up to two compatible parents. Promotion requires 12/20 direct points,
no challenger forfeits, and, when available, at least the incumbent's
held-out total and 50% against each held-out opponent. An independent
challenger can win the title. Preserve the distinction between the
tournament leader, parents, and title holder.

## Monitor, pause and resume

Set `run` to the directory from the trainer. Inspect without starting more games.

```sh
./play-ghq status "$run"
./play-ghq elo "$run" --json
./play-ghq elo "$run" --html
```

Report completed generations, current phase, game count, elapsed time,
initial and revised Elo, historical results, direct score and champion.
Elo uses K = 32 with the seed pinned at 1,000 within each run. Compare
different runs on common openings and opponents. Use `docs/evolution.md`
for the benchmark commands, scoring rules and recovery details.

On a stop request interrupt the relevant trainer and any associated
benchmarks, then verify `state.json` and worker shutdown. To resume the
saved target use `./play-ghq evolve --resume "$run"`. Adding
`--generations N` sets the target to the completed count plus N.
Keep the original run files and Codex sessions for resume. Changed
engines, rules or source policies need a new experiment.

## Preserve results

Keep `champion.py`, its metadata, and the requested finalist's actual
`bots/bot-NN/revised/policy.py` under its generation when they differ.
Preserve source hashes, settings, paired results and an Elo summary for
the selected bots. Review generated code before local execution. Use
Docker for unreviewed policies. Before replacing a saved difficulty,
compare both colors on matched openings, check legal play and timing,
and test the browser worker with `node --import tsx scripts/test-bot-worker.ts`.
See `docs/gen3-bot-ratings.md` for the reference comparison. Keep release
files outside the experiment directory. Delete run checkpoints only
when cleanup is requested and the chosen exports have been verified.
