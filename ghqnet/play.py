"""Run local, real-time GHQ matches between two Python bots."""
import argparse
from collections import Counter, deque
from contextlib import ExitStack
import json
import math
from pathlib import Path
import random
import re
import sys
import time
import uuid

from .bot import BotError, BotSpec, start_bot
from .data import Sample, label_game, write_replay
from .rules import e, rules_source_hash
from .selfplay import random_opening
from .value_targets import PROVENANCE_VERSION, validate_value_provenance


def _color(player):
    return "RED" if player == e.RED else "BLUE"


def _policy(decision, actions):
    if decision.policy is None:
        return [float(action == decision.move) for action in actions]
    policy = decision.policy
    if policy.keys() - set(actions):
        raise BotError("Policy must map legal UCI strings to probabilities")
    values = [policy.get(action, 0.0) for action in actions]
    if (any(not 0 <= p <= 1 for p in values)
            or not math.isclose(sum(values), 1.0, abs_tol=1e-6)):
        raise BotError("Policy probabilities must be nonnegative and sum to one")
    return values


class IllegalMove(BotError):
    pass


def _play_turn(board, bot, record, previous, budget_ms, samples, game_id):
    player = board.turn
    plan = deque()
    while board.turn == player:
        legal = {move.uci(): move for move in board.generate_legal_moves()}
        actions = tuple(sorted(legal))
        state = board.serialize()
        if not plan:
            remaining = budget_ms - record["elapsed_ms"]
            if remaining <= 0:
                raise TimeoutError
            started = time.monotonic()
            try:
                plan.extend(bot.choose(state, actions, record["turn"], tuple(record["moves"]),
                                       previous, remaining))
            finally:
                record["elapsed_ms"] += (time.monotonic() - started) * 1000
            if record["elapsed_ms"] >= budget_ms:
                raise TimeoutError
            if getattr(bot, "last_search", None):
                record.setdefault("search", []).append(bot.last_search)
        decision = plan.popleft()
        if decision.move == "resign":
            return "resign"
        if decision.move not in legal:
            raise IllegalMove(f"Illegal action {decision.move!r} on turn {record['turn']}")
        if samples is not None or decision.policy is not None:
            policy = _policy(decision, actions)
            if samples is not None:
                samples.append(Sample(state, list(actions), policy, game_id=game_id,
                                      source=f"bot:{record['bot']}", model_id=bot.model_id))
        board.push(legal[decision.move])
        record["moves"].append(decision.move)
        if board.outcome() is not None:
            break
    # Any unused part of a plan expires when the side changes or the game ends.
    return None


def _pgn(trajectory, reason, winner):
    """GHQ export format. Cutoffs and bot faults have no board result tag."""
    lines = []
    terminal = reason in ("hq-capture", "double-skip", "stalemate", "timeout", "resign")
    score = {"RED": "1-0", "BLUE": "0-1", None: "1/2-1/2"}[winner]
    for turn in trajectory:
        if not turn["moves"]:
            continue
        moves = " ".join(turn["moves"])
        elapsed = f"[%emt {turn['elapsed_ms'] / 1000:.1f}]"
        if terminal and turn is trajectory[-1]:
            moves += f" {score}"
            elapsed += f" [%sts {reason}]"
        lines.append(f"{turn['turn']}. {moves} {{{elapsed}}}")
    if terminal and (not trajectory or not trajectory[-1]["moves"]):
        lines.append(f"{score} {{[%sts {reason}]}}")
    return "\n".join(lines)


def _save_replay(directory, samples, result, terminal):
    # Only an engine result supplies training labels. A broken or slow
    # opponent says nothing about the value of a board position.
    label_game(samples, terminal)
    players = result["players"]
    red, blue = players["RED"], players["BLUE"]
    # Matching script paths alone cannot establish neural self-play.
    if ((terminal or result["status"] == "unfinished") and red["model_id"]
            and red.get("search", {}).get("kind") == "neural"
            and all(red.get(key) == blue.get(key) for key in ("sha256", "model_id", "search"))):
        provenance = {
            "version": PROVENANCE_VERSION, "collection_kind": "self",
            "players": {side: {"model_id": p["model_id"], "search": p["search"]}
                        for side, p in players.items()},
            "terminal": terminal, "termination_reason": result["reason"],
            "final_state": result["final_state"],
        }
        validate_value_provenance(provenance)
        for sample in samples:
            sample.value_provenance = provenance
    path = Path(directory) / f"{result['game_id']}.jsonl"
    result["replay"] = str(path)
    write_replay(path, samples, game=result)


def _opening(pair_seed, turns):
    rng = random.Random(f"ghq-opening-{pair_seed}")
    for _ in range(100):
        seed = rng.getrandbits(32)
        board = random_opening(seed, turns, stable_order=True)
        if board.outcome() is None:
            return seed, board
    raise ValueError("Could not sample a playable opening. Try fewer opening turns.")


def play_game(bot_a, bot_b, *, seed, game=1, fen=e.STARTING_FEN, opening_turns=0, max_turns=150,
              turn_ms=5000, turn_ms_a=None, turn_ms_b=None, initial_state=None,
              clock_ms=None, increment_ms=0, startup_ms=30000,
              replay_dir=None, live=False, forfeit_startup=False):
    """Run a fresh game. Odd games seat A as Red, even games seat B as Red."""
    game_id = uuid.uuid4().hex
    opening_seed = None
    if clock_ms is not None and (turn_ms_a is not None or turn_ms_b is not None):
        raise ValueError("Per-seat turn limits cannot be combined with a whole-game clock")
    limits = {"A": turn_ms if turn_ms_a is None else turn_ms_a,
              "B": turn_ms if turn_ms_b is None else turn_ms_b}
    if clock_ms is None and any(type(t) is not int or t < 1 for t in limits.values()):
        raise ValueError("Turn limits must be positive integers")
    if initial_state is not None:
        if opening_turns or fen != e.STARTING_FEN:
            raise ValueError("Choose either a saved position or an opening")
        board = e.BaseBoard.deserialize(initial_state)
        fen = board.board_fen()
    elif opening_turns:
        # Both colors face the same position before moving on to the next pair.
        opening_seed, board = _opening(seed - (game - 1) % 2, opening_turns)
        fen = board.board_fen()
    else:
        board = e.BaseBoard(fen)
    seats = [("A", bot_a), ("B", bot_b)]
    if game % 2 == 0:
        seats.reverse()
    rng = random.Random(seed)
    sides = dict(zip(("RED", "BLUE"), seats))
    players = {side: bot.describe(seat, rng.getrandbits(32))
               for side, (seat, bot) in sides.items()}
    for player in players.values():
        player["turn_ms"] = limits[player["bot"]] if clock_ms is None else None
    trajectory = []
    samples = [] if replay_dir is not None else None
    seen = Counter()
    clocks = {"RED": clock_ms, "BLUE": clock_ms}
    reason, winner, error = "max-turns", None, None
    outcome = board.outcome()
    with ExitStack() as stack:
        bots = {side: stack.enter_context(start_bot(spec, players[side]["seed"]))
                for side, (_, spec) in sides.items()}
        deadline = time.monotonic() + startup_ms / 1000
        for side, bot in bots.items():
            try:
                players[side].update(bot.ready(deadline, players[side]["path"]))
            except BotError as exc:
                if not forfeit_startup:
                    raise
                reason, error = "bot-error", str(exc)
                winner = "BLUE" if side == "RED" else "RED"
                break

        started = time.monotonic()
        while winner is None and outcome is None and len(trajectory) < max_turns:
            state = board.serialize()
            seen[state] += 1
            if seen[state] >= 4:
                reason = "repetition-cutoff"
                break
            player = board.turn
            side = _color(player)
            previous = tuple(trajectory[-1]["moves"]) if trajectory else ()
            record = {"turn": len(trajectory) + 1, "player": side, "bot": players[side]["bot"],
                      "moves": [], "elapsed_ms": 0.0}
            trajectory.append(record)
            budget = clocks[side] if clock_ms is not None else players[side]["turn_ms"]
            try:
                stop = _play_turn(board, bots[side], record, previous, budget, samples, game_id)
            except TimeoutError:
                stop = "timeout"
            except BotError as exc:
                stop = "illegal-move" if isinstance(exc, IllegalMove) else "bot-error"
                error = str(exc)
            if clock_ms is not None:
                clocks[side] = max(0, budget - record["elapsed_ms"]) + (0 if stop else increment_ms)
                record["clock_remaining_ms"] = round(clocks[side], 3)
            record["elapsed_ms"] = round(record["elapsed_ms"], 3)
            if live:
                print(f"Game {game}  {side} ({record['bot']})  {record['turn']}. "
                      f"{' '.join(record['moves'])}  {record['elapsed_ms']:.1f} ms",
                      file=sys.stderr, flush=True)
            if stop:
                reason, winner = stop, _color(not player)
                break
            outcome = board.outcome()
        elapsed_ms = round((time.monotonic() - started) * 1000, 3)

    terminal = None
    if outcome is not None:
        reason = outcome.termination
        winner = _color(outcome.winner) if outcome.winner is not None else None
        terminal = {"winner": winner, "reason": reason}
        status = "win" if winner else "draw"
    elif winner:
        status = "win" if reason == "resign" else "forfeit"
    else:
        status = "unfinished"
    result = {
        "game": game, "game_id": game_id, "seed": seed, "players": players,
        "opening_turns": opening_turns, "opening_seed": opening_seed,
        "rules_sha256": rules_source_hash(), "max_turns": max_turns,
        "turn_ms": limits["A"] if clock_ms is None and limits["A"] == limits["B"] else None,
        "turn_ms_by_bot": limits if clock_ms is None else None, "clock_ms": clock_ms,
        "increment_ms": increment_ms, "elapsed_ms": elapsed_ms,
        "status": status, "reason": reason, "winner": winner,
        "winner_bot": players[winner]["bot"] if winner else None,
        "turns": len(trajectory), "actions": sum(len(t["moves"]) for t in trajectory),
        "starting_fen": fen, "trajectory": trajectory, "pgn": _pgn(trajectory, reason, winner),
        "final_fen": board.board_fen(), "final_state": board.serialize(),
    }
    if error:
        result["error"] = error
    if initial_state is not None:
        result["starting_state"] = initial_state
    if samples is not None:
        _save_replay(replay_dir, samples, result, terminal)
    return result


def _params(value):
    try:
        params = json.loads(value)
        json.dumps(params, allow_nan=False)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid JSON parameters: {exc}") from exc
    if not isinstance(params, dict):
        raise argparse.ArgumentTypeError("Bot parameters must be a JSON object")
    return params


def _positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Expected a positive integer")
    return number


def _fen(value):
    # The engine also accepts partial editor input. Require a complete start here.
    fields = value.split()
    ranks = fields[0].split("/") if fields else []
    if (len(fields) != 4 or len(ranks) != 8 or fields[3] not in ("r", "b")
            or not re.fullmatch(r"-|[IFPRTH]+", fields[1])
            or not re.fullmatch(r"-|[ifprth]+", fields[2])):
        raise argparse.ArgumentTypeError("Expected eight GHQ ranks, two reserves and side r/b")
    for rank in ranks:
        tokens = re.findall(r"[1-8]|[QIFPqifp]|[RTHrth][↑↗→↘↓↙←↖]?", rank)
        if "".join(tokens) != rank or sum(int(t) if t.isdigit() else 1 for t in tokens) != 8:
            raise argparse.ArgumentTypeError(f"Invalid GHQ FEN rank: {rank!r}")
    return " ".join(fields)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="play-ghq", description=__doc__)
    from .evolution.runner import add_parser

    commands = parser.add_subparsers(required=True)
    add_parser(commands, _params, _positive)
    run = commands.add_parser("run", help="Play and print one JSON result per game")
    run.add_argument("bot_a", type=Path, metavar="botA.py")
    run.add_argument("params_a", type=_params, metavar="paramsA", help="JSON object for bot A")
    run.add_argument("bot_b", type=Path, metavar="botB.py")
    run.add_argument("params_b", type=_params, metavar="paramsB", help="JSON object for bot B")
    run.add_argument("--games", type=_positive, default=1, help="Number of games, alternating colors")
    run.add_argument("--seed", type=int, default=random.getrandbits(32), help="First game seed")
    run.add_argument("--max-turns", type=_positive, default=150, help="Player turns before cutoff (150)")
    start = run.add_mutually_exclusive_group()
    start.add_argument("--fen", type=_fen, default=e.STARTING_FEN, help="Starting GHQ FEN")
    start.add_argument("--opening-turns", type=int, default=0,
                       help="Sample this many turns before play, sharing one opening per pair")
    limit = run.add_mutually_exclusive_group()
    limit.add_argument("--turn-ms", type=_positive, default=5000, help="Shared limit per turn (5000 ms)")
    limit.add_argument("--clock-ms", type=_positive, help="Whole-game clock per player instead")
    run.add_argument("--turn-ms-a", type=_positive, help="Override the per-turn limit for bot A across colors")
    run.add_argument("--turn-ms-b", type=_positive, help="Override the per-turn limit for bot B across colors")
    run.add_argument("--increment-ms", type=int, default=0, help="Bonus per turn with --clock-ms")
    run.add_argument("--startup-ms", type=_positive, default=30000, help="Bot loading limit (30000 ms)")
    run.add_argument("--replay-dir", type=Path, help="Write GHQNet training replays here")
    run.add_argument("--live", action="store_true", help="Print turns as they happen to stderr")
    args = parser.parse_args(argv)
    if hasattr(args, "handler"):
        return args.handler(args)
    if args.opening_turns < 0:
        run.error("--opening-turns must be nonnegative")
    if args.clock_ms and (args.turn_ms_a or args.turn_ms_b):
        run.error("--turn-ms-a and --turn-ms-b cannot be combined with --clock-ms")
    if args.increment_ms < 0 or (args.increment_ms and args.clock_ms is None):
        run.error("--increment-ms requires --clock-ms and must be nonnegative")
    try:
        bot_a = BotSpec.load(args.bot_a, args.params_a)
        bot_b = BotSpec.load(args.bot_b, args.params_b)
        if args.replay_dir:
            args.replay_dir.mkdir(parents=True, exist_ok=True)
        for i in range(args.games):
            result = play_game(bot_a, bot_b, game=i + 1, seed=args.seed + i, fen=args.fen,
                               opening_turns=args.opening_turns,
                               max_turns=args.max_turns, turn_ms=args.turn_ms, clock_ms=args.clock_ms,
                               turn_ms_a=args.turn_ms_a, turn_ms_b=args.turn_ms_b,
                               increment_ms=args.increment_ms, startup_ms=args.startup_ms,
                               replay_dir=args.replay_dir, live=args.live)
            print(json.dumps(result, ensure_ascii=False, allow_nan=False), flush=True)
    except (BotError, OSError, ValueError) as exc:
        run.error(str(exc))
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
