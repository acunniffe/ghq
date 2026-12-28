"""Read-only Elo reports from the same files used for tournament recovery."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ghqnet.evolution import elo, elo_report
from ghqnet.evolution.storage import save, save_rows
from ghqnet.evolution.tournament import schedule
from ghqnet.play import main


class EloTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "experiment"
        self.folder = self.root / "generation-0001"
        self.stage = self.folder / "tournament-01"
        save(self.root / "state.json", dict(completed=0, target=2, status="paused", champion="seed"))
        save(self.root / "config.json", dict(population=2, games_per_pair=4, seed=42))
        save(self.root / "seed/policy.json", dict(path="seed", parent=None, sha256="original"))
        self.bots = {"bot-01": "one", "bot-02": "two"}
        self.fixtures = list(schedule(self.bots, 4, 42, 1, self.stage.name))

    def policies(self):
        for bot, sha in self.bots.items():
            folder = self.folder / "bots" / bot / "initial"
            save(folder / "policy.json", dict(path=str(folder.relative_to(self.root)),
                                               parent="seed", sha256=sha))

    def result(self, i, status="win", winner="A"):
        fixture = self.fixtures[i]
        # Colors swap every game. The winner is recorded by seat.
        red, blue = ("RED", "BLUE") if i % 2 == 0 else ("BLUE", "RED")
        players = {red: dict(bot="A", sha256=self.bots[fixture.a]),
                   blue: dict(bot="B", sha256=self.bots[fixture.b])}
        return dict(game=fixture.game, seed=fixture.seed, seats=fixture.seats, fixture=fixture.name,
                    players=players, status=status, winner_bot=winner, reason=status)

    def commit(self, result):
        path = self.stage / "replays" / (result["fixture"] + ".jsonl")
        save_rows(path, [{"metadata": {"game": result}}, {"training": "example"}])

    def cli(self, *options, status=0):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = main(["elo", str(self.root), *options])
        self.assertEqual(code, status, err.getvalue())
        return err.getvalue() if status else out.getvalue()

    def test_ratings_follow_game_elo(self):
        self.assertEqual(elo.update(1000, 1000, 1), 1016)
        self.assertEqual(elo.update(1000, 1000, 0), 984)
        self.assertEqual(elo.update(1000, 1000, 0.5), 1000)
        self.assertEqual(elo.update(1000, 1400, 1), 1029)
        self.assertEqual(elo.update(1400, 1000, 1), 1403)

    def test_partial_replays_then_export_are_ordered_and_never_double_counted(self):
        self.policies()
        games = [self.result(0), self.result(1, "draw", None), self.result(2, "unfinished", None),
                 self.result(3, "forfeit", "B")]
        self.commit(games[-1])
        partial = elo.snapshot(self.root)
        self.assertEqual(partial["played"], 1)
        self.assertEqual(partial["generations"][0]["initial"]["bots"]["bot-01"]["elo"], 984)
        for game in reversed(games[:-1]):
            self.commit(game)
        before = elo.snapshot(self.root)
        self.assertEqual((before["played"], before["rated"]), (4, 3))
        a, b = before["generations"][0]["initial"]["bots"].values()
        self.assertEqual([g["elo"] for g in a["history"]], [1016, 1015, 1015, 998])
        self.assertEqual([g["elo"] for g in b["history"]], [984, 985, 985, 1002])
        self.assertEqual([a[k] for k in ("wins", "draws", "losses", "skipped")], [1, 1, 1, 1])
        save_rows(self.stage / "results.jsonl", reversed(games))
        self.assertEqual(elo.snapshot(self.root), before)
        self.assertEqual(json.loads(self.cli("--json")), before)
        self.assertIn("3/4 games rated", self.cli("--watch"))
        self.assertIn("vs Parent", self.cli("--generation", "1"))

    def test_seed_is_fixed_and_identical_sources_are_unrated(self):
        self.bots["bot-02"] = "original"
        self.policies()
        self.commit(self.result(0))
        report = elo.snapshot(self.root)
        self.assertEqual(report["champion"], {"elo": 1000, "path": "seed"})
        a, b = report["generations"][0]["initial"]["bots"].values()
        self.assertEqual((a["elo"], b["elo"]), (1016, 1000))
        self.bots["bot-01"] = "original"
        self.policies()
        self.commit(self.result(0))
        report = elo.snapshot(self.root)
        self.assertEqual((report["played"], report["rated"]), (1, 0))

    def test_invalid_checkpoints_never_produce_a_ranking(self):
        self.policies()
        game = self.result(0)
        game["players"]["RED"]["sha256"] = "wrong"
        self.commit(game)
        self.assertIn("Policy mismatch", self.cli(status=1))
        self.commit(self.result(0, "draw", "A"))
        self.assertIn("Invalid outcome", self.cli(status=1))
        games = [self.result(i) for i in range(4)]
        save_rows(self.stage / "results.jsonl", games + games[:1])
        self.assertIn("Duplicate or missing", self.cli(status=1))
        save_rows(self.stage / "results.jsonl", games[:3])
        self.assertIn("Duplicate or missing", self.cli(status=1))

    def test_before_authoring_and_standalone_report(self):
        report = elo.snapshot(self.root)
        self.assertEqual(report["rated"], 0)
        self.assertIn("0/0 games rated", self.cli())
        self.assertIn("has not started", self.cli("--generation", "2", status=1))
        self.assertIn("Port", self.cli("--serve", "65536", status=1))
        self.assertFalse((self.root / "elo.html").exists())
        page = Path(self.cli("--generation", "1", "--html").strip()).read_text()
        self.assertIn('"selected":1,"live":false', page)
        self.assertNotIn("__GHQ_DATA__", page)
        report["run"] = "</script><script>alert(1)</script>"
        self.assertNotIn(report["run"], elo_report.html(report))

    def test_watch_refreshes_and_exits_when_run_stops(self):
        self.policies()
        save(self.root / "state.json", dict(completed=0, target=2, status="running", champion="seed"))

        def pause(_):
            self.commit(self.result(0))
            save(self.root / "state.json", dict(completed=0, target=2, status="paused", champion="seed"))

        with patch.object(elo_report.time, "sleep", side_effect=pause) as sleep:
            result = self.cli("--watch")
        sleep.assert_called_once_with(5)
        self.assertIn("0/0 games rated", result)
        self.assertIn("1/1 games rated", result)
