"""Rules, portability and promotion invariants for the classical shared planner."""
from collections import Counter
import json
import math
from pathlib import Path
import random
import tempfile
import time
import unittest
from unittest.mock import patch

from ghqnet import shared_search as search
from ghqnet.bot import BotContext, BotSpec, _load_player
from ghqnet.evolution import diversity, evaluation, fixture, openings, shared
from ghqnet.evolution.sandbox import InvalidPolicy
from ghqnet.evolution.selection import parents
from ghqnet.evolution.storage import digest, read, save
from ghqnet.evolution.tournament import schedule
from ghqnet.play import _opening, play_game
from ghqnet.rules import e


def ctx(board, ms=1000):
    return BotContext(board, tuple(sorted(m.uci() for m in board.generate_legal_moves())),
                      {}, 137, random.Random(137), 1, (), (), ms)


def planner(**params):
    return search.Planner(search.base_evaluate, lambda b, m, p: 0, "test", params)


def enumerate_all(board, side, turns):
    """Slow rules-only reference. Depth changes only when the turn changes."""
    outcome = board.outcome()
    if outcome:
        if outcome.winner is None:
            return 0
        return search.WIN if outcome.winner == side else -search.WIN
    legal = list(board.generate_legal_moves())
    if not turns and legal[0].name != "AutoCapture":
        return search.base_evaluate(board, side)
    values = []
    for move in legal:
        child = board.copy()
        child.push(move)
        values.append(enumerate_all(child, side, turns - int(child.turn != board.turn)))
    return (max if board.turn == side else min)(values)


class SharedPlannerTests(unittest.TestCase):
    def test_forced_captures_and_safe_fallback(self):
        for fen, prefix in [
            ("7q/8/7R↑/8/8/8/8/Q7 - - r", {"sbh8"}),
            ("8/8/8/8/8/8/7r↓/q6Q - - b", {"sbh1"}),
            ("7q/8/8/8/8/2IiI3/2r←I4/Q7 - - r", {"sfc2", "sfd3"}),
        ]:
            board = e.BaseBoard(fen)
            chooser = planner()
            moves = chooser(ctx(board, ms=0))
            self.assertEqual(set(moves[:len(prefix)]), prefix)
            actual, final = search._legal_plan(board, moves)
            self.assertEqual(actual, moves)
            self.assertTrue(final.turn != board.turn or final.outcome())
            self.assertTrue(chooser.search_metrics["fallback"])

    def test_direct_and_two_action_wins_preserved_across_color_and_hostile_ordering(self):
        for fen in ["6Iq/8/6I1/8/8/8/8/Q7 - - r", "8/8/8/4q3/2I5/4I3/8/Q7 - - r"]:
            board = e.BaseBoard(fen)
            for original in (board, board.mirror()):
                chooser = search.Planner(lambda b, p: -1e9, lambda b, m, p: -1000, "hostile", {})
                before = original.serialize()
                moves = chooser(ctx(original))
                self.assertEqual(before, original.serialize())
                path, final = search._legal_plan(original, moves + ("skip",))
                self.assertEqual(path, moves)
                self.assertEqual(final.outcome().winner, original.turn)
                self.assertFalse(chooser.search_metrics["fallback"])

    def test_exhaustive_tiny_positions_agree_with_cached_and_uncached_planner(self):
        for fen in ("7q/8/8/8/8/8/8/Q7 - - r", "7q/8/8/8/8/2IiI3/2r←I4/Q7 - - r",
                    "8/8/8/4q3/2I5/4I3/8/Q7 - - r"):
            board = e.BaseBoard(fen)
            if not fen.startswith("7q/8/8/8/8/2"):
                board.turn_moves = 2
            expected = enumerate_all(board.copy(), board.turn, 1)
            for cache in (False, True):
                work = search.Search(search.base_evaluate, None, "pure", board.turn, time.monotonic() + 12,
                                     Counter(), cache=cache, exhaustive=True)
                self.assertAlmostEqual(work.minimax(board, 1, 1), expected)
                self.assertAlmostEqual(work.minimax(board, 1, 1), expected)
                if cache:
                    self.assertGreater(work.cache_hits, 0)
                work.history[board._transposition_key()] = 3
                self.assertEqual(work.minimax(board, 1, 1), 0)

    def test_private_history_full_position_keys_and_perspective(self):
        left, right = planner(node_budget=30), planner(node_budget=30)
        board = e.BaseBoard()
        left(ctx(board))
        self.assertTrue(left.history)
        self.assertFalse(right.history)
        work = search.Search(lambda b, side: (1 if side else -1) * (2 + b.turn_moves),
                             None, "test", e.RED, math.inf, Counter())
        self.assertEqual(work.score(board, e.RED), -2)
        self.assertEqual(work.score(board, e.BLUE), 2)
        board.turn_moves = 1
        self.assertEqual(work.score(board, e.RED), -3)
        board.turn_pieces = 1
        work.score(board, e.RED)
        board.free_capture_num_allowed = 1
        work.score(board, e.RED)
        self.assertEqual(len(work.scores), 5)
        self.assertEqual(work.cache_hits, 0)

    def test_interruption_keeps_the_completed_plan_and_stays_inside_budget(self):
        board = e.BaseBoard()
        completed = []
        original = search.Search.iteration

        def interrupt(run, board, depth, width, previous):
            if depth > 1:
                raise search.OutOfTime
            result = original(run, board, depth, width, previous)
            completed.append(result[1])
            return result

        with patch.object(search.Search, "iteration", interrupt):
            chooser = planner()
            moves = chooser(ctx(board, ms=3000))
        self.assertEqual(moves, completed[-1])
        self.assertEqual(chooser.search_metrics["completed_depth"], 1)
        self.assertEqual(chooser.search_metrics["termination"], "deadline")
        quick = planner()
        actual = quick(ctx(board, ms=250))
        self.assertLess(quick.search_metrics["elapsed_ms"], 250)
        self.assertEqual(actual, search._legal_plan(board, actual)[0])

    def test_versioned_portable_snapshots_match_development_with_identical_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            params = {"node_budget": 180}
            engines = {}
            for name in shared.PROFILES:
                hooks = shared.profile_source(name)
                engine = shared.identity("shared-2")
                folder = Path(tmp) / name
                _, info = shared.materialize(folder, hooks, engine, params)
                shared.verify(folder, info)
                engines[name] = info["engine_sha256"]
                self.assertEqual(info["combined_sha256"], digest(folder / "policy.py"))
                base = BotSpec.load(shared.PROFILE_DIR / f"{name}.py", params)
                portable = BotSpec.load(folder / "policy.py", params)
                for turns in (0, 4):
                    board = _opening(9708, turns)[1]
                    dev = _load_player(base, 7)
                    packed = _load_player(portable, 7)
                    self.assertEqual(dev(ctx(board, 5000)), packed(ctx(board, 5000)))
                    self.assertEqual(dev.search_metrics["nodes"], packed.search_metrics["nodes"])
                (folder / "hooks.py").write_text(hooks + "# changed")
                with self.assertRaises(ValueError):
                    shared.verify(folder, info)
                a, b = (shared.bundle(hooks, shared.identity(v), params) for v in shared.VERSIONS)
                self.assertNotEqual(a[1]["combined_sha256"], b[1]["combined_sha256"])
                self.assertEqual(a[1]["policy_sha256"], b[1]["policy_sha256"])
            self.assertEqual(len(set(engines.values())), 1)

    def test_seat_limit_follows_policy_and_search_replays(self):
        a, b = (BotSpec.load(shared.PROFILE_DIR / (name + ".py"), {"node_budget": 180})
                for name in shared.PROFILES[:2])
        with tempfile.TemporaryDirectory() as tmp:
            for game in (1, 2):
                row = play_game(a, b, game=game, seed=7, max_turns=2, turn_ms_a=250,
                                turn_ms_b=1000, replay_dir=tmp)
                self.assertEqual(row["status"], "unfinished")
                self.assertIsNone(row["turn_ms"])
                self.assertEqual(row["turn_ms_by_bot"], {"A": 250, "B": 1000})
                self.assertEqual(row["players"]["RED"]["turn_ms"], 250 if game == 1 else 1000)
                with Path(row["replay"]).open() as f:
                    self.assertEqual(json.loads(next(f))["metadata"]["game"], row)
                self.assertTrue(all(turn["search"][0]["engine"] == "shared-2" for turn in row["trajectory"]))
            equal = play_game(a, b, seed=6, max_turns=2, turn_ms=1000)
            explicit = play_game(a, b, seed=6, max_turns=2, turn_ms_a=1000, turn_ms_b=1000)
            self.assertEqual(equal["final_state"], explicit["final_state"])
            with self.assertRaises(ValueError):
                play_game(a, b, seed=6, turn_ms_a=250, clock_ms=2000)

    def test_hooks_cannot_replace_engine_or_use_nondeterministic_and_mutating_calls(self):
        hooks = shared.profile_source("attacker")
        for bad in ("import random", "def mutate(b): b.push(None)", "while True: pass",
                    "def walk(b): return list(b.generate_legal_moves())", "def t(): return time.time()"):
            with self.assertRaises(InvalidPolicy):
                shared.validate(hooks + "\n" + bad)
        for bad in ("from ghqnet.shared_search import Planner", "import ghqnet.shared_search as p"):
            with self.assertRaises(InvalidPolicy):
                diversity.validate_source(bad)
        board = e.BaseBoard()
        with self.assertRaisesRegex(ValueError, "Non-finite"):
            search.Search(lambda b, s: math.nan, None, "bad", e.RED, math.inf, Counter()).score(board, e.RED)

    def test_independent_champion_cannot_replace_shared_parent(self):
        def bot(name, engine):
            return dict(path=name, fingerprint=name, session=name, shared={"engine_sha256": engine})
        entries = {"free": bot("free", None), "right": bot("right", "pinned"), "old": bot("old", "old")}
        ranking = [dict(bot=k, eligible=True) for k in entries]
        result = evaluation.select(None, ranking, entries, bot("seed", None), [], 2, engine={"sha256": "pinned"})
        self.assertEqual(result["challenger"], "free")
        self.assertEqual(result["elites"], ["right"])
        slots = list(parents(10, ["right"], ["bot-08", "bot-09", "bot-10"], parent_slots=2))
        self.assertEqual(slots[:3], [("bot-01", "right", True), ("bot-02", "seed", False),
                                     ("bot-03", "right", False)])

    def test_paired_resampling_and_openings(self):
        self.assertEqual(fixture.interval([[.5, .5], [.5, .5]], 19, 100), [.5, .5])
        base = e.BaseBoard("7q/8/8/8/8/2IiI3/2r←I4/Q7 - - r")
        sets = openings.make_pairs("fixed", 4, iter([base.serialize()]), set())
        self.assertEqual([p["family"] for p in sets], list(openings.FAMILIES))
        self.assertEqual(len({p["starting_fen"] for p in sets}), 4)
        for p in sets:
            self.assertFalse(p["pair_seed"] % 2)
        self.assertEqual(sets[-1]["initial_state"], base.serialize())

    def test_frozen_opening_waves_share_both_colors_and_every_family(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            generation = root / "generation-0001"
            config = dict(seed=111, population=10, games_per_pair=2, history=True, opening_turns=2)
            opponents = {k: [f"{k}-{i}" for i in range(n)] for k, n in (("archive", 3), ("holdout", 4))}
            states = [_opening(i * 2, 8)[1].serialize() for i in range(40)]
            save(root / "tactical.json", {"tournament-01": states[:25], "archive": states[25:28],
                                          "holdout": states[28:]})
            openings.freeze_generation(root, generation, config, 1, opponents)
            one = read(generation / "openings.json")
            openings.freeze_generation(root, generation, config, 1, opponents)
            self.assertEqual(one, read(generation / "openings.json"))
            seen = set()
            for stage, fixtures in one.items():
                self.assertEqual({p["family"] for p in fixtures.values()}, set(openings.FAMILIES))
                for position in fixtures.values():
                    if position["family"] != "standard":
                        self.assertNotIn(position["starting_fen"], seen)
                        seen.add(position["starting_fen"])
                if not stage.startswith("tournament"):
                    continue
                names = [f"bot-{i+1:02d}" for i in range(10)]
                counts = {name: Counter() for name in names}
                for game in schedule(names, 2, 111, 1, stage):
                    family = fixtures[str(game.seed - (game.game - 1) % 2)]["family"]
                    for name in game.seats.values():
                        counts[name][family] += 1
                self.assertTrue(all(c == counts[names[0]] for c in counts.values()))
                self.assertEqual(sorted(counts[names[0]].values()), [4, 4, 4, 6])
            self.assertEqual(Counter(p["family"] for p in one["holdout"].values()),
                             Counter(dict.fromkeys(openings.FAMILIES, 4)))

    def test_score_requires_cross_style_gains_no_regression_and_no_forfeits(self):
        jobs, rows = [], []

        def add(name, tag, index, color, winner):
            ident = str(len(jobs))
            jobs.append(dict(name=ident, profile=name, test=tag, second=tag.split("-")[0],
                             position=dict(pair_seed=index * 2, family=openings.FAMILIES[index % 4],
                                           starting_fen="start" if index % 4 == 0 else str(index))))
            rows.append(dict(fixture=ident, trajectory=[], players={"RED": {"bot": color}},
                             status="win", winner_bot=winner))

        for name in shared.PROFILES:
            for i in range(20):
                for color in "AB":
                    add(name, "direct", i, color, "A")
            for ref in ("historical", "independent"):
                for version in shared.VERSIONS:
                    for i in range(4):
                        for color in "AB":
                            add(name, f"{ref}-{version}", i, color, color)
        spec = dict(games=len(jobs), jobs=jobs, pairs=20, profiles=shared.PROFILES, mode="engine", seed=102,
                    rules=dict(overall=.55, each_profile=.50, bootstrap_replicates=100, max_forfeits=0))
        result = fixture.score(spec, rows)
        self.assertTrue(result["passed"])
        self.assertEqual(result["scores"]["direct"]["points"], 120)
        self.assertEqual(result["scores"]["confirmation/shared-2"]["points"], 24)
        self.assertEqual(result["openings"]["standard"], dict(pairs=5, boards=1))
        self.assertIn("Both confirmation opponents | 24/48 | 24/48", fixture.report(spec, result))
        self.assertEqual(result["interval"], [1, 1])
        rows[0].update(status="unfinished", winner_bot=None)
        rows[1].update(status="draw", winner_bot=None)
        rows[2].update(status="forfeit", winner_bot="B")
        rows[-2].update(winner_bot="B")
        result = fixture.score(spec, rows)
        self.assertFalse(result["passed"])
        self.assertEqual(result["scores"]["direct"]["points"], 117.5)
        self.assertIn("Candidate forfeited", result["reasons"])
        self.assertIn("Regression against independent opponent", result["reasons"])
        for row in rows[:21]:
            row.update(status="win", winner_bot="B")
        self.assertIn("Below 50% for attacker", fixture.score(spec, rows)["reasons"])
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            fixture.score(spec, rows[:-1])


if __name__ == "__main__":
    unittest.main()
