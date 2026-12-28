"""Attack with coordinated infantry and overlapping batteries."""
from ghqnet.shared_search import Planner, base_evaluate, e


# Policy hooks
def evaluate(board, perspective):
    me, them = board.occupied_co[perspective], board.occupied_co[not perspective]
    king = e.msb(them & board.hq)
    ring = e.BB_REGULAR_MOVES[king]
    near = me & (board.infantry | board.armored_infantry | board.airborne_infantry)
    pressure = 57 * (ring & near).bit_count() + 26 * (ring & board.bombarded_co[perspective]).bit_count()
    return base_evaluate(board, perspective) + pressure + 93 * bool(them & board.hq & board.bombarded_co[perspective])


def priority(board, action, perspective):
    enemy = e.msb(board.hq & board.occupied_co[not perspective])
    destination = action.to_square
    if destination is None:
        return 0
    return 16 * (4 - e.square_distance(destination, enemy)) + 55 * (action.capture_preference is not None)
# End hooks


def create_bot(params, seed):
    return Planner(evaluate, priority, "attacker", params)
