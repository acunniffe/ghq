"use client";

import PlayArea from "./PlayArea";
import Sidebar from "./Sidebar";
import GameoverDialog from "./GameoverDialog";
import { useEffect, useMemo, useState } from "react";
import MobileHeader from "../MobileHeader";
import {
  GameClient,
  GameClientOptions,
  GameEngine,
  useEngine,
} from "@/game/engine-v2";
import { useGameClient } from "./useGameClient";
import useSeek from "./useSeek";
import { useSettings } from "./useSettings";
import { cn } from "@/lib/utils";
import {
  BotMultiplayer,
  Multiplayer,
  OnlineMultiplayer,
} from "@/game/engine-v2-multiplayer";
import { useAuth } from "@clerk/nextjs";
import GameLoader from "./GameLoader";
import { MatchV3 } from "@/lib/types";
import { useUsers } from "./useUsers";
import { GameoverReason, GameoverState } from "@/game/engine";
import { prepareAnalysisImport, ImportFormat } from "@/game/analysis-import";
import { useBoardArrow } from "@/game/BoardArrowProvider";
import { config } from "@/lib/config";

export interface GHQBoardV3Props extends GameClientOptions {
  credentials?: string;
  match?: MatchV3;
  isLearning?: boolean;
}

export function GHQBoardV3(opts: GHQBoardV3Props) {
  return config.useClerk && !opts.bot ? (
    <AuthenticatedBoard opts={opts} />
  ) : (
    <BoardContent opts={opts} auth={localAuth} />
  );
}

const localAuth = { isSignedIn: false, getToken: async () => null };

function AuthenticatedBoard({ opts }: { opts: GHQBoardV3Props }) {
  const auth = useAuth();
  return <BoardContent opts={opts} auth={auth} />;
}

function BoardContent({
  opts,
  auth,
}: {
  opts: GHQBoardV3Props;
  auth: { isSignedIn?: boolean; getToken: () => Promise<string | null> };
}) {
  const [loaded, setLoaded] =
    useState<Pick<GameClientOptions, "fen" | "initialTurns">>();
  const [revision, setRevision] = useState(0);
  const { engine } = useEngine();
  const { setBoardArrows } = useBoardArrow();
  const canImport =
    opts.isPassAndPlayMode &&
    !opts.bot &&
    !opts.isOnline &&
    !opts.isTutorial &&
    !opts.match &&
    !opts.credentials;
  function load(format: ImportFormat, text: string) {
    if (!engine) throw new Error("The engine is still loading.");
    const next = prepareAnalysisImport(engine, format, text);
    // Construct before committing so replay failures leave the current board intact.
    new GameClient({ ...opts, ...next, engine });
    setLoaded(next);
    setRevision((value) => value + 1);
    setBoardArrows([]);
  }
  return (
    <BoardSession
      key={opts.bot ? JSON.stringify([opts.id, opts.botDifficulty, opts.fen]) : revision}
      engine={engine}
      opts={{ ...opts, ...loaded }}
      auth={auth}
      onLoad={canImport ? load : undefined}
    />
  );
}

function BoardSession({
  opts,
  auth,
  onLoad,
  engine,
}: {
  opts: GHQBoardV3Props;
  auth: { isSignedIn?: boolean; getToken: () => Promise<string | null> };
  onLoad?: (format: ImportFormat, text: string) => void;
  engine: GameEngine | null;
}) {
  const { isSignedIn, getToken } = auth;
  const [multiplayer, setMultiplayer] = useState<Multiplayer | undefined>(
    undefined
  );

  const [settings, setSettings] = useSettings();

  useEffect(() => {
    if (!engine) {
      return;
    }

    if (opts.bot && opts.id) {
      const multiplayer = new BotMultiplayer(engine, opts.id, opts.fen, undefined, opts.botDifficulty);
      setMultiplayer(multiplayer);
      return () => multiplayer.dispose();
    }

    if (
      opts.credentials !== undefined &&
      opts.id &&
      isSignedIn !== undefined &&
      opts.playerId &&
      getToken
    ) {
      const multiplayer = new OnlineMultiplayer(
        opts.id,
        opts.credentials,
        opts.playerId,
        getToken
      );
      setMultiplayer(multiplayer);
      return () => {
        multiplayer.disconnect();
      };
    }
  }, [opts.bot, opts.botDifficulty, opts.id, opts.fen, engine, isSignedIn, getToken]);

  const realGame = useGameClient({
    ...opts,
    engine,
    multiplayer,
  });

  const simGame = useGameClient({
    ...opts,
    engine,
    isReplayMode: true,
    isPassAndPlayMode: true,
  });

  const userIds = useMemo(() => {
    if (opts.match) {
      return [opts.match.player0UserId, opts.match.player1UserId];
    }
    return [];
  }, [opts.match]);
  const { users } = useUsers({ userIds });

  const gameover = useMemo(() => {
    return getGameover(realGame, opts.match);
  }, [realGame, opts.match, realGame?.gameover]);

  // Hack so we can debug in the console
  if (typeof window !== "undefined") {
    (window as any).realGame = realGame;
    (window as any).simGame = simGame;
  }

  const { seek, seekIndex, game, showSim } = useSeek({ realGame, simGame });

  if (!game || (opts.bot && !multiplayer)) {
    return <GameLoader message="Loading engine..." />;
  }

  return (
    <div
      className={cn("game-layout flex flex-col md:flex-row", showSim ? "bg-muted" : "")}
    >
      <div className="block sm:hidden mb-1">
        <MobileHeader />
      </div>
      {!opts.isTutorial && (
        <Sidebar
          game={realGame || game}
          activeGame={game}
          seek={seek}
          gameover={gameover}
          seekIndex={seekIndex}
          className="order-3 md:order-1 mt-8 md:mt-0"
          settings={settings}
          setSettings={setSettings}
          isLearning={opts.isLearning}
          onLoad={onLoad}
        />
      )}
      <PlayArea
        match={opts.match}
        className="order-1 md:order-2 m-auto"
        game={game}
        users={users}
        seek={seek}
        settings={settings}
      />
      <GameoverDialog
        game={realGame || game}
        match={opts.match}
        gameover={gameover}
        users={users}
      />
    </div>
  );
}

function getGameover(
  game: GameClient | null,
  match?: MatchV3
): GameoverState | undefined {
  if (!game) {
    return undefined;
  }

  // If the game was aborted, we can show that first
  if (match?.status === "ABORTED") {
    return {
      winner: undefined,
      status: "DRAW", // TODO(tyler): technically not a draw or a win, but it's the closest thing we have
      reason: "cancelled",
    };
  }

  // If the match object from the database is available, use it to get the gameover state first.
  if (match?.status && match.gameoverReason) {
    const winner =
      match.status === "WIN"
        ? match.player0UserId === match.winnerUserId
          ? "RED"
          : "BLUE"
        : undefined;
    return {
      winner,
      status: match.status as "WIN" | "DRAW",
      reason: match.gameoverReason as GameoverReason,
    };
  }

  // Otherwise use the gameover from the game client.
  return game.gameover;
}
