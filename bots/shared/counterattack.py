"""Protect escape routes and punish unescorted advances."""
from ghqnet.shared_search import Planner, base_evaluate, e


# Policy hooks
def evaluate(board, perspective):
    own, enemy = board.occupied_co[perspective], board.occupied_co[not perspective]
    ring = e.BB_REGULAR_MOVES[e.msb(own & board.hq)]
    danger = board.bombarded_co[not perspective]
    exits = (ring & ~board.occupied & ~danger).bit_count()
    support = (ring & own & (board.infantry | board.armored_infantry)).bit_count()
    theft = (enemy & board.bombarded_co[perspective]).bit_count()
    return (base_evaluate(board, perspective) + 27 * min(3, exits) + 23 * support
            - 55 * (ring & danger).bit_count() - 77 * (own & danger).bit_count() + 34 * theft)


def priority(board, action, perspective):
    home = e.msb(board.occupied_co[perspective] & board.hq)
    score = 0
    if action.capture_preference is not None:
        score += 70
    if action.from_square is not None and (1 << action.from_square) & board.bombarded_co[not perspective]:
        score += 95
    if action.to_square is not None and e.square_distance(home, action.to_square) <= 2:
        score += 18
    return score
# End hooks


def create_bot(params, seed):
    return Planner(evaluate, priority, "counterattack", params)
