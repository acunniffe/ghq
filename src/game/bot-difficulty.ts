export const BOT_DIFFICULTIES = {
  easy: {
    label: "Easy",
    name: "Billy Pilgrim",
    surname: "Pilgrim",
    portrait: "/bots/pilgrim.webp",
    tagline: "Let’s see what happens.",
    timeMs: 150,
    minimumThinkMs: 800,
  },
  medium: {
    label: "Medium",
    name: "Eliot Rosewater",
    surname: "Rosewater",
    portrait: "/bots/rosewater.webp",
    tagline: "A little planning never hurt.",
    timeMs: 250,
    minimumThinkMs: 1200,
  },
  hard: {
    label: "Hard",
    name: "Kilgore Trout",
    surname: "Trout",
    portrait: "/bots/trout.webp",
    tagline: "I’ve already considered that.",
    timeMs: 1000,
    minimumThinkMs: 1600,
  },
} as const;

export type BotDifficulty = keyof typeof BOT_DIFFICULTIES;
export type BotProfile = (typeof BOT_DIFFICULTIES)[BotDifficulty];

export function parseBotDifficulty(value: string | null): BotDifficulty {
  return value === "easy" || value === "hard" || value === "medium"
    ? value
    : "medium";
}
