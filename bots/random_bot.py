"""A small seeded baseline. Set prefer_captures to favor immediate captures."""
from ghqnet.bot import BotContext


def choose_move(ctx: BotContext):
    moves = ctx.legal_moves
    if ctx.params.get("prefer_captures", False):
        moves = [move for move in moves if "x" in move] or moves
    return ctx.rng.choice(moves)
