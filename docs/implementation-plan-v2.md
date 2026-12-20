# Sleeper Lock-In Engine — Phased Implementation Plan

## Implementation record · 2026-12-20

**Current milestone B · Phase 3 live validation.** The Pi moved from
0.4.0 to 0.4.1 (`0000f30`) on December 18. The service, both served pages,
ledger preservation and scheduled weekend digests were verified. All five
scheduled frozen mornings from December 16–20 and the extra Friday run
replayed successfully. Week 9 remains a rehearsal because December 14–15
ran on 0.3.1 without frozen inputs.

**Stabilization and schedule.** [Week 9 reconciliation](phase-3-validation.md#week-9-reconciliation)
completed December 20. Investigate [missing late reports](0.4.1-plan.md#late-reporting).
Review week 9 on December 21 once scored. Keep normal capture running
December 21–27 and check the new start, final-game and ledger controls daily.
Review week 10 and [Phase 4 readiness](phase-3-validation.md#phase-4-handoff)
on December 28. Continue [weekly reviews](phase-3-validation.md#weekly-reviews)
on January 4, 11 and 18. Four qualifying weeks are possible by January 18
only for evidence collected from week 10 onward. A later experiment starts
its own count. Leave the production policy and cron unchanged.

This roadmap follows the [original implementation record](implementation-plan.md).
Release 0.4.0 combines the first two phases with early research
tools for later phases. The proposed version numbers below describe milestones.
Publication, deployment, supervised activation and promotion are separate decisions.

| Phase | Current status | Remaining evidence or work |
|---|---|---|
| 1 | Implemented. The headline applies every recommended lock. Individual calls use integer half-wins, paired uncertainty and a points tie-breaker. | Continue monitoring close decisions and expired calls. |
| 2 | Deployed. Frozen decision inputs, run-ID replay, append-only weekly confirmations and conflict reporting. | Confirm historical scores where verifiable. The first possible full week of frozen runs is week 10. |
| 3 | Live validation in progress. Both evaluation tracks and human and JSON reports implemented. A synthetic week exercises all seven mornings. | Review the partial week on December 21 and the first possible full week on December 28. Investigate missing captures, disputed labels and simulated lock conflicts. |
| 4 | Logistic baseline and designation challenger run side by side in research. Optional pre-tip comparison added. | Verify the recovery assumptions, subgroup errors and downstream zeroes on held-out weeks. |
| 5 | Joint lock enumeration, WAIT with fallback, additional draws for close plans and final-day convolution implemented for research. | Compare on meaningful live disagreements. The simpler WAIT benchmark defers until the last safe check. |
| 6 | EWMA, direct and revised sources, an independent continuation fit and single-feature trials available. | Compare prospective errors and downstream decisions. Feature trial coefficients are exploratory. |
| 7 | Experimental slot checks, pre-lock exchanges, one-slot rotations, intervening games and return plans. | Validate legality in supervised use. Search is bounded and cannot claim a global optimum across simultaneous swaps. |
| 8 | Experimental opponent scenarios, probability ranges and sensitive calls. | Confirm league rules and outcomes. Manager-specific weights and playoff implications remain deferred. |
| 9 | Opt-in research preview and separate experiment records. Production messages continue to carry the regular lock policy. | Integrated notifications, supervised activation and 1.0 await validation. |

### Evidence and decisions

The tables below retain the December 15 benchmarks. On December 20, seeds
20260815 and 20260816 covered 70 fixed roster-weeks on the updated 2026 data.
The first seed gave rollout 35.5 and joint 36 win credits. Both software
versions agreed on that snapshot. Running 0.4.1 on the December 15 backup
reproduced the original 35.5 and 37. Record the input snapshot with future
comparisons. Weeks 2–8 still have no frozen mornings or confirmed results.

Review reconstructions use the original morning roster cutoff, bank and seed,
with revised game history. A win earns one unit and a tie earns half a unit.
These are checks of the arithmetic and presentation.

| 2026 morning | Pass all | Follow independent calls | Check |
|---|---:|---:|---|
| Oct 30 | 4.20% | 26.15% | Joint locks on Okongwu and Alexander-Walker give 34.15%. |
| Dec 3 | 2.10% | 10.35% | Both recommended locks affect the headline. |
| Dec 6 | 0% | 0% | Allen's 56.5 wins the points tie-breaker. No 212-point target or claim of elimination. |
| Dec 9 | 38.075% | 54.025% | The close-call rule adds Alexander-Walker to Okongwu. The joint solution agrees. |
| Dec 11 | 80.55% | 91.90% | The headline reflects Towns' 80.5. |

**Availability.** The weeks 5–8 historical designation benchmark reproduced a
23.50% reduction in starter absence Brier score, from 0.077135 to 0.059007
over 671 player-games. The sample includes 605 clear, 37 GTD and 29 Out.
The other 833 player-games went from 0.086894 to 0.056681. This retrospective
test of the review estimator does not validate the new multi-day forecast.

**Fixed-lineup comparisons.** Each side faces a greedy opponent on the same
2,000 shared paths, seed 20260815. The unit is a roster-week. Win credit is
summed over those roster-weeks. Changes are overlapping player-game calls
that differ from the corrected rollout. SE is the standard error of weekly
mean differences in win credit.

| Season and weeks | Sample | Greedy | Legacy | Rollout | Joint | Joint changes | Weekly SE | Avoidable zeroes, rollout / joint |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2025, 18–24 | 66 | 33 | 34 | 34 | 34 | 4 | 0.000 | 5 / 5 |
| 2026, 2–8 | 70 | 35 | 36.5 | 35.5 | 37 | 8 | 0.0149 | 6 / 6 |

Changing the 2025 seed to 20260816 changes the joint advantage from zero to
one win. The archived tests deliberately use final starting lineups. Neither
sample reaches 20 changed decisions. Recorded evaluation has **zero complete
prospective scoring weeks**. All seven prior scored weeks in the 2026 archive
have disputed paired totals. Across the league, 28 of 35 matchups in weeks
2–8 showed a post-final winner reversal. Selecting the last poll as ground
truth and filling missing decision inputs from a future box score were rejected.

**December 15 replay and operations.** SQLite backups passed integrity checks
before and after migration. Original-column checksums matched on both seasons, including
13,156 current-season player polls and all nine ledger entries. A December 15
trial on a Pi 5 took 0.92 s to generate and persist a digest and 7.00 s in
total including replay and the 2,000-path strategy experiment. Peak RSS was
about 107 MiB. This single measurement excludes ingestion and the 20,000-path
refinement. Run-ID JSON and the 250-row archived bench replay agreed under
`PYTHONHASHSEED=0` and `17`.

**Promotion decision.** Keep EWMA and independent calls as the default.
Keep bench-aware advice off. The new opponent mix, recovery model, WAIT,
continuation estimates and rotations remain experimental. The recorded track
uses frozen snapshots for decisions and later box scores solely for grading.
It holds observed lineup changes fixed and excludes a week for every policy
if those changes violate a simulated pin. Rotation comparisons score the
saved slot rules in isolation, assuming attended checks. Overlapping horizons
cannot establish a realized weekly gain. Retain confirmed outcome history,
collect complete weeks and review changes and uncertainty before promotion.
See the [command guide](../README.md#replay-and-evaluate).

---

## 1. Direction and objectives

Transform the application from a daily lock/pass assistant into a **daily fantasy basketball strategy engine** that optimizes the entire remaining matchup.

This roadmap is based on the [December model review](model-review-2026-12-14.md) and its [supporting analysis](review_2026_12_14.py).

The engine will follow five principles:

- **Maximize matchup wins**, using expected points when winning probabilities are statistically indistinguishable.
- Produce one coherent, executable morning plan, with optional alerts for material changes.
- Optimize locks, starting assignments, bench opportunities and future flexibility together.
- Evaluate every recommendation using information available when it was made.
- Introduce new decision policies through prospective comparison before enabling them in production.

Preserve the existing scoring engine, ingestion infrastructure, manual Sleeper interaction, lock ledger and deployment environment. Reconsider every modeling assumption independently.

## 2. Roadmap

| Phase | Proposed release | Primary deliverable | Production impact |
|---|---|---|---|
| 1 | 0.3.2 | Correct forecasts and decision mathematics | Immediate fixes |
| 2 | 0.4.0 | Reliable historical state and confirmed results | Data collection |
| 3 | 0.5.0 | Replacement evaluation framework | Background analysis |
| 4 | 0.6.0 | Injury-aware availability model | Shadow, then promotion |
| 5 | 0.7.0 | Joint lock optimization and WAIT decisions | Shadow, then promotion |
| 6 | 0.8.0 | Competing player projection models | Independent promotion |
| 7 | 0.9.0 | Daily lineup and rotation optimization | Supervised pilot |
| 8 | 0.10.0 | Opponent uncertainty and adaptive strategy | Integrated pilot |
| 9 | 1.0.0 | Validated daily strategy engine | Production release |

Phases 4–6 can proceed independently once Phase 3 is complete. Begin collecting Phase 2 evidence as early as possible.

---

## 3. Implementation phases

### Phase 1 — Correctness and immediate usability

**Goal:** Make the existing recommendations internally consistent and understandable.

#### Implementation

- Calculate the headline probability, projected totals and margin distribution after applying all recommended locks together.
- Display the probability of passing on everything as a separate comparison.
- Preserve the existing individual decision policy until Phase 5.
- Replace floating-point win comparisons with integer half-win accounting.
- Introduce a close-decision classification using paired simulation uncertainty.
- When neither action has a measurable win advantage, prefer expected points. Preserve flexibility when expected points also tie.
- Suppress implausible break-even targets when simulated outcomes cannot distinguish the choices.
- Distinguish a simulated zero probability from mathematical elimination.
- Mark forecasts as outdated following ledger changes.
- Correct snapshot drift reporting, schedule changes with unknown tipoffs, and nondeterministic bench simulation ordering.
- Separate archived-season test configuration from the live `.env` configuration.

Update the CLI, JSON output, advice page, notifications and `explain` consistently.

#### Acceptance criteria

- December 3, 6, 9 and 11 become regression fixtures.
- The Allen 212-point threshold is replaced by an informative unresolved-decision explanation.
- Displayed probabilities agree with the recommended plan.
- Identical simulations reproduce across Python hash seeds.
- The existing release test suite passes against its intended season.

### Phase 2 — Historical integrity and ground truth

**Goal:** Make every future decision reproducible and establish trustworthy evaluation data.

#### Implementation

Create an immutable record of each decision's inputs, including:

- Both teams' roster polls, starting slots and benches.
- Player eligibility, team membership and known lineup history.
- Available completed scores and their deadlines.
- Banked scores, ledger cutoff and injury designations.
- Schedule and statistical input versions.
- Projection parameters, model version and simulation seed.

Use immutable, deduplicated input records referenced by digest run ID. Retain existing season databases and introduce additive schema migrations.

Add a weekly confirmation form to the served advice page for:

- Your final score.
- Opponent's final score.
- Optional commissioner override and correction notes.

Keep corrections append-only. Distinguish confirmed, inferred, disputed and unavailable outcomes. Give confirmed results precedence in evaluation.

Introduce `lockin replay --run-id` for historical reproduction. Preserve date-based reconstruction with an explicit indication of its limitations.

#### Acceptance criteria

- Later roster changes, trades, schedule revisions and corrected statistics cannot change a previously frozen replay.
- Unknown lock eligibility produces an explicit warning and suppresses an unsafe recommendation.
- Conflicting final snapshots remain visible without silently replacing confirmed outcomes.
- Existing databases migrate without losing observations or ledger history.

### Phase 3 — Rebuild the evaluation framework

**Goal:** Establish a credible way to determine whether an improvement actually works.

#### Implementation

Build a shared chronological decision simulator used by live advice, historical replay and policy evaluation.

Enforce decision-time access to rosters, injuries, player history and schedules. Eliminate future final-score fallbacks and final-lineup selection from realistic evaluations.

Maintain two evaluation tracks:

- Historical fixed-lineup benchmarks for comparison with previous research.
- Decision-time replays using genuine recorded lineup and availability history.

Implement a policy comparison framework containing:

1. Never lock.
2. Lock first.
3. Simple adaptive scoring threshold from the review.
4. Expected-points greedy.
5. Existing rollout.
6. Each new experimental policy.
7. Perfect foresight as a diagnostic ceiling.

Use shared random paths and identical eligible matchup sets. Exclude voided, incomplete and unscored weeks. Apply consistent tie treatment and denominators.

Add `lockin evaluate` with human-readable and JSON reports.

#### Required metrics

| Category | Measurements |
|---|---|
| Availability | Brier score, calibration by designation and forecast horizon |
| Player scoring | Distribution accuracy, absolute error, bias, upper-tail coverage |
| Decisions | Changed calls, points gained or sacrificed, avoidable zeroes |
| Lineups | Legal moves, rotation gains, missed opportunities |
| Matchups | Paired wins, ties, calibrated win probability |
| Reliability | Reproduction failures, abstentions, runtime, missing inputs |

Report uncertainty using weekly matchup groups. Keep simulation-seed variability separate from historical sample uncertainty.

#### Acceptance criteria

A policy cannot qualify merely by making no changes. Every comparison reports its effective sample, actual disagreements, uncertainty and known limitations.

### Phase 4 — Injury-aware availability

**Goal:** Address the strongest demonstrated forecasting opportunity in the review.

#### Implementation

- Retain the existing logistic absence model as a baseline.
- Introduce the review's designation-adjusted probability estimator as the first challenger.
- Incorporate designation, time until tipoff, recent absences, rest, return from injury and observed starting behavior.
- Replace the blanket starter correction incrementally as evidence supports it.
- Model same-day availability separately from later-week recovery.
- Apply consistent probabilities to starters, bench players and opponents.
- Generate durability warnings from the same paths used for decisions.
- Correct Monday initialization and distinguish forecast date from scheduled game date.

Store baseline and experimental forecasts side by side.

Add an optional pre-tip refresh through the existing notification infrastructure. Notify only when an actionable recommendation changes or a material availability risk emerges.

#### Acceptance criteria

- Reproduce the review's approximately 23.5% starter absence error reduction as a historical benchmark.
- Demonstrate improvement on newly collected, held-out weeks.
- Check performance separately for healthy, GTD and Out populations.
- Confirm that improved availability forecasts do not increase avoidable zeroes or materially degrade lineup decisions.

### Phase 5 — Joint lock optimization and the value of waiting

**Goal:** Replace independent player decisions with a coherent team strategy.

#### Implementation

Enumerate every feasible combination of currently available locks. Six starters allow at most 64 immediate combinations.

Evaluate each combination against common simulated futures. Select the winning plan and calculate the marginal cost of changing each decision while re-optimizing the others.

Introduce three distinct actions:

| Action | Meaning |
|---|---|
| **LOCK** | Bank the score now. |
| **WAIT** | Preserve the score and reconsider at the next check-in. |
| **PASS** | Relinquish the score because continuing or making a lineup move is preferable. |

WAIT is available when the deadline survives the next planned check-in and the player can retain eligibility. Model both successful and missed check-ins, with an explicit fallback instruction.

Use 2,000 initial simulation paths and increase to 20,000 for close competing plans. Validate the leading alternatives using independent draws. Treat differences within two paired standard errors as unresolved and use the agreed expected-points tie-breaker.

For final-day decisions, implement an exact discrete score-distribution calculation as a cross-check on simulation extremes.

#### Acceptance criteria

- Every recommendation belongs to one mutually compatible plan.
- The October 30 and December 9 joint-decision examples are covered.
- WAIT never silently sacrifices the current score.
- Calls, thresholds, explanations and matchup forecasts use the same policy.
- The new policy demonstrates benefit over independently evaluated locks on meaningful disagreements.

### Phase 6 — Challenge the projection architecture

**Goal:** Determine whether the existing sophisticated projection model earns its complexity.

Develop three competing projection sources behind a common interface.

| Model | Approach |
|---|---|
| Existing EWMA | Current component-based simulator, corrected for identified defects |
| Direct fantasy-score model | Shrunk player averages, role-sensitive residual distributions and explicit availability |
| Revised component model | Coherent shooting statistics, minutes distributions, role changes and derived bonuses |

For all challengers, investigate:

- Prior-season information for returning players.
- Gradual shrinkage for sparse histories.
- Recent changes in minutes and usage.
- Injury-related minutes restrictions.
- Teammate absences and opportunity redistribution.
- Schedule density, pace and opponent effects.
- Persistent form and correlated availability.

Introduce features through controlled, individual comparisons. Evaluate conditional-on-playing distributions separately from absence predictions.

Replace the scalar continuation approximation experimentally with state-conditioned continuation estimates trained on independent simulated paths.

#### Acceptance criteria

Promote the simplest model that demonstrates superior out-of-sample decision performance. Require evidence across distribution accuracy, strong-score frequency, relevant player populations and downstream lock decisions.

Retain the existing model if challengers fail to demonstrate an advantage.

### Phase 7 — Daily lineup and rotation planning

**Goal:** Recover the original application's broader purpose of deciding who should start and when.

#### Phase 7A — Eligibility and slot management

- Validate current positional eligibility and player-specific exceptions.
- Track locked slots, completed games, started games and remaining legal moves.
- Evaluate legal repositioning among starters before committing a lock.
- Quantify the value of preserving flexible slots.
- Handle trades, acquisitions, injury-reserve restrictions and empty slots explicitly.

#### Phase 7B — Reversible daily rotation

- Use the December 20 case as a regression test. With five locked slots
  and one open center slot, compare locking the prior score, keeping the
  current starter and starting each eligible replacement on the same
  simulated opponent outcomes. Include starters who also play today.
- Show the earliest deadline for each move and the lineup behind each
  forecast. Count a different starter as a lineup disagreement even when
  both lock decisions are PASS. The current bench comparison records this
  difference, but the log summary suppresses it and the rotation search
  skips a starter with a game today.
- Generate legal one-night swaps involving unlocked players.
- Allow players to return after being benched.
- Evaluate opportunities to start players while regular starters are idle.
- Include replacement opportunities following a final-game absence.
- Compare each proposed move with doing nothing.

#### Phase 7C — Multi-day planning

Implement a rolling-horizon optimizer that evaluates today's lineup through the remaining week, updating after each morning's observations.

Use the existing assignment solver to generate legal candidate lineups. Retain promising alternatives using expected contribution and future slot flexibility, then evaluate them through shared matchup simulations.

Limit search complexity through candidate pruning and a configurable runtime budget. Always retain the current legal lineup as a fallback.

#### Acceptance criteria

- Zero known illegal recommendations in automated tests and supervised shadow evaluation.
- No retroactive credit for bench performances.
- Reversible rotation and missed-check-in scenarios pass.
- Demonstrated gains on actual changed lineups without increased avoidable zeroes.
- The existing experimental bench flag remains disabled until the replacement qualifies.

### Phase 8 — Opponent modeling and adaptive strategy

**Goal:** Make risk-taking decisions robust to uncertainty about the opposing team.

Replace deterministic opponent lock inference with a distribution over plausible opponent states.

Evaluate scenarios including:

- Conservative early locking.
- Expected-points threshold locking.
- Aggressive upside seeking.
- Active daily rotation.
- Missed check-ins and incomplete management.

Assign equal initial weights to plausible scenarios, eliminating impossible states using available evidence. Learn manager-specific tendencies only when reliable observations become sufficient.

Show a probability range and identify decisions sensitive to uncertain opponent locks.

Test strategic differences between leading, trailing and close matchups. Validate league-specific tie and playoff rules before incorporating standings or postseason implications.

#### Acceptance criteria

- No unverified opponent lock is treated as certain.
- Decision sensitivity to opponent assumptions is measurable.
- The selected policy remains competitive across multiple opponent strategies.
- Confirmed results support improved probability calibration before manager-specific modeling is promoted.

### Phase 9 — Integrated product and production validation

**Goal:** Deliver a reliable daily strategy assistant.

The morning advice page and notification should answer, in order:

1. How does the matchup look if I follow today's plan?
2. What must I lock before the next deadline?
3. What can I safely wait on?
4. Who should I start, bench or reposition?
5. Which injuries or opponent assumptions could change the plan?
6. What should I do if I miss tomorrow?

Provide individual explanations, expected points, probability impact, confidence and alternative actions.

Preserve the existing ledger workflow and add weekly result confirmation. Continue requiring the user to execute every Sleeper action manually.

---

## 4. Testing, promotion and deployment

### Promotion policy

Every experimental capability follows the same progression.

**Offline evaluation → prospective shadow operation → supervised activation → default production use.**

The proposed minimum evidence requirements are:

- Four complete prospective scoring weeks for changes to statistical models.
- At least 20 genuinely different decisions or lineup opportunities for policy comparisons.
- No unresolved legality or reproducibility defects.
- Improvement in the capability's primary metric without material regression in downstream outcomes.
- Explicit reporting of inconclusive results when evidence is insufficient.

These are initial engineering thresholds for review. They do not establish statistical significance by themselves.

Correctness fixes can ship independently after regression testing. Model changes remain individually configurable and reversible.

### Engineering safeguards

- Maintain the current model as a frozen comparison baseline.
- Use additive database migrations and verified backups.
- Preserve the original historical analysis and review script.
- Separate production recommendations from experimental records.
- Ensure failed experiments cannot interrupt the morning digest.
- Benchmark runtime and memory on the deployment hardware.
- Preserve existing CLI compatibility where possible and version changed JSON interfaces.
- Follow the existing release, changelog, testing and tagging procedures.
- Keep releases and deployment as separate operations.

### Definition of 1.0

The application qualifies for 1.0 when the integrated planner has demonstrated reliable live operation, reproducible decisions, legal lineup recommendations, improved predictive performance, and credible evidence of better matchup decisions.

A release date alone cannot qualify it.

## 5. Recommended execution order

| Milestone | Phases | Outcome |
|---|---|---|
| **A — Restore trust** | 1–2 | Accurate presentation and reliable historical evidence |
| **B — Establish measurement** | 3 | Credible comparisons between algorithms |
| **C — Improve decisions** | 4–6 | Better availability, coordinated locks and validated projections |
| **D — Expand strategy** | 7–8 | Daily rotations and opponent-aware planning |
| **E — Prove the product** | 9 | Integrated, validated production release |

Milestone A shipped in 0.4.0. Continue collecting decision-time records every
morning during [Milestone B](phase-3-validation.md). Keep the
[original implementation plan](implementation-plan.md) as historical documentation.
Update this roadmap when a phase changes, an experiment is rejected or a policy
is promoted. Record the evidence and the reason for each decision.
