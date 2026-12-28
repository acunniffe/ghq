"""Python bot interface and isolated, time-bounded local players."""
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import hashlib
import importlib.util
import multiprocessing
import os
from pathlib import Path
import random
import sys
import time
import traceback

from .rules import e
from .value_targets import validate_search_settings


@dataclass(frozen=True)
class BotContext:
    """A fresh, private board for this decision. The RNG persists for the game."""

    board: e.BaseBoard
    legal_moves: tuple[str, ...]
    params: dict
    seed: int
    rng: random.Random
    turn: int
    turn_moves: tuple[str, ...]
    last_turn_moves: tuple[str, ...]
    time_left_ms: float

    @property
    def player(self) -> str:
        return "RED" if self.board.turn == e.RED else "BLUE"


@dataclass(frozen=True)
class Decision:
    """Optionally record a search policy keyed by legal UCI, in addition to the action."""

    move: str | e.Move
    policy: dict[str, float] | None = None


@dataclass(frozen=True)
class BotSpec:
    path: Path
    params: dict
    source: bytes

    @classmethod
    def load(cls, path, params):
        path = Path(path).expanduser().resolve()
        if path.suffix != ".py" or not path.is_file():
            raise ValueError(f"Expected a Python bot file: {path}")
        return cls(path, params, path.read_bytes())

    def describe(self, seat, seed):
        return {"bot": seat, "path": str(self.path), "params": self.params,
                "sha256": hashlib.sha256(self.source).hexdigest(), "seed": seed}


class BotError(Exception):
    """A bot failed to initialize or respond."""


def _load_player(spec, seed):
    sys.path.insert(0, str(spec.path.parent))
    module_spec = importlib.util.spec_from_file_location("_ghq_player", spec.path)
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[module_spec.name] = module
    # Play the exact source we fingerprinted, even if the next generation is
    # already writing the same filename or a timestamp-based .pyc is stale.
    exec(compile(spec.source, str(spec.path), "exec"), module.__dict__)
    if hasattr(module, "create_bot"):
        choose = module.create_bot(spec.params, seed)
    else:
        choose = getattr(module, "choose_move", None)
    if not callable(choose):
        raise TypeError("Define choose_move(ctx) or create_bot(params, seed) returning a callable")
    return choose


def _decision(item):
    decision = item if isinstance(item, Decision) else Decision(item)
    move = decision.move
    if hasattr(move, "uci"):
        move = move.uci()
    if type(move) is not str:
        raise TypeError("Expected a UCI string, engine.Move or Decision")
    # Keep bot-defined objects (including array/tensor scalars) in the worker.
    policy = decision.policy
    if policy is not None:
        if not isinstance(policy, dict) or any(type(k) is not str for k in policy):
            raise TypeError("A policy must map UCI strings to probabilities")
        policy = {key: float(value) for key, value in policy.items()}
    return Decision(move, policy)


def _telemetry(choose):
    """Pass only bounded primitive search counters across the worker boundary."""
    stats = getattr(choose, "search_metrics", None)
    if stats is None:
        return None
    if type(stats) is not dict:
        raise TypeError("search_metrics must be a dictionary")
    clean = {}
    for key in ("engine", "policy", "termination"):
        if key in stats and type(stats[key]) is str:
            clean[key] = stats[key][:96]
    for key in ("nodes", "completed_depth", "candidate_turns", "cache_hits", "elapsed_ms"):
        value = stats.get(key)
        if type(value) in (int, float) and 0 <= value < 1e15:
            clean[key] = value
    for key in ("fallback", "selective"):
        if type(stats.get(key)) is bool:
            clean[key] = stats[key]
    return clean


def _worker(connection, spec, seed):
    # Keep prints (including native libraries writing fd 1) out of JSON stdout.
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    try:
        random.seed(seed)
        rng = random.Random(seed)
        choose = _load_player(spec, seed)
        model_id = getattr(choose, "model_id", "")
        if type(model_id) is not str or (model_id and not model_id.strip()):
            raise TypeError("model_id must be a string")
        info = {"model_id": model_id}
        if hasattr(choose, "ghqnet_search"):
            validate_search_settings(choose.ghqnet_search)
            info["search"] = dict(choose.ghqnet_search)
        connection.send((True, info))
        while True:
            try:
                state, legal, turn, played, previous, remaining = connection.recv()
            except EOFError:
                return
            ctx = BotContext(e.BaseBoard.deserialize(state), legal, spec.params, seed, rng,
                             turn, played, previous, remaining)
            reply = choose(ctx)
            plan = reply if isinstance(reply, (tuple, list)) else [reply]
            if not plan:
                raise ValueError("Got an empty turn plan")
            connection.send((True, ([_decision(item) for item in plan], _telemetry(choose))))
    except BaseException:
        # The runner may already have closed its end after a timeout.
        with suppress(OSError):
            connection.send((False, traceback.format_exc()))
    finally:
        connection.close()


class BotProcess:
    def __init__(self, connection):
        self.connection = connection
        self.model_id = ""
        self.last_search = None

    def _receive(self, deadline):
        if not self.connection.poll(max(0, deadline - time.monotonic())):
            raise TimeoutError
        try:
            ok, result = self.connection.recv()
        except (EOFError, OSError) as exc:
            raise BotError("Bot process exited without a reply") from exc
        if time.monotonic() >= deadline:
            raise TimeoutError
        if not ok:
            raise BotError(result.strip())
        return result

    def ready(self, deadline, path):
        try:
            info = self._receive(deadline)
            self.model_id = info["model_id"]
            return info
        except TimeoutError as exc:
            raise BotError(f"Timed out starting {path}") from exc
        except BotError as exc:
            raise BotError(f"Cannot start {path}: {exc}") from exc

    def choose(self, state, legal, turn, played, previous, remaining_ms):
        deadline = time.monotonic() + remaining_ms / 1000
        try:
            self.connection.send((state, legal, turn, played, previous, remaining_ms))
        except OSError as exc:
            raise BotError("Bot process exited before its turn") from exc
        moves, self.last_search = self._receive(deadline)
        return moves


@contextmanager
def start_bot(spec, seed):
    """Fresh interpreter per seat, including for two copies of the same bot."""
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(target=_worker, args=(child, spec, seed))
    process.start()
    child.close()
    try:
        yield BotProcess(parent)
    finally:
        parent.close()
        process.join(timeout=0.1)
        if process.is_alive():
            process.kill()
            process.join()
        process.close()
