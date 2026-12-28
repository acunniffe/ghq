"""Small atomic checkpoints. A policy, game or generation has one commit marker."""
import ast
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def save(path, value):
    write(path, encode(value) + "\n")


def save_rows(path, rows):
    write(path, "".join(encode(row) + "\n" for row in rows))


@contextmanager
def run_lock(root):
    import fcntl

    with (root / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"Another trainer is using {root}") from None
        yield


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint(source):
    """Normalize syntax without importing or executing generated code."""
    tree = ast.parse(source, filename="policy.py")
    compile(tree, "policy.py", "exec")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                del node.body[0]
    return hashlib.sha256(ast.dump(tree).encode()).hexdigest()


def snapshot(root, directory, source, strategy, session, parent=None, **extra):
    """Commit a standalone source version. Its relative directory identifies it across generations."""
    write(directory / "policy.py", source)
    write(directory / "strategy.md", strategy.strip() + "\n")
    info = dict(path=str(directory.relative_to(root)), session=session, parent=parent,
                sha256=digest(directory / "policy.py"), fingerprint=fingerprint(source), **extra)
    save(directory / "policy.json", info)
    return info


def load_policy(root, relative):
    directory = root / relative
    info = read(directory / "policy.json")
    if info["path"] != str(relative) or digest(directory / "policy.py") != info["sha256"]:
        raise ValueError(f"Policy snapshot changed at {directory}")
    if info.get("shared"):
        from .shared import verify
        verify(directory, info["shared"])
    return info
