import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  jest,
} from "@jest/globals";
import { BotMultiplayer } from "./engine-v2-multiplayer";
import type { BotReply } from "./analysis";
import { GameClient, type GameEngine, type Turn } from "./engine-v2";
import { allowedMoveFromUci } from "./notation-uci";

jest.mock("@/lib/console", () => ({ printWelcome: () => undefined }));
jest.mock("@/lib/api", () => ({ ghqFetch: jest.fn() }));

// A tiny turn-state machine isolates async delivery/transaction behavior from
// Python's separately tested rules and search.
function fakeEngine(): GameEngine {
  const create = (saved?: string) => {
    let state = saved
      ? JSON.parse(saved)
      : { blue: false, moves: 0, ended: false, draw: false, winner: true };
    return {
      piece_at: () => null,
      serialize: () => JSON.stringify(state),
      is_red_turn: () => !state.blue,
      is_blue_turn: () => state.blue,
      outcome: () =>
        state.ended
          ? {
              winner: state.draw ? undefined : state.winner,
              termination: state.draw ? "double-skip" : "hq-capture",
            }
          : undefined,
      is_legal: (move: { uci: () => string }) =>
        !state.ended &&
        ((!state.blue && ["skip", "a1a2xb8"].includes(move.uci())) ||
          (state.blue &&
            ["sba1", "a8a7", "b8b7", "c8c7", "a8a7xb1", "skip"].includes(
              move.uci()
            ))),
      push: (move: { uci: () => string }) => {
        const uci = move.uci();
        if (uci === "a1a2xb8") {
          state.ended = true;
          state.winner = false;
          return;
        }
        if (uci === "a8a7xb1") {
          state.ended = true;
          return;
        }
        if (uci.startsWith("sb")) return;
        if (uci === "skip" && state.blue) {
          state.ended = true;
          state.draw = true;
          return;
        }
        state.moves++;
        if (uci === "skip" || state.moves === 3) {
          state.blue = !state.blue;
          state.moves = 0;
        }
      },
    };
  };
  const BaseBoard = Object.assign(() => create(), { deserialize: create });
  return {
    BaseBoard,
    Move: { from_uci: (uci: string) => ({ uci: () => uci }) },
  } as unknown as GameEngine;
}

function answer(moves = ["sba1", "a8a7", "b8b7", "c8c7"]): BotReply {
  return { state: "test", turnMoves: moves, elapsedMs: 100 };
}

describe("Gen 3 bot integration", () => {
  let bot: BotMultiplayer;
  const human: Turn = {
    turn: 1,
    moves: [{ name: "Skip", args: [] }],
    elapsedSecs: 1,
  };
  beforeEach(() => {
    jest.useFakeTimers();
    localStorage.clear();
  });
  afterEach(() => {
    bot?.dispose();
    jest.useRealTimers();
  });

  async function sendAndWait() {
    const sending = bot.sendTurn(human);
    await jest.advanceTimersByTimeAsync(1200);
    await sending;
  }

  it.each([
    ["easy", 150, 800],
    ["medium", 250, 1200],
    ["hard", 1000, 1600],
  ] as ["easy" | "medium" | "hard", number, number][])("uses the %s policy and its clock", async (difficulty, timeMs, minimum) => {
    const play = jest.fn<() => Promise<BotReply>>().mockResolvedValue(answer());
    bot = new BotMultiplayer(fakeEngine(), "test", undefined, {
      play, dispose: jest.fn(),
    }, difficulty);
    bot.onTurnPlayed(jest.fn());
    const sending = bot.sendTurn(human);
    await jest.advanceTimersByTimeAsync(minimum - 1);
    expect(bot.loadGameTurns("test")).toHaveLength(0);
    await jest.advanceTimersByTimeAsync(1);
    await sending;
    expect(bot.loadGameTurns("test")[1].elapsedSecs).toBe(minimum / 1000);
    expect(play).toHaveBeenCalledWith(expect.any(String), {
      timeMs, difficulty, turn: 2,
    });
  });

  it("counts a slow worker toward the delay without adding another wait", async () => {
    bot = new BotMultiplayer(fakeEngine(), "test", undefined, {
      play: () => new Promise(resolve => setTimeout(() => resolve(answer()), 1900)),
      dispose: jest.fn(),
    });
    bot.onTurnPlayed(jest.fn());
    const sending = bot.sendTurn(human);
    await jest.advanceTimersByTimeAsync(1900);
    await sending;
    expect(bot.loadGameTurns("test")[1].elapsedSecs).toBe(1.9);
  });

  it("cancels the minimum wait without storing a stale exchange", async () => {
    bot = new BotMultiplayer(fakeEngine(), "test", undefined, {
      play: async () => answer(), dispose: jest.fn(),
    });
    const delivered = jest.fn();
    bot.onTurnPlayed(delivered);
    const sending = bot.sendTurn(human);
    await jest.advanceTimersByTimeAsync(500);
    await expect(bot.sendTurn(human)).rejects.toThrow("already thinking");
    bot.dispose();
    await expect(sending).rejects.toMatchObject({ name: "AbortError" });
    expect(jest.getTimerCount()).toBe(0);
    expect(bot.loadGameTurns("test")).toHaveLength(0);
    expect(delivered).not.toHaveBeenCalled();
  });

  function startGame(moves?: string[]) {
    const engine = fakeEngine();
    bot = new BotMultiplayer(engine, "test", undefined, {
      play: async () => answer(moves), dispose: jest.fn(),
    });
    return new GameClient({ engine, bot: true, playerId: "0", multiplayer: bot });
  }

  it("plays captures and moves once each and holds input until the last animation ends", async () => {
    const game = startGame();
    const unlocked: number[] = [];
    game.subscribe(() => {
      if (game.canEndTurn()) unlocked.push(game.turn);
    });
    const sending = game.endTurn();
    expect(game.isSendingTurn).toBe(true);
    expect(game.canEndTurn()).toBe(false);
    await jest.advanceTimersByTimeAsync(1200);
    await sending;
    expect(game.turn).toBe(2);
    expect(game.moves).toHaveLength(1);
    await jest.advanceTimersByTimeAsync(1);
    expect(game.botMove?.move.name).toBe("AutoCapture");
    for (let i = 0; i < 4; i++) {
      expect(game.moves).toHaveLength(2 + i);
      expect(game.canEndTurn()).toBe(false);
      expect(game.canUndo()).toBe(false);
      await game.endTurn();
      await jest.advanceTimersByTimeAsync(350);
    }
    expect(game.turn).toBe(3);
    expect(game.canEndTurn()).toBe(true);
    expect(game.botMove).toBeUndefined();
    expect(game.moves).toHaveLength(5);
    expect(game.getLastTurnMoves()).toHaveLength(4);
    expect(unlocked).toEqual([3]);
  });

  it("cancels playback on disposal and restores the complete exchange without replay", async () => {
    const game = startGame();
    const sending = game.endTurn();
    await jest.advanceTimersByTimeAsync(1250);
    await sending;
    bot.dispose();
    jest.runOnlyPendingTimers();
    expect(game.moves).toHaveLength(2);
    const restored = startGame();
    expect(restored.moves).toHaveLength(5);
    expect(restored.botMove).toBeUndefined();
    expect(restored.canEndTurn()).toBe(true);
  });

  it("reveals a bot victory only after the capture plays", async () => {
    const game = startGame(["a8a7xb1"]);
    const sending = game.endTurn();
    await jest.advanceTimersByTimeAsync(1550);
    await sending;
    expect(game.gameover).toBeUndefined();
    expect(game.canEndTurn()).toBe(false);
    await jest.advanceTimersByTimeAsync(1);
    expect(game.gameover?.winner).toBe("BLUE");
    expect(game.moves).toHaveLength(2);
  });

  it("shares the search budget across partial replies", async () => {
    const play = jest.fn<() => Promise<BotReply>>()
      .mockResolvedValueOnce({ ...answer(["a8a7"]), elapsedMs: 150 })
      .mockResolvedValueOnce(answer(["b8b7", "c8c7"]));
    bot = new BotMultiplayer(fakeEngine(), "test", undefined, { play, dispose: jest.fn() });
    bot.onTurnPlayed(jest.fn());
    await sendAndWait();
    expect(play).toHaveBeenNthCalledWith(2, expect.any(String), expect.objectContaining({ timeMs: 100 }));
    expect(bot.loadGameTurns("test")).toHaveLength(2);
  });

  it("delivers a full coordinated turn after the human turn completes, including free captures", async () => {
    const play = jest
      .fn<() => Promise<BotReply>>()
      .mockResolvedValue(answer());
    bot = new BotMultiplayer(fakeEngine(), "test", undefined, {
      play,
      dispose: jest.fn(),
    });
    const delivered = jest.fn();
    bot.onTurnPlayed(delivered);
    await sendAndWait();
    expect(play).toHaveBeenCalledTimes(1);
    expect(delivered).not.toHaveBeenCalled();
    jest.runOnlyPendingTimers();
    expect(delivered).toHaveBeenCalledWith(
      expect.objectContaining({ turn: 2, moves: expect.any(Array) })
    );
    const reply = delivered.mock.calls[0][0] as Turn;
    expect(reply.moves).toHaveLength(4);
    expect(reply.moves[0].name).toBe("AutoCapture");
  });

  it("does not commit a failed search, so sending the same turn can be retried", async () => {
    const play = jest
      .fn<() => Promise<BotReply>>()
      .mockRejectedValueOnce(new Error("Worker unavailable"))
      .mockResolvedValueOnce(answer());
    bot = new BotMultiplayer(fakeEngine(), "test", undefined, {
      play,
      dispose: jest.fn(),
    });
    bot.onTurnPlayed(jest.fn());
    await expect(bot.sendTurn(human)).rejects.toThrow("Worker unavailable");
    expect(localStorage.getItem("bot_game_history")).toBeNull();
    await sendAndWait();
    expect(play).toHaveBeenCalledTimes(2);
    const history = JSON.parse(localStorage.getItem("bot_game_history")!);
    expect(history.games).toHaveLength(1);
    expect(history.games[0].pgn).toContain("a8a7");
  });

  it("stops at HQ capture and reports the terminal outcome", async () => {
    bot = new BotMultiplayer(fakeEngine(), "test", undefined, {
      play: jest
        .fn<() => Promise<BotReply>>()
        .mockResolvedValue(answer(["a8a7xb1", "invalid"])),
      dispose: jest.fn(),
    });
    const delivered = jest.fn();
    bot.onTurnPlayed(delivered);
    await sendAndWait();
    jest.runOnlyPendingTimers();
    const reply = delivered.mock.calls[0][0] as Turn;
    expect(reply.moves).toHaveLength(1);
    expect(reply.status).toBe("hq-capture");
    expect(reply.winner).toBe("BLUE");
    const saved = bot.loadGameTurns("test");
    expect(saved).toHaveLength(2);
    expect(saved[1]).toEqual(reply);
  });

  it("persists a human terminal move and outcome without requesting a bot reply", async () => {
    const play = jest.fn<() => Promise<BotReply>>();
    bot = new BotMultiplayer(fakeEngine(), "test", undefined, {
      play,
      dispose: jest.fn(),
    });
    const delivered = jest.fn();
    bot.onTurnPlayed(delivered);
    await bot.sendTurn({
      turn: 1,
      moves: [allowedMoveFromUci("a1a2xb8")],
      elapsedSecs: 1,
    });
    expect(play).not.toHaveBeenCalled();
    expect(delivered).not.toHaveBeenCalled();
    expect(bot.loadGameTurns("test")).toEqual([
      {
        turn: 1,
        moves: [allowedMoveFromUci("a1a2xb8")],
        elapsedSecs: 1,
        status: "hq-capture",
        winner: "RED",
      },
    ]);
  });

  it("reports a drawn reply and cancels pending delivery on disposal", async () => {
    bot = new BotMultiplayer(fakeEngine(), "test", undefined, {
      play: jest
        .fn<() => Promise<BotReply>>()
        .mockResolvedValue(answer(["skip"])),
      dispose: jest.fn(),
    });
    const delivered = jest.fn();
    bot.onTurnPlayed(delivered);
    await sendAndWait();
    bot.dispose();
    jest.runOnlyPendingTimers();
    expect(delivered).not.toHaveBeenCalled();
    expect(localStorage.getItem("bot_game_history")).toContain("skip");
    expect(bot.loadGameTurns("test")[1].status).toBe("double-skip");
    expect(bot.loadGameTurns("test")[1].winner).toBeUndefined();
  });
});
