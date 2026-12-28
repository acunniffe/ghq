export const BOT_DIFFICULTIES = {
  easy: {
    label: "Easy",
    timeMs: 150,
    description: "Easy chooses one move at a time.",
  },
  medium: {
    label: "Medium",
    timeMs: 250,
    description: "Medium plans its whole turn.",
  },
  hard: {
    label: "Hard",
    timeMs: 1000,
    description: "Hard plans its turn and anticipates your replies.",
  },
} as const;

export type BotDifficulty = keyof typeof BOT_DIFFICULTIES;

export function parseBotDifficulty(value: string | null): BotDifficulty {
  return value === "easy" || value === "hard" || value === "medium"
    ? value
    : "medium";
}
