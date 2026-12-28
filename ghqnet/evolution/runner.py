"""Train GHQ policies through paired tournaments and feedback to their Codex authors."""
from datetime import timedelta
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from . import benchmark, codex, diversity, evaluation, feedback, fixture, openings, sandbox, shared, status
from .authors import population
from .elo_report import add_elo_parser
from .storage import (ROOT, digest, encode, fingerprint, load_policy, read, run_lock, save, save_rows,
                      snapshot, write)
from .tournament import CHALLENGE_GAMES, tournament

DEFAULTS = dict(population=10, elites=2, games_per_pair=2, opening_turns=2, turn_ms=1000,
                max_turns=150, game_workers=5, codex_workers=10, model=codex.DEFAULT_MODEL,
                codex_effort=codex.DEFAULT_EFFORT, params={}, seed=42)


def add_parser(commands, params, positive):
    add_elo_parser(commands, positive)
    benchmark.add_parser(commands)
    fixture.add_parser(commands, positive)
    monitor = commands.add_parser("status", help="Inspect a policy evolution run without starting it")
    monitor.add_argument("run_dir", nargs="?", type=Path, help="Run directory (default latest under .data/evolution)")
    monitor.add_argument("--watch", action="store_true", help="Refresh every five seconds while running")
    monitor.set_defaults(handler=status.show, challenge_games=CHALLENGE_GAMES)
    parser = commands.add_parser("evolve", help="Evolve Python GHQ policies with Codex and Docker",
                                 description=__doc__)
    parser.set_defaults(handler=main)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--start-policy", type=Path, help="Standalone Python policy to evolve")
    mode.add_argument("--resume", type=Path, help="Continue an existing experiment directory")
    parser.add_argument("--generations", type=positive,
                        help="Generations to train from the last completed generation (required on a new run)")
    parser.add_argument("--output", type=Path, help="New run directory (default .data/evolution/run-NNN)")
    parser.add_argument("--dry-run", action="store_true", help="Print planned workload without running or writing")
    parser.add_argument("--shared-search", action="store_true",
                        help="Freeze a shared planner in seven slots and keep three independent planners")
    parser.add_argument("--engine-version", choices=shared.VERSIONS, help="Pinned shared planner (shared-2)")
    parser.add_argument("--history", type=Path, help="Freeze historical opponents from a separate experiment")
    parser.add_argument("--population", type=positive, help="Competing policies (10)")
    parser.add_argument("--elites", type=positive, help="Winning parents carried into the next generation (2)")
    parser.add_argument("--games-per-pair", type=positive, help="Even number of games per matchup (2)")
    parser.add_argument("--opening-turns", type=int, help="Sampled opening turns, shared per pair (2)")
    parser.add_argument("--turn-ms", type=positive, help="Milliseconds per player turn (1000)")
    parser.add_argument("--max-turns", type=positive, help="Player turns before a cutoff (150)")
    parser.add_argument("--game-workers", type=positive, help="Maximum simultaneous match containers (5)")
    parser.add_argument("--codex-workers", type=positive, help="Maximum simultaneous author updates (10)")
    parser.add_argument("--model", help=f"Codex author model ({codex.DEFAULT_MODEL})")
    parser.add_argument("--codex-effort", choices=("low", "medium", "high", "xhigh", "max"),
                        help=f"Reasoning effort per author turn ({codex.DEFAULT_EFFORT})")
    parser.add_argument("--params", type=params, help="Fixed JSON parameters for all policies ({})")
    parser.add_argument("--seed", type=int, help="Schedule and opening seed (42)")


def _new_directory():
    parent = ROOT / ".data" / "evolution"
    index = 1
    while (parent / f"run-{index:03d}").exists():
        index += 1
    return parent / f"run-{index:03d}"


def _first_evaluation(root, config, state):
    """Migrate only at the first generation without incompatible committed work."""
    number = state["completed"] + 1
    directory = root / f"generation-{number:04d}"
    if (directory / "tournament-01").exists():
        return number + 1
    for bot in evaluation.rules(number, config)["explorers"]:
        path = directory / "bots" / bot
        if (path / "initial/policy.json").exists():
            return number + 1
        # Codex creates a zero-byte output file before the first event.
        if any(file.stat().st_size for file in path.glob("codex/initial/*/response.json")):
            return number + 1
        if any(codex._events(file)[3] for file in path.glob("codex/initial/*/events.jsonl")):
            return number + 1
    return number


def seed_source(path):
    """Freeze a local difficulty entry point as a single Docker policy."""
    source = path.read_text(encoding="utf-8")
    if path.parent == ROOT / "bots" and path.name in {"easy.py", "medium.py", "hard.py"}:
        # Only the policy file is mounted in the sandbox. Inline the reviewed
        # planner without importing or executing the supplied starting file.
        entry = "from public.ghq_gen3 import create_bot as _create_bot"
        if entry in source:
            planner = (ROOT / "public/ghq_gen3.py").read_text(encoding="utf-8")
            source = source.replace(entry, planner + "\n_create_bot = create_bot", 1)
    return source


def prepare(args):
    overrides = {key: getattr(args, key) for key in DEFAULTS if getattr(args, key) is not None}
    if args.resume:
        if args.output:
            raise ValueError("Use --output only for a new experiment")
        root = args.resume.expanduser().resolve()
        config, state = read(root / "config.json"), read(root / "state.json")
        if config["version"] != 1 or config["runtime"] != sandbox.runtime_id():
            raise ValueError("The match runtime changed. Restore it or start a new experiment.")
        if args.history or (args.shared_search and not config.get("engine")):
            raise ValueError("Cannot change the experiment type or historical source on resume")
        if args.engine_version and config.get("engine", {}).get("version") != args.engine_version:
            raise ValueError("A changed engine requires a separate experiment")
        if config.get("engine"):
            shared.verify_run(root, config)
        # Older runs inherited the global CLI profile. Resolve those defaults for all future calls.
        config["model"] = config.get("model") or codex.DEFAULT_MODEL
        config.setdefault("codex_effort", codex.DEFAULT_EFFORT)
        if "evaluation_from" not in config:
            config["evaluation_from"] = _first_evaluation(root, config, state)
        for key, value in overrides.items():
            if key not in ("game_workers", "codex_workers", "model", "codex_effort") and value != config[key]:
                raise ValueError(f"Cannot change --{key.replace('_', '-')} on resume")
        config.update(overrides)
        if args.generations:
            state["target"] = state["completed"] + args.generations
        if state["target"] <= state["completed"]:
            raise ValueError("Run is complete. Specify --generations to add more generations.")
        return root, config, state, None

    if not args.generations:
        raise ValueError("Specify --generations when starting an experiment")
    config = dict(DEFAULTS, **overrides)
    if not 1 <= config["elites"] < config["population"]:
        raise ValueError("Use at least one elite and fewer elites than the population")
    if config["opening_turns"] < 0 or config["games_per_pair"] % 2:
        raise ValueError("--opening-turns must be nonnegative and --games-per-pair must be even")
    root = (args.output or _new_directory()).expanduser().resolve()
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError(f"Output is not empty. Use --resume or a fresh directory instead of {root}")
    seed = args.start_policy.expanduser().resolve()
    if seed.suffix != ".py" or not seed.is_file():
        raise ValueError(f"Expected a Python policy at {seed}")
    source = seed_source(seed)
    fingerprint(source)
    if args.shared_search:
        if (config["population"], config["elites"]) != (10, 2):
            raise ValueError("Shared search uses ten slots with two shared parents")
        config["engine"] = shared.identity(args.engine_version or shared.VERSIONS[-1])
        config["profiles"] = {name: shared.sha(shared.profile_source(name)) for name in shared.PROFILES}
        if args.history:
            config["history"] = shared.history_settings(args.history.expanduser().resolve())
        if seed.parent == shared.PROFILE_DIR and seed.stem in shared.PROFILES:
            config["seed_profile"] = seed.stem
            source, _ = shared.bundle(shared.profile_source(seed.stem), config["engine"], config["params"])
    elif args.history or args.engine_version:
        raise ValueError("Use --shared-search for a pinned planner or historical opponents")
    config.update(version=1, runtime=sandbox.runtime_id(), start_policy=str(seed), image=sandbox.IMAGE,
                  evaluation_from=1)
    return root, config, dict(completed=0, target=args.generations, champion="seed", elites=[]), source


def workload(root, config, state):
    count = state["target"] - state["completed"]
    n = config["population"]
    games = n * (n - 1) // 2 * config["games_per_pair"]
    calls = count * (2 * n - config["elites"]) + config["elites"] - len(state["elites"])
    total = count * games * 2
    for number in range(state["completed"] + 1, state["target"] + 1):
        if number < config["evaluation_from"]:
            total += CHALLENGE_GAMES
        else:
            total += evaluation.TITLE_GAMES
            has_history = number > 1 or bool(config.get("history"))
            total += n * (evaluation.ARCHIVE_SIZE if has_history else 1) * evaluation.ARCHIVE_GAMES
            if has_history:
                total += 2 * evaluation.HOLDOUT_SIZE * evaluation.HOLDOUT_GAMES
    plan = dict(run=str(root), generations=count, first_generation=state["completed"] + 1,
                games_per_tournament=games, games=total, games_are_upper_bound=True,
                codex_calls=calls, config=config)
    if config.get("engine"):
        plan.update(shared_slots=7, independent_slots=3, max_calls_before_retries=count * 2 * n,
                    separate_engine_comparison_games=216, separate_clock_games_per_finalist=24,
                    expensive_clock_games_during_training=0)
    return plan


def _export(root, config, champion):
    info = load_policy(root, champion)
    source = (root / champion / "policy.py").read_text(encoding="utf-8")
    write(root / "champion.py", source)
    if info.get("shared"):
        save(root / "champion-manifest.json", info["shared"])
    elif (root / "champion-manifest.json").exists():
        save(root / "champion-manifest.json", {"standalone": True, "combined_sha256": info["sha256"]})
    save(root / "champion.json", dict(info, params=config["params"]))


def _evaluate(root, directory, number, state, bots, board, games, log):
    config = games.config
    incumbent = load_policy(root, state["champion"])
    if config.get("engine"):
        panels = read(directory / "opponents.json")
    else:
        panels = evaluation.panels(root, number, config["seed"], bots, incumbent)
    evaluation.freeze(directory / "opponents.json", panels)
    archive = panels["archive"]
    log("Historical opponents · " + "  ".join(p["path"] for p in archive.values()))
    results, records = tournament(root, directory / "archive", number, bots, evaluation.ARCHIVE_GAMES,
                                  games, log, opponents=archive)
    scores = evaluation.scores(records, results, archive, evaluation.ARCHIVE_GAMES)
    ranked = evaluation.rank(board, scores, (len(bots) - 1) * config["games_per_pair"])
    selected = evaluation.select(root, ranked, bots, incumbent, state["elites"], config["elites"],
                                 engine=config.get("engine"))
    challenger = selected["challenger"]
    save(directory / "leaderboard.json", ranked)
    evaluation.freeze(directory / "selection.json", selected)
    log(f'{len(selected["eligible"])}/{len(bots)} qualified · challenger {challenger or "none"}')
    for row in ranked:
        file = directory / "bots" / row["bot"] / "final-feedback.md"
        write(file, file.read_text(encoding="utf-8") + feedback.qualifier(row))

    holdout = panels["holdout"]
    tested, challenge = {}, []
    if challenger:
        finalists = {challenger: bots[challenger], "incumbent": incumbent}
        if holdout:
            results, records = tournament(root, directory / "holdout", number, finalists,
                                          evaluation.HOLDOUT_GAMES, games, log, opponents=holdout)
            tested = evaluation.scores(records, results, holdout, evaluation.HOLDOUT_GAMES)
            save(directory / "holdout" / "standings.json", tested)
            log(f'Held-out points · {challenger} {tested[challenger]["points"]:g}  '
                f'incumbent {tested["incumbent"]["points"]:g} of {tested[challenger]["games"]}')
        _, challenge = tournament(root, directory / "champion-challenge", number, finalists,
                                  evaluation.TITLE_GAMES, games, log)
    reasons = evaluation.promotion(challenger, challenge, tested)
    champion = incumbent["path"] if reasons else bots[challenger]["path"]
    if config.get("engine") and not reasons and not bots[challenger].get("shared"):
        winner = bots[challenger]
        save(directory / "engine-nomination.json",
             dict(path=winner["path"], sha256=winner["sha256"], assignment=winner.get("assignment"),
                  strategy=(root / winner["path"] / "strategy.md").read_text(encoding="utf-8")))
    log("Retained champion · " + ", ".join(reasons) if reasons else f"Promoted {challenger}")
    return dict(**selected, challenge=challenge, promoted=not reasons, champion=champion,
                leaderboard=ranked, opponents=panels, holdout=tested, retained_because=reasons)


def _legacy_evaluation(root, directory, number, state, bots, board, games, log):
    """Finish a version-one tournament with its original schedule if it was already started."""
    save(directory / "leaderboard.json", board)
    winners = [bots[row["bot"]]["path"] for row in board[:games.config["elites"]]]
    challenger = board[0]["bot"]
    opponents = {"incumbent": load_policy(root, state["champion"]), challenger: bots[challenger]}
    _, challenge = tournament(root, directory / "champion-challenge", number, opponents,
                              CHALLENGE_GAMES, games, log)
    score = next(row["points"] for row in challenge if row["bot"] == challenger)
    promoted = score > CHALLENGE_GAMES / 2
    return dict(elites=winners, challenge=challenge, promoted=promoted, leaderboard=board,
                champion=winners[0] if promoted else state["champion"])


def _generation(root, state, games, log):
    config = games.config
    number = state["completed"] + 1
    directory = root / f"generation-{number:04d}"
    guarded = number >= config["evaluation_from"]
    explorers, probes = {}, None
    if guarded:
        rules = evaluation.rules(number, config)
        evaluation.freeze(directory / "rules.json", rules)
        explorers = rules["explorers"]
        if config.get("engine"):
            shared.verify_run(root, config)
            old = {path: load_policy(root, path) for path in state["elites"]}
            panels = evaluation.panels(root, number, config["seed"], old, load_policy(root, state["champion"]),
                                       population=config["population"])
            evaluation.freeze(directory / "opponents.json", panels)
            openings.freeze_generation(root, directory, config, number, panels)
            log(f'Pinned {config["engine"]["version"]} · seven shared policies · three independent planners')
        for bot, strategy in explorers.items():
            log(f"{bot} · independent · {strategy}")
        probes = diversity.Probes(root, directory, number, state, games, log)
    initial = None
    boards = []
    for round_no, report in ((1, "feedback.md"), (2, "final-feedback.md")):
        bots = population(root, directory, number, state["elites"], games, log, initial,
                          explorers=explorers, probes=probes)
        stage = directory / f"tournament-{round_no:02d}"
        results, board = tournament(root, stage, number, bots, config["games_per_pair"], games, log)
        if boards:
            original = {row["bot"]: row["points"] for row in boards[0]}
            for row in board:
                row["change"] = row["points"] - original[row["bot"]]
        boards.append(board)
        save(stage / "standings.json", board)
        for bot in bots:
            write(directory / "bots" / bot / report, feedback.report(bot, board, results, stage))
        initial = bots

    before, after = boards
    evaluate = _evaluate if guarded else _legacy_evaluation
    outcome = evaluate(root, directory, number, state, bots, after, games, log)
    summary = dict(generation=number, incumbent=state["champion"], usage=codex.usage(directory), **outcome)
    if guarded:
        summary["rules"] = rules
    lines = [f"# Generation {number}", "",
             f'Champion {"changed" if summary["promoted"] else "retained"} · `{summary["champion"]}/policy.py`',
             "", "## First tournament", "", feedback.table(before), "", "## Revised policies", "",
             feedback.table(after), *feedback.evaluation(summary), "", "## Champion challenge", "",
             feedback.table(summary["challenge"]) if summary["challenge"] else "No challenger qualified.",
             *feedback.finalist_report(directory, summary),
             "", "## Codex usage", "", encode(summary["usage"])]
    write(directory / "summary.md", "\n".join(lines) + "\n")
    save(directory / "summary.json", summary)
    return summary


def train(root, config, state, source):
    stop = threading.Event()
    started = time.monotonic()

    def log(text):
        elapsed = timedelta(seconds=int(time.monotonic() - started))
        print(f"[{elapsed}] {text}", file=sys.stderr, flush=True)

    sandbox.preflight()
    codex.preflight()
    root.mkdir(parents=True, exist_ok=True)
    with run_lock(root), tempfile.TemporaryDirectory(prefix="ghq-runtime-") as runtime:
        if source is not None:
            if any(path.name != ".lock" for path in root.iterdir()):
                raise ValueError(f"Output is no longer empty at {root}")
            extra = {}
            if config.get("engine"):
                write(root / "engine.py", shared.engine_source(config["engine"]["version"]))
                if config.get("seed_profile"):
                    hooks = shared.profile_source(config["seed_profile"])
                    _, extra["shared"] = shared.materialize(root / "seed", hooks, config["engine"], config["params"])
                if config.get("history"):
                    shared.import_history(root, config["history"])
                    for name in ("prior.json", "tactical.json"):
                        config["history"][name] = digest(root / name)
            snapshot(root, root / "seed", source, "Original starting policy.", None, **extra)
        elif read(root / "state.json")["completed"] != state["completed"]:
            raise ValueError("Experiment advanced while waiting for the lock. Retry --resume.")
        save(root / "config.json", config)
        state["status"] = "running"
        save(root / "state.json", state)
        try:
            log(f'Codex · {config["model"]} · {config["codex_effort"]} effort · '
                f'{config["codex_workers"]} author workers')
            log(f"Experiment {root} · testing the starting policy in Docker")
            games = sandbox.DockerGames(runtime, config, stop)
            games.smoke(root / "seed" / "policy.py")
            _export(root, config, state["champion"])
            history = [read(root / f"generation-{n:04d}" / "summary.json")
                       for n in range(1, state["completed"] + 1)]
            while state["completed"] < state["target"]:
                log(f'Generation {state["completed"] + 1}/{state["target"]} · champion {state["champion"]}')
                summary = _generation(root, state, games, log)
                _export(root, config, summary["champion"])
                history.append(summary)
                save_rows(root / "history.jsonl", history)
                state.update(completed=summary["generation"], champion=summary["champion"],
                             elites=summary["elites"])
                if state["completed"] == state["target"]:
                    state["status"] = "complete"
                save(root / "state.json", state)
                print(encode(summary), flush=True)
                log(f'Generation {state["completed"]} complete · champion {state["champion"]}')
            log(f'Play the champion at {root / "champion.py"} with {encode(config["params"])}')
        except BaseException:
            stop.set()
            state["status"] = "paused"
            save(root / "state.json", state)
            log(f'Paused. Continue with play-ghq evolve --resume "{root}"')
            raise


def main(args):
    try:
        root, config, state, source = prepare(args)
        plan = workload(root, config, state)
        if args.dry_run:
            print(encode(plan))
            return 0
        print(f'Planned up to {plan["games"]} games and about {plan["codex_calls"]} Codex calls '
              '(before retries, probes and checkpoint reuse)', file=sys.stderr, flush=True)
        train(root, config, state, source)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, SyntaxError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        print(f"play-ghq evolve failed. {exc}", file=sys.stderr)
        return 1
    return 0
