"""Play a GHQNet checkpoint and retain the search distribution for training."""
import hashlib

import torch

from ghqnet.bot import BotContext, Decision
from ghqnet.mcts import MCTS
from ghqnet.model import TorchEvaluator, load_checkpoint
from ghqnet.train import device_name
from ghqnet.value_targets import neural_search_settings


def create_bot(params, seed):
    torch.set_num_threads(1)
    device = device_name(params.get("device", "cpu"))
    # A generation can replace a checkpoint at the same path. Record which
    # weights actually played using the same open file for loading and hashing.
    digest = hashlib.sha256()
    with open(params["checkpoint"], "rb") as checkpoint:
        for chunk in iter(lambda: checkpoint.read(1024 * 1024), b""):
            digest.update(chunk)
        checkpoint.seek(0)
        model, _ = load_checkpoint(checkpoint, device)
    tree = MCTS(TorchEvaluator(model, device), seed=seed, simulations=params.get("simulations", 64))
    add_noise = params.get("add_noise", False)
    sample_turns = params.get("sample_turns", 0)

    def choose_move(ctx: BotContext):
        # Keep the configured simulation count for training. The referee
        # enforces the hard clock independently of the search.
        search = tree.search(ctx.board, add_noise=add_noise)
        policy = dict(zip(search.actions, search.policy))
        if ctx.turn <= sample_turns:
            move = ctx.rng.choices(search.actions, weights=search.policy, k=1)[0]
        else:
            move = max(policy, key=policy.get)
        return Decision(move, policy)

    choose_move.model_id = digest.hexdigest()
    choose_move.ghqnet_search = neural_search_settings(
        tree, add_noise=add_noise, temperature_turns=sample_turns)
    return choose_move
