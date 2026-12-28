"""Generation 3, Medium. Plan a whole turn without searching enemy replies."""
from public.ghq_gen3 import create_bot as _create_bot


def create_bot(params, seed):
    return _create_bot({"difficulty": "medium"}, seed)
