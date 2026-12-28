"""Container entry point. Only a GHQ replay leaves the match sandbox."""
import json
from pathlib import Path
import shutil
import sys

from ghqnet.bot import BotSpec
from ghqnet.play import play_game


def main():
    options = json.load(sys.stdin)
    params = options.pop("params")
    a, b = (BotSpec.load(f"/bots/{seat}.py", params) for seat in ("A", "B"))
    result = play_game(a, b, **options, forfeit_startup=True, replay_dir="/tmp")
    with Path(result["replay"]).open("rb") as replay:
        shutil.copyfileobj(replay, sys.stdout.buffer)


if __name__ == "__main__":
    main()
