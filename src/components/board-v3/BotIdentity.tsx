import Image from "next/image";
import type { BotProfile } from "@/game/bot-difficulty";

export default function BotIdentity({
  bot,
  thinking = false,
}: {
  bot: BotProfile;
  thinking?: boolean;
}) {
  return (
    <div className="flex items-center gap-2 text-left">
      <Image
        src={bot.portrait}
        alt=""
        width={40}
        height={40}
        unoptimized
        className="size-10 rounded-full border border-foreground/20"
      />
      <div className="text-sm font-semibold leading-tight">
        <span>{bot.name}</span>
        <div className="mt-0.5 flex items-center gap-1.5 text-xs font-medium">
          <span className="rounded bg-blue-100 px-1.5 text-blue-900 dark:bg-blue-900 dark:text-blue-100">
            {bot.label}
          </span>
          <span
            role="status"
            className="text-blue-800 motion-safe:animate-pulse dark:text-blue-200"
          >
            {thinking && "Thinking…"}
          </span>
        </div>
      </div>
    </div>
  );
}
