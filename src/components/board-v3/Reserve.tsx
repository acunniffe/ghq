"use client";

import { Player, ReserveFleet } from "@/game/engine";

import BotIdentity from "./BotIdentity";
import MoveCounter from "../../game/MoveCounter";
import { ChatMessage } from "boardgame.io";
import { UserActionState } from "./state";
import {
  HoverCard,
  HoverCardContent,
  HoverCardTrigger,
} from "@/components/ui/hover-card";
import classNames from "classnames";
import ChatIcon from "./ChatIcon";
import LatestChatMessage from "./LatestChatMessage";
import { MatchV3, User } from "@/lib/types";
import Username from "@/components/Username";
import { GameClient } from "@/game/engine-v2";
import { ReserveBankV2 } from "./ReserveBankV2";
import { cn } from "@/lib/utils";
import CountdownTimer from "./CountdownTimer";
import { useMemo } from "react";
import { useMatchmaking } from "../MatchmakingProvider";

export default function Reserve({
  game,
  match,
  player,
  currentPlayer,
  currentPlayerTurn,
  userActionState,
  users,
  selectReserve,
  sendChatMessage,
  chatMessages,
  squareSize,
  position,
}: {
  game: GameClient;
  match?: MatchV3;
  player: Player;
  currentPlayer: Player;
  currentPlayerTurn: Player;
  sendChatMessage: (message: string) => void;
  chatMessages: ChatMessage[];
  userActionState: UserActionState;
  users: User[];
  selectReserve: (kind: keyof ReserveFleet, isMouseDown: boolean) => void;
  squareSize: number;
  position: "top" | "bottom";
}) {
  const thinking = !!game.botProfile && game.isSendingTurn;
  const active = !game.gameover && (thinking ? player === "BLUE" : currentPlayerTurn === player);
  const playerIndex = player === "RED" ? 0 : 1;
  const defaultUsername = `Player ${playerIndex + 1}`;
  const userId = player === "RED" ? match?.player0UserId : match?.player1UserId;
  const user = useMemo(
    () => users.find((u) => u.id === userId),
    [users, userId]
  );

  if (game.isTutorial) {
    return (
      <div className="items-center justify-center flex py-2 px-1 gap-2">
        <ReserveBankV2
          player={player}
          reserve={game.reserves(player)}
          selectable={player === currentPlayerTurn && player === currentPlayer}
          selectedKind={
            player === currentPlayerTurn
              ? userActionState.selectedReserve
              : undefined
          }
          selectReserve={selectReserve}
          squareSize={squareSize}
          hideHQ={true}
        />
      </div>
    );
  }

  return (
    <div className={`game-player game-player-${player.toLowerCase()} game-player-${position}`}>
      <div
        className={cn(
          "game-player-content items-center justify-center flex flex-col w-full px-1 gap-1",
          player === "RED" && "flex-col-reverse"
        )}
      >
        <div className="game-player-info flex justify-between gap-1 w-full">
          <div className="game-player-name flex gap-2 items-center flex-1">
            <LatestChatMessage player={player} chatMessages={chatMessages} />
            {game.isOnline && <ConnectionStatus user={user} />}
            {player === "BLUE" && game.botProfile ? (
              <BotIdentity bot={game.botProfile} thinking={game.isSendingTurn} />
            ) : user ? (
              <Username user={user} includeElo />
            ) : (
              <div>{defaultUsername}</div>
            )}
          </div>
          <div className="flex gap-2 justify-center items-center">
            <MoveCounter
              numMoves={thinking ? 0 : game.numMovesThisTurn()}
              active={active}
            />
            {(!game.botProfile || !!game.timeControl?.time) && (
              <CountdownTimer active={active} player={player} game={game} />
            )}
          </div>
        </div>
        <div className="game-player-reserves flex gap-3 md:gap-5 items-center">
          <ReserveBankV2
            player={player}
            reserve={game.reserves(player)}
            selectable={
              player === currentPlayerTurn &&
              player === currentPlayer &&
              !game.isSendingTurn &&
              !game.gameover &&
              !game.hasMoveLimitReached()
            }
            selectedKind={
              player === currentPlayerTurn
                ? userActionState.selectedReserve
                : undefined
            }
            selectReserve={selectReserve}
            squareSize={squareSize}
            hideHQ={true}
          />
          {/* {player === currentPlayer && (
            <ChatIcon sendChatMessage={sendChatMessage} />
          )} */}
        </div>
      </div>
    </div>
  );
}

function ConnectionStatus({ user }: { user?: User }) {
  const { usersOnline } = useMatchmaking();
  const onlineUser = usersOnline?.users.find((u) => u.id === user?.id);
  const isConnected = onlineUser?.status && onlineUser.status !== "offline";
  return (
    <HoverCard>
      <HoverCardTrigger
        className={classNames(
          "w-3 h-3 rounded-full",
          isConnected ? "bg-green-600" : "bg-red-600"
        )}
      ></HoverCardTrigger>
      <HoverCardContent className="text-sm">
        Player is currently {isConnected ? "connected" : "disconnected"}.
      </HoverCardContent>
    </HoverCard>
  );
}
