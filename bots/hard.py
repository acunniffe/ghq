"""Generation 3, Hard. Use revised Bot 08 with its original tournament clock."""
from public.ghq_gen3 import create_bot as _create_bot


def create_bot(params, seed):
    return _create_bot({"difficulty": "hard"}, seed)
