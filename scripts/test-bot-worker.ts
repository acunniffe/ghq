// Offline integration check. Run with node --import tsx scripts/test-bot-worker.ts
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { loadPyodide } from "pyodide";
import { BotClient, CpuAnalysisClient } from "../src/game/analysis";
import { BOT_DIFFICULTIES, type BotDifficulty } from "../src/game/bot-difficulty";

async function main() {
  const python = await loadPyodide();
  const source = (name: string) =>
    readFileSync(`${__dirname}/../public/${name}`, "utf8");
  const fetched: string[] = [];

  // Execute the real worker and Python sources with a local Pyodide runtime.
  function localWorker(): Worker {
    const worker = {
      onmessage: null as null | ((event: { data: unknown }) => void),
      postMessage(data: unknown) {
        void scope.onmessage({ data });
      },
      terminate() {},
    };
    const scope = {
      onmessage: async (_event: { data: unknown }) => {},
      postMessage(data: unknown) {
        worker.onmessage?.({ data });
      },
    };
    runInNewContext(source("analysis-worker.js"), {
      self: scope,
      crypto: webcrypto,
      importScripts() {},
      loadPyodide: async () => python,
      fetch: async (path: string) => {
        fetched.push(path);
        return { ok: true, text: () => source(path.slice(1)) };
      },
    });
    return worker as unknown as Worker;
  }

  python.FS.writeFile("engine.py", source("engine.py"));
  const state = python.runPython(`
import engine as e
import json
board = e.BaseBoard()
board.push(e.Move.skip())
board.serialize()
`);
  const analysis = new CpuAnalysisClient(localWorker);
  const result = await analysis.analyze(state, { timeMs: 150 });
  assert.ok(result.engineVersion && result.bestMove);
  assert.ok(!fetched.includes("/ghq_gen3.py"));
  analysis.dispose();

  const bot = new BotClient(localWorker);
  const winning = python.runPython(
    'e.BaseBoard("7q/8/7R↑/8/8/8/8/Q7 - - r").mirror().serialize()'
  );
  for (const difficulty of Object.keys(BOT_DIFFICULTIES) as BotDifficulty[]) {
    const { timeMs } = BOT_DIFFICULTIES[difficulty];
    const options = { difficulty, timeMs, turn: 2 };
    const reply = await bot.play(state, options);
    assert.equal(reply.state, state);
    assert.ok(reply.elapsedMs >= 0);
    python.globals.set("level", difficulty);
    python.globals.set("moves_json", JSON.stringify(reply.turnMoves));
    python.runPython(`
import ghq_gen3
position = board.copy()
for uci in json.loads(moves_json):
    assert position.turn == board.turn and not position.outcome()
    move = e.Move.from_uci(uci)
    assert position.is_legal(move), uci
    position.push(move)
assert position.turn != board.turn or position.outcome()
`);
    assert.equal(python.runPython("ghq_gen3.TURN_MS[level]"), timeMs);
    const capture = await bot.play(winning, { ...options, turn: 4 });
    assert.deepEqual([...capture.turnMoves], ["sba1"]);
    console.log(difficulty, reply.turnMoves, Math.round(reply.elapsedMs), "ms");
  }
  assert.equal(fetched.filter((file) => file === "/ghq_gen3.py").length, 1);
  bot.dispose();
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
