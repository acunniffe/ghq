"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  AllowedMove,
  AnimatedMove,
  Board,
  isMoveCapture,
  isSkipMove,
} from "@/game/engine";
import { UserActionState } from "./state";
import {
  playCaptureSound,
  playMoveSound,
  playNextTurnSound,
} from "@/game/audio";
import { GameClient } from "@/game/engine-v2";
import { Settings } from "./SettingsMenu";
import { toast } from "sonner";

function playActionSound(move: AllowedMove) {
  if (isMoveCapture(move)) playCaptureSound();
  else if (!isSkipMove(move)) playMoveSound();
}
const ANIMATION_DELAY = 250;

export default function useBoard({
  game,
  settings,
  userActionState,
}: {
  game: GameClient;
  settings: Settings;
  userActionState: UserActionState;
}) {
  const [animatedBoard, setAnimatedBoard] = useState<Board>(() =>
    game.getV1Board()
  );
  const [animatedMoveIndex, setAnimatedMoveIndex] = useState<number>(
    game.moves.length
  );
  const [mostRecentMove, setMostRecentMove] = useState<
    AnimatedMove | undefined
  >();
  const [lastMove, setLastMove] = useState<AllowedMove | undefined>();
  const skipAnimations = game.isReplayMode; // || G.isPassAndPlayMode;
  const currentPlayer = game.currentPlayer();
  const currentPlayerTurn = game.currentPlayerTurn();

  const timers = useRef<ReturnType<typeof setTimeout>[]>([]);
  const cancelAnimation = useCallback(() => {
    timers.current.forEach(clearTimeout);
    timers.current = [];
  }, []);

  const animateOpponentsTurnToLatestBoardState = useCallback(() => {
    cancelAnimation();
    // Only animate when it's our turn (opponent's move has ended)
    if (game.isMyTurn()) {
      const lastTurnBoards = game.getLastTurnBoards();
      const lastTurnMoves = game.getLastTurnMoves();

      // Slowly re-apply the state to allow for animations.
      for (let i = 0; i < lastTurnBoards.length; i++) {
        timers.current.push(
          setTimeout(() => {
            setAnimatedBoard(lastTurnBoards[i]);

            const lastMove = lastTurnMoves[i];
            setMostRecentMove({ move: lastMove, reverse: false });

            playActionSound(lastMove);
          }, i * ANIMATION_DELAY)
        );
      }

      // Wait for all the animations to finish before setting the final board state.
      timers.current.push(
        setTimeout(() => {
          setMostRecentMove(undefined);
          setAnimatedBoard(game.getV1Board());
        }, lastTurnBoards.length * ANIMATION_DELAY)
      );
    }
  }, [game, cancelAnimation]);

  // Change the board state when the current turn changes or it's game over.
  useEffect(() => {
    // Live bot moves arrive individually. Never replay them again on completion
    // or animate a restored game as if it were a new reply.
    if (!skipAnimations && !game.botProfile) {
      animateOpponentsTurnToLatestBoardState();
    }
    return cancelAnimation;
  }, [
    game,
    skipAnimations,
    game.turn,
    cancelAnimation,
    animateOpponentsTurnToLatestBoardState,
  ]);

  useEffect(() => {
    if (game.isReplayMode) {
      return;
    }

    if (game.botProfile) {
      cancelAnimation();
      const move = game.botMove?.move;
      const slides = move?.name === "Move" || move?.name === "MoveAndOrient";
      setAnimatedBoard(
        game.botMove && slides ? game.botMove.board : game.getV1Board()
      );
      setMostRecentMove(move ? { move, reverse: false } : undefined);
      if (move) playActionSound(move);
      else if (currentPlayerTurn !== currentPlayer && !game.gameover)
        playNextTurnSound();
      return;
    }

    // Animate when it's our turn (i.e. we just made move 1 or 2, or hit undo to go to move 0)
    if (currentPlayerTurn === currentPlayer && game.numMovesThisTurn() >= 0) {
      setAnimatedBoard(game.getV1Board());
    }

    // Also if it's our opponents turn and they have made 0 moves (i.e. we just made our move)
    if (!game.isMyTurn() && game.numMovesThisTurn() === 0) {
      setAnimatedBoard(game.getV1Board());
      playNextTurnSound();
    }
  }, [game, currentPlayerTurn, game.moves, game.botMove, cancelAnimation]);

  // In replay mode, animate single moves.
  useEffect(() => {
    if (game.isReplayMode) {
      const reverse = animatedMoveIndex > game.moves.length;

      // Account for whether we're moving forward or backward in the move history.
      if (reverse) {
        setMostRecentMove({ move: lastMove!, reverse });
      } else {
        setMostRecentMove({ move: game.moves[game.moves.length - 1], reverse });
      }

      setLastMove(game.moves[game.moves.length - 1]);

      const timer = setTimeout(() => {
        setAnimatedBoard(game.getV1Board());
        setAnimatedMoveIndex(game.moves.length);
        setMostRecentMove(undefined);
      }, 150);
      return () => clearTimeout(timer);
    }
  }, [game, game.isReplayMode, game.moves]);

  // In replay mode, don't animate the board state when the game state changes, just set it immediately.
  useEffect(() => {
    if (skipAnimations) {
      const lastMove = game.moves[game.moves.length - 1];
      if (!lastMove) {
        return;
      }

      playActionSound(lastMove);
    }
  }, [game.moves, skipAnimations]);

  // Actually make the move that's been chosen by the user.
  useEffect(() => {
    if (userActionState.chosenMove && !game.isSendingTurn && !game.botMove) {
      game.push(userActionState.chosenMove);

      playActionSound(userActionState.chosenMove);
    }
  }, [userActionState.chosenMove]);

  // Clear bombardments for the user when the turn starts.
  useEffect(() => {
    if (game.isMyTurn()) {
      const cleared = game.clearBombardments();
      if (cleared) {
        playCaptureSound();
      }
    }
  }, [game.turn]);

  // Terminal bombardments must be submitted even with turn confirmation enabled.
  // Otherwise only confirm completed turns; never skip a fresh turn.
  useEffect(() => {
    const terminalBombardment =
      game
        .getThisTurnMoves()
        .some(
          (move) => move.name === "AutoCapture" && move.args[0] === "bombard"
        ) && !!game.getGameover();
    if (
      game.isReplayMode ||
      game.gameover ||
      (!terminalBombardment &&
        (!game.needsTurnConfirmation || settings.confirmTurn)) ||
      !game.canEndTurn()
    )
      return;

    let active = true;
    const timer = setTimeout(async () => {
      if (!game.canEndTurn()) return;
      try {
        await game.endTurn();
      } catch (error) {
        if (!active || (error instanceof Error && error.name === "AbortError"))
          return;
        toast.error(
          "There was a problem sending your turn: " +
            (error instanceof Error ? error.message : "Unknown")
        );
      }
    }, 1);

    // A failed request keeps the completed turn available for manual retry.
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [
    game,
    game.moves,
    game.turn,
    game.needsTurnConfirmation,
    game.gameover,
    settings.confirmTurn,
  ]);

  return {
    animatedBoard,
    mostRecentMove,
    replay: () => animateOpponentsTurnToLatestBoardState(),
  };
}
