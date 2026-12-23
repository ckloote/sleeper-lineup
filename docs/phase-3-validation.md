# Phase 3 validation and Phase 4 handoff

**Next check · each morning at 9:15 AM through Sunday, December 27, 2026.**
Run the [week 10 daily checks](#week-10-daily-checks). Before Sunday
closes, confirm the weeks 2–8 historical results from Sleeper and rerun the
recorded comparison. The week 10 review follows on December 28.

[Overall roadmap](implementation-plan-v2.md) · [Schedule](#schedule) ·
[Progress log](#progress-log) ·
[Phase 4 handoff](#phase-4-handoff)

## Week 9 reconciliation

**Sunday, December 20 · Manager checklist.** The current starter's lock
window ends at 7 PM Eastern if he stays in the lineup. Benching him can
forfeit his previous score. The local ledger stops accepting week 9 entries
when Monday begins. Recording a past lock never reopens a Sleeper deadline.

- [x] Match the three manager-confirmed locks to the exact games and final
  box scores. Verify the recovery on a copy and back up the live database.
- [x] Record the three locks after authorization. Refresh the digest and
  verify five banked slots and one remaining call on the served and static
  pages. All seven saved runs replayed, including the original morning run.
- [x] Before 6 PM, verify availability and slot eligibility in Sleeper.
  Compare locking the previous score, keeping the starter for tonight and
  starting each available replacement. Make any swap in Sleeper before tip.
- [x] PASS means declining the previous score. Record what you
  actually did on the [served page](deployment.md#8-serve-the-pages)
  (`http://<pi>:8080/`). Review **Not answered from earlier this week**
  before the week closes.

**If another lock is missing**, use **Record a lock already made in Sleeper**
for the exact game only. **Started before tip** confirms eligibility only.
If the game is absent, keep the details privately and follow the
[late reporting checks](0.4.1-plan.md#late-reporting). Never substitute
another game. After a correction, run `uv run --frozen lockin digest`
from the project directory without `--notify` and reload the page.
This saves a fresh run and preserves the morning one. Compare **BANKED**
and the remaining calls with Sleeper. A page reload alone cannot recompute
the forecast. If discrepancies remain, flag the forecast as unreliable.
After rollover, document any gap and confirm the final result separately.

## Schedule

All times are Eastern. Continue normal capture while investigating the
reporting issue. Keep week 9 as a rehearsal regardless of recovery.

| Date | Review |
|---|---|
| Dec 20 | Reconcile locks and reproduce the late reporting problem on a copy. |
| Dec 21 at 9:15 AM | Verify the first week 10 run. Review week 9 once scored. |
| Dec 21–27 at 9:15 AM | [Check each morning](#week-10-daily-checks) and follow up before each deadline. Confirm older results where verifiable. |
| Dec 28 | Review week 10 for completeness and revisit Phase 4 shadow collection. |
| Jan 4, 11 and 18, 2027 | [Review each scored week](#weekly-reviews). Jan 18 is the earliest possible four-week review. |

## Starting point

- [x] December 15 · Deployed `v0.4.0` (`0053d4b`) on the Pi. Verified the
  migration, all nine ledger entries, both pages and the running service.
- [x] Confirmed week 9 began on December 14. Monday and Tuesday ran 0.3.1.
  This week can test replay but cannot supply seven frozen mornings.
- [x] December 18 · The Pi moved to 0.4.1 (`0000f30`). On December 20
  both pages responded, the service was active and all nine prior ledger
  entries matched the backup. The weekend jobs ran on 0.4.1.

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

- [x] Check today's date, forecast, pass-all comparison, warnings and deadlines.
  Compare **BANKED** with the locks actually made in Sleeper.
- [x] Copy the **Run** ID from the page footer or the morning entry in
  `logs/digest.log`. Keep Wednesday's ID for Thursday. Replace `RUN_ID` below.

```bash
uv run --frozen lockin replay --run-id RUN_ID
```

- [x] Look for `Verified frozen replay`. Compare the calls, projected totals and
  win probability with the saved digest. A verified abstention reproduces the
  warning but still leaves a gap in the week's usable forecasts.

If a check fails, record the date and reason in the [progress log](#progress-log).
Inspect `logs/ingest.log`, `logs/digest.log` and `logs/advice.log`. Preserve
the original run. A date reconstruction uses revised inputs and cannot repair
a missing morning.

### Thursday, December 17 · 9:15 AM

- [x] After the new ingest and digest, replay Wednesday's saved ID again.
  Its original forecast, locks and warnings must still match, even after new
  polls or ledger answers. Then check Thursday's run against Thursday's page.

```bash
uv run --frozen lockin replay --run-id WEDNESDAY_RUN_ID
uv run --frozen lockin replay --run-id THURSDAY_RUN_ID
```

### Historical comparisons · completed December 20

- [x] Run both historical comparisons on a database copy.

```bash
uv run --frozen lockin evaluate --track fixed --first 2 --last 8 --seed 20260815 --seed 20260816
uv run --frozen lockin evaluate --track recorded --first 2 --last 8
```

| Check | Observed result |
|---|---|
| Fixed lineups | 70 roster-weeks across seven weeks for both seeds. Versions 0.4.0 and 0.4.1 agreed on the same data. |
| Recorded history | Zero complete weeks and 49 missing mornings. Capture began in week 9. |
| Weekly labels | Weeks 2–8 all disputed. No confirmed results yet. |
| Reliability | Zero reproduction failures. With no frozen runs, this alone provides no replay evidence. |
| Promotion | `inconclusive`. Changing a seed adds no historical observations. |

### Monday, December 21 · 9:15 AM and after week 9 is scored

- [x] Check that Monday's week 10 digest ran and has a run ID. Continue the
  daily checks through Sunday, December 27.
- [x] Once the page offers week 9, confirm its totals in Sleeper and save them.
  If scoring is delayed, wait for the next ingest that shows the completed week.

```bash
uv run --frozen lockin shadow
uv run --frozen lockin evaluate --track recorded --first 9 --last 9
```

- [x] Check `UNANSWERED` and `LEDGER STATE` in the shadow report. Check
  `reliability` in the evaluation. Expect **zero eligible weeks** and two
  missing mornings from 0.3.1. Expect five reproduced mornings and zero
  failures. The additional Friday evening and Sunday reconciliation runs
  verified separately and contribute no extra mornings.
- [x] Record any unreconciled locks alongside the confirmed result. A
  successful replay reproduces what the ledger knew at the time. It cannot
  establish whether that matched Sleeper.

## Week 10 daily checks

**December 21–27 · first possible full week on 0.4.1.** Repeat each day.

1. At 9:15 AM check the date, run ID, forecast, warnings and any abstention.
   Replay the scheduled run by ID. Preserve the original if a check fails.
2. Compare **BANKED** with Sleeper. Account for each remaining starter.
   Review **CHECK IN SLEEPER** and verify start evidence before confirming.
   Check **FINAL GAME** scores before moving anyone. Future targets apply
   only to the game named.
3. For each open slot, check alternatives before the earliest relevant tip.
   Log cases where both models say PASS but assume different starters.
   Check the saved bench comparison even if the log says every call agrees.
4. Before each tip, act in Sleeper. Answer each LOCK with **Locked** or
   **Passed** and record locks taken against PASS. Report any lock without
   a call against its exact game promptly. Verify the entry survives the
   next ingest and counts once. Refresh the digest if advice is outdated.
5. Before Sunday closes, review outstanding calls and missing entries.
   Log any conflicting polls, unavailable games or stale forecasts privately.

**Historical results · during week 10.**

- [ ] Under **Weekly results**, confirm both final totals from Sleeper for
  weeks 2–8 where verifiable. Mark commissioner overrides and save notes
  where applicable. Reopen the page and check for **confirmed**. Leave
  uncertain weeks unresolved. Rerun the recorded comparison above after
  corrections. This cannot supply missing frozen mornings.

## Weekly reviews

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
| Dec 18 live advice | Three ambiguous starts hid decisions. A final score lacked guidance. Three reported locks lacked matching calls. | On a copy, three reports brought the bank to five slots with one starter unresolved. |
| Dec 20 deployment and replay | All five scheduled runs from Dec 16–20 and the extra Dec 18 run verified on a copy. Cron unchanged. | Preserve the original runs. Week 9 cannot qualify. |
| Dec 20 morning | The scheduled run used two recorded locks. Two Dec 17 options disappeared after a conflicting poll. One was a manager-confirmed lock. | Investigate [late reporting](0.4.1-plan.md#late-reporting). |
| Dec 20 live reconciliation | After a verified backup, three manager-confirmed locks were appended. One required an authorized exception. Both pages showed five banked slots. All seven live runs verified. | Check the remaining decision before tip and confirm the final result once scored. |
| Dec 20 lineup comparison | Both approaches said PASS. The saved bench comparison chose a different center with an earlier tip. The experimental rotation search counted zero opportunities. | Track lineup differences separately from lock decisions. See [Phase 7B](implementation-plan-v2.md#phase-7b--reversible-daily-rotation). |
| Dec 20 history | 70 fixed roster-weeks, zero complete recorded weeks. Weeks 2–8 disputed. | Confirm verifiable results during week 10. |
| Dec 21 week 9 | Week 9 reviewed. No issues found. | Continue the week 10 daily checks. |
| Dec 23 week 10 daily | Daily check done. No issues found. | Continue the daily checks through Dec 27. |
| Dec 28 week 10 | Pending | Record eligible weeks, missing inputs, conflicts and decision. |
| Jan 4, 11 and 18 | Pending | Add one row per review with the cumulative count. |

## Phase 4 handoff

**Decision pending.** Document collection and recovery issues on December 21.
Reassess prospective shadow collection on December 28 using week 10 results
and the late reporting checks. Keep it off pending a separate decision.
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
