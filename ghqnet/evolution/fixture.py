"""Test one shared planner change at a time on matched GHQ openings."""
from collections import Counter, defaultdict
from itertools import islice
import json
from pathlib import Path
import random
from statistics import mean
import subprocess
import sys
import tempfile
import threading

from . import evaluation, openings, sandbox, shared
from .processes import parallel
from .storage import digest, encode, load_policy, read, run_lock, save, save_rows, write


def add_parser(commands, positive):
    parser = commands.add_parser("fixture", description=__doc__, help="Test shared planners and finalist clocks in Docker")
    parser.add_argument("--history", type=Path, required=True, help="Prior run containing withheld tactical games")
    parser.add_argument("--through", type=positive, help="Last historical generation to consider")
    parser.add_argument("--output", type=Path, required=True, help="Isolated result and replay directory")
    parser.add_argument("--mode", choices=("engine", "baseline", "clocks"), default="engine")
    parser.add_argument("--finalist", type=Path, help="Frozen policy directory for asymmetric clock tests")
    parser.add_argument("--pairs", type=positive, help="Opening pairs per profile, divisible by four (20, clocks 4)")
    parser.add_argument("--seed", type=int, default=9247)
    parser.add_argument("--game-workers", type=positive, default=5)
    parser.add_argument("--dry-run", action="store_true")
    parser.set_defaults(handler=main)


def references(history, through):
    champion = read(history / f"generation-{through:04d}/summary.json")["champion"]
    prior = load_policy(history, champion)
    for n in range(through, 0, -1):
        folder = f"generation-{n:04d}"
        for row in read(history / folder / "tournament-01/standings.json"):
            ref = load_policy(history, f'{folder}/bots/{row["bot"]}/initial')
            if ref.get("assignment") and not row["forfeits"] and ref["fingerprint"] != prior["fingerprint"]:
                return {"historical": prior, "independent": ref}
    raise ValueError("Supply a previous run with at least one independent policy")


def plan(args):
    history = args.history.expanduser().resolve()
    completed = read(history / "state.json")["completed"]
    through = args.through or completed
    if not 1 <= through <= completed:
        raise ValueError("Choose a completed historical generation")
    clocks = args.mode == "clocks"
    if bool(args.finalist) != clocks:
        raise ValueError("Supply --finalist only for --mode clocks")
    pairs = args.pairs or (4 if clocks else 20)
    if pairs % 4:
        raise ValueError("--pairs must be divisible by four")
    if clocks:
        folder = args.finalist.expanduser().resolve()
        manifest = read(folder / "manifest.json")
        shared.verify(folder, manifest)
        profiles = {"finalist": (folder / "hooks.py").read_text(encoding="utf-8")}
        params = manifest["params"]
        versions = [manifest["engine"]]
        if manifest["engine_sha256"] != shared.identity(versions[0])["sha256"]:
            raise ValueError("Finalist engine differs from the current version")
    else:
        params = {}
        profiles = {name: shared.profile_source(name) for name in shared.PROFILES}
        versions = shared.VERSIONS if args.mode == "engine" else shared.VERSIONS[:1]
    engines = {version: shared.identity(version) for version in versions}
    sources, bots = {}, {}
    for version, engine in engines.items():
        for name, hooks in profiles.items():
            source, frozen = shared.bundle(hooks, engine, params)
            key = f"{name}-{version}"
            sources[key] = (source, hooks)
            bots[key] = frozen
            if clocks and manifest != frozen:
                raise ValueError("Rebuilt finalist differs from the submitted snapshot")
    refs = references(history, through) if args.mode == "engine" else {}
    for key, info in refs.items():
        source = (history / info["path"] / "policy.py").read_text(encoding="utf-8")
        sources[key] = (source, None)
        bots[key] = dict(origin=info["path"], combined_sha256=info["sha256"])

    tactics = openings.tactical_states(history, through)
    if clocks:
        # Keep the finalist pilot separate from the engine trial's first
        # seven tactical examples and the training pool starting at 17.
        tactics = islice(tactics, 12, None)
    used = set()
    key = f"fixture-{args.mode}-{args.seed}"
    primary = openings.make_pairs(key, pairs, tactics, used)
    confirmations = {ref: openings.make_pairs(f"{key}-{ref}", 4, tactics, used) for ref in refs}
    jobs = []

    def add(name, tag, first, second, pos, idx, color, ms=1000):
        jobs.append(dict(name=f"{name}-{tag}-{idx:03d}-{color}", profile=name, test=tag,
                         first=first, second=second, position=pos, game=idx * 2 + color, ms=ms))

    for index, pos in enumerate(primary):
        for name in profiles:
            for color in (1, 2):
                if clocks:
                    bot = f"{name}-{versions[0]}"
                    for ms in (250, 5000, 10000):
                        add(name, f"clock-{ms}", bot, bot, pos, index, color, ms)
                else:
                    add(name, "direct", f"{name}-{versions[-1]}", f"{name}-{versions[0]}", pos, index, color)
    for ref, positions in confirmations.items():
        for index, pos in enumerate(positions):
            for name in profiles:
                for color in (1, 2):
                    for version in versions:
                        add(name, f"{ref}-{version}", f"{name}-{version}", ref, pos, index, color)
    config = dict(params=params, turn_ms=1000, max_turns=150, game_workers=args.game_workers,
                  runtime=sandbox.runtime_id(), image=sandbox.IMAGE)
    spec = dict(mode=args.mode, seed=args.seed, through=through, history=str(history), profiles=list(profiles),
                pairs=pairs, config=config, bots=bots, jobs=jobs, games=len(jobs), codex_calls=0,
                rules=dict(overall=0.55, each_profile=0.50, max_forfeits=0, bootstrap_replicates=5000))
    return spec, sources


def install(root, spec, sources):
    evaluation.freeze(root / "fixture.json", spec)
    for key, (source, hooks) in sources.items():
        folder = root / "sources" / key
        manifest = spec["bots"][key]
        for filename, text in (("hooks.py", hooks), ("policy.py", source)):
            if text is None:
                continue
            file = folder / filename
            if file.is_file():
                if file.read_text(encoding="utf-8") != text:
                    raise ValueError(f"Snapshot changed at {file}")
            else:
                write(file, text)
        if hooks:
            evaluation.freeze(folder / "manifest.json", manifest)
            shared.verify(folder, manifest)


def play(root, spec, games):
    """Independent checkpoints. No updates to training results or Elo."""
    config = spec["config"]
    completed = {}
    pending = []

    def verify(row, job):
        opening = job["position"]
        openings.verify(row, opening)
        players = {p["bot"]: p for p in row["players"].values()}
        if (row["fixture"] != job["name"] or row["game"] != job["game"]
                or row["seats"] != {"A": job["first"], "B": job["second"]}
                or row["players"]["RED"]["bot"] != ("A" if job["game"] % 2 else "B")
                or row["max_turns"] != config["max_turns"]
                or row["turn_ms_by_bot"] != {"A": job["ms"], "B": 1000}):
            raise ValueError(f'Fixture changed at {job["name"]}')
        for seat, label in [("A", "first"), ("B", "second")]:
            player = players[seat]
            if (player["sha256"] != spec["bots"][job[label]]["combined_sha256"]
                    or player["params"] != config["params"]):
                raise ValueError(f'Player mismatch at {job["name"]}')

    def path(job):
        return root / "replays" / (job["name"] + ".jsonl")

    def run(job):
        pos = job["position"]
        paths = [root / "sources" / job[side] / "policy.py" for side in ("first", "second")]
        options = dict(params=config["params"], max_turns=config["max_turns"], turn_ms=1000,
                       turn_ms_a=job["ms"], game=job["game"], seed=pos["pair_seed"] + (job["game"] - 1) % 2,
                       opening_family=pos["family"], **openings.arguments(pos))
        result = games.play(*paths, options, replay=path(job), seats={"A": job["first"], "B": job["second"]})
        verify(result, job)
        return result

    for job in spec["jobs"]:
        if not path(job).is_file():
            pending.append(job)
        else:
            with path(job).open(encoding="utf-8") as stream:
                row = json.loads(next(stream))["metadata"]["game"]
            verify(row, job)
            completed[job["name"]] = row
    print(f'{len(completed)}/{spec["games"]} fixture games saved', file=sys.stderr, flush=True)
    for row in parallel(pending, run, config["game_workers"], games.stop):
        completed[row["fixture"]] = row
        print(f'{len(completed)}/{spec["games"]} · {row["fixture"]} · {row["reason"]}', file=sys.stderr, flush=True)
    rows = [completed[job["name"]] for job in spec["jobs"]]
    save_rows(root / "results.jsonl", rows)
    return rows


def interval(groups, seed, samples):
    """Resample entire opening pairs within families. Keep all styles together per pair."""
    rng = random.Random(seed)
    values = []
    for _ in range(samples):
        parts = [rng.choices(group, k=len(group)) for group in groups]
        values.append(mean(v for part in parts for v in part))
    values.sort()
    return [round(values[int((samples - 1) * q)], 4) for q in (0.025, 0.975)]


def score(spec, results):
    if len(results) != spec["games"]:
        raise ValueError("Incomplete fixture results")
    stats = defaultdict(Counter)
    work = defaultdict(list)
    paired = defaultdict(lambda: defaultdict(list))
    for job, row in zip(spec["jobs"], results):
        if row["fixture"] != job["name"]:
            raise ValueError("Unmatched fixture result")
        family = job["position"]["family"]
        side = "RED" if row["players"]["RED"]["bot"] == "A" else "BLUE"
        points = 1 if row["winner_bot"] == "A" else 0.5 if row["status"] == "draw" else 0
        test = job["test"]
        keys = [test, f'{test}/{job["profile"]}', f"{test}/{side}", f"{test}/{family}"]
        if job["second"] in ("historical", "independent"):
            keys.append("confirmation/" + test.split("-", 1)[1])
        for key in keys:
            s = stats[key]
            s["games"] += 1
            s["points"] += points
            s["unfinished"] += int(row["status"] == "unfinished")
            s["draws"] += int(row["status"] == "draw")
            s["forfeits"] += int(row["status"] == "forfeit" and row["winner_bot"] == "B")
            s["opponent_forfeits"] += int(row["status"] == "forfeit" and row["winner_bot"] == "A")
        if test == "direct":
            paired[family][job["position"]["pair_seed"]].append(points)
        for turn in row["trajectory"]:
            for metrics in turn.get("search", []):
                ms = row["turn_ms_by_bot"][turn["bot"]]
                bot = row["seats"][turn["bot"]]
                if bot not in ("historical", "independent"):
                    work[f'{metrics["engine"]} {ms} ms'].append(metrics)
    telemetry = {}
    for name, rows in work.items():
        avg = {k: round(mean(m[k] for m in rows), 2) for k in
               ("elapsed_ms", "completed_depth", "nodes", "candidate_turns", "cache_hits")}
        telemetry[name] = dict(avg, turns=len(rows), fallbacks=sum(m["fallback"] for m in rows),
                               max_elapsed_ms=max(m["elapsed_ms"] for m in rows),
                               reasons=dict(Counter(m["termination"] for m in rows)))
    boards = defaultdict(dict)
    for job in spec["jobs"]:
        pos = job["position"]
        boards[pos["family"]][pos["pair_seed"]] = pos["starting_fen"]
    summary = dict(scores=dict(stats), telemetry=telemetry,
                   openings={family: dict(pairs=len(entries), boards=len(set(entries.values())))
                             for family, entries in boards.items()})
    if not paired:
        return summary
    groups = [[mean(scores) for scores in pairs.values()] for pairs in paired.values()]
    rules = spec["rules"]
    confidence = interval(groups, spec["seed"], rules["bootstrap_replicates"]) if spec["pairs"] >= 8 else None
    summary["interval"] = confidence
    if spec["mode"] != "engine":
        return summary
    issues = []
    if spec["pairs"] < 20:
        issues.append("Fewer than 20 opening pairs per policy")
    direct = stats["direct"]
    if direct["points"] < direct["games"] * rules["overall"]:
        issues.append("Below 55% overall")
    for profile in spec["profiles"]:
        row = stats[f"direct/{profile}"]
        if row["points"] < row["games"] * rules["each_profile"]:
            issues.append(f"Below 50% for {profile}")
    if not confidence or confidence[0] <= .5:
        issues.append("Opening-pair interval does not establish improvement")
    candidate_faults = direct["forfeits"]
    for ref in ("historical", "independent"):
        first, second = (stats[f"{ref}-{v}"] for v in shared.VERSIONS)
        candidate_faults += second["forfeits"]
        if second["points"] < first["points"]:
            issues.append(f"Regression against {ref} opponent")
    if candidate_faults > rules["max_forfeits"]:
        issues.append("Candidate forfeited")
    summary.update(passed=not issues, reasons=issues)
    return summary


def report(spec, summary):
    lines = [f'# Shared search · {spec["mode"]}', "", f'{spec["games"]} games · {spec["pairs"]} paired openings per policy',
             "", "Each row scores seat A, with one point per win, half a point per draw and zero for a cutoff. "
             "Each pair swaps colors. Standard starts reuse the starting board with different seeds.", ""]
    if spec["mode"] == "engine":
        lines += ["The direct matches put shared-2 in seat A against shared-1 with identical scoring hooks. "
                  "The two confirmation panels use identical opponents and openings for both versions.", "",
                  "**Passed the comparison.**" if summary["passed"] else "**Retain the incumbent.** " + ". ".join(summary["reasons"]) + ".", ""]
        lines += ["| Test | One-turn planner | Deeper planner |", "|---|---:|---:|"]
        direct = summary["scores"]["direct"]
        # Each draw is split and a cutoff gives both sides zero.
        other = direct["games"] - direct["points"] - direct["unfinished"]
        lines.append(f'| Direct | {other:g}/{direct["games"]} | {direct["points"]:g}/{direct["games"]} |')
        for key, name in (("historical-", "Champion"), ("independent-", "Independent"),
                          ("confirmation/", "Both confirmation opponents")):
            rows = [summary["scores"][key + v] for v in shared.VERSIONS]
            lines.append(f'| {name} | ' + " | ".join(f'{r["points"]:g}/{r["games"]}' for r in rows) + " |")
        lines.append("")
    elif spec["mode"] == "clocks":
        lines += ["Both seats use the same finalist. Seat B always gets 1,000 ms. "
                  "Seat A gets the listed budget in milliseconds.", ""]
    else:
        lines += ["Both seats use the identical one-turn engine and hooks for each style.", ""]
    if summary.get("interval"):
        low, high = summary["interval"]
        lines += [f"95% paired bootstrap interval for the direct score · {low:.1%} to {high:.1%}. "
                  "Each resampled opening includes all profiles and both colors, grouped by opening family.", ""]
    lines += ["## Positions across the fixture", "",
              "One pair uses both colors. Counts below combine all tests and count a shared position once "
              "even when several policies or clocks use it.", "",
              "| Family | Opening pairs | Unique boards |", "|---|---:|---:|"]
    for family, row in summary["openings"].items():
        lines.append(f'| {family} | {row["pairs"]} | {row["boards"]} |')
    lines += ["", "## Results by policy, color and opening", "",
              "| Test | Points | Score | Draws | Cutoffs | A forfeits | B forfeits |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for key, row in sorted(summary["scores"].items()):
        lines.append(f'| {key} | {row["points"]:g}/{row["games"]} | {row["points"]/row["games"]:.1%} | '
                     f'{row["draws"]} | {row["unfinished"]} | {row["forfeits"]} | {row["opponent_forfeits"]} |')
    lines += ["", "## Search per turn", "", "Depth counts changes of side. All values come from selective search.",
              "", "| Engine and clock | Turns | Mean ms | Peak ms | Depth | Nodes | Completed plans | Cache hits | Fallbacks |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for name, t in sorted(summary["telemetry"].items()):
        lines.append(f'| {name} | {t["turns"]} | {t["elapsed_ms"]} | {t["max_elapsed_ms"]} | {t["completed_depth"]} | '
                     f'{t["nodes"]} | {t["candidate_turns"]} | {t["cache_hits"]} | {t["fallbacks"]} |')
    return "\n".join(lines) + "\n"


def main(args):
    try:
        root = args.output.expanduser().resolve()
        spec, sources = plan(args)
        if args.dry_run:
            print(encode({k: v for k, v in spec.items() if k != "jobs"}))
            return 0
        sandbox.preflight()
        root.mkdir(parents=True, exist_ok=True)
        with run_lock(root), tempfile.TemporaryDirectory(prefix="ghq-shared-") as temp:
            install(root, spec, sources)
            games = sandbox.DockerGames(temp, spec["config"], threading.Event())
            results = play(root, spec, games)
            summary = score(spec, results)
            save(root / "scores.json", summary)
            write(root / "report.md", report(spec, summary))
            print(root / "report.md")
    except KeyboardInterrupt:
        return 130
    except (ValueError, KeyError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Shared fixture failed. {exc}", file=sys.stderr)
        return 1
    return 0
