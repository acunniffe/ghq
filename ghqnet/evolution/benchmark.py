"""Compare archived champions on one matched panel outside training and Elo."""
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from . import evaluation, sandbox, status
from .storage import encode, load_policy, read, run_lock, save, write
from .tournament import tournament


GAMES = 8


def add_parser(commands):
    parser = commands.add_parser("benchmark", help="Compare champions on the same earlier opponents in Docker",
                                 description=__doc__)
    parser.add_argument("run_dir", nargs="?", type=Path, help="Experiment directory (default latest run)")
    parser.add_argument("--panel", choices=("early", "independent"), default="early",
                        help="First four generations (default) or four distinct from-scratch authors")
    parser.add_argument("--include-challengers", action="store_true",
                        help="Also compare unpromoted finalists with the champions on the same panel")
    parser.add_argument("--dry-run", action="store_true", help="Preview the opponents and workload without playing")
    parser.set_defaults(handler=main)


def _entry(policy):
    return {"path": policy["path"], "sha256": policy["sha256"]}


def plan(root, completed, config, panel="early", *, include_challengers=False):
    """Select by first-tournament rank only. Never choose with benchmark outcomes."""
    if not completed:
        raise ValueError("Complete a generation before comparing champions.")
    seed = load_policy(root, "seed")
    candidates = {"seed": _entry(seed)}
    seen = {seed["fingerprint"]}
    excluded = set(seen)
    for number in range(1, completed + 1):
        folder = root / f"generation-{number:04d}"
        summary = read(folder / "summary.json")
        title = load_policy(root, summary["champion"])
        if title["fingerprint"] not in seen:
            candidates[f"g{number:02d}"] = _entry(title)
            seen.add(title["fingerprint"])
        if include_challengers and summary.get("challenger"):
            path = f'{folder.name}/bots/{summary["challenger"]}/revised'
            finalist = load_policy(root, path)
            if finalist["fingerprint"] not in seen:
                candidates[f"c{number:02d}"] = _entry(finalist)
                seen.add(finalist["fingerprint"])
        for file in folder.glob("bots/*/revised/policy.json"):
            excluded.add(read(file)["fingerprint"])

    # Initial versions do not enter the archive or holdout. Exclude copies,
    # including versions later reused after an unsuccessful revision.
    def select(independent):
        opponents = {}
        last = completed if independent else min(completed, 4)
        for number in range(1, last + 1):
            folder = f"generation-{number:04d}"
            for row in read(root / folder / "tournament-01/standings.json"):
                policy = load_policy(root, f'{folder}/bots/{row["bot"]}/initial')
                if row["forfeits"] or policy["fingerprint"] in excluded:
                    continue
                if independent and not policy.get("assignment"):
                    continue
                opponents[f"prior-{number:02d}"] = _entry(policy)
                excluded.add(policy["fingerprint"])
                break
            if len(opponents) == 4:
                break
        return opponents

    # Select the early panel first so both panels exclude its policies from reuse.
    opponents = select(False)
    if panel == "independent":
        opponents = select(True)
    if not opponents:
        raise ValueError(f"No distinct first-tournament opponents available for the {panel} panel.")
    extra = {}
    if include_challengers:
        # A full roster can be dealt before the run finishes. Use the target
        # generation in the seed so that later candidates get identical pairs.
        target = read(root / "state.json")["target"] if len(opponents) == 4 else completed
        extra.update(include_challengers=True, schedule_generation=target, game_workers=config["game_workers"])
    return dict(through=completed, panel=panel, candidates=candidates, opponents=opponents, games_per_opponent=GAMES,
                games=GAMES * len(opponents) * len(candidates),
                settings={k: config[k] for k in ("seed", "params", "opening_turns", "max_turns", "turn_ms",
                                                "runtime")}, **extra)


def report(spec, scores):
    opponents = spec["opponents"]
    title = "Finalist" if spec.get("include_challengers") else "Champion"
    lines = [f'# {title} comparison through generation {spec["through"]} · {spec["panel"]} panel', "",
             f'{spec["games"]} games · {GAMES // 2} opening pairs per opponent · both colors', "",
             "Each candidate faces the same initial policies on the same openings. "
             "Wins score one, draws half and unfinished games zero. This comparison is excluded from Elo "
             "and policy selection.", ""]
    if spec.get("include_challengers"):
        lines += ["The seed began the run. A g row is a new champion and a c row is an unpromoted challenger. "
                  "The number identifies its generation. Repeated policies appear only once.", ""]
    lines += ["| Policy | " + " | ".join(opponents) + " | Points | W–D–L | Unfinished | Forfeits |",
              "|---|" + "---:|" * (len(opponents) + 4)]
    for key in spec["candidates"]:
        row = scores[key]
        cells = " | ".join(f'{row["versus"][name]:g}/{GAMES}' for name in opponents)
        lines.append(f'| {key} | {cells} | {row["points"]:g}/{row["games"]} | '
                     f'{row["wins"]}–{row["draws"]}–{row["losses"]} | '
                     f'{row["unfinished"]} | {row["forfeits"]} |')
    lines += ["", "## Frozen policies", ""]
    lines.extend(f'- {key} · `{p["path"]}/policy.py`' for key, p in {**spec["candidates"], **opponents}.items())
    return "\n".join(lines) + "\n"


def main(args):
    try:
        root = status.run_directory(args.run_dir)
        config = read(root / "config.json")
        number = read(root / "state.json")["completed"]
        spec = plan(root, number, config, args.panel, include_challengers=args.include_challengers)
        if args.dry_run:
            print(encode(spec))
            return 0
        referee = {}
        if sandbox.runtime_id() != config["runtime"]:
            # An earlier experiment can still be compared using its exact saved referee.
            archived = root / "benchmarks" / "referee"
            if not archived.is_dir() or sandbox.runtime_id(archived) != config["runtime"]:
                raise ValueError("Restore the run's match runtime before benchmarking.")
            referee["base"] = archived
        sandbox.preflight()
        prefix = "independent-" if args.panel == "independent" else ""
        schedule = spec.get("schedule_generation", number)
        parent = root / "benchmarks"
        if args.include_challengers:
            parent = parent / "finalists"
        folder = parent / f"{prefix}through-{schedule:04d}"
        folder.mkdir(parents=True, exist_ok=True)
        with run_lock(folder), tempfile.TemporaryDirectory(prefix="ghq-benchmark-") as runtime:
            if args.include_challengers:
                fixed = {k: v for k, v in spec.items() if k not in ("through", "games", "candidates")}
                evaluation.freeze(folder / "panel.json", fixed)
                for name, policy in spec["candidates"].items():
                    evaluation.freeze(folder / "candidates" / f"{name}.json", policy)
                if {p.stem for p in (folder / "candidates").glob("*.json")} != set(spec["candidates"]):
                    raise ValueError("An already registered finalist is missing from the comparison")
            plan_name = "plan.json" if schedule == number else f"plan-{number:04d}.json"
            evaluation.freeze(folder / plan_name, spec)
            games = sandbox.DockerGames(runtime, config, threading.Event(), **referee)
            results, board = tournament(root, folder, schedule, spec["candidates"], GAMES, games,
                                        lambda text: print(text, file=sys.stderr, flush=True),
                                        opponents=spec["opponents"])
            positions = {}
            for game in results:
                pair = (game["seats"]["B"], (game["game"] - 1) // 2)
                if positions.setdefault(pair, game["starting_fen"]) != game["starting_fen"]:
                    raise ValueError(f"Unmatched benchmark opening for {pair}")
            scores = evaluation.scores(board, results, spec["opponents"], GAMES)
            save(folder / "scores.json", scores)
            text = report(spec, scores)
            write(folder / "report.md", text)
            print(text)
            print(folder / "report.md")
    except KeyboardInterrupt:
        return 130
    except (ValueError, KeyError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Could not benchmark champions. {exc}", file=sys.stderr)
        return 1
    return 0
