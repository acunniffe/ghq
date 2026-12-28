"""Read-only progress for an evolution run, including partially written Codex streams."""
from datetime import timedelta
import json
from pathlib import Path
import sys
import textwrap
import time

from . import elo, evaluation
from .storage import ROOT, read


def _age(path, now):
    return str(timedelta(seconds=max(0, int(now - path.stat().st_mtime))))


def author_lines(directory, phase, now):
    for bot in sorted((directory / "bots").glob("bot-*")):
        if (bot / phase / "policy.json").exists():
            continue
        attempt = max((bot / "codex" / phase).glob("attempt-*"), default=None)
        if not attempt or not (attempt / "request.json").exists():
            continue
        started = attempt / "request.json"
        events = attempt / "events.jsonl"
        progress = f"{bot.name} · {phase} · {attempt.name} · {_age(started, now)}"
        if (attempt / "rejected.txt").exists():
            yield f"{progress} · rejected"
        elif (attempt / "call.json").exists():
            step = "call failed" if read(attempt / "call.json")["error"] else "validating policy"
            yield f"{progress} · {step}"
        elif events.exists():
            commands, message = 0, ""
            with events.open(encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue  # The last event may still be streaming.
                    if not isinstance(event, dict) or event.get("type") != "item.completed":
                        continue
                    item = event.get("item")
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "command_execution":
                        commands += 1
                    elif item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                        # Show public progress only, never raw tool output or the policy payload.
                        text = " ".join(item.get("text", "").split())
                        if text and not text.startswith(("{", "```")):
                            clean = "".join(c for c in text if c.isprintable())
                            message = " · " + textwrap.shorten(clean, width=150, placeholder="…")
            yield f"{progress} · {commands} commands · last event {_age(events, now)} ago{message}"
        else:
            yield f"{progress} · starting"


def snapshot(root, challenge_games):
    config, state = read(root / "config.json"), read(root / "state.json")
    n = config["population"]
    total = n * (n - 1) // 2 * config["games_per_pair"]
    generation = min(state["completed"] + 1, state["target"])
    directory = root / f"generation-{generation:04d}"
    stages = [("Initial policies", "bots/*/initial/policy.json", n),
              ("First tournament", "tournament-01/replays/*.jsonl", total),
              ("Revised policies", "bots/*/revised/policy.json", n),
              ("Second tournament", "tournament-02/replays/*.jsonl", total)]
    rules = read(directory / "rules.json") if (directory / "rules.json").exists() else None
    selection = None
    if rules:
        archive = 1 if generation == 1 else evaluation.ARCHIVE_SIZE
        holdout = 0 if generation == 1 else evaluation.HOLDOUT_SIZE
        challenge_games = rules["title_games"]
        if (directory / "opponents.json").exists():
            panels = read(directory / "opponents.json")
            archive, holdout = len(panels["archive"]), len(panels["holdout"])
        if (directory / "selection.json").exists():
            selection = read(directory / "selection.json")
            if not selection["challenger"]:
                holdout = challenge_games = 0
        stages += [("Earlier opponents", "archive/replays/*.jsonl", archive * n * rules["archive_games"]),
                   ("Held-out comparison", "holdout/replays/*.jsonl", holdout * 2 * rules["holdout_games"])]
    stages.append(("Champion challenge", "champion-challenge/replays/*.jsonl", challenge_games))
    lines = [f'{root.name} · {state["status"]} · generation {generation}/{state["target"]} · '
             f'champion {state["champion"]}', ""]
    for label, pattern, target in stages:
        if not target:
            lines.append(f'{label:20} skipped')
            continue
        count = sum(1 for _ in directory.glob(pattern))
        filled = 20 * count // target
        lines.append(f'{label:20} [{"#" * filled}{"-" * (20 - filled)}] {count}/{target}')
    if rules:
        if config.get("engine"):
            lines.append(f'Planner · {config["engine"]["version"]} · seven shared slots · three independent')
        lines += ["", f'Authors · {config.get("model") or "CLI default"} · '
                  f'{config.get("codex_effort", "default")} effort · '
                  f'independent slots {", ".join(rules["explorers"])}']
        if selection:
            lines.append(f'{len(selection["eligible"])}/{n} qualified · '
                         f'challenger {selection["challenger"] or "none"}')
        if (directory / "holdout/standings.json").is_file():
            records = read(directory / "holdout/standings.json")
            lines.append("Held-out scores · " + "  ".join(
                f'{bot} {r["points"]:g}/{r["games"]}' for bot, r in records.items()))
    if (directory / "tournament-01").exists() or state["completed"]:
        try:
            lines.extend(["", elo.brief(elo.snapshot(root))])
        except (OSError, ValueError, KeyError) as exc:
            lines.append(f"Elo unavailable · {exc}")
    running = state["status"] == "running"
    now = time.time() if running else (root / "state.json").stat().st_mtime
    for phase in ("initial", "revised"):
        details = list(author_lines(directory, phase, now))
        if details:
            lines.extend(["", "Authors" if running else "Last author activity at pause", *details])
    return "\n".join(lines), running


def run_directory(root):
    if root is not None:
        return root.expanduser().resolve()
    states = (ROOT / ".data/evolution").glob("*/state.json")
    latest = max(states, key=lambda p: p.stat().st_mtime, default=None)
    if latest is None:
        raise ValueError("No evolution runs found. Supply a run directory.")
    return latest.parent


def show(args):
    try:
        root = run_directory(args.run_dir)
        while True:
            text, running = snapshot(root, args.challenge_games)
            if args.watch and sys.stdout.isatty():
                print("\033[2J\033[H", end="")
            print(text, flush=True)
            if not (args.watch and running):
                return 0
            time.sleep(5)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Could not read run status. {exc}", file=sys.stderr)
        return 1
