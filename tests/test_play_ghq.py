"""End-to-end tests of the executable and its real Python bot processes."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

from ghqnet.rules import e, rules_source_hash


ROOT = Path(__file__).resolve().parents[1]
RANDOM = ROOT / "bots/random_bot.py"
CPU = ROOT / "bots/cpu.py"


class BotMatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def bot(self, code, name="custom player.py"):
        path = self.folder / name
        path.write_text(textwrap.dedent(code))
        return path

    def invoke(self, *args, success=True):
        result = subprocess.run([sys.executable, "-B", ROOT / "play-ghq", "run", *args],
                                cwd=self.folder, capture_output=True, text=True, timeout=15)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
        return result

    def game(self, *args):
        return json.loads(self.invoke(*args, "--replay-dir", self.folder).stdout)

    def check_replay(self, result):
        rows = [json.loads(line) for line in Path(result["replay"]).read_text().splitlines()]
        header = rows.pop(0)
        self.assertEqual(header["metadata"]["game"], result)
        self.assertEqual(header["rules_sha256"], rules_source_hash())
        self.assertEqual(len(rows), result["actions"])
        board = e.BaseBoard(result["starting_fen"])
        index = 0
        for turn in result["trajectory"]:
            for action in turn["moves"]:
                self.assertIsNone(board.outcome())
                self.assertEqual("BLUE" if board.turn else "RED", turn["player"])
                legal = {m.uci(): m for m in board.generate_legal_moves()}
                row = rows[index]
                self.assertEqual(row["game_id"], result["game_id"])
                self.assertEqual(row["source"], f"bot:{turn['bot']}")
                self.assertEqual(row["state"], board.serialize())
                self.assertEqual(row["actions"], sorted(legal))
                self.assertAlmostEqual(sum(row["policy"]), 1)
                self.assertIn(action, legal)
                board.push(legal[action])
                index += 1
        self.assertEqual(board.serialize(), result["final_state"])
        self.assertEqual(board.board_fen(), result["final_fen"])
        terminal = board.outcome()
        for row in rows:
            mover = e.BaseBoard.deserialize(row["state"]).turn
            expected = None if terminal is None else (
                1 if terminal.winner is None else 0 if mover == terminal.winner else 2
            )
            self.assertEqual(row["outcome"], expected)
        return rows

    def test_same_module_separate_instances_json_params_and_clean_stdout(self):
        bot = self.bot("""
            from ghqnet.rules import e
            print("loading player")
            calls = 0
            def create_bot(params, seed):
                def play(ctx):
                    global calls
                    calls += 1
                    assert calls == 1 and ctx.seed == seed
                    print(ctx.player, params["config"]["name"])
                    assert ctx.board.did_offer_draw == (ctx.turn == 2)
                    assert ctx.last_turn_moves == (("skip",) if ctx.turn == 2 else ())
                    ctx.board.clear_board()
                    ctx.params.clear()
                    return e.Move.skip()
                return play
        """)
        result = self.invoke(bot.name, '{"config":{"name":"first"}}', bot, '{"config":{"name":"second"}}',
                             "--games", "2", "--max-turns", "2", "--seed", "42", "--live",
                             "--replay-dir", self.folder)
        games = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([game["seed"] for game in games], [42, 43])
        self.assertNotEqual(games[0]["replay"], games[1]["replay"])
        self.assertIn("RED first", result.stderr)
        self.assertIn("RED second", result.stderr)
        self.assertIn("Game 2", result.stderr)
        for game, red in zip(games, ("A", "B")):
            self.assertEqual(game["players"]["RED"]["bot"], red)
            self.assertEqual(game["players"]["RED"]["params"]["config"]["name"],
                             "first" if red == "A" else "second")
            self.assertEqual((game["status"], game["reason"]), ("draw", "double-skip"))
            self.assertIsNone(game["winner"])
            self.assertIsNone(game["winner_bot"])
            self.assertIn("2. skip 1/2-1/2", game["pgn"])
            self.assertEqual([row["outcome"] for row in self.check_replay(game)], [1, 1])

    def test_mandatory_captures_do_not_use_ordinary_actions_and_policy_survives(self):
        bot = self.bot("""
            from ghqnet.bot import Decision
            def choose_move(ctx):
                assert ctx.legal_moves == ("sfc2", "sfd3")
                return [Decision("sfd3", {"sfd3": 0.3, "sfc2": 0.7}), "sfc2",
                        "a1b1", "d2e2", "c3c4", "expired"]
        """)
        game = self.game(bot, "{}", RANDOM, "{}", "--max-turns", "1",
                         "--fen", "7q/8/8/8/8/2IiI3/2r←I4/Q7 - - r")
        self.assertEqual(game["trajectory"][0]["moves"], ["sfd3", "sfc2", "a1b1", "d2e2", "c3c4"])
        self.assertEqual((game["status"], game["reason"]), ("unfinished", "max-turns"))
        self.assertIsNone(game["winner"])
        self.assertNotIn("%sts", game["pgn"])
        rows = self.check_replay(game)
        self.assertEqual(rows[0]["policy"], [0.7, 0.3])
        self.assertEqual(rows[1]["policy"], [1.0])
        self.assertTrue(all(row["outcome"] is None for row in rows))

    def test_terminal_action_wins_even_mid_turn_at_turn_limit(self):
        game = self.game(CPU, '{"time_ms":100}', RANDOM, "{}", "--max-turns", "1",
                         "--fen", "8/8/8/3Iq3/5I2/8/8/Q7 - - r")
        self.assertEqual((game["winner"], game["winner_bot"], game["reason"]), ("RED", "A", "hq-capture"))
        self.assertEqual(game["actions"], 1)
        self.assertIn("xe5 1-0", game["pgn"])
        self.assertEqual(self.check_replay(game)[0]["outcome"], 0)

    def test_blue_to_move_terminal_bombardment(self):
        game = self.game(RANDOM, "{}", RANDOM, "{}", "--fen", "8/8/8/8/8/8/7r↓/q6Q - - b")
        self.assertEqual((game["winner"], game["winner_bot"]), ("BLUE", "B"))
        self.assertEqual(game["trajectory"][0]["moves"], ["sbh1"])
        self.assertIn("1. sbh1 0-1", game["pgn"])
        self.check_replay(game)

    def test_results_follow_the_bot_across_color_swaps_and_label_both_sides(self):
        player = self.bot("""
            def choose_move(ctx):
                return "skip" if "skip" in ctx.legal_moves else ctx.legal_moves[0]
        """)
        result = self.invoke(player, "{}", player, "{}", "--fen", "q7/R↑7/8/8/8/8/8/7Q - - b",
                             "--games", "2", "--replay-dir", self.folder)
        games = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([g["winner_bot"] for g in games], ["A", "B"])
        for game in games:
            self.assertEqual(game["winner"], "RED")
            self.assertEqual([row["outcome"] for row in self.check_replay(game)], [2, 0])

    def test_paired_openings_are_reproducible_and_excluded_from_training(self):
        args = (RANDOM, "{}", RANDOM, "{}", "--seed", "8", "--max-turns", "1",
                "--opening-turns", "3", "--replay-dir", self.folder)
        batch = self.invoke(*args, "--games", "3")
        first, second, third = [json.loads(line) for line in batch.stdout.splitlines()]
        self.assertEqual(first["starting_fen"], second["starting_fen"])
        self.assertEqual(first["opening_seed"], second["opening_seed"])
        self.assertEqual(first["starting_fen"], json.loads(self.invoke(*args).stdout)["starting_fen"])
        self.assertNotEqual(first["starting_fen"], third["starting_fen"])
        for game in (first, second, third):
            self.assertEqual(game["turns"], 1)
            self.assertEqual(game["trajectory"][0]["player"], "BLUE")
            self.check_replay(game)

    def test_seeded_play_and_shared_turn_budget(self):
        bot = self.bot("""
            import time
            def choose_move(ctx):
                if ctx.turn_moves:
                    assert ctx.time_left_ms < 1995
                else:
                    time.sleep(0.01)
                return ctx.rng.choice([m for m in ctx.legal_moves if m != "skip"])
        """)
        args = (bot, "{}", bot, "{}", "--seed", "7", "--turn-ms", "2000", "--max-turns", "4")
        first, second = self.game(*args), self.game(*args)
        self.assertEqual(first["actions"], 12)
        self.assertEqual(first["final_state"], second["final_state"])
        self.assertEqual([t["moves"] for t in first["trajectory"]],
                         [t["moves"] for t in second["trajectory"]])
        self.check_replay(first)

    def test_repeated_states_cut_off_without_draw_labels(self):
        bot = self.bot("""
            def choose_move(ctx):
                return [next(m for m in ("a8b8", "b8a8", "h1g1", "g1h1") if m in ctx.legal_moves), "skip"]
        """)
        game = self.game(bot, "{}", bot, "{}", "--clock-ms", "5000", "--increment-ms", "1000",
                         "--fen", "q7/8/8/8/8/8/8/7Q - - r")
        self.assertEqual((game["status"], game["reason"]), ("unfinished", "repetition-cutoff"))
        self.assertEqual(game["turns"], 12)
        clocks = {"RED": 5000, "BLUE": 5000}
        for turn in game["trajectory"]:
            clocks[turn["player"]] += 1000 - turn["elapsed_ms"]
            self.assertAlmostEqual(turn["clock_remaining_ms"], clocks[turn["player"]], delta=0.01)
        self.check_replay(game)

    def test_forfeits_do_not_apply_illegal_actions_or_create_value_labels(self):
        for code, reason in [
            ('return ["ria1", "ria1"]', "illegal-move"),
            ('raise RuntimeError("bad weights")', "bot-error"),
            ('return Decision("skip", {"skip": 0.5})', "bot-error"),
            ('import os; os._exit(7)', "bot-error"),
            ('while True: pass', "timeout"),
        ]:
            with self.subTest(code=code):
                bot = self.bot(f"from ghqnet.bot import Decision\ndef choose_move(ctx):\n    {code}\n")
                game = self.game(bot, "{}", RANDOM, "{}", "--turn-ms", "200")
                self.assertEqual((game["status"], game["reason"]), ("forfeit", reason))
                self.assertEqual((game["winner"], game["winner_bot"]), ("BLUE", "B"))
                self.assertEqual(game["actions"], int(reason == "illegal-move"))
                self.check_replay(game)

    def test_usage_and_initialization_failures_are_not_games(self):
        invalid = self.bot("choose_move = None")
        hang = self.bot("while True: pass", name="hang.py")
        for args, message in [
            ((invalid, "{}", RANDOM, "{}"), "choose_move"),
            ((hang, "{}", RANDOM, "{}", "--startup-ms", "200"), "Timed out starting"),
            (("missing.py", "{}", RANDOM, "{}"), "missing.py"),
            ((RANDOM, "not json", RANDOM, "{}"), "JSON"),
            ((RANDOM, "{}", RANDOM, "[]"), "JSON object"),
            ((RANDOM, "{}", RANDOM, "{}", "--max-turns", "0"), "positive"),
            ((RANDOM, "{}", RANDOM, "{}", "--fen", "8/8/8/8/8/8/8/7 - - r"), "rank"),
            ((RANDOM, "{}", RANDOM, "{}", "--increment-ms", "5"), "--clock-ms"),
        ]:
            with self.subTest(args=args):
                self.assertIn(message, self.invoke(*args, success=False).stderr)

    def test_resignation_preserves_moves_without_labeling_the_position(self):
        player = self.bot('def choose_move(ctx): return ["ria1", "resign"]')
        game = self.game(player, "{}", RANDOM, "{}")
        self.assertEqual((game["status"], game["reason"], game["winner_bot"]), ("win", "resign", "B"))
        self.assertIn("1. ria1 0-1", game["pgn"])
        self.assertIsNone(self.check_replay(game)[0]["outcome"])

    @unittest.skipUnless(importlib.util.find_spec("torch"), "Needs the optional training environment")
    def test_checkpoint_bot_replay_is_trainable(self):
        from ghqnet.data import read_replay
        from ghqnet.model import NetworkConfig, PolicyValueNet, save_checkpoint
        from ghqnet.train import prepare
        from ghqnet.value_targets import value_eligible

        checkpoint = self.folder / "generation.pt"
        save_checkpoint(checkpoint, PolicyValueNet(NetworkConfig(blocks=0, channels=8)))
        params = json.dumps({"checkpoint": str(checkpoint), "simulations": 0, "sample_turns": 1})
        neural = ROOT / "bots/neural.py"
        game = self.game(neural, params, RANDOM, "{}", "--seed", "8", "--max-turns", "1")
        self.assertEqual(game["status"], "unfinished")
        rows = read_replay(game["replay"])
        self.assertGreater(sum(p > 0 for p in rows[0].policy), 1)
        self.assertEqual(rows[0].model_id, hashlib.sha256(checkpoint.read_bytes()).hexdigest())
        self.assertIsNone(rows[0].value_provenance)
        self.assertEqual(len(prepare(rows)), game["actions"])

        fen = "8/8/8/3Iq3/5I2/8/8/Q7 - - r"
        self_play = self.game(neural, params, neural, params, "--fen", fen)
        row, = read_replay(self_play["replay"])
        self.assertTrue(value_eligible(row, "selfplay"))
        self.assertEqual(row.outcome, 0)

        altered = json.dumps({**json.loads(params), "simulations": 1})
        mixed = self.game(neural, params, neural, altered, "--fen", fen)
        row, = read_replay(mixed["replay"])
        self.assertFalse(value_eligible(row, "selfplay"))
        self.assertEqual(row.outcome, 0)
