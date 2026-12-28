"""Replay only committed games, in scheduled order, without changing tournament selection."""
import json
import math
from pathlib import Path

from . import evaluation
from .selection import parents
from .storage import read
from .tournament import CHALLENGE_GAMES, panel_schedule, schedule

BASE = 1000
K = 32


def update(rating, opponent, score):
    """Match src/game/elo.ts including Math.round at the end of each game."""
    expected = 1 / (1 + 10 ** ((opponent - rating) / 400))
    return math.floor(rating + K * (score - expected) + 0.5)


def _games(stage, fixtures):
    """Completed stages have an ordered export. Live stages have atomic replay files."""
    export = stage / "results.jsonl"
    if export.is_file():
        with export.open(encoding="utf-8") as stream:
            results = [json.loads(line) for line in stream if line.strip()]
        indexed = {game["fixture"]: game for game in results}
        if len(indexed) != len(results) or indexed.keys() != {f.name for f in fixtures}:
            raise ValueError(f"Duplicate or missing fixtures in {export}")
        for fixture in fixtures:
            yield fixture, indexed[fixture.name]
    else:
        for fixture in fixtures:
            path = stage / "replays" / (fixture.name + ".jsonl")
            if path.is_file():
                with path.open(encoding="utf-8") as stream:
                    yield fixture, json.loads(stream.readline())["metadata"]["game"]


def _score(game, fixture, rows):
    if (game["seats"] != fixture.seats or game["fixture"] != fixture.name
            or game["seed"] != fixture.seed or game["game"] != fixture.game):
        raise ValueError(f"Unexpected game for {fixture.name}")
    players = {player["bot"]: player["sha256"] for player in game["players"].values()}
    if players != {seat: rows[bot]["sha256"] for seat, bot in fixture.seats.items()}:
        raise ValueError(f"Policy mismatch for {fixture.name}")
    status, winner = game["status"], game["winner_bot"]
    if players["A"] == players["B"] or (status == "unfinished" and winner is None):
        return None
    if status == "draw" and winner is None:
        return 0.5
    if status in ("win", "forfeit") and winner in ("A", "B"):
        return int(winner == "A")
    raise ValueError(f"Invalid outcome for {fixture.name}")


def _stage(path, number, policies, ratings, anchor, count, pairs, seed, opponents=None):
    """Capture independent snapshots so later updates never rewrite historical ratings."""
    total = count * (count - 1) // 2 * pairs
    rows = {}
    participants = policies
    if opponents is not None:
        total = count * len(opponents) * pairs
        participants = {**policies, **opponents}
    for bot, policy in participants.items():
        sha = policy["sha256"]
        rows[bot] = dict(path=policy["path"], parent=policy["parent"], sha256=sha,
                         parent_elo=policy.get("parent_elo"),
                         start=ratings[sha], elo=ratings[sha], wins=0, draws=0, losses=0,
                         skipped=0, history=[])
    result = dict(played=0, rated=0, total=total, bots=rows)
    if not total or len(policies) < count:
        return result
    if opponents is None:
        fixtures = list(schedule(rows, pairs, seed, number, path.name))
    else:
        fixtures = list(panel_schedule(policies, opponents, pairs, seed, number, path.name))
    for fixture, game in _games(path, fixtures):
        score = _score(game, fixture, rows)
        a, b = rows[fixture.a], rows[fixture.b]
        result["played"] += 1
        if score is not None:
            result["rated"] += 1
            a_new = update(a["elo"], b["elo"], score)
            b_new = update(b["elo"], a["elo"], 1 - score)
            for row, value in ((a, a_new), (b, b_new)):
                if row["sha256"] != anchor:
                    ratings[row["sha256"]] = row["elo"] = value
        for seat, bot in fixture.seats.items():
            row = rows[bot]
            outcome = ("skipped" if score is None else "draws" if score == 0.5 else
                       "wins" if game["winner_bot"] == seat else "losses")
            row[outcome] += 1
            row["history"].append(dict(elo=row["elo"], opponent=fixture.b if seat == "A" else fixture.a,
                                       result=outcome, reason=game["reason"], fixture=fixture.name))
    return result


def _panel(folder, name, number, policies, opponents, ratings, anchor, count, pairs, seed, known):
    for opponent in opponents.values():
        if known[opponent["path"]] != opponent["sha256"]:
            raise ValueError(f"Historical policy mismatch in {folder}")
    stage = _stage(folder / name, number, policies, ratings, anchor, count, pairs, seed, opponents)
    stage["opponents"] = list(opponents)
    return stage


def snapshot(root):
    """A run is a separate rating pool. Never use a reused bot slot as a global identity."""
    config = read(root / "config.json")
    state = read(root / "state.json")
    defending = read(root / "seed/policy.json")
    if defending["path"] != "seed":
        raise ValueError("Invalid seed policy path")
    anchor = defending["sha256"]
    ratings = {anchor: BASE}
    elites = []
    known = {"seed": anchor}
    if config.get("history"):
        for entry in read(root / "prior.json"):
            known[entry["path"]] = entry["sha256"]
            ratings.setdefault(entry["sha256"], BASE)
    population = config["population"]
    generations = []
    played = rated = 0
    for number in range(1, min(state["target"], state["completed"] + 1) + 1):
        folder = root / f"generation-{number:04d}"
        generation = dict(number=number, incumbent=defending["path"], champion=None)
        if config.get("engine"):
            generation["engine"] = config["engine"]
        rules = read(folder / "rules.json") if (folder / "rules.json").exists() else {}
        explorers = rules.get("explorers", {})
        if rules:
            generation["rules"] = rules
            generation["diversity"] = {}
            for phase in ("initial", "revised"):
                check = folder / f"diversity-{phase}.json"
                if check.exists():
                    generation["diversity"][phase] = {
                        bot: min(scores.values()) for bot, scores in read(check).items()}
        for phase, name in (("initial", "tournament-01"), ("revised", "tournament-02")):
            policies = {}
            parent_slots = config["elites"] if config.get("engine") else 0
            for bot, parent, _ in parents(population, elites, explorers, parent_slots=parent_slots):
                file = folder / "bots" / bot / phase / "policy.json"
                if not file.is_file():
                    continue
                policy = read(file)
                if policy["path"] != str(file.parent.relative_to(root)):
                    raise ValueError(f"Policy path mismatch in {file}")
                # New competitors start neutral. A revision continues the author's first round.
                if phase == "revised":
                    original = generation["initial"]["bots"][bot]
                    parent = original["path"]
                    start = original["elo"]
                    policy["parent_elo"] = start
                else:
                    start = BASE
                    policy["parent_elo"] = ratings[known[parent]]
                if policy["parent"] != parent:
                    raise ValueError(f"Parent mismatch in {file}")
                ratings.setdefault(policy["sha256"], start)
                known[policy["path"]] = policy["sha256"]
                policies[bot] = policy
            generation[phase] = _stage(folder / name, number, policies, ratings, anchor,
                                       population, config["games_per_pair"], config["seed"])

        challenge, winner = {}, None
        leaderboard = folder / "leaderboard.json"
        title_games = rules.get("title_games", CHALLENGE_GAMES)
        if rules:
            panels = read(folder / "opponents.json") if (folder / "opponents.json").exists() else {}
            selection = folder / "selection.json"
            if selection.is_file():
                generation["selection"] = read(selection)
                winner = generation["selection"]["challenger"]
                if winner:
                    challenge = {"incumbent": defending, winner: policies[winner]}
                else:
                    title_games = 0
            for key, candidates, count, expected in (
                ("archive", policies, population, 1 if number == 1 and not config.get("history") else evaluation.ARCHIVE_SIZE),
                ("holdout", challenge, 2, 0 if number == 1 and not config.get("history") else evaluation.HOLDOUT_SIZE),
            ):
                pairs = rules[key + "_games"]
                opponents = panels.get(key, {}) if (key == "archive" or title_games) else {}
                generation[key] = _panel(folder, key, number, candidates, opponents, ratings, anchor,
                                         count, pairs, config["seed"], known)
                if not panels:
                    generation[key]["total"] = count * pairs * expected
            if leaderboard.is_file():
                generation["qualification"] = {
                    row["bot"]: dict(eligible=row["eligible"], combined=row["combined"], reasons=row["reasons"])
                    for row in read(leaderboard)}
        elif leaderboard.is_file():
            winner = read(leaderboard)[0]["bot"]
            challenge = {"incumbent": defending, winner: policies[winner]}
        generation["challenge"] = _stage(folder / "champion-challenge", number, challenge,
                                          ratings, anchor, 2, title_games, config["seed"])
        stages = ["initial", "revised", "challenge"]
        if rules:
            stages.extend(["archive", "holdout"])
        if number <= state["completed"]:
            summary = read(folder / "summary.json")
            if any(generation[k]["played"] != generation[k]["total"] for k in stages):
                raise ValueError(f"Incomplete results for finished generation {number}")
            if rules:
                if summary["challenger"] != winner or not panels or not selection.is_file():
                    raise ValueError(f"Missing evaluation for generation {number}")
                generation["retained_because"] = summary["retained_because"]
            if summary["incumbent"] != defending["path"]:
                raise ValueError(f"Champion mismatch before generation {number}")
            if summary["promoted"]:
                defending = policies[winner]
            if summary["champion"] != defending["path"]:
                raise ValueError(f"Champion mismatch after generation {number}")
            elites = summary["elites"]
            generation["champion"] = dict(path=defending["path"], elo=ratings[defending["sha256"]],
                                          promoted=summary["promoted"])
        for key in stages:
            played += generation[key]["played"]
            rated += generation[key]["rated"]
        generations.append(generation)
    return dict(run=root.name, status=state["status"], target=state["target"], population=population,
                base=BASE, k=K, played=played, rated=rated, generations=generations,
                champion=dict(path=defending["path"], elo=ratings[defending["sha256"]]))


def label(path):
    if path == "seed":
        return "Seed"
    generation, _, bot, _ = Path(path).parts
    source = "Prior G" if generation.startswith("prior-") else "G"
    return f"{source}{int(generation.split('-')[1])}/{bot}"


def board(generation):
    """Within-generation ratings exclude the separate challenge against the incumbent."""
    rows = []
    for bot, first in generation["initial"]["bots"].items():
        second = generation["revised"]["bots"].get(bot)
        end = second if second and second["history"] else first
        rows.append((bot, first, end))
    return sorted(rows, key=lambda entry: (-entry[2]["elo"], entry[0]))


def brief(report):
    champion = report["champion"]
    top = [row for row in board(report["generations"][-1]) if row[2]["history"]]
    leaders = "  ".join(f'{bot} {end["elo"]}' for bot, _, end in top[:3])
    line = f'Elo · champion {label(champion["path"])} {champion["elo"]} · {report["rated"]} rated games'
    return line + (f" · field leaders  {leaders}" if leaders else "")


def table(report, number=None):
    generations = report["generations"]
    if number is not None and not 1 <= number <= len(generations):
        raise ValueError(f"Choose a generation between 1 and {len(generations)}")
    current = generations[-1 if number is None else number - 1]
    lines = [f'{report["run"]} · {report["status"]} · {report["rated"]}/{report["played"]} games rated',
             f'Champion  {label(report["champion"]["path"])}  {report["champion"]["elo"]}   ·   Seed  {BASE}',
             "", "Gen   First leader   Revised leader   Challenger    W-D-L   Champion at close"]
    for generation in generations:
        def peak(phase):
            return max((row["elo"] for row in generation[phase]["bots"].values() if row["history"]),
                       default="—")
        champ = generation["champion"]
        opponents = generation["challenge"]["bots"]
        challenger = next((b for b in opponents if b != "incumbent"), "—")
        if "selection" in generation and not generation["selection"]["challenger"]:
            challenger = "none"
        challenge = opponents.get(challenger)
        record = _record(challenge) if challenge and challenge["history"] else "—"
        title = f'{label(champ["path"])}  {champ["elo"]}' if champ else "pending"
        lines.append(f'{generation["number"]:>3} {peak("initial"):>14} {peak("revised"):>16} '
                     f'{challenger:>12} {record:>8}   {title}')
    first_test = next((g["number"] for g in generations if "rules" in g), 0)
    if first_test > 1:
        lines.append(f"From G{first_test}, closing Elo includes extra games against earlier opponents.")
    lines += ["", f'Generation {current["number"]} · tournament Elo',
              "Bot       Parent        Start   First  Revised  Rev Δ   Net Δ  vs Parent     W-D-L  Skipped"]
    for bot, first, end in board(current):
        second = end is not first
        record = "-".join(str(first[k] + (end[k] if second else 0)) for k in ("wins", "draws", "losses"))
        skipped = first["skipped"] + (end["skipped"] if second else 0)
        gain = f'{end["elo"] - first["elo"]:+}' if second else "—"
        parent_gain = f'{end["elo"] - first["parent_elo"]:+}' if end["history"] else "—"
        lines.append(f'{bot:<9} {label(first["parent"]):<12} {first["start"]:>5} '
                     f'{first["elo"] if first["history"] else "—":>7} {end["elo"] if second else "—":>8} '
                     f'{gain:>6} {end["elo"] - first["start"]:>+7} {parent_gain:>10} '
                     f'{record:>9} {skipped:>8}')
    if "rules" in current:
        if current.get("engine"):
            lines += [f'Pinned engine · {current["engine"]["version"]} · {current["engine"]["sha256"][:12]}']
        lines += ["", "Independent strategies · " + ", ".join(current["rules"]["explorers"])]
        for stage in ("archive", "holdout"):
            panel = current[stage]
            if not panel["played"]:
                continue
            lines += ["", f'{stage.title()} · {panel["played"]}/{panel["total"]} games']
            for bot, row in panel["bots"].items():
                if bot in panel["opponents"]:
                    continue
                score = row["wins"] + row["draws"] / 2
                detail = current.get("qualification", {}).get(bot) if stage == "archive" else None
                note = ""
                if detail:
                    note = "qualified" if detail["eligible"] else ", ".join(detail["reasons"])
                lines.append(f'{bot:<10} {score:g}/{len(row["history"])} · {row["elo"]} Elo  {note}'.rstrip())
        if current.get("retained_because"):
            lines.append("Champion retained · " + ", ".join(current["retained_because"]))
    lines.append("\nNew variants start at 1000. Unchanged policies and revisions carry Elo forward.")
    return "\n".join(lines)


def _record(row):
    return f'{row["wins"]}-{row["draws"]}-{row["losses"]}'
