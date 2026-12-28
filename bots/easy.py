"""Generation 3, Easy. Choose a promising action without planning ahead."""
from public.ghq_gen3 import create_bot as _create_bot


def create_bot(params, seed):
    return _create_bot({"difficulty": "easy"}, seed)
