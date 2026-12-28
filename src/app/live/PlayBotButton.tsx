"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import Image from "next/image";
import { ArrowRight, Check } from "lucide-react";
import Button from "./ButtonV2";
import { Button as UIButton } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { BOT_DIFFICULTIES, BotDifficulty } from "@/game/bot-difficulty";
import { cn } from "@/lib/utils";

export function PlayBotButton() {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [difficulty, setDifficulty] = useState<BotDifficulty>("medium");

  return (
    <>
      <Button onClick={() => setOpen(true)}>🤖 Play Bot</Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[92dvh] w-[calc(100%-1.5rem)] max-w-2xl overflow-y-auto rounded-lg p-4 sm:p-6">
          <DialogHeader className="text-left">
            <DialogTitle className="pr-6 font-serif text-2xl">
              Choose your opponent
            </DialogTitle>
            <DialogDescription>You play Red and move first.</DialogDescription>
          </DialogHeader>
          <fieldset className="min-w-0">
            <legend className="sr-only">Opponent and difficulty</legend>
            <div className="grid gap-3 sm:grid-cols-3">
              {(Object.keys(BOT_DIFFICULTIES) as BotDifficulty[]).map(
                (level) => {
                  const bot = BOT_DIFFICULTIES[level];
                  const selected = difficulty === level;
                  return (
                    <label
                      key={level}
                      className={cn(
                        "relative flex cursor-pointer items-center overflow-hidden rounded-lg border-2 transition-colors has-[:focus-visible]:outline has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-ring sm:flex-col sm:items-stretch",
                        selected
                          ? "border-blue-600 bg-blue-50 dark:border-blue-400 dark:bg-blue-950"
                          : "border-border bg-card hover:border-muted-foreground"
                      )}
                    >
                      <input
                        type="radio"
                        name="bot-difficulty"
                        value={level}
                        checked={selected}
                        onChange={() => setDifficulty(level)}
                        className="sr-only"
                      />
                      <Image
                        src={bot.portrait}
                        alt=""
                        width={512}
                        height={512}
                        unoptimized
                        className="w-20 shrink-0 self-stretch object-cover sm:aspect-square sm:w-full"
                      />
                      <span className="flex flex-col gap-1 px-3 py-2 sm:py-3">
                        <span className="text-xs font-bold uppercase tracking-widest text-muted-foreground">
                          {bot.label}
                        </span>
                        <span className="font-serif text-lg font-bold leading-tight">
                          {bot.name}
                        </span>
                        <span className="text-sm italic text-muted-foreground sm:text-balance">
                          “{bot.tagline}”
                        </span>
                      </span>
                      {selected && (
                        <span className="absolute right-2 top-2 rounded-full bg-blue-600 p-1 text-white ring-2 ring-white">
                          <Check
                            aria-hidden
                            className="size-4"
                            strokeWidth={3}
                          />
                        </span>
                      )}
                    </label>
                  );
                }
              )}
            </div>
          </fieldset>
          <DialogFooter>
            <UIButton
              className="min-w-44 bg-blue-600 font-bold text-white hover:bg-blue-700"
              size="lg"
              onClick={() => {
                setOpen(false);
                router.push(`/bot?difficulty=${difficulty}`);
              }}
            >
              Play {BOT_DIFFICULTIES[difficulty].surname}{" "}
              <ArrowRight aria-hidden />
            </UIButton>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
