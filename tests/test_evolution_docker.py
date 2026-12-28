"""Opt-in real container checks. No author requests leave the machine."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

from ghqnet.data import read_replay
from ghqnet.evolution import elo, openings, runner, shared
from ghqnet.evolution.sandbox import DockerGames, InvalidPolicy, runtime_id
from ghqnet.evolution.storage import ROOT, read


@unittest.skipUnless(os.environ.get("GHQ_TEST_DOCKER") == "1", "Set GHQ_TEST_DOCKER=1 for Docker integration")
class DockerEvolutionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ghq evolution ")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.env = dict(os.environ, PATH=str(self.folder) + os.pathsep + os.environ["PATH"])
        fake = self.folder / "codex"
        shutil.copyfile(ROOT / "tests/fixtures/evolution_codex.py", fake)
        fake.chmod(0o755)

    def test_difficulty_seeds_in_match_container(self):
        runtime = self.folder / "runtime"
        runtime.mkdir()
        games = DockerGames(runtime, dict(params={}, seed=4243, turn_ms=1000,
                                          runtime=runtime_id(), engine=shared.identity("shared-2")),
                            threading.Event())
        for level in ("easy", "medium", "hard"):
            with self.subTest(level=level):
                policy = self.folder / f"{level}.py"
                policy.write_text(runner.seed_source(ROOT / "bots" / policy.name))
                games.smoke(policy)

    def test_isolation_and_qualification(self):
        runtime = self.folder / "runtime"
        runtime.mkdir()
        games = DockerGames(runtime, dict(params={}, seed=1, turn_ms=400, runtime=runtime_id()),
                            threading.Event())
        probe = self.folder / "probe.py"
        probe.write_text("""
import os, socket
from pathlib import Path
assert os.geteuid() != 0
assert not Path('/proc/net/route').read_text().splitlines()[1:]
# Docker Desktop can expose inactive tunnel devices even with --network none.
for _, interface in socket.if_nameindex():
    flags = int(Path('/sys/class/net', interface, 'flags').read_text(), 16)
    assert interface == 'lo' or not (flags & 1)
assert 'CODEX_API_KEY' not in os.environ and 'OPENAI_API_KEY' not in os.environ
assert not Path('/var/run/docker.sock').exists()
for path in [__file__, '/app/public/engine.py', '/app/ghqnet/play.py', '/new.txt']:
    try:
        Path(path).write_text('unexpected')
    except OSError:
        continue
    raise RuntimeError(path)
def choose_move(ctx):
    return ctx.rng.choice(ctx.legal_moves)
""")
        games.smoke(probe)
        for source, message in [
            ("raise RuntimeError('loading')", "bot-error"),
            ("def choose_move(ctx): return 'invalid'", "illegal-move"),
            ("def choose_move(ctx):\n    while True: pass", "timeout"),
            ("def choose_move(ctx): return 'resign'", "resign"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(InvalidPolicy, message):
                probe.write_text(source)
                games.smoke(probe)

    def test_real_referee_two_generations(self):
        run = self.folder / "experiment"
        cmd = [sys.executable, "-B", ROOT / "play-ghq", "evolve", "--start-policy", ROOT / "bots/random_bot.py",
               "--generations", "2", "--population", "3", "--elites", "1", "--output", run,
               "--max-turns", "3", "--game-workers", "3", "--params", '{"prefer_captures":true}']
        proc = subprocess.run(cmd, cwd=self.folder, env=self.env, capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        summaries = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([s["usage"]["calls"] for s in summaries], [6, 6 - len(summaries[0]["elites"])])
        self.assertEqual(read(run / "state.json")["status"], "complete")
        ratings = elo.snapshot(run)
        self.assertEqual(len(list(run.glob("generation-*/*/replays/*.jsonl"))), ratings["played"])
        self.assertEqual(ratings["generations"][0]["archive"]["played"], 12)
        self.assertGreaterEqual(ratings["generations"][1]["archive"]["played"], 12)
        for directory in sorted(run.glob("generation-*")):
            for phase in ("initial", "revised"):
                checks = read(directory / f"diversity-{phase}.json")
                self.assertEqual(len(checks), 2)
                self.assertTrue(all(min(record.values()) >= 4 for record in checks.values()))
            played = [json.loads(line) for line in (directory / "tournament-01/results.jsonl").read_text().splitlines()]
            self.assertEqual(len(played), 6)
            for a, b in zip(played[::2], played[1::2]):
                self.assertEqual(a["starting_fen"], b["starting_fen"])
                self.assertEqual(a["players"]["RED"]["sha256"], b["players"]["BLUE"]["sha256"])
                self.assertEqual(len(read_replay(a["replay"])), a["actions"])
                with open(a["replay"]) as stream:
                    self.assertEqual(json.loads(next(stream))["metadata"]["game"], a)
        params = json.dumps(read(run / "champion.json")["params"])
        check = subprocess.run([sys.executable, ROOT / "play-ghq", "run", run / "champion.py", params,
                                ROOT / "bots/random_bot.py", "{}", "--max-turns", "2"],
                               cwd=self.folder, capture_output=True, text=True, timeout=20)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertNotEqual(json.loads(check.stdout)["status"], "forfeit")

    def test_shared_hooks_and_tactical_position_in_container(self):
        runtime = self.folder / "runtime"
        runtime.mkdir()
        params = {"node_budget": 100}
        engine = shared.identity("shared-2")
        games = DockerGames(runtime, dict(params=params, seed=42, turn_ms=1000, runtime=runtime_id(),
                                          engine=engine), threading.Event())
        for name in shared.PROFILES[:2]:
            shared.materialize(self.folder / name, shared.profile_source(name), engine, params)
        a, b = (self.folder / name / "policy.py" for name in shared.PROFILES[:2])
        games.smoke(a)
        from ghqnet.rules import e
        state = e.BaseBoard("7q/8/8/8/8/2IiI3/2r←I4/Q7 - - r").serialize()
        position = openings.opening("tactical", 42, state)
        options = dict(game=2, seed=43, params=params, turn_ms=1000, turn_ms_a=250,
                       max_turns=2, opening_family="tactical", **openings.arguments(position))
        path = self.folder / "position.jsonl"
        row = games.play(a, b, options, replay=path, seats={"A": "left", "B": "right"})
        openings.verify(row, position)
        self.assertNotEqual(row["status"], "forfeit")
        self.assertEqual(row["players"]["BLUE"]["turn_ms"], 250)
        self.assertTrue(row["trajectory"][0]["search"])
        with path.open() as stream:
            self.assertEqual(row, json.loads(next(stream))["metadata"]["game"])
        bad = """def evaluate(board, perspective):
    return 0 if board.infantry else float('nan')
def priority(board, action, perspective):
    return 0
"""
        shared.materialize(self.folder / "bad", bad, engine, params)
        with self.assertRaisesRegex(InvalidPolicy, "finite"):
            games.smoke(self.folder / "bad" / "policy.py")
