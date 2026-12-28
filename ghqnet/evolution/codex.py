"""One durable Codex conversation per policy author, with explicit forks for descendants."""
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess

from .processes import run
from . import shared
from .sandbox import InvalidPolicy
from .storage import ROOT, encode, read, save, write

PROMPTS = Path(__file__).parent / "prompts"
DEFAULT_MODEL = "gpt-6.3-astra"
DEFAULT_EFFORT = "xhigh"
AUTHOR_TIMEOUT = 3600
DIRECTIONS = (
    "Coordinate early attacks on the enemy HQ.",
    "Prevent immediate and next-turn HQ threats.",
    "Improve artillery placement, orientation and bombardment.",
    "Develop supported infantry and exploit free captures.",
    "Improve material evaluation and deployment from reserves.",
    "Preserve mobility and control important squares.",
    "Look for forcing tactical sequences within each turn.",
    "Explore efficient deeper search and time management.",
    "Anticipate the opponent's strongest reply.",
    "Try an unconventional alternative to the seed's main strategic assumption.",
)
SCORING_DIRECTIONS = DIRECTIONS[:6] + (
    "Reward infantry and artillery combinations that force a concession.",
    "Simplify costly scoring terms to leave time for more completed search depths.",
    "Penalize positions with few safe replies to the opponent's strongest threat.",
    "Try an unconventional risk tradeoff that still protects the HQ.",
)


def preflight():
    if not shutil.which("codex"):
        raise RuntimeError("Install the Codex CLI with support for exec resume and exec fork.")
    for command in (["exec", "resume", "--help"], ["exec", "fork", "--help"]):
        result = subprocess.run(["codex", *command], capture_output=True, timeout=20)
        if result.returncode or b"--output-schema" not in result.stdout:
            raise RuntimeError("Update Codex CLI to a version supporting structured exec resume and fork.")
    if not os.environ.get("CODEX_API_KEY"):
        status = subprocess.run(["codex", "login", "status"], capture_output=True, timeout=20)
        if status.returncode:
            raise RuntimeError("Sign in with 'codex login' before starting the trainer.")


def prompt(base, generation, bot, phase, config, feedback, explorer=None):
    index = int(bot.split("-")[1]) - 1
    objective = DIRECTIONS[(index + generation - 1) % len(DIRECTIONS)]
    if config.get("engine") and not explorer:
        style = shared.PROFILES[index % len(shared.PROFILES)]
        objective = SCORING_DIRECTIONS[(index + generation - 1) % len(SCORING_DIRECTIONS)]
        parent = base / "hooks.py"
        context = parent.read_text(encoding="utf-8") if parent.exists() else shared.profile_source(style)
        task = ("Identify a concrete weakness in your own games and improve your policy."
                if phase == "revised" else f"Create a distinct {style} variant. {objective}")
        return f"""{(PROMPTS / 'shared.md').read_text(encoding='utf-8')}

Generation {generation} / {bot} / {phase}
Frozen engine {config["engine"]["version"]} · {config["turn_ms"]} ms/turn.
Allowed built-ins · {", ".join(sorted(shared.BUILTINS))}.
{task} Play well against different opponents and openings.
Qualification also requires strong results against earlier bots.

Reference hooks
{context}

{feedback}
"""
    if phase == "revised":
        task = ("Review your tournament results below. Identify a concrete weakness, explain it using "
                "the games, and improve your policy. Preserve the strengths of your existing approach.")
    else:
        task = f"Create an independent variant of the supplied policy. Focus on this goal. {objective}"
    if explorer:
        if phase == "initial":
            task = "Start from scratch. You have a new conversation and no inherited implementation."
        task += f"""
Independent strategy assignment: {explorer}
Build and keep this distinct decision procedure in both rounds. Implement your own
move selection. Do not access, copy or delegate to ghqnet.shared_search, cpu.analyze_json or cpu._Search. Explain the
mechanism and its tradeoffs in your strategy. The trainer checks whether your
completed turns produce different board positions from the baselines and other
independent strategies. Parameter tweaks, arbitrary randomness, move reordering
and cosmetic rewrites are insufficient. Play to win."""
    context = ""
    if not explorer or phase == "revised":
        context = f"""Previous strategy
{(base / 'strategy.md').read_text(encoding='utf-8')}

Starting policy
```python
{(base / 'policy.py').read_text(encoding='utf-8')}
```"""
    return f"""{(PROMPTS / 'author.md').read_text(encoding='utf-8')}

Generation {generation} / {bot} / {phase}
{task}
Turn budget {config['turn_ms']} ms. Cutoff {config['max_turns']} player turns.
Fixed ctx.params = {encode(config['params'])}

Play well across unfamiliar opponents and openings. Revised policies must also
qualify against older policies. A separate unseen test determines promotion.
Never specialize to bot IDs, seeds, test positions, or individual opponents.

{context}

{feedback}
"""


def command(mode, session, model, attempt, effort=DEFAULT_EFFORT):
    args = ["codex", "exec", "--sandbox", "read-only"]
    if mode != "new":
        args.append(mode)
    args.extend(["--model", model or DEFAULT_MODEL, "-c", f"model_reasoning_effort={encode(effort)}"])
    args.extend(["--json", "--output-schema", str(PROMPTS / "policy.schema.json"),
                 "--output-last-message", str(attempt / "response.json")])
    if mode != "new":
        args.append(session)
    return [*args, "-"]


def _events(path):
    session, usage, errors, complete, message = None, {}, [], False, None
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            kind = event.get("type")
            if kind == "thread.started":
                session = event.get("thread_id")
            elif kind == "item.completed" and event.get("item", {}).get("type") == "agent_message":
                message = event["item"].get("text")
            elif kind == "turn.completed":
                complete = True
                usage = {k: v for k, v in (event.get("usage") or {}).items() if type(v) is int}
            elif kind in ("error", "turn.failed"):
                errors.append(str(event.get("message") or event.get("error")))
    return session, usage, errors, complete, message


def invoke(attempt, mode, session, model, instructions, stop, effort=DEFAULT_EFFORT):
    attempt.mkdir(parents=True, exist_ok=True)
    write(attempt / "prompt.md", instructions)
    args = command(mode, session, model, attempt, effort)
    with (attempt / "events.jsonl").open("wb") as out, (attempt / "stderr.log").open("wb") as err:
        try:
            result = run(args, data=instructions.encode(), stop=stop, timeout=AUTHOR_TIMEOUT,
                         stdout=out, stderr=err, cwd=ROOT)
            status = result.returncode
        except subprocess.TimeoutExpired:
            status = -1
            err.write(f"Codex timed out after {AUTHOR_TIMEOUT} seconds".encode())
    return record(attempt, mode, session, status)


def record(attempt, mode, session, status):
    """Also recover completed calls if interrupted between CLI exit and the metadata write."""
    sid, usage, errors, complete, message = _events(attempt / "events.jsonl")
    # The CLI reports thread totals, including the parent history in a new fork.
    request = attempt / "request.json"
    previous = read(request).get("prior_usage", {}) if request.exists() else {}
    delta = {key: value - previous.get(key, 0) if value >= previous.get(key, 0) else value
             for key, value in usage.items()}
    problem = None
    if not complete:
        problem = "\n".join(errors) or (attempt / "stderr.log").read_text(errors="replace")[-1500:]
        problem = problem or f"Codex did not complete the turn (exit {status})"
    elif not sid or (mode == "resume" and sid != session) or (mode == "fork" and sid == session):
        problem = f"Unexpected Codex thread ID for {mode}. Verify Codex CLI session support."
    elif message:
        # turn.completed can reach disk before the CLI writes --output-last-message.
        path = attempt / "response.json"
        if not path.exists() or not path.stat().st_size:
            write(path, message)
    call = dict(mode=mode, from_session=session, session=sid, usage=delta, session_usage=usage,
                status=status, error=problem)
    save(attempt / "call.json", call)
    return call


def response(attempt):
    try:
        answer = read(attempt / "response.json")
    except (ValueError, FileNotFoundError) as exc:
        raise InvalidPolicy(f"Missing or malformed structured response. {exc}") from exc
    if not isinstance(answer, dict) or not all(isinstance(answer.get(k), str) and answer[k].strip()
                                              for k in ("source", "strategy")):
        raise InvalidPolicy("Return nonempty source and strategy strings.")
    return answer["source"].rstrip() + "\n", answer["strategy"]


def usage(directory):
    total = Counter()
    for path in directory.glob("bots/*/codex/*/*/call.json"):
        total["calls"] += 1
        total.update(read(path)["usage"])
    return dict(total)
