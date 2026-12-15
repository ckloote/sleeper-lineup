# What the Lock-In assistant gets wrong, and what to try next

**Review of 0.3.1 at `63ecad1` • December 14, 2026 • Roster 4**

**Keep the scoring engine. Change the decision the app solves.** You rotate players through six slots. The default engine prices the six people in them at breakfast as if they will finish the week there. Then it tells you your chance of winning if you pass on every open score, even on mornings when it recommends multiple locks. The simulation can be working exactly as written and still give a poor answer to your question.

My recommendation is to make the main output **one feasible plan for the next check-in**. Show what to bank, what can wait, who needs to be in a starting slot before tip, and a fallback if you miss tomorrow. Keep the current engine as a comparison. Keep automatic bench recommendations off for now.

| Priority | Change | Evidence for doing it |
|---|---|---|
| 1 | Show the result of following the plan. Suppress spurious thresholds and distinguish close calls. | All 153 saved lock/pass rows used the pass probability as the headline. Nine calls tied exactly. One asked for 212 points. |
| 1 | Freeze the actual morning inputs. Separate verified results from changing API values. | Default replay reversed a live call. Post-final snapshots showed **both winners in 28 of 35 matchups**. |
| 2 | Use injury tags and model the next decision time. | A small historical experiment cut same-day starter absence forecast error by **23.5%**. 89 of 153 calls could still be acted on at the next scheduled check. |
| 2 | Price the whole set of locks and plausible opponent states together. | Enumerating at most 64 sets found a higher simulated win probability on 6 of 36 decision mornings. |
| 3 | Test daily lineup planning and simpler projections prospectively. | Your lineup differed from the week's final six on 41 of 49 dates. The current bench experiment still costs points in replay. |

**What I can't conclude.** I can't establish your true win record, attribute a lost matchup to these calls, or promise extra wins from the alternatives. The archive contains seven scored weeks of live decisions, only two complete weeks on the ledger, and no independent record of the opponent's locks. Week 1 was zeroed. Week 9 is in progress. Repeated calls, polls, and random seeds do not create more independent matchups.

## 1. What the advice actually did

### The number at the top is the wrong scenario for someone following the advice

In [digest.build](../lockin/digest.py#L1149), each candidate is evaluated against the same previously banked state. A lock replaces just that player's future. The next candidate is still evaluated as if everyone else passed. The [headline calculation](../lockin/digest.py#L1254) sums all unlocked continuations. The [page](../lockin/advice.py#L919) calls that “chance to win.” The margin and projected points have the same assumption. Answering a call changes the ledger, but the page still displays the saved simulation.

Across 47 advising mornings in weeks 2–8, 36 had immediate calls, 27 recommended at least one lock. **Every one of 153 immediate calls has `ev_pass == digest_runs.p_win`.** The field names `ev_lock` and `ev_pass` actually hold probabilities.

| Morning | Saved headline | Follow all recommended locks | Best immediate set in the same simulation |
|---|---:|---:|---|
| Oct 30 | 4.2% | 26.2% | 34.2% with Okongwu and Alexander-Walker together |
| Dec 3 | 2.1% | 10.4% | 10.4% with Maxey and Booker |
| Dec 9 | 38.1% | 52.4% | 54.0% with Okongwu and Alexander-Walker |
| Dec 11 | 80.6% | 91.9% | 91.9% with Towns |

I rebuilt each morning's roster from the polls available then, held the saved banked scores fixed, and replaced combinations of future contributions with their known scores on identical paths. This recovered all 36 sets of individual calls and 26 of 36 headline probabilities exactly. Historical inputs have been revised, so these are reconstructions. The table rounds **model estimates** to one decimal place, with no bench moves and the existing opponent assumptions. They are conditional on the recorded state, especially suspect before the ledger.

The discrepancy survives increasing simulation size. Across three new 20,000-path draws, the Dec 3 plan gave 9.8–9.9% versus 2.2–2.4% for passing. On Dec 9 the extra lock's advantage shrank to 0.4–0.6 percentage points. That second decision deserves a close-call label. Choosing the maximum over many noisy estimates tends to overstate its benefit. Use fresh paths to verify the finalists.

**Change.** Enumerate subsets of currently eligible locks together. Report the probability and total *with the selected set*, alongside passing on all, plus the cost of changing each choice while re-optimizing the rest. Recompute after a recorded action or mark the numbers as predating it. Never sum the individual probability changes. The [backtest walk](../lockin/rollout.py#L532) already updates state after each lock in descending score order. It evaluates a different procedure from the morning app.

### Why the app passed on 56.5 and asked for 212

Jarrett Allen scored 56.5 on Dec 3. On Dec 4, 5 and 6 the thresholds were 97.5, 110.5 and 212. **Both branches returned zero wins on all three mornings.** On Dec 6 three further runs of 20,000 paths each also tied at zero. The estimated score for riding him was 33.4–33.7. His last game actually scored 36.

[The decision](../lockin/core/winprob.py#L96) passes on exact indifference. [The threshold](../lockin/core/winprob.py#L137) asks for the first half-point score that strictly improves the simulated win rate. At zero wins it can become the smallest simulated deficit that buys half a win somewhere. At 100% it can become infinity. The math answers a break-even question about the **team deficit**. It says nothing about whether the player plausibly scores 212. The usual warning about roughly a point of noise offers little protection here.

A better Dec 6 card would have read:

> **Allen — bank 56.5 if you want the points.** Riding him projects about 34. Neither option produced a win in the simulation. The matchup depends on the opponent estimate. Check before Sunday's 6 PM tip.

This uses **expected points as a secondary objective** when wins are indistinguishable. That is a proposed preference. If only winning matters, say “no measurable edge” and preserve flexibility. A score that still leaves a realistic comeback can be a sound pass even when it sacrifices points. Never infer mathematical elimination from zero simulated wins.

**The difficult matchups deserve context.** Even taking each player's best score in hindsight and choosing the best six on your week 7 final roster yields 338.5. The opposing final six could reach 405, including Dončić's 117.5. Your margin was negative in all 15 saved post-final versions. Those facts argue against promising a threshold change could have rescued that week. The 338.5 sets an optimistic ceiling on that roster. It requires foresight and doesn't establish the opponent's actual result.

### The locks themselves show real signal

There were 101 distinct player-game windows. For the 40 with exactly one later game, I took the last call and compared banking with that player's final score, assuming he stays in. This needs no matchup total.

| State when called | Call | Windows | Banking beat riding | Sum of bank minus ride |
|---|---|---:|---:|---:|
| Poll | LOCK | 8 | 6 | +75.5 |
| Poll | PASS | 12 | 8 | +88.0 |
| Ledger | LOCK | 7 | 7 | +157.5 |
| Ledger | PASS | 13 | 7 | +12.5 |

The ledger-era LOCK calls were particularly useful in this small slice. Taking every pass would also have given up a little score in aggregate. The seven locks include one without an answer. These **single-player comparisons** cannot establish realized team gains. They ignore lineup conflicts, unconfirmed eligibility, actual actions, and whether variance was worth taking. Don't lower every threshold based on a bad week. Track this measure separately from win probability, and split it by edge and injury status.

## 2. The results used to judge the model are unstable

The [scoring verification](../lockin/verify.py#L123) reproduced the scoring components on 8,173 played games and found a matching game for all 857 nonzero counted values. All 370 played fixtures linked. These checks are valuable. A score can match a real box score while coming from the **wrong game**.

I compared all archived versions at or after each week's `FINALIZED` marker. Each pair of scores below comes from the same snapshot. I counted a winner reversal only when each team had a strict lead in some version.

| Week | Saved versions | Starter values that varied, out of 60 | Matchups with both winners, out of 5 | Your margin range |
|---:|---:|---:|---:|---:|
| 2 | 50 | 59 | 5 | −140.5 to +85 |
| 3 | 42 | 58 | 5 | −33 to +154 |
| 4 | 36 | 58 | 5 | −45 to +72.5 |
| 5 | 29 | 52 | 3 | −173.5 to −4 |
| 6 | 22 | 56 | 4 | −112.5 to −40.5 |
| 7 | 15 | 49 | 3 | −174 to −20 |
| 8 | 2 | 22 | 3 | +32.5 in both |

Three checks currently give misleading reassurance.

1. **Reconciliation reported zero drift.** [check_snapshot_drift](../lockin/reconcile.py#L281) compares first-ever and latest only. [diff_counted](../lockin/store/snapshots.py#L156) intersects starter keys. The early empty snapshots have no keys to compare. Even equal endpoints miss changes and reversions. Report post-final variation across all versions, sample coverage, roster changes, and winner reversals. Empty intersection means unmeasured.
2. **Shadow labels move.** [The forecast grader](../lockin/shadow.py#L856) uses the latest DB team points. The same 47 predictions score **0.137** against the first post-final snapshots, **0.169** in the current DB, and **0.260** against the last archived snapshots. Lower Brier error is better, and always saying 50% scores 0.25 here. The conclusion reverses with the data source. A daily archive and a current-week database ingest cover different dates. Neither version is established truth.
3. **“Clean” measures record consistency.** Weeks 7–8 passed. Of their 23 distinct calls, five LOCKs have matching ledger entries. The other 18 were PASS calls. [Silence counts as following a PASS](../lockin/shadow.py#L301). The gate can detect bookkeeping failures. It cannot establish actual adherence, forecast accuracy, or superior decisions.

The [majority repair](../lockin/repair.py#L101) is useful evidence for investigation. In week 6 the ledger records Sabonis at **68.5**, but only 7 of 22 versions show it and the majority selected **54**. The archive deduplicates consecutive identical payloads. Each vote represents a saved version from the same source. Combining the modal value of each starter can produce a scoreline that never occurred.

**Change.** Save a weekly confirmation of the displayed Sleeper result, both totals, any override, and optional final starters. Use an independently captured standings delta as a cross-check if available. Keep observations, inferred estimates, and confirmed results separate. Until verified, mark disputed weeks unknown and report sensitivity. Score forecasts once per matchup at a fixed horizon or cluster by week. Give the manager dashboard the same uncertainty labels. [Manager grades](../lockin/managers.py#L413) combine inferred decisions with the engine's own values, so they measure agreement with that model under its assumptions.

## 3. The historical simulation and the live product have different information

**A historical date does not freeze a roster.** [load_context](../lockin/digest.py#L339) uses `weekly_matchups_latest` for both teams. The poll and ledger can be time-limited while the starters and bench come from later. Dec 6's live six included Holiday and Coward. The later six used Towns and Sabonis instead. Default replay now recommends locking Allen and also offers Sabonis. On Dec 9 it changes **38.1% to 71.6%** and drops Alexander-Walker. Restoring the morning polls reproduces both saved headline values. Use saved runs to answer “what did it say?”

**The fixed-lineup assumption matters unusually much for you.** Comparing the first seven daily DB polls of weeks 2–8 against the final six gives 281 differences in 490 league roster-days and 41 in your 49. The first date was a late recovery poll. A daily poll does not prove who started at tip. Still, a model that keeps your current six all week ignores an option you use frequently. On Dec 9 Towns, Booker and Maxey were on the bench. Pricing regulars moved the all-pass estimate from 38.1% to 67.1%. All three appeared in the next morning's starters. The two policies disagreed on just **2 of 53** paired immediate rows, both the same Allen window. Forecast changes and actionable changes deserve separate tracking.

**A current starter may have lost the old score.** [The live call loop](../lockin/digest.py#L1149) checks latest played game and next tip, without tracking continuous eligibility. On Dec 12 Coward's Dec 8 score resurfaced after two polls on the bench. The call was PASS, so I found no confirmed illegal lock here. [Sleeper's rules](https://support.sleeper.com/en/articles/6522833-lock-in-mode-details) require starting before the game, permit moving among starting slots before locking, and bar retroactive promotion. Treat an interrupted history as unverified. Check acquisitions and trades too. A traded locked player's points can stay with the original team, while [ledger.state](../lockin/ledger.py#L240) drops absent players with a warning.

**The opponent is still read by a rule the project disproved.** All 47 scored forecasts used `opponent_state=inferred`. [state.py](../lockin/state.py#L22) documents why a frozen value can be a bench night and why an actual lock may move. [opponent_totals](../lockin/rollout.py#L466) treats inferred locks and omissions as resolved, then makes a deterministic greedy decision on the open game. A wrong constant also removes uncertainty. The [0.3.0 experiment](../CHANGELOG.md#L93) found no call flips from simply switching to greedy. Neither model has independent confirmation. Test how much the decisions depend on this assumption.

**Change.** Save the poll IDs for both teams, current slot and eligibility timeline, all feasible scores and deadlines, schedule version, injury capture, available donor IDs, scoring settings, seed, and model revision with every run. All 19 ledger runs have a null lineup poll time even though the lineup was read. The [page](../lockin/advice.py#L595) calls that “not read.” Record lineup provenance separately from banked-state provenance. Replay by run ID. A regression test should append later polls, trades, corrected stats and a reschedule and leave the old decision unchanged.

For the opponent, first compare scenarios for riding, plausible early locks, and active rotation. Reject impossible locks, retain uncertainty on the rest, and allow optional manual confirmation when a high score matters. Show which calls change across scenarios. Learn manager-specific probabilities only after obtaining reliable labels. A conditional range is more useful than a precise estimate based on a guessed lock.

## 4. The strongest early evidence comes from injury tags

The project correctly started recording injury changes, including clears. [The main absence model](../lockin/core/projections.py#L239) still uses prior absences, streak, rest, recent load and season stage. [The bench filter](../lockin/digest.py#L566) uses some designations, but the default starter and opponent forecasts ignore them. A single correction for being in a starting slot assumes the manager has already processed the news.

I rebuilt same-day forecasts using each morning's polled membership and designation events before the run. The outcome is whether the player appeared in that day's box score. This can be evaluated independently of Sleeper's selection of the counted game. The following are **morning fantasy starters** across ten teams, weeks 3–8, including already banked players. This measures an input to the decision system across the whole starting lineup.

| Morning tag | Player-games | Model probability of sitting | Actually sat |
|---|---:|---:|---:|
| No flag | 996 | 6.1% | 4.2% |
| Game-time decision | 59 | 17.6% | 40.7% |
| Out | 36 | 36.7% | 86.1% |

As a deliberately simple alternative, within each morning starter/bench group and tag, I used earlier weeks' observed absence rate with ten observations' weight on the model forecast. For example, if 8 of 20 earlier games were missed and today's model says 10%, use (8 + 10 × 0.10) / 30 = 30%. Ten is a trial weight. There was no parameter search.

| Evaluated in weeks 5–8 | Games | Current Brier | With tag | Relative reduction |
|---|---:|---:|---:|---:|
| Morning starters | 671 | 0.0771 | 0.0590 | 23.5% |
| Other rostered players, raw hazard baseline | 833 | 0.0869 | 0.0567 | 34.8% |

Starter error improved in each week. The model gave Holiday about 3.6% risk on Dec 5 despite a GTD tag. He sat. Allen also carried GTD on Dec 6 and played, so a blanket rule to bench everyone tagged is a poor substitute. Only two of your 153 immediate rows had active tags at the digest. Much of the potential benefit lies in the rest of the lineup, opponent and bench. **A reduction in absence error is not a measured increase in wins.**

This is a retrospective, week-by-week test with classifications and hyperparameters selected during the review. Only earlier weeks feed the tag estimate, starting in week 3. Schedule, position and statistical revisions remain possible. Multiple games in one injury spell are related. Validate on new weeks before promoting it.

### Three corrections to make alongside that experiment

- **Use the game date for hazard and the information date for history.** [durability_warnings](../lockin/digest.py#L467) calls `project` for today even when the last game is days away. [project_path](../lockin/core/projections.py#L645) uses the scheduled game date. The same player can receive a back-to-back warning and a multi-day-rest decision. Derive both from the same simulation, with separate timestamps for forecast, game and last status update.
- **Give the season opener and every Monday a consistent prior.** [load_context](../lockin/digest.py#L391) creates scale entries only for weeks with final panel rows. Before the first game the scale defaults to 1, even with enough earlier weeks to fit it. The backtest has a row for the week and applies the correction. Use calendar boundaries. [starter_rows](../lockin/backtest.py#L246) also calls every game by a week-ending starter a start. Fit to the actual decision-time cohort, with injury tag, time to tip, previous lock, and how often the manager rotates.
- **Let information decay.** A same-day Out tag is strong evidence. A Monday designation needn't settle Sunday. Model return from absence and minutes on return separately. Capture a second read near the first relevant deadline and compare with the morning snapshot. Send a change only if it matters to a feasible decision. Keep a morning-only plan for missed check-ins.

## 5. What to keep and challenge in the projection model

**Keep a calibrated distribution as a benchmark.** Re-running 2025–26 calibration gave 5,126 held-out player-games. The continuous ranked probability score, which grades the full forecast and rewards lower error, was 8.13 against 10.07 for the player's empirical history and 11.08 for the league pool. Upper-tail frequencies were near target. The advisory low-tail test still showed excess poor outcomes. This is evidence of useful marginal skill.

**Evaluate the users of the forecast separately.** The pooled calibration includes bench players and uses raw single-game forecasts. It does not certify the starter adjustment, remaining-week maxima, post-lock margin, or opponent strategy. The 2026 cold-start gate passed overall above 400 prior played rows. Yet the 400–500 band had 4.51% above the randomized 99th percentile in 133 games versus 1% expected. Investigate this small band before adjusting the cutoff.

For weeks 5–8 I also evaluated **score conditional on playing**, using 2,000 draws per game and only earlier history. The simple alternative is a player's played-game average with five extra games at 30 points.

| Morning starters who played | Actual mean | Model mean | Model mean absolute error | Simple mean absolute error | Actual / modeled chance of 50+ |
|---|---:|---:|---:|---:|---:|
| League, 607 games | 37.45 | 39.01 | 12.12 | 11.84 | 20.6% / 24.3% |
| Your team, 60 games | 36.26 | 38.69 | 10.63 | 10.73 | 13.3% / 22.5% |

The model saw more big games coming than occurred. That can make a solid score look too easy to replace. The sample for your team is small, and absolute error of a point forecast tests a different property from distribution accuracy. A separate check on all 71 same-night standing rules found roughly 39% predicted and 38% actually clearing the score, ignoring changes in slot eligibility. There is no case for a universal haircut.

### Experiments worth running

1. **Challenge the requirement to simulate every component.** Keep scoring box scores exactly. Compare forecasts from the existing simulator with a direct distribution of historical league points conditional on playing, partially pooled by minutes and role. Resample residuals around a changing player baseline. Use prior-season talent for returning stars, discount it after role changes, and retain a pooled prior for rookies. Historical fantasy points already include the bonus discontinuities. The challenger still needs to predict their frequency.
2. **Make synthetic lines physically consistent.** [The current sampler](../lockin/core/projections.py#L607) scales a donor's integer stats by minutes and a shared form multiplier. [Rounding](../lockin/core/projections.py#L823) never enforces `PTS = 2 × FGM + 3PM + FTM`. A line with one made three scaled by 1.2 can have four points, one made three and zero free throws. Generate two-point, three-point and free-throw attempts and makes coherently, derive points, and measure bonus probabilities and 50+/65+ tails. Test whether the added complexity pays for itself.
3. **Model role changes before adding matchup features.** Below five played games, a player's own stat lines have zero donor weight. At five they jump to 5/12 and at 12 the pool disappears. Minutes use a 14-game half-life and shocks drawn across roles. Test gradual shrinkage, a fast and a slow minutes estimate, return-from-injury limits, and explicit lineup changes. Then test pace, opponent, rest and teammate absences one at a time. Record every feature as known at forecast time.
4. **Test the joint distribution.** [The base recursion](../lockin/core/policy.py#L91) uses a scalar future value. Persistent availability and shared form mean future value depends on what just happened. An average of maxima against an unconditional continuation need not equal the realized value of following those thresholds on correlated paths. Compare the recursion to simulated policy payoffs. Fit continuation on simulated histories using separate training and evaluation paths. Check all-week absences, same-team shocks, blowouts, and coverage of 10th–90th percentile team margins. Average teammate correlation near zero does not settle tail dependence.

## 6. What the backtests establish

I reran the full archived five-seed benchmark at 2,000 paths and a separate current-season comparison. The table uses the first seed, **the same matched roster-weeks for every row**, and a greedy opponent throughout. The simple rule banks a score strictly above the smoothed played-game average through that game, plus five points per remaining game beyond the first. It is an exploratory baseline.

| Policy | 2025–26 held-out points | Zeroes | Strict wins / 66 | 2026–27 weeks 2–8 points | Zeroes | Strict wins / 70 |
|---|---:|---:|---:|---:|---:|---:|
| Never lock | 213.6 | 30 | 5 | 212.5 | 38 | 7 |
| First played game | 233.5 | 9 | 13 | 231.4 | 4 | 10 |
| Simple rule | 287.4 | 14 | 33 | 286.1 | 8 | 34 |
| Expected-points greedy | 288.9 | 13 | 33 | 286.5 | 9 | 35 |
| Win-probability rollout | 285.4 | 16 | 36 | 285.5 | 11 | 39 |
| Rollout with regular bench | 285.4 | 16 | 36 | about 274 | 22–23 | 30 |
| Best game in hindsight, fixed six | 310.0 | 9 | — | 310.1 | 4 | — |

Timing matters greatly relative to never locking. A simple adaptive rule captures much of the points gain. The rollout's advantage is plausible **against the modeled opponent**. Across five seeds the archive's held-out lead was 1–5 strict wins, averaging 3, with about five changed outcomes per replay. In weeks 2–8 it led by 1–4. The larger archived significance test includes development weeks. Each matchup is seen from both sides. Repeating one schedule measures numerical sensitivity. The effective sample remains one season.

**Keep the bench flag off.** The README's loss of about 12 points describes the earlier unrestricted bench experiment. In the current filtered code all five archived replays matched baseline aggregates exactly. A gate allowing equality can pass with no demonstrated benefit. The 2026 fixed-final-lineup experiment did exercise swaps and lost roughly 11–13 points per roster-week across seeds. That is evidence against this implementation, with strong selection bias in favor of the final starters. The shadow version also uses filters the backtest lacks.

### Why I would replace the acceptance test

- **Information leakage and selection.** [run_backtest](../lockin/backtest.py#L322) gives every player in the final six access to his entire week's games, including games before a pickup or while benched. [load_panel](../lockin/projections.py#L124) selects donors from the union of latest weekly rosters. This knows later acquisitions and lost three transient players in 2026, all seen as starters. [The leakage check](../lockin/calibrate.py#L416) truncates histories after membership is chosen. It cannot catch either issue. Retrospective unprojectable players can even contribute their real last score to other decisions. Use the same fallback or abstention as live.
- **The simulated adversary matches the test.** In replay the opponent follows greedy and its past simulated locks are known exactly. The live opponent rotates and its locks are hidden. Also [greedy_thresholds](../lockin/backtest.py#L270) omits the starter hazard correction used in rollout paths. Separate the effects of objective, availability, and opponent information with matched variants. Test diverse opponents, including imperfect, conservative, rotating, and late-checking ones.
- **Different denominators and objectives.** The CLI's first wins table uses a never-lock opponent. The rollout gate uses greedy. The [zero check](../lockin/backtest.py#L618) reports 16/480 for archived rollout even though only 396 slots had rollout, and the greedy count falls from 37 to 13 on the same 396 slots. The [actual line](../lockin/cli.py#L634) averages 80 roster-weeks at 245.1. The 66 comparable roster-weeks average 276.6. [Head-to-head scoring](../lockin/backtest.py#L717) treats ties as non-wins while the optimizer gives half credit. Explicitly exclude void, incomplete and unscored weeks before any metric. Separate zero-point performances from avoidable absence zeroes.
- **Randomness can masquerade as improvement.** Same application seed 20260808, same 2,000 paths, only `PYTHONHASHSEED` changed from 0 to 1. Week 6 roster 2's bench total changed from 84.5 to 126.5. Baseline totals stayed fixed. [The swap routine](../lockin/rollout.py#L633) inserts promoted players by iterating a set, then draws depend on traversal order. Sort IDs and key random streams by player, forecast time, schedule and simulation replicate. Cache the underlying paths and share them between branches.
- **A threshold can contradict its call.** With 2,000 paths, a certain 30 on both branches, and opponent totals of 20 on 563 paths, 30 on one and 45 on 1,436, the call is PASS but the rule says 30 or more. Separate floating-point calculations of the same half-tie differ in the last bit. Compare integer `2 × wins + ties` throughout. I found no such contradiction in the 153 saved calls. Also retain explicit played flags in simulations so a zero for absence cannot be locked or counted in the chance of clearing a nonpositive threshold.

## 7. A different product to test

The [original brief](sleeper-lockin-engine-architecture.md#1-context-and-goals) asked who to start, what to lock, and how to survive a missed check-in. [The implementation record](implementation-plan.md) explains why lineup advice was deferred. The archive lacked contemporaneous availability. The [September reviews](code-review-2026-09-23.md) improved freshness, persistence and replay boundaries. November's [bench and ledger releases](../CHANGELOG.md) addressed a moving lineup and a broken lock signal. Those decisions made sense with the data available then. The 2026 polls and injury captures now make a better experiment possible.

### Recommend a sequence of decisions, starting with the next deadline

1. **Separate LOCK, WAIT and PASS.** In the current model, passing forfeits the available score immediately. In the app, doing nothing often preserves it. Of 153 call rows, 89 remained open after the next 9 AM Eastern check, including 34 of 56 LOCK rows. If no move requires the slot and tomorrow's check is reliable, waiting can reveal injuries, new scores, or opponent actions while keeping the option to bank. Simulate a missed check-in, display a fallback threshold and deadline, and make irreversible calls urgent only when necessary. A pass that frees a slot should name the exact move.
2. **Treat scarce slots as an asset.** [The bench solver](../lockin/rollout.py#L348) chooses a lineup by mean points and pins the candidate to his current slot. Try legal moves *among starters before locking*. For a center in UTIL, compare moving to C first, preserving UTIL for later guards. The best slot depends on which replacements play next. Validate observed permissions with the current app because [eligibility](../lockin/core/eligibility.py) was inferred from assignments and changing position metadata. Preserve already locked slots and started games. Never use future scores to pick a lineup.
3. **Start with one-day swaps.** Offer a short list of legal ways to give a rested regular a game tonight while an unlocked starter is idle, preserving a return path tomorrow. The current [swap replay](../lockin/rollout.py#L633) permanently removes players it benches. Your week 8 movement shows why a return path matters. Give each swap credit for the later moves it preserves. Include the option to replace a player whose final game was a DNP.
4. **Spend computation on consequential choices.** Reuse paired paths. Start cheaply, increase draws only on competing plans, and report uncertainty in their difference. On the last day, convolve independent discrete score distributions on the half-point grid as a cross-check on rare outcomes. Stress-test plausible opponent locks separately. If the recommendation changes, say what to check. A longer simulation cannot resolve an unknown lock.
5. **Make the objective explicit.** Default to matchup wins with half credit for ties where that is appropriate. For indistinguishable plans, test expected points, downside protection and fewer required moves as tie-breakers. Verify the league's standings and playoff tie rules before assigning season value to points. Preserve a single daily workflow with optional deadline reminders.

One useful first version of the Dec 9 summary would be:

> **Bank Okongwu's 54.5 now if you won't check again.** On this morning's six, that raises the estimate from 38% to 52%. Alexander-Walker's 31.5 is close. Both windows close Saturday at 10 PM Eastern. Keep any score you still want to bank in a starting slot. Towns, Booker and Maxey are currently on the bench, so the outlook depends on tomorrow's rotation.

That illustration uses the saved forecasts. The improved system would also show the best feasible slot assignment and a range across opponent scenarios.

### Delivery order and acceptance tests

| Stage | Ship or shadow | Evidence required before expanding |
|---|---|---|
| First patch | Fix headline and tie math, say when probabilities are unresolved, show ledger changes since computation, report real archive variation. | Dec 3, 6, 9 and 11 become regression cases. The plan, individual calls and displayed totals agree. Zero simulated wins cannot trigger a fabricated player target. |
| Data foundation | Freeze decision inputs, record game/slot eligibility and optional result confirmations. Version stats and schedule changes. | Replaying a run reproduces its calls after later data arrives. Unknown status, an empty slot, a trade, a postponed game and a corrected score have explicit outcomes. |
| Parallel measurement | Compare current, simple, injury-aware and joint policies on identical mornings. Start with availability and one-game decisions. | Publish sample size, disagreements, paired score differences, absence Brier, score distribution error, calibration by tag/horizon and avoidable zeroes. Use held-out **weeks** and report uncertainty. |
| Rotation pilot | Shadow WAIT and reversible one-night moves, then multi-day plans. | Every recommendation executable at its deadline. Count actual changed lineups and require evidence on those cases. A season with zero changed moves cannot qualify. |
| Win optimization | Test the winning candidates against multiple opponent policies, then confirmed live outcomes. | Compare matched rosters and decision times on the same data. Freeze candidates before testing. Report ties, confirmed outcomes and sensitivity to unresolved results separately. |

**One practical integrity test.** [The schedule upsert](../lockin/ingest/nba.py#L186) can change a game's date and retain an earlier timestamp if the replacement time is absent. Invalidate that timestamp on date changes, flag the deadline unknown, and test the new ordering against [Sleeper's postponement rule](https://support.sleeper.com/en/articles/4801525-postponed-games-in-fantasy-basketball). A missed game should not silently terminate the wrong lock window.

### Verification and reproduction

I traced the repository's 155-commit history, the architecture and implementation notes including §§12–21, prior reviews, rollover and deployment guides, release notes, logs, snapshots and both SQLite seasons. The local review used read-only sources or SQLite backup copies. No live ingest, notification, repair, roster action, or service change was performed.

- The 2026 reconciliation, scoring, cold-start and shadow commands passed subject to the limitations above. The 2025 calibration and five-seed backtest with the bench option passed their existing gates.
- Ruff checks and formatting passed. The default test selection reads the deployed season from `.env`, even for tests asserting 2025–26 results. That run had 47 failures, 59 errors and 22 skips, including 58 local-socket restrictions. With the archived season selected, 831 passed, one skipped, and only socket-dependent cases failed or errored. Rerunning the three affected files with local sockets available passed all 64 tests, including the 58 blocked cases. Split the archived fixture configuration from the deployment configuration.
- [Review script](review_2026_12_14.py) reads local databases and the snapshot archive. Run from the repository root with the installed environment. It uses temporary SQL views and does not modify the source data.

```bash
.venv/bin/python docs/review_2026_12_14.py
OPENBLAS_NUM_THREADS=1 PYTHONHASHSEED=0 .venv/bin/python docs/review_2026_12_14.py --mornings --policies
```

The quick run checks snapshot sensitivity, saved calls, deadlines, lineup turnover, the tie example and two default replays. The optional runs reconstruct morning decisions, test tags, and compare the first policy seed on each season. Use `--data` and `--snapshots` to point to preserved copies. The date cutoff limits the polls and archive, but overwritten source fields cannot be recovered from a future database. The additional seeds, roster ceilings and detailed case checks were separate probes. The repository excludes the private data, so a clean checkout alone cannot reproduce this evidence.
