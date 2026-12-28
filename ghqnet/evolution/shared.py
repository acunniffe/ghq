"""Pin a classical planner and package scoring hooks without importing author code."""
import ast
import hashlib
import json
from pathlib import Path
import textwrap

from ..rules import e
from .sandbox import InvalidPolicy
from .storage import ROOT, digest, fingerprint, read, save, write


ENGINE = ROOT / "ghqnet/shared_search.py"
VERSIONS = ("shared-1", "shared-2")
PROFILES = ("attacker", "counterattack", "positional")
PROFILE_DIR = ROOT / "bots/shared"
MARKER = "\n\n# Frozen policy hooks\n"
BUILTINS = {"abs", "all", "any", "bool", "dict", "enumerate", "float", "frozenset", "int",
            "len", "list", "max", "min", "range", "round", "set", "sorted", "sum", "tuple", "zip"}
HELPERS = {"base_evaluate", "e", "math"}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def engine_source(version):
    if version not in VERSIONS:
        raise ValueError(f"Unknown shared search version {version}")
    source = ENGINE.read_text(encoding="utf-8")
    name = 'ENGINE_VERSION = "shared-2"'
    if source.count(name) != 1:
        raise ValueError("Check the canonical shared search version")
    return source.replace(name, f'ENGINE_VERSION = "{version}"')


def identity(version):
    return dict(version=version, sha256=sha(engine_source(version)),
                rules_sha256=digest(ROOT / "public/engine.py"), geometry_sha256=digest(ROOT / "public/search.py"))


def profile_source(profile):
    if profile not in PROFILES:
        raise ValueError(f"Unknown profile {profile}")
    src = (PROFILE_DIR / f"{profile}.py").read_text(encoding="utf-8")
    return src.split("# Policy hooks\n", 1)[1].split("# End hooks", 1)[0].strip() + "\n"


def validate(hooks):
    """Restrict shared slots to side-effect-free scoring code. Docker remains the isolation boundary."""
    tree = ast.parse(hooks, filename="hooks.py")
    functions = {}
    assigned = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            if node.name in functions or node.decorator_list:
                raise InvalidPolicy("Use plain functions with unique names")
            functions[node.name] = node
        elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
            try:
                ast.literal_eval(node.value)
            except ValueError:
                raise InvalidPolicy("Only literal constants may be assigned at module scope") from None
        elif not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                  and isinstance(node.value.value, str)):
            raise InvalidPolicy("Supply only evaluate and priority hooks, scoring helpers and constants. No imports.")
    for name, expected in (("evaluate", 2), ("priority", 3)):
        fn = functions.get(name)
        if (not fn or len(fn.args.args) != expected or fn.args.vararg or fn.args.kwarg
                or fn.args.posonlyargs or fn.args.kwonlyargs or fn.args.defaults):
            raise InvalidPolicy("Define evaluate(board, perspective) and priority(board, action, perspective)")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef, ast.Global, ast.Nonlocal,
                             ast.AsyncFunctionDef, ast.Delete, ast.While, ast.Try, ast.With)):
            raise InvalidPolicy("Shared policies must only score positions and legal actions")
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            assigned.add(node.id)
        if isinstance(node, ast.arg):
            assigned.add(node.arg)
        if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, ast.Store):
            raise InvalidPolicy("Do not mutate game state or persistent data")
        if isinstance(node, ast.Attribute):
            if (node.attr.startswith("_") or node.attr.startswith(("generate_", "set_", "remove_", "clear_"))
                    or node.attr in {"push", "pop", "append", "extend", "add", "remove", "update",
                                     "insert", "discard", "clear", "sort", "reverse", "move_stack",
                                     "BaseBoard", "Move", "outcome", "is_legal", "copy", "serialize"}):
                raise InvalidPolicy(f"Scoring hooks cannot access {node.attr}. Planning belongs to the engine.")
    allowed = set(functions) | assigned | HELPERS | BUILTINS
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id not in allowed:
            raise InvalidPolicy(f"Unknown policy name {node.id}. Use only e, math, base_evaluate and pure helpers.")
    return fingerprint(hooks)


def bundle(hooks, engine, params):
    """Return a portable Python bot and a manifest covering both source and fixed settings."""
    policy_id = validate(hooks)
    pinned = engine_source(engine["version"])
    if engine != identity(engine["version"]):
        raise ValueError("The pinned planner or rules changed. Restore the version or start a separate run.")
    source = pinned + MARKER + "def _policy_hooks():\n" + textwrap.indent(hooks.strip(), "    ")
    source += ('\n    return evaluate, priority\n\n\n'
               'def create_bot(params, seed):\n'
               '    evaluate, priority = _policy_hooks()\n'
               f'    return Planner(evaluate, priority, "{policy_id}", params)\n')
    compile(source, "policy.py", "exec")
    manifest = dict(engine=engine["version"], engine_sha256=engine["sha256"],
                    rules_sha256=engine["rules_sha256"], geometry_sha256=engine["geometry_sha256"],
                    policy_sha256=sha(hooks), policy_id=policy_id, params=params,
                    params_sha256=sha(json.dumps(params, sort_keys=True, allow_nan=False)),
                    combined_sha256=sha(source))
    return source, manifest


def materialize(folder, hooks, engine, params):
    source, manifest = bundle(hooks, engine, params)
    write(folder / "hooks.py", hooks)
    write(folder / "policy.py", source)
    save(folder / "manifest.json", manifest)
    return source, manifest


def verify(folder, manifest):
    """Validate saved bytes even when checking an older release."""
    source = (folder / "policy.py").read_text(encoding="utf-8")
    engine, sep, _ = source.partition(MARKER)
    if (not sep or read(folder / "manifest.json") != manifest or sha(engine) != manifest["engine_sha256"]
            or digest(folder / "hooks.py") != manifest["policy_sha256"]
            or sha(json.dumps(manifest["params"], sort_keys=True, allow_nan=False)) != manifest["params_sha256"]
            or sha(source) != manifest["combined_sha256"]):
        raise ValueError(f"Shared policy manifest mismatch at {folder}")


def copy_hooks(source, target, manifest):
    verify(source, manifest)
    write(target / "hooks.py", (source / "hooks.py").read_text(encoding="utf-8"))
    save(target / "manifest.json", manifest)


# Appended only to a disposable probe inside the match container. Running
# these checks here would import untrusted policy code into the trainer.
HOOK_PROBE = """
_create_player = create_bot

def create_bot(params, seed):
    def check(fn, *args):
        first = fn(*args)
        if not isinstance(first, (int, float)) or not math.isfinite(first):
            raise ValueError(fn.__name__ + " must return a finite number")
        if fn(*args) != first:
            raise ValueError(fn.__name__ + " changed its answer for the same position")

    evaluate, priority = _policy_hooks()
    for fen in (e.STARTING_FEN, "7q/8/8/8/8/8/8/Q7 - - r",
                "7q/8/8/8/8/2IiI3/2r←I4/Q7 - - r", "8/8/8/8/8/8/7r↓/q6Q - - b"):
        board = e.BaseBoard(fen)
        before = board.serialize()
        for side in (e.RED, e.BLUE):
            check(evaluate, board, side)
        for move in board.generate_legal_moves():
            action = move.uci()
            check(priority, board, move, board.turn)
            if action != move.uci():
                raise ValueError("priority changed the legal action")
        if before != board.serialize():
            raise ValueError("Policy hooks changed the board")
    return _create_player(params, seed)
"""


def history_settings(root):
    """Pin the old experiment at a completed generation. No need for its author threads."""
    state = read(root / "state.json")
    through = state["completed"]
    if not through:
        raise ValueError("Choose historical opponents from a completed generation")
    return dict(source=str(root), through=through,
                summaries=[digest(root / f"generation-{n:04d}/summary.json") for n in range(1, through + 1)])


def import_history(root, history):
    """Copy candidate sources only. Never rewrite older bots with the shared planner."""
    from . import evaluation, openings
    from .storage import load_policy, snapshot

    other = Path(history["source"])
    through = history["through"]
    index = []
    seen = set()
    for n, expected in enumerate(history["summaries"], 1):
        name = f"generation-{n:04d}"
        file = other / name / "summary.json"
        if digest(file) != expected:
            raise ValueError(f"Historical summary changed at {file}")
        summary = read(file)
        for rank, row in enumerate(summary["leaderboard"], 1):
            path = f'{name}/bots/{row["bot"]}/revised'
            old = load_policy(other, path)
            title = path == summary["champion"]
            if rank > 5 and not (title or old.get("assignment")):
                continue
            if old["fingerprint"] in seen or row["forfeits"]:
                continue
            seen.add(old["fingerprint"])
            dest = root / f'prior-{n:04d}/bots/{row["bot"]}/revised'
            src = (other / path / "policy.py").read_text(encoding="utf-8")
            saved = snapshot(root, dest, src, f"Frozen historical opponent from {path}", None,
                             historical=path, independent=bool(old.get("assignment")))
            if saved["sha256"] != old["sha256"]:
                raise ValueError("Historical source changed during snapshot")
            index.append(dict(number=n, path=saved["path"], sha256=saved["sha256"],
                              champion=title, independent=bool(old.get("assignment"))))
    if not index:
        raise ValueError("No playable archived opponents")
    evaluation.freeze(root / "prior.json", index)
    # Keep separate pools of prior replay positions for each use. Reserve the
    # earliest withheld examples for the standalone engine comparison.
    pools = {}
    used = set()
    for stage in ("holdout", "archive", "tournament-01"):
        pool = []
        for i, state in enumerate(openings.tactical_states(other, through, stage)):
            if stage == "holdout" and i < 16:
                continue
            fen = e.BaseBoard.deserialize(state).board_fen()
            if fen not in used:
                used.add(fen)
                pool.append(state)
            if len(pool) >= (300 if stage == "tournament-01" else 160):
                break
        pools[stage] = pool
    evaluation.freeze(root / "tactical.json", pools)


def verify_run(root, config):
    engine = config["engine"]
    if config["profiles"] != {name: sha(profile_source(name)) for name in PROFILES}:
        raise ValueError("Reference profiles changed during training")
    if (identity(engine["version"]) != engine
            or digest(root / "engine.py") != engine["sha256"]):
        raise ValueError("The shared engine changed. Resume with its pinned version or start a separate experiment.")
    if config.get("history"):
        from .storage import load_policy
        for filename in ("prior.json", "tactical.json"):
            if digest(root / filename) != config["history"][filename]:
                raise ValueError(f"Frozen historical data changed in {filename}")
        for old in read(root / "prior.json"):
            if load_policy(root, old["path"])["sha256"] != old["sha256"]:
                raise ValueError("Historical opponent changed")
