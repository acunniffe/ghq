"""Offline tests for scheduling, authors, checkpoints, selection and the CLI."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from ghqnet.evolution import diversity, elo, evaluation, sandbox, shared
from ghqnet.evolution.processes import parallel, run
from ghqnet.evolution.selection import parents, standings
from ghqnet.evolution.storage import ROOT, digest, fingerprint, read, run_lock, save
from ghqnet.evolution.tournament import panel_schedule, schedule
from ghqnet.play import main


class TournamentTests(unittest.TestCase):
    def test_sleep_interruptions_replay_the_same_fixture_before_checkpointing(self):
        with tempfile.TemporaryDirectory() as tmp:
            games = sandbox.DockerGames(tmp, {"runtime": sandbox.runtime_id()}, threading.Event())
            a, b = ROOT / "bots/cpu.py", ROOT / "bots/random_bot.py"
            replay = Path(tmp) / "fixture.jsonl"
            seats = {"A": "one", "B": "two"}
            options = {"seed": 123, "game": 1}

            def result(status, reason):
                game = dict(status=status, reason=reason, game=1, seed=123, actions=0,
                            players={"RED": {"bot": "A", "sha256": digest(a)},
                                     "BLUE": {"bot": "B", "sha256": digest(b)}})
                return (json.dumps({"metadata": {"game": game}}) + "\n").encode()

            # A sleep can influence either a win or a timeout. The last attempt
            # has a genuine timeout with no sleep and must count immediately.
            attempts = iter([result("forfeit", "timeout"), result("win", "hq-capture"),
                             result("forfeit", "timeout")])

            def play(first, second, settings):
                self.assertEqual((first, second, settings), (a, b, options))
                self.assertFalse(replay.exists())
                return next(attempts)

            offsets = [10, 74, 74, 75, 75, 75.0001]
            with patch.object(sandbox, "_sleep_offset", side_effect=offsets), \
                    patch.object(games, "_run", side_effect=play) as run_match:
                saved = games.play(a, b, options, replay=replay, seats=seats)
            self.assertEqual(run_match.call_count, 3)
            self.assertEqual(saved["sleep_retries_seconds"], [64, 1])
            self.assertEqual(saved["status"], "forfeit")
            self.assertEqual(read(replay)["metadata"]["game"], saved)

    def test_benchmark_openings_are_paired_and_shared_only_within_a_stage(self):
        panels = []
        for stage in ("archive", "holdout"):
            fixtures = list(panel_schedule(["bot-01", "incumbent"], ["past-a", "past-b"], 8, 42, 4, stage))
            self.assertEqual(len(fixtures), 32)
            self.assertEqual(len({f.name for f in fixtures}), len(fixtures))
            a = {(f.b, f.game): f.seed for f in fixtures if f.a == "bot-01"}
            b = {(f.b, f.game): f.seed for f in fixtures if f.a == "incumbent"}
            self.assertEqual(a, b)
            for (opponent, game), seed in a.items():
                if game % 2:
                    self.assertEqual(a[opponent, game + 1], seed + 1)
            panels.append(set(a.values()))
        self.assertTrue(panels[0].isdisjoint(panels[1]))

    def test_no_cherry_picking_on_old_opponents_or_title_games(self):
        board = [dict(bot="local", points=18, forfeits=0), dict(bot="balanced", points=10, forfeits=0)]
        old = {"local": dict(points=8, games=12, forfeits=0, versus={"a": 4, "b": 4, "c": 0}),
               "balanced": dict(points=7, games=12, forfeits=0, versus={"a": 3, "b": 2, "c": 2})}
        first, second = evaluation.rank(board, old, 18)
        self.assertEqual(first["bot"], "balanced")
        self.assertTrue(first["eligible"])
        self.assertFalse(second["eligible"])
        self.assertIn("25%", second["reasons"][0])
        challenge = [dict(bot="winner", points=12, forfeits=0)]
        holdout = {"winner": dict(points=14, forfeits=0, versus={"a": 7, "b": 7}),
                   "incumbent": dict(points=14)}
        self.assertFalse(evaluation.promotion("winner", challenge, holdout))
        holdout["incumbent"]["points"] = 15
        self.assertIn("trailed", evaluation.promotion("winner", challenge, holdout)[0])
        holdout["winner"].update(points=11, versus={"a": 8, "b": 3})
        holdout["incumbent"]["points"] = 10
        self.assertIn("50%", evaluation.promotion("winner", challenge, holdout)[0])
        challenge[0]["points"] = 11.5
        self.assertIn("12/20", evaluation.promotion("winner", challenge, {})[0])
        self.assertTrue(evaluation.promotion(None, [], {}))

    def test_independent_strategy_requires_distinct_decisions(self):
        roles = diversity.assignments(5, 10, 2)
        self.assertEqual(list(roles), ["bot-08", "bot-09", "bot-10"])
        self.assertEqual(len(set(roles.values())), 3)
        self.assertTrue(set(roles.values()).isdisjoint(diversity.assignments(6, 10, 2).values()))
        with self.assertRaises(sandbox.InvalidPolicy):
            diversity.validate_source("def choose_move(ctx): return cpu.analyze_json(ctx)")
        probes = diversity.Probes.__new__(diversity.Probes)
        probes.references = {"seed": list("abcdef")}
        with self.assertRaises(sandbox.InvalidPolicy):
            probes.compare("bot-10", list("abc123"), {})
        with self.assertRaises(sandbox.InvalidPolicy):
            probes.compare("bot-10", list("123456"), {"bot-09/initial": list("123xxx")})
        result = probes.compare("bot-10", list("ab3456"), {"bot-10/initial": list("ab3456")})
        self.assertEqual(result, {"seed": 4})

    def test_full_population_color_balance_and_seed_pairs(self):
        bots = [f"bot-{n}" for n in range(10)]
        fixtures = list(schedule(bots, 2, 42, 1, "first"))
        self.assertEqual(fixtures, list(schedule(reversed(bots), 2, 42, 1, "first")))
        self.assertEqual(len(fixtures), 90)
        self.assertEqual(len({f.name for f in fixtures}), 90)
        self.assertEqual(len({f.seed for f in fixtures}), 90)
        self.assertEqual(len({(f.a, f.b) for f in fixtures}), 45)
        self.assertEqual(Counter(b for f in fixtures for b in f.seats.values()), dict.fromkeys(bots, 18))
        for n in range(0, 90, 5):
            self.assertEqual(sorted(b for f in fixtures[n:n + 5] for b in f.seats.values()), sorted(bots))
        for first in fixtures:
            if first.game == 1:
                second = next(f for f in fixtures if f.seats == first.seats and f.game == 2)
                self.assertEqual(second.seed, first.seed + 1)
        for generation, phase in [(2, "first"), (1, "revised")]:
            self.assertTrue({f.seed for f in fixtures}.isdisjoint(
                f.seed for f in schedule(bots, 2, 42, generation, phase)))

    def test_odd_population_four_games(self):
        board = list(schedule("abcde", 4, 8, 3, "stage"))
        self.assertEqual(len(board), 40)
        self.assertEqual(set(Counter((f.a, f.b) for f in board).values()), {4})
        self.assertEqual(len(list(parents(10, ["a", "b"]))), 10)
        self.assertEqual([p for _, p, carry in parents(10, ["a", "b"]) if not carry], ["a", "b"] * 4)

    def test_scores_and_ties(self):
        def game(a, b, winner, status="win"):
            return dict(seats={"A": a, "B": b}, status=status, winner_bot=winner)

        rows = standings("abc", [game("b", "a", "A"), game("b", "c", None, "unfinished"),
                                   game("a", "c", "A", "forfeit"), game("a", "b", None, "draw")])
        self.assertEqual([r["bot"] for r in rows], ["b", "a", "c"])
        self.assertEqual(rows[0]["points"], 1.5)
        self.assertEqual(rows[1]["head_to_head"], 0.5)
        self.assertEqual(rows[2]["forfeits"], 1)
        self.assertEqual(rows[2]["unfinished"], 1)
        self.assertEqual(rows[2]["draws"], 0)
        rows = standings("ab", [game("a", "b", "B", "forfeit"), game("a", "b", "A")])
        self.assertEqual(rows[0]["bot"], "b")
        rows = standings("abc", [game("a", "c", "A", "forfeit"), game("b", "c", "A")])
        self.assertEqual(rows[0]["bot"], "b")
        self.assertEqual(standings("ba", [])[0]["bot"], "a")

    def test_fingerprint_ignores_comments_whitespace_and_docstrings(self):
        self.assertEqual(fingerprint("def play(ctx): return 1"),
                         fingerprint('"metadata"\n# note\ndef play(ctx):\n    "hi"\n    return 1'))
        self.assertNotEqual(fingerprint("a=1"), fingerprint("a=2"))
        with self.assertRaises(SyntaxError):
            fingerprint("return 1")


class ScriptedGames:
    """Simulated outcomes only. Real matches are covered by test_evolution_docker.py."""

    def __init__(self, config, stop):
        self.config, self.stop = config, stop
        self.checks = []
        self.played = []
        self.fail_smoke = False
        self.fail_game = False
        self.challenge_wins = 12
        self.fail_stage = None
        self.fail_archive = False

    def probe(self, path, seed, turns):
        return f"{digest(path)}-{seed}-{turns}"

    def smoke(self, path):
        self.checks.append(path)
        if self.fail_smoke and "revised" in path.parts:
            self.fail_smoke = False
            raise KeyboardInterrupt
        if "return 'bad'" in path.read_text():
            raise sandbox.InvalidPolicy("illegal action")

    def play(self, a, b, options, replay, seats):
        self.played.append(replay)
        winner = "A" if "incumbent" not in seats.values() or options["game"] <= self.challenge_wins else "B"
        if self.fail_archive and "archive" in replay.parts:
            winner = "B"
        game = dict(game=options["game"], seed=options["seed"], seats=seats,
                    fixture=replay.stem, replay=str(replay), winner_bot=winner, reason="resign",
                    status="win", turns=0, actions=0, trajectory=[], starting_fen="start", final_fen="end",
                    players={color: dict(bot=seat, sha256=digest(path))
                             for color, seat, path in (("RED", "A", a), ("BLUE", "B", b))})
        if self.config.get("engine"):
            from ghqnet.play import _opening
            from ghqnet.rules import e
            turns = options["opening_turns"]
            if options["game"] % 2 == 0:
                players = game["players"]
                players["RED"], players["BLUE"] = players["BLUE"], players["RED"]
            game.update(turn_ms=options["turn_ms"], max_turns=options["max_turns"], opening_turns=turns,
                        turn_ms_by_bot={"A": options["turn_ms"], "B": options["turn_ms"]},
                        opening_family=options.get("opening_family"),
                        starting_fen=_opening(options["seed"] - (options["game"] - 1) % 2, turns)[1].board_fen()
                        if turns else e.STARTING_FEN)
            for player in game["players"].values():
                player["params"] = options["params"]
        save(replay, {"metadata": {"game": game}})
        if self.fail_game or self.fail_stage in replay.parts:
            self.fail_game = False
            self.fail_stage = None
            raise KeyboardInterrupt
        return game


class EvolutionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ghq offline ")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.root = self.folder / "experiment"
        fake = self.folder / "codex"
        shutil.copyfile(ROOT / "tests/fixtures/evolution_codex.py", fake)
        fake.chmod(0o755)
        self.env = self.enter_patch(patch.dict(os.environ, PATH=str(self.folder) + os.pathsep + os.environ["PATH"],
                                               FAKE_AUTHOR_FAILURE=""))
        self.preflight = self.enter_patch(patch.object(sandbox, "preflight"))
        self.enter_patch(patch.object(sandbox, "DockerGames", side_effect=self.sandbox))
        self.games = None
        self.start = ["--start-policy", str(ROOT / "bots/cpu.py"), "--output", str(self.root),
                      "--generations", "1", "--population", "3", "--elites", "1",
                      "--game-workers", "1", "--codex-workers", "1", "--seed", "12"]
        self.resume = ["--resume", str(self.root)]

    def enter_patch(self, manager):
        self.addCleanup(manager.stop)
        return manager.start()

    def sandbox(self, directory, config, stop):
        if self.games is None:
            self.games = ScriptedGames(config, stop)
        self.games.config, self.games.stop = config, stop
        return self.games

    def cli(self, *args, status=0):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            result = main(["evolve", *args])
        self.assertEqual(result, status, err.getvalue())
        self.error = err.getvalue()
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_dry_run_and_input_checks(self):
        plan, = self.cli(*self.start[:4], "--generations", "10", "--dry-run")
        self.assertEqual(plan["games_per_tournament"], 90)
        self.assertEqual((plan["games"], plan["codex_calls"]), (3696, 182))
        self.assertEqual((plan["config"]["model"], plan["config"]["codex_effort"]), ("gpt-6.3-astra", "xhigh"))
        self.assertEqual(plan["config"]["codex_workers"], 10)
        self.assertFalse(self.root.exists())
        self.preflight.assert_not_called()
        for extra in (["--games-per-pair", "3"], ["--elites", "3"], ["--opening-turns", "-1"]):
            self.cli(*self.start, *extra, status=1)
        self.root.mkdir()
        (self.root / "important").write_text("keep")
        self.cli(*self.start, status=1)
        self.assertEqual((self.root / "important").read_text(), "keep")

    def test_generation_extension_lineage_champion_and_usage(self):
        first, = self.cli(*self.start)
        self.assertTrue(first["promoted"])
        first_history = elo.snapshot(self.root)["generations"][0]
        self.assertEqual(first["usage"], {"calls": 6, "input_tokens": 72, "output_tokens": 24})
        original = (self.root / "champion.py").read_bytes()
        self.assertEqual(original, (self.root / first["elites"][0] / "policy.py").read_bytes())
        self.cli(*self.resume, status=1)
        self.cli(*self.resume, "--generations", "1", "--seed", "123", status=1)
        self.games.challenge_wins = 10
        second, = self.cli(*self.resume, "--generations", "1")
        self.assertFalse(second["promoted"])
        self.assertEqual(second["usage"], {"calls": 5, "input_tokens": 60, "output_tokens": 20})
        self.assertEqual((self.root / "champion.py").read_bytes(), original)
        self.assertEqual(read(self.root / "state.json")["completed"], 2)
        self.assertEqual(len((self.root / "history.jsonl").read_text().splitlines()), 2)
        bots = self.root / "generation-0002/bots"
        parent = read(self.root / first["champion"] / "policy.json")
        for i in range(1, 4):
            folder = bots / f"bot-{i:02d}"
            lineage = read(folder / "lineage.json")
            self.assertEqual(lineage["initial"]["parent"], parent["path"] if i == 1 else "seed")
            self.assertEqual(lineage["initial"]["session"], lineage["revised"]["session"])
            if i == 1:
                self.assertEqual(lineage["initial"]["session"], parent["session"])
                self.assertEqual((folder / "initial/policy.py").read_bytes(), original)
            else:
                call = read(folder / "codex/initial/attempt-0001/call.json")
                self.assertEqual((call["mode"], call["from_session"]), ("new", None))
                self.assertTrue(lineage["initial"]["assignment"])
                self.assertEqual(lineage["revised"]["assignment"], lineage["initial"]["assignment"])
                self.assertNotEqual(call["session"], parent["session"])
            self.assertIn(f"Results for bot-{i:02d}", (folder / "feedback.md").read_text())
        self.assertEqual(len(self.games.played), 104)
        ratings = elo.snapshot(self.root)
        self.assertEqual((ratings["played"], ratings["rated"]), (104, 104))
        one, two = ratings["generations"]
        self.assertEqual(one, first_history)
        self.assertEqual(one["challenge"]["bots"]["incumbent"]["elo"], elo.BASE)
        self.assertTrue(one["champion"]["promoted"])
        self.assertFalse(two["champion"]["promoted"])
        self.assertEqual(ratings["champion"]["path"], first["champion"])
        self.assertEqual(two["initial"]["bots"]["bot-01"]["start"], one["champion"]["elo"])
        self.assertEqual(two["initial"]["bots"]["bot-02"]["start"], elo.BASE)
        for bot, row in two["initial"]["bots"].items():
            self.assertEqual(row["parent_elo"], one["champion"]["elo"] if bot == "bot-01" else elo.BASE)
            self.assertEqual(row["elo"], two["revised"]["bots"][bot]["start"])
        self.assertEqual(two["holdout"]["bots"]["incumbent"]["start"],
                         two["initial"]["bots"]["bot-01"]["elo"])
        self.assertEqual(two["challenge"]["bots"]["incumbent"]["start"],
                         two["holdout"]["bots"]["incumbent"]["elo"])
        self.assertEqual(two["challenge"]["bots"]["incumbent"]["elo"], ratings["champion"]["elo"])
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["status", str(self.root)]), 0)
        self.assertIn("104 rated games", output.getvalue())
        self.assertIn("Held-out scores", output.getvalue())
        self.assertIn("Generation 1 · tournament Elo", elo.table(ratings, 1))

    def test_recover_game_and_pending_author_without_replaying_or_rebilling(self):
        self.games = ScriptedGames({}, None)
        self.games.fail_game = True
        self.cli(*self.start, status=130)
        self.assertEqual(read(self.root / "state.json")["status"], "paused")
        self.assertEqual(elo.snapshot(self.root)["rated"], 1)
        self.games.fail_smoke = True
        self.cli(*self.resume, status=130)
        folder = self.root / "generation-0001/bots/bot-01/codex/revised/attempt-0001"
        self.assertTrue((folder / "call.json").is_file())
        # Only the JSONL events survived a simulated interruption during CLI shutdown.
        (folder / "call.json").unlink()
        (folder / "response.json").unlink()
        previous = (folder / "events.jsonl").stat().st_mtime_ns
        result, = self.cli(*self.resume)
        self.assertEqual((folder / "events.jsonl").stat().st_mtime_ns, previous)
        self.assertTrue(read(folder / "response.json")["source"])
        self.assertEqual(result["usage"]["calls"], 6)
        self.assertEqual(len(self.games.played), 44)
        self.assertEqual(len(set(self.games.played)), 44)
        self.assertEqual(elo.snapshot(self.root)["rated"], 44)
        self.assertEqual(read(self.root / "state.json")["status"], "complete")

    def test_invalid_syntax_or_malformed_reply_retries_in_same_session(self):
        for fault in ("retry", "invalid-json"):
            with self.subTest(fault=fault):
                self.env["FAKE_AUTHOR_FAILURE"] = fault
                run = self.folder / fault
                result, = self.cli(*self.start, "--output", str(run))
                self.assertEqual(result["usage"]["calls"], 12)
                self.assertEqual(result["usage"]["input_tokens"], 144)
                folder = run / "generation-0001/bots/bot-01/codex/initial"
                one, two = [read(folder / f"attempt-000{i}/call.json") for i in (1, 2)]
                self.assertEqual(two["mode"], "resume")
                self.assertEqual(two["session"], one["session"])
                self.assertTrue((folder / "attempt-0001/rejected.txt").exists())

    def test_failed_archive_carries_old_sources_and_cannot_promote(self):
        first, = self.cli(*self.start)
        self.games.fail_archive = True
        second, third = self.cli(*self.resume, "--generations", "2")
        for summary in (second, third):
            self.assertEqual(summary["eligible"], [])
            self.assertEqual(summary["elites"], first["elites"])
            self.assertEqual(summary["champion"], first["champion"])
            self.assertFalse(summary["promoted"])
            self.assertFalse(summary["challenge"])
            self.assertFalse(summary["holdout"])
        report = elo.snapshot(self.root)
        self.assertEqual(report["generations"][-1]["challenge"]["total"], 0)
        self.assertEqual(report["generations"][-1]["holdout"]["total"], 0)
        self.assertEqual(report["generations"][-1]["initial"]["bots"]["bot-01"]["parent"],
                         first["champion"])
        self.assertEqual(report["played"], len(self.games.played))

    def test_shared_training_imports_history_and_resumes_with_same_planner(self):
        self.cli(*self.start, "--generations", "3")
        old = digest(self.root / "champion.py")
        run = self.folder / "shared"
        start = [*self.start[:2], "--generations", "2", "--shared-search", "--history", str(self.root),
                 "--output", str(run), "--seed", "318"]
        plan, = self.cli(*start, "--dry-run")
        self.assertEqual((plan["games"], plan["codex_calls"]), (768, 38))
        self.assertEqual((plan["shared_slots"], plan["independent_slots"]), (7, 3))
        self.assertFalse(run.exists())
        self.games.fail_stage = "holdout"
        self.cli(*start, status=130)
        folder = run / "generation-0001"
        frozen = [run / "prior.json", run / "tactical.json", folder / "openings.json",
                  folder / "opponents.json", folder / "selection.json"]
        hashes = list(map(digest, frozen))
        engine = run / "engine.py"
        original = engine.read_bytes()
        engine.write_bytes(original + b"# altered\n")
        self.cli("--resume", str(run), status=1)
        self.assertIn("engine changed", self.error)
        engine.write_bytes(original)
        self.cli("--resume", str(run), "--engine-version", "shared-1", status=1)
        self.assertIn("changed engine", self.error)
        replay = next((folder / "holdout/replays").glob("*.jsonl"))
        saved = read(replay)
        saved["metadata"]["game"]["turn_ms_by_bot"]["B"] = 1
        save(replay, saved)
        self.cli("--resume", str(run), status=1)
        self.assertIn("Changed match settings", self.error)
        saved["metadata"]["game"]["turn_ms_by_bot"]["B"] = 1000
        save(replay, saved)
        first, second = self.cli("--resume", str(run))
        self.assertEqual(digest(self.root / "champion.py"), old)
        self.assertEqual(hashes, list(map(digest, frozen)))
        self.assertEqual(len(first["opponents"]["archive"]), 3)
        self.assertEqual(len(first["opponents"]["holdout"]), 4)
        self.assertEqual((first["usage"]["calls"], second["usage"]["calls"]), (20, 18))
        self.assertEqual(elo.snapshot(run)["played"], 768)
        self.assertIn("Finalists by opening", (folder / "summary.md").read_text())
        per_bot = read(folder / "archive/by-opening.json")
        for row in first["leaderboard"]:
            stats = per_bot[row["bot"]].values()
            self.assertEqual(sum(item["points"] for item in stats), row["archive"]["points"])
            self.assertTrue(all(item["RED"]["games"] == item["BLUE"]["games"] for item in stats))
        for file in folder.glob("bots/*/final-feedback.md"):
            self.assertNotIn("Held-out", file.read_text())
        for i in (1, 2):
            g = run / f"generation-{i:04d}"
            for stage in ("initial", "revised"):
                for slot in range(1, 11):
                    policy = g / f"bots/bot-{slot:02d}" / stage
                    info = read(policy / "policy.json")
                    if slot <= 7:
                        self.assertEqual(info["shared"]["engine_sha256"], digest(engine))
                        shared.verify(policy, info["shared"])
                    else:
                        self.assertNotIn("shared", info)
                        self.assertTrue(info["assignment"])
            for parent in read(g / "summary.json")["elites"]:
                self.assertTrue(read(run / parent / "policy.json")["shared"])

    def test_standalone_benchmark_deduplicates_titles_and_never_updates_training(self):
        self.cli(*self.start)
        self.games.challenge_wins = 9
        self.cli(*self.resume, "--generations", "1")
        original = elo.snapshot(self.root)
        markers = [self.root / name for name in ("state.json", "config.json", "history.jsonl", "champion.py")]
        before = [digest(file) for file in markers]
        command = ["benchmark", str(self.root)]
        folder = self.root / "benchmarks/through-0002"
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([*command, "--dry-run"]), 0)
        plan = json.loads(out.getvalue())
        self.assertEqual(list(plan["candidates"]), ["seed", "g01"])
        self.assertEqual(plan["games"], 32)
        self.assertFalse(folder.exists())
        self.assertTrue(all(row["path"].endswith("/initial") for row in plan["opponents"].values()))
        n = len(self.games.played)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.games.fail_stage = "through-0002"
            self.assertEqual(main(command), 130)
            self.assertEqual(main(command), 0)
            self.assertEqual(main(command), 0)
        self.assertEqual(len(self.games.played) - n, plan["games"])
        self.assertEqual(read(folder / "plan.json"), plan)
        self.assertEqual(read(folder / "scores.json")["g01"]["games"], 16)
        self.assertIn("16/16", (folder / "report.md").read_text())
        # The second comparison uses disjoint opponents and its own checkpoints.
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main([*command, "--panel", "independent"]), 0)
        other = self.root / "benchmarks/independent-through-0002"
        independent = read(other / "plan.json")
        self.assertEqual(independent["panel"], "independent")
        self.assertEqual(independent["candidates"], plan["candidates"])
        self.assertEqual(len(independent["opponents"]), 2)
        first_hashes = {policy["sha256"] for policy in plan["opponents"].values()}
        for opponent in independent["opponents"].values():
            self.assertNotIn(opponent["sha256"], first_hashes)
            self.assertTrue(read(self.root / opponent["path"] / "policy.json")["assignment"])
        self.assertEqual(read(folder / "plan.json"), plan)
        self.assertEqual(len(self.games.played) - n, plan["games"] + independent["games"])
        self.assertEqual(original, elo.snapshot(self.root))
        self.assertEqual(before, [digest(file) for file in markers])

    def test_finalist_benchmark_keeps_openings_and_reuses_games_as_candidates_arrive(self):
        self.cli(*self.start)
        self.games.challenge_wins = 8
        self.cli(*self.resume, "--generations", "3")
        state = read(self.root / "state.json")
        state["target"] = 5
        save(self.root / "state.json", state)
        command = ["benchmark", str(self.root), "--include-challengers"]
        folder = self.root / "benchmarks/finalists/through-0005"
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([*command, "--dry-run"]), 0)
        spec = json.loads(out.getvalue())
        self.assertEqual(spec["schedule_generation"], 5)
        self.assertEqual(list(spec["candidates"]), ["seed", "g01", "c02", "c03", "c04"])
        self.assertFalse(folder.exists())
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(command), 0)
        self.assertEqual(read(folder / "plan-0004.json"), spec)
        original = {p: digest(p) for p in (folder / "replays").glob("*.jsonl")}
        self.assertEqual(len(original), 5 * 32)
        self.cli(*self.resume)
        ratings = elo.snapshot(self.root)
        played = len(self.games.played)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(command), 0)
            self.assertEqual(main(command), 0)
        self.assertEqual(len(self.games.played) - played, 32)
        self.assertEqual(elo.snapshot(self.root), ratings)
        self.assertEqual(read(folder / "plan.json")["opponents"], spec["opponents"])
        self.assertEqual(read(folder / "scores.json")["c05"]["games"], 32)
        self.assertTrue(all(digest(p) == sha for p, sha in original.items()))
        self.assertFalse((self.root / "benchmarks/through-0005").exists())

    def test_full_population_migrates_empty_fork_outputs_and_recovers_held_out_checkpoints(self):
        first, = self.cli(*self.start, "--population", "10", "--elites", "2",
                          "--game-workers", "5", "--codex-workers", "10")
        config = read(self.root / "config.json")
        config.pop("evaluation_from")
        config.update(model="gpt-6.2-sol", codex_effort="high")
        save(self.root / "config.json", config)
        generation = self.root / "generation-0002"
        folder = generation / "bots/bot-10/codex/initial"
        interrupted = folder / "attempt-0001"
        save(interrupted / "request.json", dict(mode="fork", session="prior", diagnostic="", prior_usage={}))
        for name in ("response.json", "events.jsonl", "stderr.log"):
            (interrupted / name).touch()
        self.games.fail_stage = "holdout"
        self.cli(*self.resume, "--generations", "1", "--model", "gpt-6.3-astra",
                 "--codex-effort", "xhigh", status=130)
        request = read(folder / "attempt-0002/request.json")
        self.assertEqual((request["model"], request["effort"]), ("gpt-6.3-astra", "xhigh"))
        self.assertEqual((request["mode"], request["session"]), ("new", None))
        self.assertNotIn("Starting policy", (folder / "attempt-0002/prompt.md").read_text())
        self.assertTrue((interrupted / "call.json").exists())
        self.assertEqual(read(self.root / "config.json")["evaluation_from"], 2)
        self.assertEqual(read(generation / "bots/bot-04/codex/initial/attempt-0001/call.json")["mode"], "fork")
        diversity_file = generation / "diversity-revised.json"
        self.assertEqual(len(read(diversity_file)), 3)
        # Concurrent author completion order may differ from checkpoint read order.
        save(diversity_file, dict(reversed(list(read(diversity_file).items()))))
        original = digest(diversity_file)
        partial = elo.snapshot(self.root)["generations"][-1]
        self.assertEqual(partial["archive"]["played"], 120)
        self.assertGreater(partial["holdout"]["played"], 0)
        self.assertEqual(partial["challenge"]["played"], 0)
        second, = self.cli(*self.resume)
        self.assertEqual(digest(diversity_file), original)
        self.assertEqual(len(self.games.played), len(set(self.games.played)))
        panels = second["opponents"]
        hashes = [p["sha256"] for group in panels.values() for p in group.values()]
        self.assertEqual(len(set(hashes)), len(hashes))
        self.assertNotIn(read(self.root / first["champion"] / "policy.json")["sha256"], hashes)
        self.assertEqual(elo.snapshot(self.root)["played"], len(self.games.played))
        self.assertNotIn("holdout", (generation / "bots/bot-01/final-feedback.md").read_text().lower())

    def test_repeated_bad_revisions_keep_their_valid_initial_versions(self):
        self.env["FAKE_AUTHOR_FAILURE"] = "bad-revision"
        result, = self.cli(*self.start)
        self.assertEqual(result["usage"]["calls"], 12)
        folder = self.root / "generation-0001/bots/bot-02"
        self.assertEqual((folder / "initial/policy.py").read_bytes(), (folder / "revised/policy.py").read_bytes())
        self.assertEqual(read(folder / "revised/policy.json")["copied"], "failed-revision")

    def test_duplicate_initial_policy_pauses_and_can_be_repaired(self):
        self.env["FAKE_AUTHOR_FAILURE"] = "duplicate"
        self.cli(*self.start, status=1)
        self.assertIn("valid distinct", self.error)
        self.assertFalse(self.games.played)
        self.env["FAKE_AUTHOR_FAILURE"] = ""
        self.cli(*self.resume)
        self.assertEqual(len(self.games.played), 44)

    def test_auth_failure_pauses_before_tournament(self):
        self.env["FAKE_AUTHOR_FAILURE"] = "auth"
        self.cli(*self.start, status=1)
        self.assertIn("Authentication failed", self.error)
        self.assertFalse(self.games.played)
        self.assertEqual(read(self.root / "state.json")["status"], "paused")
        self.env["FAKE_AUTHOR_FAILURE"] = ""
        self.cli(*self.resume)
        self.assertEqual(len(self.games.played), 44)

    def test_legacy_pause_status_and_astra_resume(self):
        self.env["FAKE_AUTHOR_FAILURE"] = "auth"
        self.cli(*self.start, status=1)
        self.env["FAKE_AUTHOR_FAILURE"] = ""
        config = read(self.root / "config.json")
        config.pop("codex_effort")
        config["model"] = None
        save(self.root / "config.json", config)
        attempt = self.root / "generation-0001/bots/bot-01/codex/initial/attempt-0001"
        (attempt / "call.json").unlink()
        (attempt / "events.jsonl").write_text(
            '{"type":"item.completed","item":{"type":"agent_message","text":"Checking turns"}}\n'
            '{"type":"item.completed","item":{"type":"command_execution","command":"hidden"}}\n'
            '{"type":"item.star')
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["status", str(self.root), "--watch"]), 0)
        self.assertIn("paused", output.getvalue())
        self.assertIn("Checking turns", output.getvalue())
        self.assertNotIn("hidden", output.getvalue())
        self.assertFalse((attempt / "call.json").exists())
        self.cli(*self.resume)
        request = read(attempt.parent / "attempt-0002/request.json")
        self.assertEqual((request["model"], request["effort"]), ("gpt-6.3-astra", "xhigh"))

    def test_lock_rejects_two_writers(self):
        with run_lock(self.folder), self.assertRaisesRegex(ValueError, "Another trainer"):
            with run_lock(self.folder):
                self.fail("acquired overlapping lock")

    def test_prompt_larger_than_pipe_survives_slow_cli_startup(self):
        data = b"policy" * 100_000
        result = run([sys.executable, "-c",
                      "import sys,time; time.sleep(0.7); print(len(sys.stdin.buffer.read()))"],
                     data=data, stop=threading.Event(), timeout=5, stdout=subprocess.PIPE)
        self.assertEqual(int(result.stdout), len(data))

    def test_ten_authors_can_work_concurrently(self):
        started = threading.Barrier(10, timeout=5)
        def author(slot):
            started.wait()
            return slot

        results = parallel(range(10), author, 10, threading.Event())
        self.assertEqual(sorted(results), list(range(10)))

    def test_saved_policy_integrity_checked_before_reuse(self):
        first, = self.cli(*self.start)
        (self.root / first["elites"][0] / "policy.py").write_text("raise Exception()")
        self.cli(*self.resume, "--generations", "1", status=1)
        self.assertIn("snapshot changed", self.error)
        self.assertEqual(len(self.games.played), 44)
