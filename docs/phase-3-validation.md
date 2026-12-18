# Phase 3 validation and Phase 4 handoff

**Next check · Wednesday, December 16, 2026 at 9:15 AM Eastern.** Verify
the first scheduled frozen digest. Start with the first unchecked item below.

[Overall roadmap](implementation-plan-v2.md) · [Progress log](#progress-log) ·
[Phase 4 handoff](#phase-4-handoff)

## Starting point

- [x] December 15 · Deployed `v0.4.0` (`0053d4b`) on the Pi. Verified the
  migration, all nine ledger entries, both pages and the running service.
- [x] Confirmed week 9 began on December 14. Monday and Tuesday ran 0.3.1.
  This week can test replay but cannot supply seven frozen mornings.

Leave cron and the production model unchanged for the rehearsal. The Pi
ingests at 6:30 AM, sends the digest at 9:00 AM and writes static advice at
9:05 AM. Use the **served page** for answers and weekly scores. Keep
`--bench-aware`, `--strategy-shadow` and extra pre-tip jobs off during the
rehearsal. The existing bench comparison can keep running in the background.

Run the commands below from the project directory on the Pi.

```bash
cd /home/ckloote/sleeper-lineup
```

## Week 9 rehearsal

### Wednesday, December 16 · 9:15 AM

- [ ] Check today's date, forecast, pass-all comparison, warnings and deadlines.
  Compare **BANKED** with the locks actually made in Sleeper.
- [ ] Copy the **Run** ID from the page footer or the morning entry in
  `logs/digest.log`. Keep Wednesday's ID for Thursday. Replace `RUN_ID` below.

```bash
uv run --frozen lockin replay --run-id RUN_ID
```

- [ ] Look for `Verified frozen replay`. Compare the calls, projected totals and
  win probability with the saved digest. A verified abstention reproduces the
  warning but still leaves a gap in the week's usable forecasts.

If a check fails, record the date and reason in the [progress log](#progress-log).
Inspect `logs/ingest.log`, `logs/digest.log` and `logs/advice.log`. Preserve
the original run. A date reconstruction uses revised inputs and cannot repair
a missing morning.

### Wednesday, December 16 · evening

- [ ] Open **Weekly results**. For each week from 2 through 8, enter your final
  score and the opponent's final score from Sleeper. Mark commissioner overrides
  and add correction notes where applicable. Leave uncertain weeks unresolved.
  Reopen the page and check which weeks say **confirmed**.

### Thursday, December 17 · 9:15 AM

- [ ] After the new ingest and digest, replay Wednesday's saved ID again.
  Its original forecast, locks and warnings must still match, even after new
  polls or ledger answers. Then check Thursday's run against Thursday's page.

```bash
uv run --frozen lockin replay --run-id WEDNESDAY_RUN_ID
uv run --frozen lockin replay --run-id THURSDAY_RUN_ID
```

### Friday, December 18 · any time after the morning jobs

- [ ] Run both historical comparisons. Allow several minutes on the Pi.

```bash
uv run --frozen lockin evaluate --track fixed --first 2 --last 8 --seed 20260815 --seed 20260816
uv run --frozen lockin evaluate --track recorded --first 2 --last 8
```

| Check | Expected result |
|---|---|
| Fixed lineups | About 70 roster-weeks across seven weeks. Check that both seeds use the same sample. |
| Recorded history | Zero complete weeks. Missing inputs are expected because capture began in week 9. |
| Weekly labels | Verified entries appear as `confirmed`. Record any disputed or unavailable weeks. |
| Reliability | Zero reproduction failures. With no frozen runs, this alone provides no replay evidence. |
| Promotion | `inconclusive`. Changing a seed adds no historical observations. |

### Every day, including Saturday and Sunday, December 19–20

- [ ] Check **BANKED**, act manually before each deadline and answer every
  **LOCK** call with **Locked** or **Passed**. Record any lock you made
  against a PASS call. A ledger edit can mark the forecast outdated until
  the next digest. Note unusual calls, missing starts and abstentions.
- [ ] Before the week closes, review unanswered calls on the served page.
  The ledger accepts answers only for the current week.

### Monday, December 21 · 9:15 AM or after week 9 is scored

- [ ] Check that Monday's week 10 digest ran and has a run ID. Continue the
  daily checks through Sunday, December 27.
- [ ] Once the page offers week 9, confirm its totals in Sleeper and save them.
  If scoring is delayed, wait for the next ingest that shows the completed week.

```bash
uv run --frozen lockin shadow
uv run --frozen lockin evaluate --track recorded --first 9 --last 9
```

- [ ] Check `UNANSWERED` and `LEDGER STATE` in the shadow report. Check
  `reliability` in the evaluation. Expect **zero eligible weeks** and two
  missing mornings from 0.3.1. If Wednesday through Sunday all supplied
  usable forecasts, expect five reproduced mornings and zero failures.
- [ ] Record the outcome below. Decide whether replay or data collection needs
  repairs before proceeding with Phase 4 research.

## First complete week

### Monday, December 28 · after week 10 is scored and ingested

- [ ] Confirm the week 10 result, then run the checks with the default single
  seed so the reproduction count reflects individual mornings.

```bash
uv run --frozen lockin shadow
uv run --frozen lockin evaluate --track recorded --first 10 --last 10
```

- [ ] Look for **one eligible roster-week**, a **confirmed** result and
  **seven reproduced mornings**. Target zero missing inputs, abstentions,
  reproduction failures, missing designations and lineup conflicts. Some
  counters appear only when nonzero.
- [ ] If the week is excluded, check the daily logs, final box scores, result
  status and whether a later lineup move displaced a simulated lock. Record
  the reason. Keep excluded weeks out of the qualifying count. A single week
  cannot estimate week-to-week uncertainty.

Repeat after each scoring week, replacing both week numbers with the week
just closed. Use the cumulative report for a model review.

| Week | Scoring dates | Earliest review | Possible cumulative complete weeks |
|---|---|---|---:|
| 10 | Dec 21–27, 2026 | Dec 28 | 1 |
| 11 | Dec 28, 2026 – Jan 3, 2027 | Jan 4 | 2 |
| 12 | Jan 4–10, 2027 | Jan 11 | 3 |
| 13 | Jan 11–17, 2027 | Jan 18 | 4 |

```bash
uv run --frozen lockin evaluate --track recorded --first 10 --last 13 --json
```

## Progress log

After each review, tick completed items, update **Next check** at the top
and commit the summary here. Keep raw reports, run IDs, scores, names and
correction notes on the Pi. Use `logs/` for private working files.

| Review | Observed result | Open issue or next action |
|---|---|---|
| Dec 15 deployment | Service and schema verified. Zero frozen runs so far. | Verify first capture Dec 16. |
| Dec 16–17 replay | Original saved hashes reproduced under 0.4.1 on a database copy. | Compare subsequent live runs during Phase 3. |
| Dec 18 live advice | Three lock decisions were suppressed by ambiguous starts. A final score was included without guidance. Three actual locks lacked matching calls. | [0.4.1 draft](0.4.1-plan.md) covers recovery and regression checks. Replays for Dec 16–18 verified on a copy under 0.4.1. Three trial lock reports recovered five banked slots at their exact box-score total and left one starter unresolved. Live reconciliation pending. |
| Dec 18 history | Pending | Record sample size and unresolved week numbers. |
| Dec 21 week 9 | Pending | Record reproduced mornings, failures and unexpected gaps. |
| Dec 28 week 10 | Pending | Record eligible weeks, missing inputs, conflicts and decision. |
| Jan 4, 11 and 18 | Pending | Add one row per review with the cumulative count. |

## Phase 4 handoff

**Decision pending.** At the December 21 review, identify any fixes needed
for credible comparisons. Revisit the decision with the first full week.
Offline work on [injury-aware availability](implementation-plan-v2.md#phase-4--injury-aware-availability)
can proceed while evidence accumulates.

1. Record the last reviewed week, usable weeks, replay failures, exclusions,
   unresolved issues and next review date. Update the roadmap status together
   with this log.
2. Decide whether to begin prospective shadow collection. Record the date,
   model version and settings. The normal digest already freezes inputs.
   `--strategy-shadow` additionally stores the baseline and challenger forecasts
   and the experimental plan. Enabling that flag is a separate decision.
3. Compare absence Brier scores by designation and forecast horizon. Check
   healthy, GTD and Out samples, changed decisions, avoidable zeroes and
   lineup effects. The 23.5% historical improvement is a benchmark. An empty
   rotation report while strategy capture is off supplies no lineup evidence.
4. Apply the [promotion criteria](implementation-plan-v2.md#promotion-policy).
   January 18 is the earliest four-week review if every week qualifies.
   Count prospective evidence for the model actually being reviewed. A later
   shadow start can move its review date. Policy comparisons need at least
   20 genuine differences or opportunities. Keep production unchanged until
   legality, reproducibility and downstream results have been reviewed.
