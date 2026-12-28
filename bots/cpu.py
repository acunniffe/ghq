"""Play the coordinated-turn search used by GHQ's position analysis panel."""
import json

from ghqnet.bot import BotContext
from ghqnet.rules import cpu


def choose_move(ctx: BotContext):
    options = {"time_ms": 300, "max_depth": 1, "beam_width": 4, **ctx.params}
    # Leave room for the final evaluation and delivery before the hard clock.
    options["time_ms"] = min(options["time_ms"], ctx.time_left_ms * 0.9)
    analysis = cpu.analyze_json(ctx.board.serialize(), multi_pv=1, **options)
    return json.loads(analysis)["turnMoves"]


choose_move.model_id = cpu.ENGINE_VERSION
