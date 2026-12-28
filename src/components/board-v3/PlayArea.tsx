"use client";

import React, { useEffect, useMemo, useState } from "react";
import { getOpponent } from "../../game/board-moves";

import { updateReserveClick, UserActionState } from "./state";
import Reserve from "./Reserve";
import MoveProgressBar from "./MoveProgressBar";
import Board from "./Board";
import classNames from "classnames";
import ControlsView from "./ControlsView";
import useBoard from "./useBoard";
import { Settings } from "./SettingsMenu";
import { GameClient, Player } from "@/game/engine-v2";
import { pieceSizes } from "@/game/constants";
import { useMeasure } from "@uidotdev/usehooks";
import { squareSizes } from "@/game/constants";
import { SeekFunc } from "./useSeek";
import { MatchV3, User } from "@/lib/types";
import { ReserveFleet } from "@/game/engine";

interface PlayAreaProps {
  className: string;
  game: GameClient;
  users: User[];
  match?: MatchV3;
  seek: SeekFunc;
  settings: Settings;
}

export default function PlayArea({
  className,
  game,
  match,
  users,
  seek,
  settings,
}: PlayAreaProps) {
  const [userActionState, setUserActionState] = useState<UserActionState>({});
  const [viewPlayerPref, setViewPlayerPref] = useState<Player>("RED");
  const currentPlayerTurn = useMemo(
    () => game.currentPlayerTurn(),
    [game, game.turn]
  );
  const { isReplayMode, isTutorial, isPassAndPlayMode, playerId } = game;
  const { measureRef, squareSize, pieceSize } = useBoardDimensions(isTutorial);
  const [overridePOV, setOverridePOV] = useState<Player | undefined>(undefined);

  const defaultPlayerPOV = "RED";

  // Note: playerId is null in local play (non-multiplayer, non-bot), also when spectating, replaying, and tutorials.
  const currentPlayer = useMemo(() => {
    if (isReplayMode) {
      return defaultPlayerPOV;
    }
    return !playerId ? currentPlayerTurn : playerIdToPlayer(playerId);
  }, [currentPlayerTurn, playerId, isReplayMode, game.turn]);

  const isFlipped = useMemo(() => viewPlayerPref === "BLUE", [viewPlayerPref]);

  useEffect(() => {
    if (overridePOV) {
      setViewPlayerPref(overridePOV);
      return;
    }

    // If G.isPassAndPlayMode, then viewPlayerPref should snap to currentPlayerTurn.
    if (isPassAndPlayMode && settings.autoFlipBoard && playerId === null) {
      setViewPlayerPref(currentPlayerTurn);
    } else if (playerId) {
      setViewPlayerPref(playerIdToPlayer(playerId));
    }
  }, [isPassAndPlayMode, playerId, currentPlayerTurn, settings, overridePOV]);

  const possibleAllowedMoves = useMemo(
    () => game.getAllowedMoves(),
    [game, game.moves, game.turn, game.isSendingTurn]
  );

  const { animatedBoard, mostRecentMove, replay } = useBoard({
    game,
    settings,
    userActionState,
  });

  return (
    <div
      className={
        isTutorial
          ? "flex flex-col w-[360px]"
          : classNames(
              "game-play-area flex flex-col w-[360px] md:w-[600px] lg:w-[600px] overflow-x-hidden overflow-y-auto gap-1",
              className
            )
      }
    >
      <Reserve
        position="top"
        game={game}
        match={match}
        users={users}
        player={isFlipped ? defaultPlayerPOV : getOpponent(defaultPlayerPOV)}
        currentPlayer={currentPlayer}
        currentPlayerTurn={currentPlayerTurn}
        userActionState={userActionState}
        selectReserve={(kind, isMouseDown) =>
          setUserActionState((userActionState) =>
            updateReserveClick(
              userActionState,
              kind,
              possibleAllowedMoves,
              isMouseDown
            )
          )
        }
        sendChatMessage={(message) =>
          game.sendChatMessage({ message, time: Date.now() })
        }
        chatMessages={game.chatMessages}
        squareSize={squareSize}
      />
      <div className="game-board-column flex flex-col">
        <Board
          game={game}
          board={animatedBoard}
          mostRecentMove={mostRecentMove}
          userActionState={userActionState}
          setUserActionState={setUserActionState}
          possibleAllowedMoves={possibleAllowedMoves}
          currentPlayer={currentPlayer}
          currentPlayerTurn={currentPlayerTurn}
          isFlipped={isFlipped}
          measureRef={measureRef}
          squareSize={squareSize}
          pieceSize={pieceSize}
        />
        <MoveProgressBar
          numMoves={
            !isReplayMode && currentPlayer === currentPlayerTurn
              ? game.numMovesThisTurn()
              : 0
          }
        />
      </div>
      <Reserve
        position="bottom"
        game={game}
        match={match}
        users={users}
        player={isFlipped ? getOpponent(defaultPlayerPOV) : defaultPlayerPOV}
        currentPlayer={currentPlayer}
        currentPlayerTurn={currentPlayerTurn}
        userActionState={userActionState}
        selectReserve={(kind, isMouseDown) =>
          setUserActionState((userActionState) =>
            updateReserveClick(
              userActionState,
              kind,
              possibleAllowedMoves,
              isMouseDown
            )
          )
        }
        sendChatMessage={(message) =>
          game.sendChatMessage({ message, time: Date.now() })
        }
        chatMessages={game.chatMessages}
        squareSize={squareSize}
      />
      <div className="game-board-controls">
        <ControlsView
          game={game}
          seek={seek}
          settings={settings}
          cancel={() => setUserActionState({})}
          replay={() => replay()}
          togglePOV={() =>
            setOverridePOV(getOpponent(viewPlayerPref))
          }
        />
      </div>
    </div>
  );
}

function playerIdToPlayer(playerId: string): Player {
  return playerId === "0" ? "RED" : "BLUE";
}

function useBoardDimensions(preferSmall: boolean) {
  const [measureRef, { width, height }] = useMeasure();

  const [squareSize, pieceSize] = useMemo(() => {
    const smallestDim: number = Math.min(width || 0, height || 0);
    if (!width || !height) {
      return [squareSizes.large, pieceSizes.large];
    }

    const squareSize = smallestDim / 8;
    const pieceRatio = smallestDim <= 360
      ? pieceSizes.small / squareSizes.small
      : pieceSizes.large / squareSizes.large;
    return [squareSize, squareSize * pieceRatio];
  }, [width, height]);

  if (preferSmall) {
    return {
      measureRef,
      squareSize: squareSizes.small,
      pieceSize: pieceSizes.small,
    };
  }

  return { measureRef, squareSize, pieceSize };
}
