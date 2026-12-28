"""Tournament scoring and ancestry. An unfinished game awards no points."""
from collections import Counter


def points(game, bot):
    if game["winner_bot"] is not None:
        return int(game["seats"][game["winner_bot"]] == bot)
    return 0.5 if game["status"] == "draw" else 0


def standings(bots, games):
    rows = {bot: dict(bot=bot, points=0, wins=0, outright_wins=0, draws=0, losses=0, unfinished=0,
                      forfeits=0, head_to_head=0) for bot in bots}
    versus = Counter()
    for game in games:
        a, b = game["seats"]["A"], game["seats"]["B"]
        for bot, opponent in ((a, b), (b, a)):
            row = rows[bot]
            score = points(game, bot)
            row["points"] += score
            versus[bot, opponent] += score
            if game["status"] == "unfinished":
                row["unfinished"] += 1
            elif score == 0.5:
                row["draws"] += 1
            elif score:
                row["wins"] += 1
                row["outright_wins"] += int(game["status"] == "win")
            else:
                row["losses"] += 1
                row["forfeits"] += int(game["status"] == "forfeit")

    for bot, row in rows.items():
        row["head_to_head"] = sum(versus[bot, other] for other in rows
                                  if rows[other]["points"] == row["points"])
    return sorted(rows.values(), key=lambda r: (-r["points"], -r["head_to_head"],
                                               r["forfeits"], -r["outright_wins"], r["bot"]))


def parents(population, elites, explorers=(), *, parent_slots=0):
    """Return (slot, parent snapshot, carry unchanged), spreading siblings evenly."""
    for index in range(population):
        bot = f"bot-{index + 1:02d}"
        vacant = len(elites) <= index < parent_slots
        parent = elites[index % len(elites)] if elites and not vacant and bot not in explorers else "seed"
        yield bot, parent, index < len(elites) and bot not in explorers
