"""Matched opening families. Saved board states retain compulsory captures and draw flags."""
import json
import random

from ..play import _opening
from ..rules import e


FAMILIES = ("standard", "short", "developed", "tactical")


def tactical_states(history, through, stage="holdout"):
    """Use one nonterminal midgame per old match. Never give authors held-out traces."""
    for number in range(1, through + 1):
        folder = history / f"generation-{number:04d}" / stage / "replays"
        for path in sorted(folder.glob("*.jsonl")):
            with path.open(encoding="utf-8") as stream:
                game = json.loads(next(stream))["metadata"]["game"]
                if game["status"] == "forfeit":
                    continue
                candidates = []
                for i, turn in enumerate(game["trajectory"]):
                    moves = turn["moves"]
                    if not moves:
                        continue
                    state = json.loads(next(stream))["state"]
                    for _ in moves[1:]:
                        next(stream)
                    if i < 4 or i >= game["turns"] - 3:
                        continue
                    board = e.BaseBoard.deserialize(state)
                    if board.hq & board.occupied_co[board.turn] & board.bombarded_co[not board.turn]:
                        rank = 2
                    elif moves[0].startswith(("sb", "sf")):
                        rank = 1
                    else:
                        continue
                    candidates.append((rank, -abs(i - 15), state))
                    if rank == 2:
                        break
                if candidates:
                    yield max(candidates)[2]


def opening(family, seed, tactical=None):
    """Return the referee arguments plus the expected initial position for verification."""
    turns = {"standard": 0, "short": 2, "developed": 10, "tactical": 0}[family]
    if family == "tactical":
        if not tactical:
            raise ValueError("No withheld tactical position available")
        board = e.BaseBoard.deserialize(tactical)
        if board.outcome() is not None or board.turn_moves or board.turn_auto_moves:
            raise ValueError("Tactical opening must be a nonterminal turn boundary")
    elif turns:
        _, board = _opening(seed, turns)
    else:
        board = e.BaseBoard(e.STARTING_FEN)
    return dict(family=family, opening_turns=turns, initial_state=tactical,
                starting_fen=board.board_fen(), pair_seed=seed)


def make_pairs(key, pairs, tactics, used):
    """Cross a balanced family sample with both seats and every candidate."""
    rng = random.Random(key)
    positions = []
    for i in range(pairs):
        family = FAMILIES[i % len(FAMILIES)]
        for _ in range(500):
            seed = rng.getrandbits(62) * 2
            tactical = next(tactics, None) if family == "tactical" else None
            pos = opening(family, seed, tactical)
            if family == "standard" or pos["starting_fen"] not in used:
                used.add(pos["starting_fen"])
                positions.append(pos)
                break
        else:
            raise ValueError("Could not sample a distinct opening")
    return positions


def arguments(position):
    return {key: position[key] for key in ("opening_turns", "initial_state") if position[key] is not None}


def verify(game, position):
    if (game["starting_fen"] != position["starting_fen"]
            or game.get("starting_state") != position["initial_state"]
            or game.get("opening_family", position["family"]) != position["family"]
            or game["seed"] - (game["game"] - 1) % 2 != position["pair_seed"]
            or game["opening_turns"] != position["opening_turns"]):
        raise ValueError("Referee opening does not match its frozen schedule")


def breakdown(games, bots):
    """Keep cutoffs in the denominator and separate the two colors for each bot."""
    from .selection import points

    records = {name: {} for name in bots}
    for game in games:
        family = game["opening_family"]
        for color, seat in game["players"].items():
            name = game["seats"][seat["bot"]]
            if name not in records:
                continue
            row = records[name].setdefault(family, dict(games=0, points=0, unfinished=0, forfeits=0,
                                                         RED=dict(games=0, points=0), BLUE=dict(games=0, points=0)))
            score = points(game, name)
            for item in (row, row[color]):
                item["games"] += 1
                item["points"] += score
            row["unfinished"] += game["status"] == "unfinished"
            row["forfeits"] += game["status"] == "forfeit" and not score
    return records


def freeze_generation(root, directory, config, number, opponents):
    """Deal both rounds, earlier opponents and title positions before the first author call."""
    from . import evaluation
    from .storage import read
    from .tournament import panel_schedule, schedule

    names = [f"bot-{i+1:02d}" for i in range(config["population"])]
    pairs = config["games_per_pair"]
    seed = config["seed"]
    stages = {key: schedule(names, pairs, seed, number, key)
              for key in ("tournament-01", "tournament-02")}
    finalists = ["challenger", "incumbent"]
    for key, players, count in (("archive", names, evaluation.ARCHIVE_GAMES),
                                ("holdout", finalists, evaluation.HOLDOUT_GAMES)):
        stages[key] = panel_schedule(players, opponents[key], count, seed, number, key)
    stages["champion-challenge"] = schedule(finalists, evaluation.TITLE_GAMES, seed, number,
                                            "champion-challenge")
    used = set()
    for prior in range(1, number):
        saved = read(root / f"generation-{prior:04d}" / "openings.json")
        used.update(pos["starting_fen"] for group in saved.values() for pos in group.values())
    pools = read(root / "tactical.json") if config.get("history") else {}
    dealt = {}
    for stage, fixtures in stages.items():
        group = "tournament-01" if stage.startswith("tournament") else "archive" if stage == "archive" else "holdout"
        rng = random.Random(f"ghq-openings-{seed}-{number}-{stage}")
        choices = list(pools.get(group, []))
        rng.shuffle(choices)
        pairs_by_seed = {f.seed: f for f in fixtures if f.game % 2}
        positions = {}
        families = list(FAMILIES if choices else FAMILIES[:-1])
        rng.shuffle(families)
        waves = [i % len(families) for i in range((len(names) - 1) * (pairs // 2))]
        rng.shuffle(waves)
        for i, (pair_seed, fixture) in enumerate(pairs_by_seed.items()):
            # Each round uses one family for the whole field. On the held-out
            # panel each opponent sees all four families, in both colors.
            if stage.startswith("tournament"):
                index = waves[i // (len(names) // 2)]
            elif stage in ("archive", "holdout"):
                opponent = sorted(opponents[stage]).index(fixture.b)
                stride = 2 if stage == "archive" else 1
                index = opponent + stride * (fixture.game // 2)
            else:
                index = i
            family = families[index % len(families)]
            if family == "tactical":
                while choices:
                    pos = opening(family, pair_seed, choices.pop())
                    if pos["starting_fen"] not in used:
                        break
                else:
                    family = "developed"
            if family != "tactical":
                pos = opening(family, pair_seed)
                if family == "short" and config["opening_turns"] > 0:
                    pos["opening_turns"] = config["opening_turns"]
                    pos["starting_fen"] = _opening(pair_seed, pos["opening_turns"])[1].board_fen()
                # Keep the seed fixed for Elo and for the second color.
                while family != "standard" and pos["starting_fen"] in used:
                    pos["opening_turns"] += 1
                    if pos["opening_turns"] > 100:
                        raise ValueError("Cannot find a distinct opening")
                    pos["starting_fen"] = _opening(pair_seed, pos["opening_turns"])[1].board_fen()
            used.add(pos["starting_fen"])
            positions[str(pair_seed)] = pos
        dealt[stage] = positions
    evaluation.freeze(directory / "openings.json", dealt)
