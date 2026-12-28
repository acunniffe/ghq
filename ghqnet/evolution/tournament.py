"""Paired-color round robins with deterministic, independently checkpointed games."""
from dataclasses import dataclass
import json
import random

from . import openings
from .processes import parallel
from .selection import standings
from .storage import read, save, save_rows

CHALLENGE_GAMES = 10  # Existing runs retain their original fixtures.


@dataclass(frozen=True)
class Fixture:
    a: str
    b: str
    game: int
    seed: int

    @property
    def name(self):
        return f"{self.a}-vs-{self.b}-{self.game:03d}"

    @property
    def seats(self):
        return {"A": self.a, "B": self.b}


def schedule(bots, count, seed, generation, phase):
    """Circle method. Each wave can play every bot once before swapping colors."""
    ring = sorted(bots)
    if len(ring) % 2:
        ring.append(None)
    rng = random.Random(f"ghq-{seed}-{generation}-{phase}")
    for _ in range(len(ring) - 1):
        pairs = [sorted((a, b)) for a, b in zip(ring[:len(ring)//2], reversed(ring))
                 if a is not None and b is not None]
        for offset in range(0, count, 2):
            starts = [rng.getrandbits(62) * 2 for _ in pairs]
            for color in (0, 1):
                for (a, b), start in zip(pairs, starts):
                    yield Fixture(a, b, offset + color + 1, start + color)
        ring = [ring[0], ring[-1], *ring[1:-1]]


def panel_schedule(candidates, opponents, count, seed, generation, phase):
    """Give each candidate exactly the same openings, opponent seeds and both colors."""
    rng = random.Random(f"ghq-{seed}-{generation}-{phase}")
    for offset in range(0, count, 2):
        for opponent in sorted(opponents):
            start = rng.getrandbits(62) * 2
            for color in (0, 1):
                for candidate in sorted(candidates):
                    yield Fixture(candidate, opponent, offset + color + 1, start + color)


def tournament(root, directory, generation, bots, games_per_pair, sandbox, log, *, opponents=None):
    config = sandbox.config
    args = games_per_pair, config["seed"], generation, directory.name
    participants = bots
    if opponents is None:
        fixtures = list(schedule(bots, *args))
    else:
        fixtures = list(panel_schedule(bots, opponents, *args))
        participants = {**bots, **opponents}
    completed = {}
    pending = []
    deal = directory.parent / "openings.json"
    # Standalone benchmarks have their own seed schedule and no training panel.
    training = directory.parent == root / f"generation-{generation:04d}"
    positions = read(deal)[directory.name] if config.get("engine") and training else None

    def verify_position(game):
        if positions is not None:
            pos = positions[str(game["seed"] - (game["game"] - 1) % 2)]
            openings.verify(game, pos)
            order = ("A", "B") if game["game"] % 2 else ("B", "A")
            if (tuple(game["players"][k]["bot"] for k in ("RED", "BLUE")) != order
                    or game["turn_ms_by_bot"] != dict.fromkeys(order, config["turn_ms"])
                    or game["turn_ms"] != config["turn_ms"] or game["max_turns"] != config["max_turns"]
                    or any(p["params"] != config["params"] for p in game["players"].values())):
                raise ValueError(f"Changed match settings for {game['fixture']}")
            game["opening_family"] = pos["family"]
        return game

    def checkpoint(fixture):
        return directory / "replays" / (fixture.name + ".jsonl")

    def play(fixture):
        paths = [root / participants[bot]["path"] / "policy.py" for bot in (fixture.a, fixture.b)]
        options = {k: config[k] for k in ("params", "turn_ms", "opening_turns", "max_turns")}
        options.update(seed=fixture.seed, game=fixture.game)
        if positions is not None:
            position = positions[str(fixture.seed - (fixture.game - 1) % 2)]
            options.update(openings.arguments(position), opening_family=position["family"])
        return verify_position(sandbox.play(*paths, options, replay=checkpoint(fixture), seats=fixture.seats))

    for fixture in fixtures:
        path = checkpoint(fixture)
        if not path.exists():
            pending.append(fixture)
            continue
        with path.open(encoding="utf-8") as stream:
            game = json.loads(stream.readline())["metadata"]["game"]
        if (game["fixture"] != fixture.name or game["seed"] != fixture.seed
                or game["seats"] != fixture.seats or game["game"] != fixture.game
                or {p["bot"]: p["sha256"] for p in game["players"].values()} !=
                   {seat: participants[bot]["sha256"] for seat, bot in fixture.seats.items()}):
            raise ValueError(f"Game checkpoint does not match its scheduled policies at {path}")
        completed[fixture.name] = verify_position(game)

    log(f"{directory.name} · {len(completed)}/{len(fixtures)} games")
    for game in parallel(pending, play, config["game_workers"], sandbox.stop):
        completed[game["fixture"]] = game
        board = [row for row in standings(participants, completed.values()) if row["bot"] in bots]
        scores = "  ".join(f'{r["bot"]} {r["points"]:g}' for r in board[:3])
        if game.get("sleep_retries_seconds"):
            log(f'{game["fixture"]} replayed after host sleep · {sum(game["sleep_retries_seconds"]):g}s')
        log(f'{directory.name} · {len(completed)}/{len(fixtures)} · {game["fixture"]} '
            f'({game["reason"]}) · {scores}')
    ordered = [completed[fixture.name] for fixture in fixtures]
    save_rows(directory / "results.jsonl", ordered)
    if positions is not None:
        save(directory / "by-opening.json", openings.breakdown(ordered, bots))
    return ordered, [row for row in standings(participants, ordered) if row["bot"] in bots]
