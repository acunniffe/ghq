"""Generate, qualify and freeze distinct policies before a tournament starts."""
import threading
import time

from . import codex, diversity, evaluation, shared, status
from .processes import parallel
from .sandbox import InvalidPolicy
from .selection import parents
from .storage import fingerprint, load_policy, read, save, snapshot, write


def _copy(root, target, base, reason, usage=None):
    folder = root / base["path"]
    extra = {k: base[k] for k in ("assignment", "positions") if k in base and reason == "failed-revision"}
    if base.get("shared"):
        extra["shared"] = base["shared"]
        shared.copy_hooks(folder, target, base["shared"])
    return snapshot(root, target, (folder / "policy.py").read_text(encoding="utf-8"),
                    (folder / "strategy.md").read_text(encoding="utf-8"), base["session"],
                    parent=base["path"], copied=reason, session_usage=usage or base["session_usage"], **extra)


def _next_call(folder, mode, base, assignment=None):
    """Recheck a pending answer before requesting another potentially billable turn."""
    attempts = sorted(folder.glob("attempt-*"))
    session = base["session"]
    prior = base.get("session_usage", {})
    diagnostic = ""
    if attempts:
        last = attempts[-1]
        marker = last / "call.json"
        if not marker.exists() and (last / "events.jsonl").exists():
            if (last / "request.json").exists():
                request = read(last / "request.json")
                codex.record(last, request["mode"], request["session"], 0)
        # A paused legacy fork can become a new independent slot during migration.
        # Keep its audit trail, but never reuse a prompt or a thread from the old assignment.
        if marker.exists() and read(last / "request.json").get("assignment") == assignment:
            call = read(marker)
            if not call["error"]:
                if not (last / "rejected.txt").exists():
                    return last, call
                mode, session = "resume", call["session"]
                prior = call["session_usage"]
                diagnostic = (last / "rejected.txt").read_text(encoding="utf-8")
            else:
                return folder / f"attempt-{len(attempts) + 1:04d}", read(last / "request.json")
    attempt = folder / f"attempt-{len(attempts) + 1:04d}"
    return attempt, dict(mode=mode, session=session, diagnostic=diagnostic, prior_usage=prior,
                         assignment=assignment)


def _author(root, directory, generation, bot, phase, base, sandbox, reserve, log, assignment, probes):
    target = directory / "bots" / bot
    mode = "resume" if phase == "revised" else "fork" if base["session"] else "new"
    if mode == "resume":
        feedback = (target / "feedback.md").read_text(encoding="utf-8")
    elif mode == "fork":
        feedback = (root / base["path"]).parent.joinpath("final-feedback.md").read_text(encoding="utf-8")
    else:
        feedback = ""
    instructions = codex.prompt(root / base["path"], generation, bot, phase, sandbox.config, feedback, assignment)
    attempts = target / "codex" / phase
    for retry in range(3):
        attempt, call = _next_call(attempts, mode, base, assignment)
        if "diagnostic" in call:
            prompt = instructions
            if call["diagnostic"]:
                prompt += "\nFix the following problem with your last attempt.\n" + call["diagnostic"]
            call.update(model=sandbox.config["model"], effort=sandbox.config["codex_effort"])
            save(attempt / "request.json", call)
            log(f'{bot} {phase} · Codex {call["mode"]} · attempt {int(attempt.name.split("-")[-1])}')
            call = codex.invoke(attempt, call["mode"], call["session"], call["model"],
                                prompt, sandbox.stop, call["effort"])
        if call["error"]:
            problem = call["error"]
            fatal = ("unauthorized", "authentication", "login", "quota", "usage limit",
                     "rate limit", "unexpected codex thread", "not logged in", "401", "429")
            if retry == 2 or any(word in problem.lower() for word in fatal):
                raise RuntimeError(f"{bot} Codex failure in {attempt}. {problem[-1200:]}")
            continue

        try:
            source, strategy = codex.response(attempt)
            manifest = None
            if sandbox.config.get("engine") and not assignment:
                source, manifest = shared.materialize(attempt, source, sandbox.config["engine"],
                                                      sandbox.config["params"])
            identity = fingerprint(source)
            candidate = attempt / "policy.py"
            if not manifest:
                write(candidate, source)
            if assignment:
                diversity.validate_source(source)
            sandbox.smoke(candidate)
            positions = probes.run(candidate) if assignment else None
            reserve(identity, bot, positions)
        except (InvalidPolicy, SyntaxError, UnicodeError, RecursionError, OverflowError) as exc:
            write(attempt / "rejected.txt", str(exc))
            log(f"{bot} {phase} · rejected · {str(exc).splitlines()[0][:180]}")
            continue
        extra = {}
        if manifest:
            shared.copy_hooks(attempt, target / phase, manifest)
            extra["shared"] = manifest
        return snapshot(root, target / phase, source, strategy, call["session"], parent=base["path"],
                        attempt=str(attempt.relative_to(root)), session_usage=call["session_usage"],
                        assignment=assignment, positions=positions, **extra)
    if phase == "revised":
        log(f"{bot} · keeping initial policy after three rejected revisions")
        return _copy(root, target / phase, base, "failed-revision", call["session_usage"])
    raise RuntimeError(f"Could not create a valid distinct {bot} after three attempts. See {attempts}")


def population(root, directory, generation, elites, sandbox, log, initial=None, *, explorers=None, probes=None):
    """Keep both copies of an elite's lineage while forking its children before any revisions."""
    config = sandbox.config
    phase = "revised" if initial else "initial"
    versions, pending, used = {}, [], set()
    explorers = explorers or {}
    if config.get("engine"):
        panels = read(directory / "opponents.json")
        used.update(load_policy(root, p["path"])["fingerprint"]
                    for panel in panels.values() for p in panel.values())
    peers = {f"{bot}/initial": initial[bot]["positions"] for bot in explorers} if initial else {}
    lock = threading.Lock()

    def reserve(identity, bot, positions):
        with lock:
            if identity in used:
                raise InvalidPolicy("Duplicate policy. Change the actual strategy or implementation.")
            if positions is not None:
                probes.compare(bot, positions, peers)
                peers[f"{bot}/{phase}"] = positions
            used.add(identity)

    parent_slots = config["elites"] if config.get("engine") else 0
    for bot, parent, carry in parents(config["population"], elites, explorers, parent_slots=parent_slots):
        base = initial[bot] if initial else load_policy(root, parent)
        used.add(base["fingerprint"])  # Also reserve the original for a possible revision fallback.
        folder = directory / "bots" / bot / phase
        if (folder / "policy.json").exists():
            version = load_policy(root, folder.relative_to(root))
            if version["parent"] != base["path"]:
                raise ValueError(f"Parent does not match saved policy in {folder}")
        elif carry and not initial:
            version = _copy(root, folder, base, "elite")
        else:
            pending.append((bot, base))
            continue
        versions[bot] = version
        if config.get("engine") and bot not in explorers:
            if version.get("shared", {}).get("engine_sha256") != config["engine"]["sha256"]:
                raise ValueError(f"Incompatible shared planner at {folder}")
        if bot in explorers and version.get("shared"):
            raise ValueError(f"Independent slot contains a shared planner at {folder}")
        if bot in explorers:
            if version.get("assignment") != explorers[bot]:
                raise ValueError(f"Independent assignment changed at {folder}")
            peers[f"{bot}/{phase}"] = version["positions"]
        used.add(version["fingerprint"])

    def generate(job):
        bot, base = job
        return bot, _author(root, directory, generation, bot, phase, base, sandbox, reserve, log,
                            explorers.get(bot), probes)

    def heartbeat():
        log(f'{phase} · {len(versions)}/{config["population"]} policies ready')
        for line in status.author_lines(directory, phase, time.time()):
            log(line)

    for bot, version in parallel(pending, generate, config["codex_workers"], sandbox.stop, heartbeat):
        versions[bot] = version
        usage = codex.usage(directory)
        log(f'{phase} · {len(versions)}/{config["population"]} policies · {bot} ready · '
            f'{usage.get("calls", 0)} calls · {usage.get("input_tokens", 0)} input / '
            f'{usage.get("output_tokens", 0)} output tokens')

    if len({info["fingerprint"] for info in versions.values()}) != config["population"]:
        raise ValueError("Population has duplicate policies")
    if len({info["session"] for info in versions.values()}) != config["population"]:
        raise ValueError("Population has duplicate author sessions")
    if explorers:
        differences = {bot: probes.compare(bot, versions[bot]["positions"], peers) for bot in explorers}
        evaluation.freeze(directory / f"diversity-{phase}.json", differences)
        for bot, counts in differences.items():
            log(f"{bot} · independent strategy · differs in at least {min(counts.values())}"
                f"/{len(diversity.OPENINGS)} positions")
    for bot, version in versions.items():
        lineage = {"initial": initial[bot], "revised": version} if initial else {"initial": version}
        save(directory / "bots" / bot / "lineage.json", lineage)
    return versions
