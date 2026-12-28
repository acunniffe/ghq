"""Develop reserves, control lanes and maintain connected infantry."""
from ghqnet.shared_search import Planner, base_evaluate, e


# Policy hooks
def network(board, color):
    troops = board.occupied_co[color] & (board.infantry | board.armored_infantry | board.airborne_infantry)
    safe = ~board.occupied & ~board.bombarded_co[not color]
    reach = 0
    links = 0
    for square in e.scan_forward(troops):
        reach |= e.BB_REGULAR_MOVES[square]
        links += (troops & e.BB_REGULAR_MOVES[square]).bit_count()
    return 8 * links + 5 * (reach & safe).bit_count() + 6 * board.bombarded_co[color].bit_count()


def evaluate(board, perspective):
    return base_evaluate(board, perspective) + network(board, perspective) - network(board, not perspective)


def priority(board, action, perspective):
    if action.to_square is None:
        return 0
    reach = e.BB_REGULAR_MOVES[action.to_square]
    return 13 * (reach & board.occupied_co[perspective]).bit_count() + 20 * (action.from_square is None)
# End hooks


def create_bot(params, seed):
    return Planner(evaluate, priority, "positional", params)
