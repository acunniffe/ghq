import { GameEngine, PythonBoard, Turn } from "./engine-v2";
import { allowedMoveFromUci, allowedMoveToUci } from "./notation-uci";
import { ghqFetch, SendTurnRequest } from "@/lib/api";
import { createPGN, pgnToTurns } from "./pgn";
import { API_URL } from "@/app/live/config";
import { BotClient } from "./analysis";
import { BOT_DIFFICULTIES, BotDifficulty } from "./bot-difficulty";
import type { AllowedMove, GameoverReason } from "./engine";

export type OnTurnPlayedCallback = (turn: Turn) => void;
type OnBotMove = (turnNumber: number, move: AllowedMove) => void;
const BOT_MOVE_MS = 350;

class TurnReplicator {
  private turns: Map<number, Turn> = new Map();
  private nextExpectedTurn = 1;
  private callbacks: OnTurnPlayedCallback[] = [];

  addCallback(callback: OnTurnPlayedCallback): void {
    this.callbacks.push(callback);
  }

  receiveTurns(incomingTurns: Turn[], skipDelivery = false): void {
    if (skipDelivery) {
      for (const turn of incomingTurns) {
        if (turn.turn === this.nextExpectedTurn) {
          this.nextExpectedTurn++;
        }
      }
      this.deliverOrderedTurns();
      return;
    }

    for (const turn of incomingTurns) {
      if (!this.turns.has(turn.turn)) {
        this.turns.set(turn.turn, turn);
      }
    }

    this.deliverOrderedTurns();
  }

  private deliverOrderedTurns(): void {
    while (this.turns.has(this.nextExpectedTurn)) {
      const turn = this.turns.get(this.nextExpectedTurn)!;
      this.callbacks.forEach((callback) => callback(turn));
      this.turns.delete(this.nextExpectedTurn);
      this.nextExpectedTurn++;
    }
  }
}

export interface Multiplayer {
  initGame(): Promise<void>;
  sendTurn(turn: Turn): Promise<void>;
  onTurnPlayed(callback: OnTurnPlayedCallback, onBotMove?: OnBotMove): void;
}

interface BotGameHistory {
  games: { id: string; pgn: string }[];
}

export class BotMultiplayer implements Multiplayer {
  private board: PythonBoard;
  private _callbacks: OnTurnPlayedCallback[];
  private _id: string;
  private disposed = false;
  private replyTimer?: ReturnType<typeof setTimeout>;
  private cancelWait?: () => void;
  private moveListeners: OnBotMove[] = [];
  private sending = false;

  constructor(
    private engine: GameEngine,
    id: string,
    private fen?: string,
    private opponent: Pick<BotClient, "play" | "dispose"> = new BotClient(),
    private difficulty: BotDifficulty = "medium"
  ) {
    this.board = this.engine.BaseBoard(fen);
    this._id = id;
    this._callbacks = [];
  }

  loadGameTurns(id: string): Turn[] {
    const d = localStorage.getItem("bot_game_history");
    if (!d) {
      return [];
    }
    const games = JSON.parse(d) as BotGameHistory;
    const pgn = games.games?.find((game) => game.id === id)?.pgn ?? "";
    return pgnToTurns(pgn);
  }

  private appendGameTurns(id: string, ...turns: Turn[]): void {
    const games = JSON.parse(
      localStorage.getItem("bot_game_history") || '{"games":[]}'
    ) as BotGameHistory;
    const currentGame = games.games.find((game) => game.id === id) || {
      id,
      pgn: "",
    };

    // Remove the current game from the list
    games.games = games.games.filter((game) => game.id !== id);

    // Store a whole exchange in one write, even if the tab closes during playback.
    currentGame.pgn = createPGN([...pgnToTurns(currentGame.pgn), ...turns]);

    // Add the current game back to the list
    if (!games.games) {
      games.games = [];
    }
    games.games.push(currentGame);

    // Limit the number of games to 10
    if (games.games.length > 10) {
      games.games = games.games.slice(-10);
    }

    localStorage.setItem("bot_game_history", JSON.stringify(games));
  }

  async initGame(): Promise<void> {
    this.board = this.engine.BaseBoard(this.fen);
    const turns = this.loadGameTurns(this._id);
    if (this._callbacks.length === 0) {
      throw new Error("onTurnPlayed callback not set");
    }
    for (const turn of turns) {
      for (const move of turn.moves) {
        const allowedMove = this.engine.Move.from_uci(allowedMoveToUci(move));
        this.board.push(allowedMove);
      }
      this._callbacks.forEach((callback) => callback(turn));
    }
  }

  async sendTurn(turn: Turn): Promise<void> {
    if (this.disposed) throw new DOMException("Bot closed", "AbortError");
    if (turn.status) {
      this.dispose();
      this.appendGameTurns(this._id, turn);
      return;
    }
    if (this.sending || this.replyTimer !== undefined) throw new Error("The bot is already thinking.");
    if (this._callbacks.length === 0) throw new Error("onTurnPlayed callback not set");
    this.sending = true;
    try {
      await this.calculateReply(turn);
    } finally {
      this.sending = false;
    }
  }

  private async calculateReply(turn: Turn): Promise<void> {
    // Stage the whole exchange so a failed worker request can be retried without
    // applying the human's turn or appending history twice.
    const board = this.engine.BaseBoard.deserialize(this.board.serialize());
    for (const move of turn.moves) {
      const allowedMove = this.engine.Move.from_uci(allowedMoveToUci(move));
      if (!board.is_legal(allowedMove)) throw new Error("The submitted turn contains an illegal move.");
      board.push(allowedMove);
    }

    const humanOutcome = board.outcome();
    if (humanOutcome || board.is_red_turn()) {
      if (humanOutcome) {
        turn = {
          ...turn,
          status: humanOutcome.termination as GameoverReason,
          winner: humanOutcome.winner === false ? "RED" : humanOutcome.winner === true ? "BLUE" : undefined,
        };
      }
      this.appendGameTurns(this._id, turn);
      this.board = board;
      return;
    }

    const replyTurn: Turn = {
      turn: turn.turn + 1,
      moves: [],
      elapsedSecs: 0,
    };
    const started = performance.now();
    const preset = BOT_DIFFICULTIES[this.difficulty];
    let remainingMs: number = preset.timeMs;
    // Search normally returns the entire remaining turn. Re-search a partial
    // fallback if its time budget expired during turn generation.
    for (let attempt = 0; attempt < 8 && board.is_blue_turn() && !board.outcome(); attempt++) {
      const result = await this.opponent.play(board.serialize(), {
        timeMs: Math.max(25, remainingMs),
        difficulty: this.difficulty,
        turn: replyTurn.turn,
      });
      // Use engine-reported search time so initial Python loading is excluded.
      // Reserve only the minimum search window for completing a partial turn.
      remainingMs = Math.max(0, remainingMs - result.elapsedMs);
      if (this.disposed) throw new DOMException("Bot closed", "AbortError");
      const plan = result.turnMoves;
      if (!plan.length) throw new Error("The bot did not return a legal turn. Please try again.");
      for (const uci of plan) {
        if (!board.is_blue_turn() || board.outcome()) break;
        const move = this.engine.Move.from_uci(uci);
        if (!board.is_legal(move)) throw new Error("The bot returned an illegal move. Please try again.");
        board.push(move);
        replyTurn.moves.push(allowedMoveFromUci(uci));
      }
    }
    if (board.is_blue_turn() && !board.outcome()) throw new Error("The bot could not finish its turn. Please try again.");
    const outcome = board.outcome();
    if (outcome) {
      replyTurn.status = outcome.termination as GameoverReason;
      replyTurn.winner = outcome.winner === false ? "RED" : outcome.winner === true ? "BLUE" : undefined;
    }
    // Count worker startup and all partial searches toward one visible wait.
    const waitMs = preset.minimumThinkMs - (performance.now() - started);
    if (waitMs > 0) {
      await new Promise<void>((resolve, reject) => {
        const timer = setTimeout(resolve, waitMs);
        this.cancelWait = () => {
          clearTimeout(timer);
          reject(new DOMException("Bot closed", "AbortError"));
        };
      });
      this.cancelWait = undefined;
    }
    if (this.disposed) throw new DOMException("Bot closed", "AbortError");
    replyTurn.elapsedSecs = Math.round((performance.now() - started) / 100) / 10;
    this.appendGameTurns(this._id, turn, replyTurn);
    this.board = board;

    // Let GameClient finish the human's turn before delivering the reply.
    let index = 0;
    const advance = () => {
      if (this.disposed) return;
      if (this.moveListeners.length && index < replyTurn.moves.length) {
        const move = replyTurn.moves[index++];
        this.moveListeners.forEach((listener) => listener(replyTurn.turn, move));
        this.replyTimer = setTimeout(advance, BOT_MOVE_MS);
      } else {
        this.replyTimer = undefined;
        this._callbacks.forEach((callback) => callback(replyTurn));
      }
    };
    this.replyTimer = setTimeout(advance, 0);
  }

  onTurnPlayed(callback: OnTurnPlayedCallback, onBotMove?: OnBotMove): void {
    this._callbacks.push(callback);
    if (onBotMove) this.moveListeners.push(onBotMove);
  }

  dispose() {
    this.disposed = true;
    this.opponent.dispose();
    this.cancelWait?.();
    this.cancelWait = undefined;
    clearTimeout(this.replyTimer);
    this._callbacks = [];
    this.moveListeners = [];
  }
}

export class OnlineMultiplayer implements Multiplayer {
  private abortController?: AbortController;
  private eventSource?: EventSource;
  private isConnected = false;
  private retryCount = 0;
  private maxRetries = 20;
  private baseRetryDelay = 1000;
  private replicator: TurnReplicator;

  constructor(
    private id: string,
    private credentials: string,
    private playerId: string,
    private getToken: () => Promise<string | null>
  ) {
    this.replicator = new TurnReplicator();
  }

  async initGame(): Promise<void> {
    this.streamTurnsSSE();
  }

  private async streamTurns(): Promise<void> {
    // NB(tyler): This streaming code is mostly Cursor and I apologize for it.
    if (this.abortController?.signal.aborted) {
      return;
    }

    // TODO(tyler): seems like tokens are expiring, we should figure out how to refresh the connection or do something else.

    try {
      const token = await this.getToken();
      this.abortController = new AbortController();

      // NB(tyler): for now, we still use the old API for sending turns
      const response = await fetch(`${API_URL}/v3/match/${this.id}/turns`, {
        headers: {
          Authorization: `Bearer ${token}`,
          Accept: "text/event-stream",
        },
        signal: this.abortController.signal,
      });

      if (!response.ok) {
        throw new Error(`Failed to connect: ${response.statusText}`);
      }

      if (!response.body) {
        throw new Error("Response body is null");
      }

      this.isConnected = true;
      this.retryCount = 0;

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { done, value } = await reader.read();

        if (done) {
          console.log("Stream complete");
          break;
        }

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() || "";

        for (const line of lines) {
          if (line.startsWith("data: ")) {
            const data = line.slice(6);
            try {
              const parsed = JSON.parse(data);
              // console.log("Received turns:", parsed);

              if (parsed.turns && Array.isArray(parsed.turns)) {
                this.replicator.receiveTurns(parsed.turns);
              }
            } catch (error) {
              console.error("Error parsing SSE data:", error);
            }
          }
        }
      }
    } catch (error) {
      if (error instanceof Error && error.name === "AbortError") {
        console.log("Stream aborted");
        return;
      }

      console.error("Stream error:", error);
      this.isConnected = false;

      if (this.retryCount < this.maxRetries) {
        this.retryCount++;
        const delay = Math.min(
          this.baseRetryDelay * Math.pow(2, this.retryCount - 1),
          30_000
        );
        console.log(
          `Reconnecting in ${delay}ms (attempt ${this.retryCount}/${this.maxRetries})`
        );

        await new Promise((resolve) => setTimeout(resolve, delay));
        await this.streamTurns();
      } else {
        console.error(
          `Failed to connect after ${this.maxRetries} attempts. Giving up.`
        );
        throw error;
      }
    }
  }

  private streamTurnsSSE(): void {
    const url = `${API_URL}/v3/match/${this.id}/turns`;
    this.eventSource = new EventSource(url);

    this.eventSource.onopen = () => {
      this.isConnected = true;
    };

    this.eventSource.onmessage = (event) => {
      try {
        const parsed = JSON.parse(event.data);

        if (parsed.turns && Array.isArray(parsed.turns)) {
          this.replicator.receiveTurns(parsed.turns);
        }
      } catch (error) {
        console.error("Error parsing SSE data:", error);
      }
    };

    this.eventSource.onerror = () => {
      this.isConnected = false;
    };
  }

  async sendTurn(turn: Turn): Promise<void> {
    const request: SendTurnRequest = {
      turn,
      playerId: this.playerId,
      credentials: this.credentials,
    };

    const data = await ghqFetch<any>({
      url: `${API_URL}/v3/match/${this.id}/turns`,
      method: "POST",
      body: JSON.stringify(request),
      getToken: this.getToken,
    });

    if (data.error) {
      throw new Error(data.error);
    }

    this.replicator.receiveTurns([turn], true);
  }

  onTurnPlayed(callback: OnTurnPlayedCallback): void {
    this.replicator.addCallback(callback);
  }

  disconnect(): void {
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = undefined;
    }
    if (this.eventSource) {
      this.eventSource.close();
      this.eventSource = undefined;
    }
  }
}
