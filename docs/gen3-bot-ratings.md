# GHQ Gen 3 difficulty ratings

**Hard won 29 of 32 games against Medium. Medium won all 32 against Easy.**
Each matchup used the same 16 starting positions with colors reversed on
the second game. Every game ended by HQ capture. All 9,750 actions replayed
legally and reproduced the recorded final positions.

| Level | Elo | Wins | Losses | Mean time per turn | Strategy |
| --- | ---: | ---: | ---: | ---: | --- |
| Easy | **661** | 0 | 64 | 1.6 ms | Chooses one move at a time and varies quiet moves |
| Medium | **1,054** | 35 | 29 | 197 ms | Compares complete turns without searching enemy replies |
| Hard | **1,285** | 61 | 3 | 805 ms | Tests its best plans against likely replies |

These ratings compare the three Python bots with one another. The ordering
is clear in this set, but the gaps are provisional. Easy lost every game,
so its rating could keep falling against these opponents. The experiment
does not estimate ratings against human players.

## Head-to-head results

| Matchup | First bot wins | Second bot wins | Openings swept by first bot | Openings split |
| --- | ---: | ---: | ---: | ---: |
| Medium vs Easy | 32 | 0 | 16 | 0 |
| Hard vs Easy | 32 | 0 | 16 | 0 |
| Hard vs Medium | 29 | 3 | 13 | 3 |

Hard won 31 games as Red and 30 as Blue. Medium won 18 as Red and 17 as
Blue. There were no draws, timeouts, forfeits or unfinished games.

## Elo by games completed

| Games | Easy | Medium | Hard |
| ---: | ---: | ---: | ---: |
| 0 | 1,000 | 1,000 | 1,000 |
| 24 | 831 | 1,002 | 1,167 |
| 48 | 752 | 1,020 | 1,228 |
| 72 | 701 | 1,039 | 1,260 |
| 96 | 661 | 1,054 | 1,285 |

GHQ's Elo formula starts all three bots at 1,000 with K = 32, a 400-point
scale and rounding after every game. The scheduled order determines the
updates, independent of which game finished first. Each opening contributes
six games. The matchups rotate through Easy–Medium, Easy–Hard and Medium–Hard,
starting one pair later on each successive opening.

Resampling the 16 openings as whole six-game groups 10,000 times gave
middle 95% ranges of 654–670 for Easy, 1,002–1,084 for Medium and 1,249–1,345
for Hard. These ranges describe variation in this schedule. In particular,
every resample repeats Easy's losing record, so its narrow range says very
little about its strength outside this set.

## Setup and provenance

The first pair used the normal start. The next 15 used two, four and eight
sampled opening turns in rotation. Pair seeds started at 681000 and
increased by two per opening. Each game allowed 150 turns and 1,000 ms per
turn. Easy, Medium and Hard capped their own time at 150, 250 and 1,000 ms
respectively. Timings include local Python worker communication and exclude
startup. Browser speed varies by device. A separate 12-game preliminary
check was excluded from these ratings.

Hard uses run-003's generation 3 revised Bot 08. It finished the revised
tournament at 1,208 Elo and closed the generation at 1,110 after the
historical, held-out and title games. Those ratings belong to the training
pool. This three-bot comparison starts fresh, so the difference between
1,208 and 1,285 does not measure progress. With a fixed clock and seed,
Hard chose the same moves as the archived policy on 14 test positions.
