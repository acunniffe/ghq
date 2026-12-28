"""Select parents across eras. Test one frozen finalist against a separate panel."""
import random

from . import diversity
from .selection import points
from .storage import load_policy, read, save


ARCHIVE_SIZE = 3
ARCHIVE_GAMES = 4
HOLDOUT_SIZE = 4
HOLDOUT_GAMES = 8
TITLE_GAMES = 20
TITLE_POINTS = 12


def rules(number, config):
    result = dict(version=1, explorers=diversity.assignments(number, config["population"], config["elites"]),
                  archive_games=ARCHIVE_GAMES, holdout_games=HOLDOUT_GAMES,
                  title_games=TITLE_GAMES, title_points=TITLE_POINTS)
    if config.get("engine"):
        result.update(version=2, engine=config["engine"], turn_ms=config["turn_ms"])
    return result


def freeze(file, value):
    """A resumed evaluation must use the same rules, opponents and finalists."""
    if file.exists():
        if read(file) != value:
            raise ValueError(f"Saved evaluation differs at {file}")
    else:
        save(file, value)


def panels(root, number, seed, bots, incumbent, *, population=None):
    """Pick opponents without consulting any of the new generation's scores.

    Reserve the oldest available champion as a repeatable comparison. Split
    other archived finalists across eras and rotate a held-out opponent.
    """
    original = load_policy(root, "seed")
    excluded = {p["fingerprint"] for p in [*bots.values(), incumbent, original]}
    pool = {}
    champions = []
    first = 1
    # Imported historical opponents are immutable, with no live author sessions.
    if (root / "prior.json").is_file():
        prior = read(root / "prior.json")
        count = max(p["number"] for p in prior)
        first -= count
        for item in prior:
            info = load_policy(root, item["path"])
            if item["champion"]:
                champions.append(item["path"])
            if info["fingerprint"] not in excluded:
                excluded.add(info["fingerprint"])
                pool[item["path"]] = (item["number"] - count, info)
    for previous in range(1, number):
        history = read(root / f"generation-{previous:04d}" / "summary.json")
        champions.append(history["champion"])
        # Shared runs deal their panels before the authors start. Only the
        # returning parents are known then, but the field is still ten bots.
        for row in history["leaderboard"][:max(2, (population or len(bots)) // 2)]:
            path = f'generation-{previous:04d}/bots/{row["bot"]}/revised'
            info = load_policy(root, path)
            if info["fingerprint"] not in excluded:
                excluded.add(info["fingerprint"])
                pool[path] = (previous, info)

    archive, holdout = [], []
    if not pool:
        # First generation has only the supplied CPU. Give the title match
        # independent openings, and never report a nonexistent held-out panel.
        if original["fingerprint"] in {p["fingerprint"] for p in bots.values()}:
            raise ValueError("No distinct reference opponents for historical evaluation")
        archive.append(original)
    else:
        if original["fingerprint"] not in {p["fingerprint"] for p in [*bots.values(), incumbent]}:
            holdout.append(original)
        for path in dict.fromkeys([*champions[:1], *reversed(champions)]):
            if path in pool and len(pool) > ARCHIVE_SIZE and len(holdout) < HOLDOUT_SIZE - 1:
                holdout.append(pool.pop(path)[1])
        # Prefer the highest remaining finisher in a recent, middle and early generation.
        for target in (number - 1, (number + first - 1) // 2, first):
            if not pool:
                break
            path = min(pool, key=lambda p: abs(pool[p][0] - target))
            archive.append(pool.pop(path)[1])
        # Fresh openings and a rotating opponent discourage tuning to the same old champions.
        rng = random.Random(f"ghq-holdout-{seed}-{number}")
        remaining = list(pool.values())
        rng.shuffle(remaining)
        if first < 1:
            remaining.sort(key=lambda entry: not (entry[1].get("assignment") or entry[1].get("independent")))
        holdout.extend(info for _, info in remaining[:HOLDOUT_SIZE - len(holdout)])
    return {name: {f"{name}-{i:02d}": {"path": p["path"], "sha256": p["sha256"], "parent": p["parent"]}
                   for i, p in enumerate(players, 1)}
            for name, players in (("archive", archive), ("holdout", holdout))}


def scores(board, games, opponents, games_per_opponent):
    """Keep every scheduled game in the denominator, including unfinished games."""
    result = {}
    for row in board:
        bot = row["bot"]
        totals = dict.fromkeys(opponents, 0)
        counts = dict.fromkeys(opponents, 0)
        for game in games:
            if game["seats"]["A"] == bot:
                other = game["seats"]["B"]
                totals[other] += points(game, bot)
                counts[other] += 1
        if (not totals or any(count != games_per_opponent for count in counts.values())
                or sum(totals.values()) != row["points"]):
            raise ValueError(f"Incomplete historical evaluation for {bot}")
        result[bot] = dict(row, versus=totals, games=sum(counts.values()))
    return result


def rank(board, archive, games_per_bot):
    """Require a non-losing record in each pool and reject a sweep by any old opponent."""
    ranked = []
    for row in board:
        older = archive[row["bot"]]
        current_rate = row["points"] / games_per_bot
        prior_rate = older["points"] / older["games"]
        problems = []
        if current_rate < 0.5:
            problems.append("below 50% in the revised tournament")
        if prior_rate < 0.5:
            problems.append("below 50% against the archive")
        if min(older["versus"].values()) < ARCHIVE_GAMES / 4:
            problems.append("below 25% against an archive opponent")
        if row["forfeits"] or older["forfeits"]:
            problems.append("forfeited a game")
        ranked.append(dict(row, archive=older, combined=(current_rate + prior_rate) / 2,
                           eligible=not problems, reasons=problems))
    # The existing tournament tiebreaks form the stable final ordering.
    return sorted(ranked, key=lambda r: (not r["eligible"], -r["combined"]))


def select(root, ranked, bots, incumbent, old_parents, count, *, engine=None):
    """Fill gaps with tested old policies, never with a failed new candidate."""
    eligible = [r["bot"] for r in ranked if r["eligible"]]
    challenger = next((b for b in eligible if bots[b]["fingerprint"] != incumbent["fingerprint"]), None)
    def compatible(info):
        return not engine or (info.get("shared", {}).get("engine_sha256") == engine["sha256"]
                              and info.get("session"))

    parents = [bots[bot] for bot in eligible if compatible(bots[bot])][:count]
    for path in dict.fromkeys([incumbent["path"], *old_parents]):
        if len(parents) >= count:
            break
        if path == "seed":
            continue
        old = load_policy(root, path)
        # A single author session cannot receive two concurrent revisions.
        if compatible(old) and all(old["session"] != p["session"] and old["fingerprint"] != p["fingerprint"]
                                   for p in parents):
            parents.append(old)
    return dict(eligible=eligible, challenger=challenger, elites=[p["path"] for p in parents])


def promotion(challenger, challenge, holdout):
    """Return all reasons to retain the incumbent. Never try a second finalist."""
    if challenger is None:
        return ["No distinct candidate qualified"]
    record = next(row for row in challenge if row["bot"] == challenger)
    problems = []
    if record["points"] < TITLE_POINTS:
        problems.append(f"scored below {TITLE_POINTS}/{TITLE_GAMES} against the incumbent")
    if record["forfeits"]:
        problems.append("forfeited a title game")
    if holdout:
        test = holdout[challenger]
        if test["points"] < holdout["incumbent"]["points"]:
            problems.append("trailed the incumbent on the same held-out openings")
        if min(test["versus"].values()) < HOLDOUT_GAMES / 2:
            problems.append("scored below 50% against a held-out opponent")
        if test["forfeits"]:
            problems.append("forfeited a held-out game")
    return problems
