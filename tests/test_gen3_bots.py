"""Regression tests for the Gen 3 policy, level boundaries and browser adapter."""
import itertools
import json
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ghqnet.bot import BotContext, BotSpec, _load_player
from ghqnet.evolution.runner import seed_source
from ghqnet.rules import e
from public import ghq_gen3 as gen3


ROOT = Path(__file__).resolve().parents[1]
LEVELS = ("easy", "medium", "hard")


def player(level, seed=7):
    return _load_player(BotSpec.load(ROOT / "bots" / f"{level}.py", {}), seed)


def context(board, ms=5000, seed=7):
    legal = tuple(sorted(m.uci() for m in board.generate_legal_moves()))
    return BotContext(board, legal, {}, seed, random.Random(seed), 1, (), (), ms)


def clock():
    # Give the policy a deterministic amount of work even on a busy machine.
    ticks = itertools.count()
    return patch.object(gen3, "time", SimpleNamespace(monotonic=lambda: next(ticks) / 2500))


class Gen3Bots(unittest.TestCase):
    def test_training_seeds_load_without_companion_files(self):
        board = e.BaseBoard("7q/8/7R↑/8/8/8/8/Q7 - - r")
        with tempfile.TemporaryDirectory() as folder:
            seed = Path(folder) / "policy.py"
            for level in LEVELS:
                with self.subTest(level=level):
                    seed.write_text(seed_source(ROOT / "bots" / f"{level}.py"))
                    with patch.dict(sys.modules, {"public.ghq_gen3": None}):
                        choose = _load_player(BotSpec.load(seed, {}), 7)
                        self.assertEqual(choose.model_id, f"ghq-gen3-b08-{level}")
                        self.assertEqual(choose(context(board)), ["sbh8"])
            other = Path(folder) / "hard.py"
            other.write_text((ROOT / "bots/hard.py").read_text())
            self.assertEqual(seed_source(other), other.read_text())

    def play(self, level, board):
        before = board.serialize()
        with clock():
            plan = player(level)(context(board))
        self.assertEqual(board.serialize(), before)
        copy = board.copy()
        self.assertIsInstance(plan, list)
        for uci in plan:
            self.assertEqual(copy.turn, board.turn)
            self.assertIsNone(copy.outcome())
            move = e.Move.from_uci(uci)
            self.assertTrue(copy.is_legal(move), uci)
            copy.push(move)
        self.assertTrue(copy.outcome() or copy.turn != board.turn)
        return plan, copy

    def test_each_level_searches_the_intended_turns(self):
        calls = []

        class TracedPopulation(gen3.Population):
            def run(self, until, imports=()):
                calls.append((self.c, until))
                return super().run(until, imports)

        with patch.object(gen3, "Population", TracedPopulation):
            for level in LEVELS:
                with self.subTest(level=level):
                    calls.clear()
                    self.assertEqual(player(level).model_id, f"ghq-gen3-b08-{level}")
                    self.play(level, e.BaseBoard())
                    if level == "easy":
                        self.assertFalse(calls)
                    elif level == "medium":
                        self.assertEqual([side for side, _ in calls], [e.RED])
                        self.assertAlmostEqual(calls[0][1], .205)
                    else:
                        self.assertEqual(calls[0][0], e.RED)
                        self.assertAlmostEqual(calls[0][1], .455 * .87)
                        self.assertIn(e.BLUE, [side for side, _ in calls])
                        self.assertLessEqual(max(end for _, end in calls), .87)

    def test_wins_immediately_for_either_color(self):
        for fen in ("6Iq/8/6I1/8/8/8/8/Q7 - - r", "7q/8/7R↑/8/8/8/8/Q7 - - r"):
            red = e.BaseBoard(fen)
            for level, board in itertools.product(LEVELS, (red, red.mirror())):
                with self.subTest(level=level, fen=board.board_fen()):
                    plan, final = self.play(level, board)
                    self.assertEqual(len(plan), 1)
                    self.assertEqual(final.outcome().winner, board.turn)

    def test_mandatory_capture_then_regular_actions(self):
        board = e.BaseBoard("7q/8/3i4/8/3R↑4/8/1II5/Q7 - - r")
        for level in LEVELS:
            plan, _ = self.play(level, board)
            self.assertEqual(plan[0], "sbd6")
            self.assertIn(len(plan), range(2, 5))

    def test_partial_turn_and_short_external_clock(self):
        board = e.BaseBoard()
        board.push(e.Move.from_uci("f2f3"))
        for level in LEVELS:
            plan, _ = self.play(level, board)
            self.assertLessEqual(len(plan), 2)
            self.assertEqual(player(level)(context(board, ms=10)), "skip")

    def test_browser_matches_cli_given_same_seed_position_and_clock(self):
        board = e.BaseBoard()
        board.push(e.Move.skip())
        for level in LEVELS:
            with self.subTest(level=level):
                play = gen3.create_browser_bot(level, 7)
                with clock():
                    result = json.loads(play(board.serialize(), 1, gen3.TURN_MS[level]))
                plan, _ = self.play(level, board)
                self.assertEqual(result["turnMoves"], plan)
                self.assertEqual(result["state"], board.serialize())
                self.assertGreater(result["elapsedMs"], 0)

    def test_bad_level_is_rejected(self):
        with self.assertRaises(ValueError):
            gen3.create_bot({"difficulty": "typo"}, 7)
