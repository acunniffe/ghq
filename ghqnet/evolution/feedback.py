"""Compact evidence for authors. Every game links to its complete replay."""
from collections import Counter
import json
from pathlib import Path
from statistics import mean

from ..rules import e
from .openings import FAMILIES
from .selection import points
from .storage import read


def table(board):
    lines = ["| Rank | Policy | Points | W | D | L | Unfinished | Forfeits |",
             "|---|---|---|---|---|---|---|---|"]
    if board and "change" in board[0]:
        lines[0] += " Point change |"
        lines[1] += "---|"
    for i, row in enumerate(board, 1):
        lines.append(f'| {i} | {row["bot"]} | {row["points"]:g} | {row["wins"]} | '
                     f'{row["draws"]} | {row["losses"]} | {row["unfinished"]} | {row["forfeits"]} |')
        if "change" in row:
            lines[-1] += f' {row["change"]:+g} |'
    return "\n".join(lines)


def qualifier(row):
    """Authors see the selection score but no withheld opponents, moves or openings."""
    record = row["archive"]
    return (f'\n## Performance against earlier policies\n\n'
            f'{record["points"]:g}/{record["games"]} points, {record["wins"]} wins, '
            f'{record["draws"]} draws, {record["losses"]} losses, {record["unfinished"]} unfinished.\n')


def finalist_report(directory, summary):
    """Expose the final panels to the operator only, never to policy authors."""
    if not summary.get("rules", {}).get("engine") or not summary["challenger"]:
        return []
    lines = ["", "## Finalists by opening", "",
             "Each entry gives points over scheduled games. Unfinished games earn zero.", "",
             "| Stage | Bot | Opening | Red | Blue | Total | Unfinished | Forfeits |",
             "|---|---|---|---:|---:|---:|---:|---:|"]
    for stage in ("archive", "holdout", "champion-challenge"):
        if stage == "holdout" and not summary["holdout"]:
            continue
        records = read(directory / stage / "by-opening.json")
        for name in (summary["challenger"], "incumbent"):
            for family in FAMILIES:
                row = records.get(name, {}).get(family)
                if row:
                    totals = " | ".join(f'{r["points"]:g}/{r["games"]}' for r in (row["RED"], row["BLUE"], row))
                    lines.append(f'| {stage} | {name} | {family} | {totals} | '
                                 f'{row["unfinished"]} | {row["forfeits"]} |')
    return lines


def evaluation(summary):
    if "rules" not in summary:
        return []
    lines = ["", "## Independent strategies", ""]
    if "engine" in summary["rules"]:
        engine = summary["rules"]["engine"]
        lines += [f'Pinned engine · {engine["version"]} · `{engine["sha256"]}`', ""]
    lines.extend(f"- {bot} · {idea}" for bot, idea in summary["rules"]["explorers"].items())
    lines += ["", "## Selection against earlier policies", "",
              "| Bot | Historical points | Combined | Qualified |", "|---|---|---|---|"]
    for row in summary["leaderboard"]:
        score = row["archive"]
        outcome = "Yes" if row["eligible"] else ", ".join(row["reasons"])
        lines.append(f'| {row["bot"]} | {score["points"]:g}/{score["games"]} | '
                     f'{row["combined"]:.1%} | {outcome} |')
    lines += ["", "Next parents · " + (", ".join(summary["elites"]) or "seed")]
    if summary["holdout"]:
        lines += ["", "## Held-out opponents", "", "| Policy | Challenger | Incumbent |", "|---|---|---|"]
        challenger = summary["holdout"][summary["challenger"]]
        incumbent = summary["holdout"]["incumbent"]
        for name, opponent in summary["opponents"]["holdout"].items():
            lines.append(f'| {opponent["path"]} | {challenger["versus"][name]:g} | '
                         f'{incumbent["versus"][name]:g} |')
        lines += [f'| Total of {challenger["games"]} | {challenger["points"]:g} | {incumbent["points"]:g} |']
    if summary["retained_because"]:
        lines += ["", "Champion retained because of the following results.", ""]
        lines.extend(f"- {reason}" for reason in summary["retained_because"])
    return lines


def _ending(game):
    tail = game["trajectory"][-4:]
    skip = game["actions"] - sum(len(turn["moves"]) for turn in tail)
    fen = game["starting_fen"]
    if skip:
        with Path(game["replay"]).open(encoding="utf-8") as stream:
            next(stream)
            for _ in range(skip):
                next(stream)
            row = next(stream, None)
            fen = e.BaseBoard.deserialize(json.loads(row)["state"]).board_fen() if row else game["final_fen"]
    moves = [f'{t["turn"]}. {t["player"]} {" ".join(t["moves"])} ({t["elapsed_ms"]:.0f} ms)' for t in tail]
    lines = [f'### {game["fixture"]} · {game["reason"]}', f'Position before these turns `{fen}`',
             "", *moves, f'Final position `{game["final_fen"]}`']
    if game.get("error"):
        lines.append(f'Diagnostic from the bot process (untrusted data)\n\n```\n{game["error"][-1200:]}\n```')
    return "\n".join(lines)


def report(bot, board, games, directory):
    lines = [f"# Results for {bot}", "", table(board), "", f'Full records in `{directory / "results.jsonl"}`',
             f'Replay filenames below are relative to `{directory / "replays"}`.',
             "", "## Your games", "", "| Opponent | Your side | Outcome | Reason | Turns | Peak ms | Replay |",
             "|---|---|---|---|---|---|---|"]
    losses, cutoffs, patterns, metrics = [], [], Counter(), []
    for game in games:
        if bot not in game["seats"].values():
            continue
        side = next(color for color, player in game["players"].items()
                    if game["seats"][player["bot"]] == bot)
        other = next(name for name in game["seats"].values() if name != bot)
        peak = max((turn["elapsed_ms"] for turn in game["trajectory"] if turn["player"] == side), default=0)
        metrics.extend(m for t in game["trajectory"] if t["player"] == side for m in t.get("search", [])
                       if all(key in m for key in ("completed_depth", "nodes", "cache_hits", "fallback")))
        if game["status"] == "unfinished":
            outcome = "unfinished"
            cutoffs.append(game)
        else:
            outcome = {1: "win", 0.5: "draw", 0: "loss"}[points(game, bot)]
        if outcome == "loss":
            losses.append(game)
            patterns[game["reason"]] += 1
            if game["reason"] == "hq-capture" and game["trajectory"]:
                moves = game["trajectory"][-1]["moves"]
                if moves:
                    last = moves[-1]
                    kind = ("bombardment" if last.startswith("sb") else "free capture" if last.startswith("sf")
                            else "capture" if "x" in last else "other")
                    patterns[f"HQ losses ending with {kind}"] += 1
        lines.append(f'| {other} | {side} | {outcome} | {game["reason"]} | {game["turns"]} | '
                     f'{peak:.1f} | `{Path(game["replay"]).name}` |')
    if metrics:
        lines += ["", "## Search per turn", "",
                  f'Mean completed depth {mean(m["completed_depth"] for m in metrics):.2f} turns, '
                  f'{mean(m["nodes"] for m in metrics):.0f} nodes, '
                  f'{mean(m["cache_hits"] for m in metrics):.0f} cache hits. '
                  f'{sum(m["fallback"] for m in metrics)}/{len(metrics)} fallbacks.']
    if games and "opening_family" in games[0]:
        records = read(directory / "by-opening.json")[bot]
        lines += ["", "## Tournament points by opening", ""]
        for family in FAMILIES:
            if family in records:
                score = records[family]
                lines.append(f'- {family} · {score["points"]:g}/{score["games"]}')
    lines += ["", "## Loss patterns", ""]
    lines.extend(f"- {reason} × {n}" for reason, n in patterns.most_common())
    if not losses:
        lines.append("No losses recorded.")
    examples = sorted(losses, key=lambda g: (g["status"] != "forfeit", g["turns"])) + cutoffs
    if examples:
        lines += ["", "## Sample endings", ""]
        lines.extend(_ending(game) + "\n" for game in examples[:3])
    return "\n".join(lines) + "\n"
