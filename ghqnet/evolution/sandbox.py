"""Run the existing Python referee and both seats inside a disposable container."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid

from .processes import run
from .storage import ROOT, digest, encode, write

# Official multi-platform python:3.13-slim image. Keep the runner reproducible across resumes.
IMAGE = "python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f"
FILES = ("public/engine.py", "public/search.py", "ghqnet/__init__.py", "ghqnet/rules.py",
         "ghqnet/bot.py", "ghqnet/play.py", "ghqnet/data.py", "ghqnet/selfplay.py",
         "ghqnet/mcts.py", "ghqnet/value_targets.py", "ghqnet/evolution/__init__.py",
         "ghqnet/evolution/match.py")


class InvalidPolicy(ValueError):
    """The referee rejected a candidate. Its author may be able to fix it."""


def runtime_id(base=ROOT):
    return hashlib.sha256((IMAGE + "".join(digest(base / item) for item in FILES)).encode()).hexdigest()


def _sleep_offset():
    """Difference between clocks including and excluding suspend. Ignore wall-clock changes."""
    if hasattr(time, "CLOCK_BOOTTIME"):  # Linux
        continuous, awake = time.CLOCK_BOOTTIME, time.CLOCK_MONOTONIC
    elif hasattr(time, "CLOCK_UPTIME_RAW"):  # macOS
        continuous, awake = time.CLOCK_MONOTONIC_RAW, time.CLOCK_UPTIME_RAW
    else:
        return 0.0
    return time.clock_gettime(continuous) - time.clock_gettime(awake)


def preflight():
    if not shutil.which("docker"):
        raise RuntimeError("Install Docker to run isolated matches.")
    result = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"],
                            capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError("Docker is unavailable. Start Docker Desktop or the local Docker daemon.")


class DockerGames:
    def __init__(self, directory, config, stop, *, base=ROOT):
        self.runtime = Path(directory).resolve()
        self.config, self.stop = config, stop
        # Never mount the project, user home or the experiment directory into a game.
        self.runtime.chmod(0o755)
        for item in FILES:
            target = self.runtime / item
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(base / item, target)
            target.chmod(0o644)
            target.parent.chmod(0o755)
        if runtime_id(self.runtime) != config["runtime"]:
            raise ValueError("The match runtime changed. Restore it or start a new run.")

    def command(self, name, a, b):
        return ["docker", "run", "--rm", "-i", "--name", name, "--network", "none",
                "--read-only", "--user", "65534:65534", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--memory", "512m", "--cpus", "1",
                "--pids-limit", "32", "--tmpfs", "/tmp:rw,noexec,nosuid,size=96m",
                "-v", f"{self.runtime}:/app:ro", "-v", f"{a.resolve()}:/bots/A.py:ro",
                "-v", f"{b.resolve()}:/bots/B.py:ro", "-w", "/app",
                IMAGE, "python", "-B", "-m", "ghqnet.evolution.match"]

    def _run(self, a, b, options):
        name = f"ghq-{uuid.uuid4().hex}"
        command = self.command(name, a, b)
        # Include startup, image pull on the first invocation and cleanup outside the bot clocks.
        longest = max(options["turn_ms"], options.get("turn_ms_a") or 0, options.get("turn_ms_b") or 0)
        timeout = 180 + options["max_turns"] * (0.2 + longest / 1000)
        try:
            result = run(command, data=encode(options).encode(), stop=self.stop, timeout=timeout,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except BaseException:
            # Killing the client alone can leave an orphaned game on the Docker daemon.
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=15)
            raise
        if result.returncode:
            detail = result.stderr.decode(errors="replace")[-2000:]
            raise RuntimeError(f"Match container exited with {result.returncode}. {detail}")
        return result.stdout

    def play(self, a, b, options, *, replay=None, seats=None):
        options = dict(options)
        family = options.pop("opening_family", None)
        # Docker Desktop may charge the waking VM's delay to an arbitrary player.
        # Discard the entire fixture on host sleep, independent of the result.
        interruptions = []
        while True:
            before = _sleep_offset()
            output = self._run(a, b, options)
            slept = _sleep_offset() - before
            if slept < 1.0:
                break
            interruptions.append(round(slept, 3))

        first, _, samples = output.partition(b"\n")
        header = json.loads(first)
        game = header["metadata"]["game"]
        if family:
            game["opening_family"] = family
        if interruptions:
            game["sleep_retries_seconds"] = interruptions
        if game["seed"] != options["seed"] or samples.count(b"\n") != game["actions"]:
            raise ValueError("Incomplete match replay")
        for player in game["players"].values():
            source = {"A": a, "B": b}[player["bot"]]
            if player["sha256"] != digest(source):
                raise ValueError(f"Source changed during match for {source}")
            player["path"] = str(source)
        if replay is not None:
            game.update(replay=str(replay), seats=seats, fixture=replay.stem)
            # The header is also the per-game checkpoint. Never use a path supplied by a bot.
            write(replay, encode(header) + "\n" + samples.decode())
        return game

    def smoke(self, path):
        game = self.play(path, path, dict(params=self.config["params"], seed=self.config["seed"],
                                          game=1, max_turns=2, turn_ms=self.config["turn_ms"]))
        if game["status"] == "forfeit" or game["reason"] == "resign" or not game["actions"]:
            raise InvalidPolicy(f'{game["reason"]} during smoke test. {game.get("error", "")[-1800:]}')
        if self.config.get("engine"):
            # Check a developed position as well as the start. Exercise
            # shared hooks on sparse and compulsory-capture boards at startup.
            with tempfile.TemporaryDirectory(prefix="ghq-probe-") as tmp:
                candidate = path
                if (path.parent / "manifest.json").is_file():
                    from .shared import HOOK_PROBE
                    candidate = Path(tmp) / "probe.py"
                    write(candidate, path.read_text(encoding="utf-8") + HOOK_PROBE)
                    candidate.chmod(0o644)
                self.probe(candidate, self.config["seed"] + 10000, 12)

    def probe(self, path, seed, turns):
        """Compare resulting positions, so reordering the same actions earns no novelty."""
        options = dict(params=self.config["params"], seed=seed, game=1, max_turns=1,
                       opening_turns=turns, turn_ms=self.config["turn_ms"])
        game = self.play(path, path, options)
        if game["status"] == "forfeit" or game["reason"] == "resign" or not game["actions"]:
            raise InvalidPolicy(f'{game["reason"]} during position check. {game.get("error", "")[-1800:]}')
        return game["final_fen"]
