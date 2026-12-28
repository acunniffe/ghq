# Kurt Vonnegut's GHQ
> We like to think that if heaven is real, the most interesting thing going on in Kurt's life is watching all us earthly fools playing his board game. **Is GHQ winnable?** idk...**war winnable**. So it goes. Play on or write some code with us

### Contributing ideas
- Help us build the GHQ bot and figure out if this is a solvable game. It could be 🤷 
- Build an interactive instruction manual with embedded playable boards to grow the community
- Mobile friendly PWA 
- Correspondence games
- Refactor of board logic is needed. We didn't know the reqs when we started so there's a lot to do. 
- Build some cool variants. What does 4 player GHQ look like? Infinite canvas

Huge Kudos to everyone who has contributed to https://github.com/boardgameio/boardgame.io. 

### Play two Python bots

From the repository root, run a match with Python 3.10+ and the standard library.
Each bot file takes its own quoted JSON object. The runner uses the live rules in
`public/engine.py` and runs locally without a game server.

```sh
./play-ghq run bots/medium.py '{}' bots/hard.py '{}' --live
```

The same [three difficulties](docs/play-ghq.md#play-the-gen-3-bots) are available
from **Play Bot** in the browser. Easy picks one action at a time, Medium plans
its full turn, and Hard also searches the opponent's replies.

For self-play, pass the same file twice. This example alternates colors, saves
training positions, and prints one JSON result per game to `results.jsonl`.

```sh
./play-ghq run bots/cpu.py '{"beam_width":4}' bots/cpu.py '{"beam_width":6}' \
  --games 4 --opening-turns 2 --seed 42 --replay-dir .data/replays > results.jsonl
```

Use `winner_bot` to track A or B across color swaps. Check `status` before scoring
a game. The CLI reports draws, unfinished games and forfeits separately.
See [writing a bot, setting clocks and training from replays](docs/play-ghq.md).

### Evolve a Python bot

Use the [`$train-ghq` Codex skill](training/skills/train-ghq/SKILL.md) for
the training workflow, selection rules and Elo checks. To preview ten
generations starting with the saved Hard bot without using Codex credits,
run the following from this checkout.

```sh
source .venv-neural/bin/activate
./play-ghq evolve --start-policy bots/hard.py --generations 10 \
  --shared-search --engine-version shared-2 --seed 4243 --dry-run
```

To train, start Docker, sign in to the Codex CLI and remove `--dry-run`.
Ten generations schedule up to 3,696 scored matches and about 182 author turns
before retries. Three authors try independent strategies. Each author reviews
its games and revises its policy. Bots must qualify against earlier generations
to become parents, and challengers face a separate comparison against the
incumbent. In a second terminal, use `./play-ghq elo --watch` or run
`./play-ghq elo --serve` and open [the live Elo dashboard](http://127.0.0.1:8787/).
See [policy evolution](docs/evolution.md) for rating details, costs, resuming
an experiment and playing the exported champion.

Use [the shared search fixture](docs/shared-search.md) to compare two planner
versions on the same positions, then train seven policies on the winning
version alongside three independently written planners.

### CPU bot and position analysis

`public/search.py` searches coordinated player turns using `public/engine.py` as
the rules authority. It ranks every legal action at each expanded position,
keeps a bounded set of promising continuations, deduplicates complete rule
states, and runs iterative minimax across turn boundaries. The first narrow
pass prioritizes looking at an opponent reply before widening the search.
Artillery orientations share candidate families so rotations do not consume
the entire shortlist. The shortlist preserves different first decisions and a
quiet alternative, so reordering one attractive capture cannot exclude every
safer plan. It also retains distinct capture targets before filling the
shortlist with different preparations for the same capture. Mandatory captures are resolved before completed plans
are ranked; threatened pieces are also discounted while pruning partial turns.

The analysis panel runs this search in a dedicated Pyodide Web Worker, starting
at 1.8 seconds with 6- and 15-second deeper-analysis requests. Play Bot runs
`public/ghq_gen3.py` in a separate worker for each game. Loading Pyodide takes
additional startup time. Cancellation terminates the worker, and the game checks
each action against the rules engine. Reload after editing Python sources so
new workers pick up the changes.

Scores are heuristic infantry units, positive for Red, including reserve
material, deployment, threats, artillery coverage, mobility, and HQ safety.
Unsupported advances also carry a positional cost: deep units with little
friendly support, few exits, and nearby enemy pressure are risky even when
the search cannot calculate a complete trapping sequence.
Speculative HQ and material threats from immediately capturable batteries
receive reduced weight, so a hanging gun cannot crowd safer plans out of the
search simply by aiming at the HQ. Legal firing zones and bombardments already
due remain unchanged; overlapping fire from a safe battery retains its threat.
Future free-capture threats receive reduced weight when the defender can move
the threatened piece first. Reply search can then compare rescuing that piece
and removing its attacker with taking a different capture target.
They are not calibrated win probabilities. Depth counts player turns, not
individual actions. Candidate plans and winning lines are selective search
results, not proofs of optimal play. Analysis is available in learning mode
and finished games (including their replays), and is hidden during all unfinished games.

Run the complete Python regression suite (including the imported AlphaZero
GHQ tests) with:

```sh
python3 -m pip install -r requirements-test.txt
python3 -B -m pytest tests -q
```

`tests/alpha_zero/` contains the tests and fixtures copied from
`../alpha-zero-general/ghq/`, plus its action encoder, NumPy serializer,
`GHQGame` wrapper, and base `Game` class as test-only support. Imports point to
this project's `public/engine.py`; assertions and fixture expectations are
unchanged. These tests do not require the sibling repository at runtime.

The TypeScript worker, bot, PGN, and UI lifecycle tests run with `npm test`.
Compare playing strength against the retained legacy `ValuePlayer` with:

```sh
python3 -B scripts/benchmark_cpu_bot.py --games 4 --time-ms 1200 --max-turns 60 > /tmp/ghq-arena.json
```

The arena uses paired colors and openings, checks legal actions and input
immutability, records source fingerprints, and reports actual latency and
completed search depth. Games stopped by the turn cap are unfinished, not
draws. A short smoke run is useful for regressions; it does not establish Elo
or an overall strength gain. Native Python throughput also differs from
browser WebAssembly, so test important positions in both runtimes.

Profile a complete CPU-versus-itself game, with an unprofiled baseline and
identical fixed-depth search work under cProfile:

```sh
python3 -B scripts/profile_selfplay.py --output .data/profiles/selfplay
```

The output directory must be new. It contains `report.json`, `selfplay.prof`,
and `rules-replay.prof`. The default is depth 1, beam width 4; use `--depth`
and `--beam-width` for larger searches. A search timeout invalidates the run;
`--max-turns` exhaustion is explicitly unfinished. The rules replay measures
legal-action enumeration, execution, and outcome checks across the same game,
without search. See [the measured bottleneck report](docs/python-selfplay-profile.md).

For lower-overhead CPU stack sampling on POSIX systems, alternating three
normal and three sampled games with identical search work:

```sh
python3 -B scripts/sample_selfplay.py --output .data/profiles/selfplay-sampled
```

This records CPU samples in mutually exclusive categories as well as inclusive
function counts. Sampling percentages estimate CPU distribution; normal runs
provide wall-clock throughput. The output directory must be new.
