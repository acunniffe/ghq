#!/usr/bin/env python3
"""Offline Codex CLI double. Emits a distinct deterministic legal-move selector per slot."""
import json
import os
from pathlib import Path
import re
import sys
import uuid

args = sys.argv[1:]
if "--help" in args or args == ["login", "status"]:
    print("Offline fixture --output-schema")
    sys.exit(0)

assert args[0:3] == ["exec", "--sandbox", "read-only"]
assert "--json" in args and args[-1] == "-"
assert json.loads(Path(args[args.index("--output-schema") + 1]).read_text())["required"] == ["source", "strategy"]
answer = Path(args[args.index("--output-last-message") + 1])
request = json.loads((answer.parent / "request.json").read_text())
assert args[args.index("--model") + 1] == request["model"]
assert args[args.index("-c") + 1] == 'model_reasoning_effort=' + json.dumps(request["effort"])
instructions = sys.stdin.read()
gen, slot, phase = re.search(r"Generation (\d+) / bot-(\d+) / (initial|revised)", instructions).groups()
if phase == "revised":
    assert "resume" in args and f"# Results for bot-{slot}" in instructions
if "fork" in args:
    assert "# Results for bot-" in instructions and phase == "initial"
session = args[-2] if "resume" in args else str(uuid.uuid4())
print(json.dumps({"type": "thread.started", "thread_id": session}))
fault = os.environ.get("FAKE_AUTHOR_FAILURE", "")
if fault == "auth":
    print(json.dumps({"type": "turn.failed", "error": {"message": "Authentication failed"}}))
    sys.exit(1)
index = int(gen) * 1000 + int(slot) * 2 + (phase == "revised")
source = f"def choose_move(ctx):\n    return ctx.legal_moves[{index} % len(ctx.legal_moves)]\n"
if "Frozen engine shared-" in instructions:
    assert "Reference hooks" in instructions
    assert int(slot) < 8
    source = (f"def evaluate(board, perspective):\n    return base_evaluate(board, perspective) + {index}\n"
              "def priority(board, action, perspective):\n    return 0\n")
if fault == "retry" and answer.parent.name == "attempt-0001":
    source = "def invalid syntax"
elif fault == "duplicate":
    source = "def choose_move(ctx): return ctx.legal_moves[0]"
elif fault == "bad-revision" and phase == "revised":
    source = "def choose_move(ctx): return 'bad'"
elif fault == "invalid-json" and answer.parent.name == "attempt-0001":
    answer.write_text("not-json")
if not answer.exists():
    answer.write_text(json.dumps({"source": source, "strategy": f"Select index {index}"}))
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": answer.read_text()}}))
prior = request["prior_usage"]
usage = {"input_tokens": 12 + prior.get("input_tokens", 0),
         "output_tokens": 4 + prior.get("output_tokens", 0)}
print(json.dumps({"type": "turn.completed", "usage": usage}))
