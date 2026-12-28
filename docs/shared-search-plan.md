# Shared search for GHQ bots

The [shared-search trainer](shared-search.md) implements this experiment.
The [Gen 3 release](gen3-bot-ratings.md) came from an independent slot.

**Goal** — Ship several distinct playing styles on one versioned search engine. Let every final bot benefit from improvements in planning, caching and time management. Keep three training slots free to challenge the engine itself.

## Why try this

The generation 8 experiments point to two questions. Can deeper search improve decisions under the same clock? Do those gains transfer across strategies and opening positions?

| Experiment | Result | Design implication |
| --- | --- | --- |
| G8 with a 10 s clock vs standard G8 at 1 s | 7–3. Mean thinking time was 668 vs 615 ms. The longer-clock bot peaked at 1.57 s. | Measure completed search depth and work per turn. A larger clock alone leaves most of the budget unused. |
| G8 vs G7 on two fresh sets | 3–7 after short openings and 7–3 after longer openings | Test on several opening families and report each separately. |
| G8 vs the winner of a fresh ten-policy population | 10–0, then 10–0 against the same winner with wider search | Preserve strong historical bots as opponents. Make room for alternatives to the winning search method. |

Each ten-game set used five positions with colors reversed. The clock experiment also raised G8's internal cap from 815 ms to 8.15 s. The fresh population used one new search framework and local parameter evolution. These pilots motivate a larger test. They cannot establish optimal play or a reliable win probability.

## What final bots share

| Component | Responsibilities |
| --- | --- |
| Rules and referee | Keep [the rules](../public/engine.py) authoritative for legal moves, captures, outcomes and turn transitions. The referee enforces the clock. |
| Shared search | Generate and order complete turns, deepen search, prune branches, cache positions, enforce deadlines and return a legal fallback. |
| Policy | Evaluate positions, prioritize tactical ideas and express preferences about material, reserves, HQ risk, mobility and initiative. |
| Bot profile | Select a policy, engine version and validated time budget. A player can change difficulty while keeping the same playing style. |

Start with three candidate profiles — a direct attacker, a defensive counterattacker and a positional player. Treat these as design targets. Release a profile only if its games demonstrate both strength and distinct behavior.

### Proposed Python interface

Keep the public [bot interface](play-ghq.md#write-a-bot) unchanged. A shared-engine bot's `choose_move(ctx)` calls the planner and returns its legal action sequence. The planner accepts a policy with two required hooks.

| Hook | Contract |
| --- | --- |
| `evaluate(board, perspective)` | Return a finite score from the named side's perspective on a common scale. The engine handles terminal wins, losses and draws. |
| `priority(board, action, perspective)` | Return an ordering preference for an already legal action. The engine retains control of forced actions, tactical checks and pruning. |

Keep policy hooks deterministic for a given position and configuration. Give each game its own search state. Share code across bots while keeping caches, random state and opponent history private to each seat.

### How a turn works

1. Start from the referee's remaining time. Reserve a measured margin for communication and validation. Save an immediately legal fallback before doing expensive work.
2. Resolve mandatory bombardments and free captures. Search coordinated sequences of up to three ordinary actions. Change perspective and count depth only when the player changes.
3. Complete a shallow search first. Use the best line to order the next depth. Widen promising alternatives when another full depth is unlikely to finish. Keep the best completed result if time expires.
4. Protect immediate HQ captures and essential defenses from ordinary pruning. Check tactical continuations before trusting a static evaluation. Label selective results as estimates.
5. Cache repeated states using the full rules position, including remaining actions, moved pieces, reserves, orientation and pending captures. Include the policy identity, scoring perspective, search bounds and depth where relevant. Avoid reusing a score when repetition history could change the outcome.
6. Validate the chosen sequence against a board copy. Stop at a terminal state or side change. Record elapsed time, nodes, completed depth, candidate turns, cache hits, fallback use and termination reason.

Use [the existing search module](../public/search.py) as a reference and benchmark. Prototype in a separate Python module so experiments cannot silently change the website bot or the analysis UI. Keep this work classical and exclude neural evaluation.

## Two evolution tracks

### 1. Evolve policies against a frozen engine

Freeze the engine version, clocks, opponents and opening schedule before each generation. Keep the existing population of ten and up to ten parallel Astra Extra High author sessions.

| Slots | Assignment |
| --- | --- |
| 01–02 | Carry the two strongest qualifying shared-engine parents into round one. Start fresh policies here when no compatible parents exist. |
| 03–07 | Fork distinct policy variants. Change evaluation, tactical preferences and risk tradeoffs while keeping the engine fixed. |
| 08–10 | Start fresh sessions without inherited policy code. Rotate simulation, forcing tactical search and positional planning. These authors may replace the entire planner. |

Run the existing 90-game round robin, return each author's own results, then play 90 games after revisions. Keep the independent strategy checks in both rounds. Require different resulting boards on at least four of six common positions against each reference and peer. Check that independent entries implement their assigned method without delegating to the shared planner.

Keep [historical qualification and title rules](evolution.md#historical-qualification) for all ten. A new parent needs at least 50% in the revised tournament and archive separately, at least 25% against each archive opponent and no forfeits in either stage. Rank by the mean of the two score percentages. Keep tested parents if too few replacements qualify.

An independent bot can win the overall title. Preserve its original source as a benchmark and nominate its search ideas for the engine track. The seven shared-engine slots continue from compatible parents. If an independent winner's strategy is adapted for release, requalify the adapted version before shipping it.

### 2. Evolve the engine against frozen policies

Test one engine change at a time. Start with deadline handling and iterative deepening, then add caching, move ordering and selective pruning. For each candidate, keep policy source, settings, referee, hardware load, opponents, seeds and colors fixed.

**Proposed initial release test**

- Freeze three contrasting policies. For each, run the candidate and incumbent engines head to head on 20 opening pairs at 1 s per turn. This gives 120 games across three policies.
- Split the pairs evenly across standard starts, short openings, developed positions and tactical positions from withheld games. Use distinct seeds for repeated standard starts and report those separately from unique boards.
- Require at least 55% of scheduled points overall, at least 50% for each policy and no candidate forfeits. Wins earn one, draws half and unfinished games zero. Report unfinished games and both colors separately.
- Confirm the result against the same frozen historical and independent opponents for both engine versions. Require the candidate to match or exceed the incumbent's aggregate score. Investigate any opponent-specific regression before release.
- Report uncertainty by resampling whole opening pairs within each family. If the comparison is inconclusive, keep the incumbent and confirm on a new panel before promoting.

These are proposed engineering thresholds. Calibrate them against repeated baseline runs before the first release, then freeze them before seeing candidate results.

Promote a passing engine only between generations. Rebuild and retest every final profile against its previous version at the same clock. Keep the previous release available for rollback.

## Test strength across openings and clocks

Use separate sets for author feedback, qualification, promotion and final comparison. Freeze each set before games begin. Keep final test positions, seeds, opponents and move traces out of author feedback. Retire a final panel once its results guide development.

| Test | What to hold fixed | What to learn |
| --- | --- | --- |
| Engine comparison | Same policies and clock | Does this code change improve multiple styles? |
| Clock comparison | Same engine and policy, swap colors at each position | Does 5 s or 10 s beat 1 s, and how much extra work actually completes? |
| Policy comparison | Same engine and clock | Which strategy generalizes across opponents? |
| Historical benchmark | Same opponents, openings and color assignments for every champion | Are newer champions improving on a common test? |

Keep 1 s as the normal training budget. Reserve the more expensive 5 s and 10 s matches for finalists. For fast difficulty, pilot 250 ms. Choose public difficulty labels only after measured strength and latency justify them. Add per-seat clocks to the referee for asymmetric tests and save both limits in every result.

For promotion, retain the existing requirement of at least 12/20 directly against the incumbent, an equal or better aggregate held-out score, at least 50% against each held-out opponent and no challenger forfeits. Use the [standalone benchmark](evolution.md#compare-champions-on-the-same-opponents) for separate early and independent comparisons. Keep diagnostic matches outside training Elo.

## Packaging, history and rollout

1. **Baseline and telemetry.** Record current champions, source hashes and matched panels. Add search metrics and per-seat timing tests. Verify that equal clocks reproduce current behavior and that a timed-out search returns its last completed legal plan before the referee deadline.
2. **Shared planner.** Implement the two hooks and a reference policy. Test mandatory captures, interrupted searches, early wins, repetition, move ordering and cache isolation. On small tactical positions compare cached and uncached search against exhaustive legal continuations.
3. **Portable snapshots.** Keep one canonical engine source. Generate standalone training exports containing the pinned engine and policy so [the Docker runner](../ghqnet/evolution/sandbox.py) can still load one file per seat. Save engine, policy, parameters, rules and combined source hashes in the manifest. Test that packaged and development versions choose the same actions under a fixed node budget.
4. **Trainer integration.** Add the seven shared slots and three independent slots, validation, test panels and engine comparison reports. Keep `--start-policy` and `--generations` as the main training controls. Show estimated matches, author calls and expensive clock tests in the dry run.
5. **Historical integrity.** Never rewrite archived bots with a new engine. Start a separate experiment when the referee runtime changes. Verify that resume rejects mismatched versions and reuses intact checkpoints. Give changed engine–policy combinations distinct rating identities and mark engine changes on the Elo chart.
6. **Release.** Publish one reviewed engine artifact plus the qualifying profile definitions. Verify identical legal choices between packaged Python and the intended player runtime on fixed test positions. Run the release tests above, check latency on target hardware and retain a rollback manifest. Website deployment is a separate step.

**First milestone** — Two contrasting policies can play through the existing CLI with the same pinned engine. Each can be replayed from its snapshot, deeper search respects the clock, and a matched report shows whether the change helped both policies. Use that evidence to decide whether to scale to the full ten-bot population.
