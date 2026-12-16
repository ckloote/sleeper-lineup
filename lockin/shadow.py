"""`lockin shadow`: what the digest said, against what was then done.

The 2026-09-23 review's fourth step: run live in shadow before trusting the
notifications unattended — capture the recommendations and the actions actually
taken, and judge the engine prospectively. The recommendations are already
captured (`digest_runs`, `recommendations`, `digest_banked`). The actions are
recoverable too, once a week is final: the counted scores say which game each
starter banked, which is Phase 2's lock inference (`lockin.core.locks`).

Four questions, for each week the league has finished scoring:

1. **Calls against actions.** Was each LOCK/PASS call followed, overridden, or
   moot because he had already banked an earlier game? Some cannot be told:
   two games with the same score, or a counted value nothing explains.
2. **The state reading.** Each run's BANKED list came from that morning's poll
   (`lockin.state`). Once the week is final, the truth is known: did the run
   bank exactly the locks that were knowable by then? This is day-one.md step
   7's daily comparison, done by the code.
3. **Calibration.** Each morning's P(win) against the result. Reported, not
   gated: a week gives about seven mornings, and a Brier score on seven
   forecasts says very little.
4. **Stability.** A call that changed between two runs. After a new night of
   games that is expected. On the same inputs it is a bug, because a digest is
   seeded and deterministic.

Only runs made on the morning they describe count. A replay of a past date,
run afterwards, advised nobody. And only your roster's: the cron advises that
one, and a digest run by hand for another — a look at an opponent — is not a
morning anything owed.

Writes nothing.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from lockin import calendar, clock
from lockin import ledger as ledger_mod
from lockin.core.locks import Game, LockStatus, infer_lock
from lockin.core.scoring import score_recorded
from lockin.locks import game_sequence
from lockin.managers import last_scored_week
from lockin.projections import date_of, day_index
from lockin.verify import scoring_settings

FOLLOWED, OVERRIDDEN, MOOT, UNKNOWN = "followed", "overridden", "moot", "unknown"
UNANSWERED = "unanswered"
"""A LOCK call with nothing recorded in the ledger. Whether it was taken is
unknown, and the banked state that followed it may be wrong, so it blocks the
week. A PASS call needs no answer: doing nothing is passing."""

GATE_WEEKS = 2
"""Consecutive clean weeks before the daily cross-check can stop (day-one.md step 7)."""

NO_EARLY_LOCK = {LockStatus.RODE_TO_END, LockStatus.SINGLE_GAME, LockStatus.NO_GAMES}
"""Final readings that mean nothing was banked before his last game."""

UNREADABLE = {
    LockStatus.UNRESOLVED: "final score matches none of his games",
    LockStatus.NO_LOCKABLE_GAME: "final zero despite a played game",
    LockStatus.AMBIGUOUS: "final score ties his last game with an earlier one",
}
"""Final readings that cannot say what he banked, and why. AMBIGUOUS lands here
only when riding explains the score too; a tie between earlier games is still
a lock, and is read as one."""


@dataclass(frozen=True, slots=True)
class Truth:
    """What a starter banked, as the final counted score shows it."""

    days: frozenset[int] | None
    """Days of the games he may have banked early: one when it is clear, several
    when their scores tie, none when he rode. None when it cannot be told."""
    counted: float
    game_days: tuple[int, ...]
    reason: str | None = None
    """Why ``days`` cannot be told, when it cannot."""


@dataclass(frozen=True, slots=True)
class CallOutcome:
    week: int
    roster_id: int
    sleeper_id: str
    action: str
    for_day: int
    as_of: str
    verdict: str
    detail: str


@dataclass(frozen=True, slots=True)
class StateMiss:
    week: int
    roster_id: int
    sleeper_id: str
    as_of: str
    run_banked: float | None
    expected: float | None
    detail: str
    evidence: str = "final poll"
    """What the morning is judged against: the final poll, or the ledger's final
    answers with the box scores."""


LEDGER_EVIDENCE = "ledger"


@dataclass(frozen=True, slots=True)
class Unverified:
    """A starter's reading on a morning the final score cannot settle.

    Not a miss — the reading may be right — and not a check either: a wrong
    banked score here goes unseen (review 2026-09-26, finding 2).
    """

    week: int
    roster_id: int
    sleeper_id: str
    as_of: str
    run_banked: float | None
    detail: str


@dataclass(frozen=True, slots=True)
class Forecast:
    week: int
    roster_id: int
    as_of: str
    p_win: float
    outcome: float
    """1 won, 0 lost, 0.5 tied."""


@dataclass(frozen=True, slots=True)
class Flip:
    week: int
    roster_id: int
    sleeper_id: str
    for_day: int
    before: str
    after: str
    same_inputs: bool
    detail: str


@dataclass(slots=True)
class WeekSummary:
    week: int
    runs: int = 0
    mornings_missing: list[str] = field(default_factory=list)
    failed_inference: list[str] = field(default_factory=list)
    supplied_only: list[str] = field(default_factory=list)
    uncheckable: list[str] = field(default_factory=list)
    exemptions: list[str] = field(default_factory=list)
    partial: bool = False
    final_incomplete: bool = False
    """The week's final poll does not vouch for every starting slot, so a starter
    it dropped is in neither the checks nor the unverified readings."""
    calls: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    state_checked: int = 0
    state_misses: int = 0
    state_unverified: int = 0
    flips: int = 0
    same_input_flips: int = 0
    ledger: bool = False
    """Banked state came from the lock ledger this week, so the calls are judged
    by its answers and the poll is not read for the truth."""

    @property
    def clean(self) -> bool:
        return (
            self.runs > 0
            and (self.state_checked > 0 or bool(self.exemptions) or self.ledger)
            and self.calls[UNANSWERED] == 0
            and not self.partial
            and not self.final_incomplete
            and not self.failed_inference
            and not self.supplied_only
            and not self.uncheckable
            and self.state_misses == 0
            and self.state_unverified == 0
            and self.same_input_flips == 0
            and not self.mornings_missing
        )


@dataclass(slots=True)
class ShadowReport:
    finalized: int = 0
    """The last week the league has finished scoring: weeks 1 to this are final."""
    weeks: list[WeekSummary] = field(default_factory=list)
    """From the first week with a live run to `finalized`, unbroken — a week with
    no run is in it. Empty when no finalized week has one."""
    calls: list[CallOutcome] = field(default_factory=list)
    misses: list[StateMiss] = field(default_factory=list)
    unverified: list[Unverified] = field(default_factory=list)
    forecasts: list[Forecast] = field(default_factory=list)
    flips: list[Flip] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)

    def brier(self) -> float | None:
        if not self.forecasts:
            return None
        return sum((f.p_win - f.outcome) ** 2 for f in self.forecasts) / len(self.forecasts)

    def gate(self) -> tuple[bool, str]:
        """Passed once the latest ``GATE_WEEKS`` weeks of tracking are all clean.

        `weeks` is unbroken, so they are consecutive by construction, and a week
        with no run is among them rather than skipped.
        """
        recent = self.weeks[-GATE_WEEKS:]
        if len(recent) < GATE_WEEKS:
            return False, f"{len(self.weeks)} finalized week(s) of tracking; need {GATE_WEEKS}"
        dirty = [w.week for w in recent if not w.clean]
        if dirty:
            return False, f"week(s) {', '.join(map(str, dirty))} not clean"
        return True, f"weeks {recent[0].week}-{recent[-1].week} clean"


# ------------------------------------------------------------------ the truth


def truths(
    conn: sqlite3.Connection, season: str, weeks: list[int], rosters: set[int]
) -> dict[tuple[int, int, str], Truth]:
    """(week, roster, player) -> what he banked, for every starter of ``rosters``.

    The starters are the final poll's, which is the week's whole lineup only when
    that poll is whole. `build` asks (`_whole_finals`).
    """
    scoring = scoring_settings(conn)
    seq = game_sequence(conn, season)
    out: dict[tuple[int, int, str], Truth] = {}
    marks = ",".join("?" * len(weeks))
    for row in conn.execute(
        f"SELECT week, roster_id, sleeper_id, counted_points FROM weekly_matchups_latest"
        f" WHERE is_starter = 1 AND week IN ({marks})",
        weeks,
    ):
        if row["roster_id"] not in rosters:
            continue
        raw = seq.get((row["sleeper_id"], row["week"]), [])
        games = [
            Game(
                index=i,
                played=bool(g["played"]),
                score=score_recorded(json.loads(g["raw_stats"]), scoring) if g["played"] else 0.0,
            )
            for i, g in enumerate(raw)
        ]
        counted = row["counted_points"] if row["counted_points"] is not None else 0.0
        inference = infer_lock(counted, games)
        game_days = tuple(day_index(g["game_date"]) for g in raw)
        reason = None
        if row["counted_points"] is None:
            # Missing final evidence is not a counted zero.
            days, reason = None, "no final counted score"
        elif inference.status is LockStatus.LOCKED_EARLY:
            days = frozenset({game_days[inference.matched_index]})
        elif inference.status is LockStatus.AMBIGUOUS and inference.locked_early:
            days = frozenset(game_days[i] for i in inference.candidates)
        elif inference.status in NO_EARLY_LOCK:
            days = frozenset()
        else:
            days = None
            reason = UNREADABLE.get(inference.status, "final score cannot be read")
        key = (row["week"], row["roster_id"], row["sleeper_id"])
        out[key] = Truth(days, counted, game_days, reason)
    return out


def verdict(action: str, day: int, truth: Truth | None) -> tuple[str, str]:
    """Whether a LOCK/PASS call on the game of ``day`` was followed."""
    if truth is None or truth.days is None:
        return UNKNOWN, "what he banked cannot be read from the final score"
    days = truth.days
    if days and max(days) < day:
        return MOOT, f"he had already banked {date_of(max(days))}"
    if len(days) > 1 and min(days) <= day:
        return UNKNOWN, "tied with another game he may have banked instead"
    locked_it = day in days
    if action == "LOCK":
        if locked_it:
            return FOLLOWED, "locked"
        if days:
            return OVERRIDDEN, f"banked {date_of(min(days))} instead"
        return OVERRIDDEN, "rode instead"
    if locked_it:
        return OVERRIDDEN, "locked it anyway"
    return FOLLOWED, "passed"


def ledger_verdict(
    action: str,
    day: int,
    pid: str,
    answers: dict[tuple[str, int], ledger_mod.Answer],
    *,
    read_at: str | None = None,
) -> tuple[str, str]:
    """Whether a call was taken, by the manager's own answers.

    ``read_at`` is when the run that made the call read the ledger. A PASS
    recorded before it answered an earlier call: Tuesday's PASS does not answer
    Wednesday's LOCK, which is unanswered until something is recorded after it.
    """
    found = answers.get((pid, day))
    if (
        found is not None
        and action == "LOCK"
        and found.decision == "PASS"
        and read_at is not None
        and clock.utc(found.recorded_at) < clock.utc(read_at)
    ):
        found = None
    locks = sorted(d for (p, d), a in answers.items() if p == pid and a.decision == "LOCK")
    if found is not None:
        took = found.decision == "LOCK"
        if action == "LOCK":
            return (FOLLOWED, "locked") if took else (OVERRIDDEN, "passed instead")
        return (OVERRIDDEN, "locked it anyway") if took else (FOLLOWED, "passed")
    if earlier := [d for d in locks if d < day]:
        return MOOT, f"he had already banked {date_of(earlier[-1])}"
    if later := [d for d in locks if d > day]:
        if action == "LOCK":
            return OVERRIDDEN, f"banked {date_of(later[0])} instead"
        return FOLLOWED, "passed"
    if action == "PASS":
        return FOLLOWED, "passed (nothing recorded, which is passing)"
    return UNANSWERED, "nothing recorded: tap Locked or Passed on the page"


def lock_can_show(truth: Truth, known_through: int) -> bool:
    """Could a poll read the morning after ``known_through`` show him locked?

    Only once he has played again: two of his games on or before it.
    """
    return sum(d <= known_through for d in truth.game_days) >= 2


def expected_banked(truth: Truth, known_through: int) -> float | None | bool:
    """What a poll read on the morning after ``known_through`` should show as banked.

    A lock shows once he has played again: before that, the counted value is
    last night's score whether or not he locked it. Returns the banked score,
    None for nothing banked, or False when the truth cannot settle it.

    So until his second game has tipped, nothing can show, and nothing banked
    is the right reading whatever the final score says — or fails to.
    """
    if not lock_can_show(truth, known_through):
        return None
    if truth.days is None:
        return False
    if not truth.days:
        return None
    later = [d for d in truth.game_days if d <= known_through]
    if any(d > max(truth.days) for d in later):
        return truth.counted
    if not any(d > min(truth.days) for d in later):
        return None
    return False  # tied games either side of the morning: could be either


# ------------------------------------------------------------------ the report


def _live_runs(conn: sqlite3.Connection, weeks: list[int], roster_id: int) -> list[sqlite3.Row]:
    """The roster's runs made on the morning they describe, in finalized weeks, oldest first."""
    marks = ",".join("?" * len(weeks))
    zone = clock.zone()
    rows = conn.execute(
        f"SELECT * FROM digest_runs WHERE run_id IS NOT NULL AND week IN ({marks})"
        " AND roster_id = ? ORDER BY generated_at",
        [*weeks, roster_id],
    ).fetchall()
    return [
        r
        for r in rows
        if not ("retrospective" in r.keys() and r["retrospective"])
        and datetime.fromisoformat(r["generated_at"]).astimezone(zone).date().isoformat()
        == r["as_of"]
    ]


def _final_points(conn: sqlite3.Connection, week: int, roster_id: int) -> float | None:
    row = conn.execute(
        "SELECT points FROM weekly_matchup_teams WHERE week = ? AND roster_id = ?"
        " ORDER BY observed_at DESC LIMIT 1",
        (week, roster_id),
    ).fetchone()
    return row["points"] if row else None


def _whole_finals(conn: sqlite3.Connection, weeks: list[int], roster_id: int) -> set[int]:
    """The weeks whose final poll of the roster accounts for every starting slot.

    `truths` reads its starters from the same poll: both views take the latest
    `observed_at` in weekly_matchup_teams. A starter that poll dropped was in
    nothing to check, so a final poll that kept one starter passed a week on one
    check a morning (review 2026-09-26 follow-up, finding 1). NULL — a poll
    written before the column existed — does not vouch for itself.
    """
    marks = ",".join("?" * len(weeks))
    return {
        row["week"]
        for row in conn.execute(
            f"SELECT week FROM weekly_matchup_teams_latest"
            f" WHERE roster_id = ? AND poll_complete = 1 AND week IN ({marks})",
            [roster_id, *weeks],
        )
    }


def build(conn: sqlite3.Connection, season: str, roster_id: int) -> ShadowReport:
    last = last_scored_week(conn) if _has_league(conn) else 0
    report = ShadowReport(finalized=last)
    weeks = list(range(1, last + 1))
    if not weeks:
        return report
    runs = _live_runs(conn, weeks, roster_id)
    by_week: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for r in runs:
        by_week[r["week"]].append(r)
    truth = truths(conn, season, weeks, {roster_id})
    whole = _whole_finals(conn, weeks, roster_id)
    opening = calendar.opening_night(conn, season)
    first_live = runs[0]["as_of"] if runs else None
    first_week = min(by_week) if by_week else last + 1

    for week in range(first_week, last + 1):
        summary = WeekSummary(week=week, runs=len(by_week[week]))
        summary.ledger = any(r["state_source"] == "ledger" for r in by_week[week])
        # A ledger run's truth is the manager's answers, not the final poll, which
        # Sleeper keeps rewriting. A poll-read run still needs a whole final poll,
        # even in a week that switched to the ledger after it.
        summary.final_incomplete = week not in whole and any(
            r["state_source"] == "inferred" for r in by_week[week]
        )
        report.weeks.append(summary)
        answers = ledger_mod.answers(conn, week, roster_id) if summary.ledger else None
        _mornings(summary, by_week[week], week, opening, roster_id, first_live, truth)
        _calls(conn, report, summary, by_week[week], truth, answers)
        _state(conn, report, summary, by_week[week], truth)
        if answers is not None:
            _ledger_state(conn, season, report, summary, by_week[week], answers)
        _forecasts(conn, report, by_week[week])

    pids = {c.sleeper_id for c in report.calls} | {m.sleeper_id for m in report.misses}
    pids |= {f.sleeper_id for f in report.flips} | {u.sleeper_id for u in report.unverified}
    if pids:
        marks = ",".join("?" * len(pids))
        report.names = {
            r[0]: r[1]
            for r in conn.execute(
                f"SELECT sleeper_id, full_name FROM players WHERE sleeper_id IN ({marks})",
                sorted(pids),
            )
            if r[1]
        }
    return report


def _has_league(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT EXISTS (SELECT 1 FROM league_settings)").fetchone()[0] == 1


def _mornings(
    summary: WeekSummary,
    runs: list[sqlite3.Row],
    week: int,
    opening: date | None,
    roster_id: int,
    first_live: str | None,
    truth: dict[tuple[int, int, str], Truth],
) -> None:
    """Require automatic, checkable inference each calendar morning.

    A morning with no starter the final scores can check is uncheckable here.
    One with some is not thereby vouched for: each starter the final scores
    cannot settle is `_state`'s to report, and blocks the week there.

    Monday is owed a run, not an inference. Nothing is banked before a week's
    first game, so there is no state to read, and its digest may abstain for want
    of the week itself: Sleeper need not have rolled over by the 06:30 ingest,
    which then fetches only the week just gone.

    So is any morning on which no starter can yet show a lock: none has played
    twice, so the reading has nothing to get right. Usually that is Tuesday. In
    2026-27 it mattered: the cold start held advice back through the Tuesday of
    week 2, the first week that counted, and that abstention would otherwise
    have kept the week from being clean.
    """
    if opening is None or first_live is None:
        summary.partial = True
        return
    monday, sunday = calendar.week_bounds(week, opening)
    start = date.fromisoformat(first_live)
    if start > sunday:
        return
    if start > monday:
        summary.partial = True
    starters = [t for (w, rid, _), t in truth.items() if w == week and rid == roster_id]
    day = monday
    while day <= sunday:
        label = f"roster {roster_id} {day.isoformat()}"
        known_through = day.toordinal() - 1
        morning = [r for r in runs if r["as_of"] == day.isoformat()]
        inferred = [r for r in morning if r["state_source"] == "inferred" and not r["abstained"]]
        recorded = [r for r in morning if r["state_source"] == "ledger" and not r["abstained"]]
        checkable = any(expected_banked(t, known_through) is not False for t in starters)
        nothing_to_show = bool(starters) and not any(
            lock_can_show(t, known_through) for t in starters
        )
        if recorded or (inferred and checkable):
            pass
        elif any(
            "verified_no_matchup" in r.keys() and r["verified_no_matchup"] and not r["abstained"]
            for r in morning
        ):
            summary.exemptions.append(label)
        elif not morning:
            summary.mornings_missing.append(label)
        elif day == monday or nothing_to_show:
            pass
        elif inferred:
            summary.uncheckable.append(label)
        elif any(r["state_source"] == "supplied" and not r["abstained"] for r in morning):
            summary.supplied_only.append(label)
        else:
            summary.failed_inference.append(label)
        day += timedelta(days=1)


def _calls(
    conn: sqlite3.Connection,
    report: ShadowReport,
    summary: WeekSummary,
    runs: list[sqlite3.Row],
    truth: dict[tuple[int, int, str], Truth],
    answers: dict[tuple[str, int], ledger_mod.Answer] | None = None,
) -> None:
    """Each call's last word before his window closed, and whether it was taken.

    With ``answers`` (a ledger week), taken means what the manager recorded.
    """
    run_of = {r["run_id"]: r for r in runs}
    marks = ",".join("?" * len(run_of))
    rows = conn.execute(
        f"SELECT run_id, sleeper_id, action, for_day FROM recommendations"
        f" WHERE run_id IN ({marks}) AND action IN ('LOCK', 'PASS') ORDER BY generated_at",
        list(run_of),
    ).fetchall()
    # What each run banked: on a ledger morning a lock recorded between two runs
    # changes it with the date, ingest and poll unchanged, and may rightly move
    # another player's call.
    banked_by: dict[str, dict[str, float]] = defaultdict(dict)
    for run_id, pid, score in conn.execute(
        f"SELECT run_id, sleeper_id, score FROM digest_banked WHERE run_id IN ({marks})",
        list(run_of),
    ):
        banked_by[run_id][pid] = round(score, 2)
    history: dict[tuple[int, str, int], list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        history[(run_of[row["run_id"]]["roster_id"], row["sleeper_id"], row["for_day"])].append(row)
    for (roster_id, pid, day), seen in history.items():
        final = seen[-1]
        run = run_of[final["run_id"]]
        if answers is not None:
            keys = run.keys()
            read_at = (run["ledger_read_at"] if "ledger_read_at" in keys else None) or run[
                "generated_at"
            ]
            outcome, detail = ledger_verdict(final["action"], day, pid, answers, read_at=read_at)
        else:
            outcome, detail = verdict(
                final["action"], day, truth.get((summary.week, roster_id, pid))
            )
        summary.calls[outcome] += 1
        report.calls.append(
            CallOutcome(
                summary.week, roster_id, pid, final["action"], day, run["as_of"], outcome, detail
            )
        )
        for a, b in zip(seen, seen[1:], strict=False):
            if a["action"] == b["action"]:
                continue
            ra, rb = run_of[a["run_id"]], run_of[b["run_id"]]
            same_data = (ra["as_of"], ra["ingest_run_id"], ra["poll_observed_at"]) == (
                rb["as_of"],
                rb["ingest_run_id"],
                rb["poll_observed_at"],
            )
            same = same_data and banked_by[ra["run_id"]] == banked_by[rb["run_id"]]
            summary.flips += 1
            summary.same_input_flips += int(same)
            report.flips.append(
                Flip(
                    summary.week,
                    roster_id,
                    pid,
                    day,
                    f"{a['action']} ({ra['as_of']})",
                    f"{b['action']} ({rb['as_of']})",
                    same,
                    "same ingest and poll: a bug"
                    if same
                    else "a lock recorded in between"
                    if same_data
                    else "new data in between"
                    if ra["as_of"] == rb["as_of"]
                    else "a night of games in between",
                )
            )


def _ledger_state(
    conn: sqlite3.Connection,
    season: str,
    report: ShadowReport,
    summary: WeekSummary,
    runs: list[sqlite3.Row],
    answers: dict[tuple[str, int], ledger_mod.Answer],
) -> None:
    """Each ledger morning's BANKED list against the week's final answers.

    A run should have banked every lock the week ended with on a game played by
    then, at that game's score. The final answers can say a call was followed
    while a morning in between ran on the wrong state (review of PR #4).

    **When a lock was made is bounded, not known.** It was made before his next
    tip, the deadline the digest itself printed for the call, and no later than
    it was recorded. A run is faulted for missing it only once both bounds had
    passed: before that, the decision may still have been open, and the run was
    right to price him unlocked. With no recorded deadline, the recording time
    is the only bound.

    A banked score that is not the final lock's game score is a miss whenever it
    was recorded: a corrected record means the morning ran on the wrong one. So
    is a banked player whose final answer is no longer a lock.
    """
    pids = {pid for pid, _ in answers}
    scores = _game_scores(conn, season, summary.week, pids)
    deadlines = _deadlines(conn, [r["run_id"] for r in runs])
    for run in runs:
        if run["abstained"] or run["state_source"] != "ledger":
            continue
        known_through = day_index(run["as_of"]) - 1
        # The moment it read the ledger, not when it was saved: a tap made while
        # it computed was not in its advice.
        read_at = run["ledger_read_at"] if "ledger_read_at" in run.keys() else None
        ran_at = clock.utc(read_at or run["generated_at"])
        saved_at = clock.utc(run["generated_at"])
        banked = {
            r["sleeper_id"]: r["score"]
            for r in conn.execute(
                "SELECT sleeper_id, score FROM digest_banked WHERE run_id = ?", (run["run_id"],)
            )
        }
        locked: dict[str, ledger_mod.Answer] = {}
        for (pid, day), ans in answers.items():
            if ans.decision == "LOCK" and day <= known_through:
                if pid not in locked or day > locked[pid].game_day:
                    locked[pid] = ans
        for pid in sorted(set(locked) | set(banked)):
            ans = locked.get(pid)
            expected = None if ans is None else scores.get((pid, ans.game_day))
            if ans is not None and pid in banked and expected is None:
                # Nothing to check the banked score against: not verified, and
                # blocking the week, rather than taken on trust.
                summary.state_unverified += 1
                report.unverified.append(
                    Unverified(
                        summary.week,
                        run["roster_id"],
                        pid,
                        run["as_of"],
                        banked[pid],
                        f"no box score for the locked game ({date_of(ans.game_day)})",
                    )
                )
                continue
            summary.state_checked += 1
            if ans is not None and pid in banked:
                if abs(banked[pid] - expected) < 0.005:
                    continue
                detail = (
                    f"banked {banked[pid]:.1f}, but the lock was {expected:.1f}"
                    f" ({date_of(ans.game_day)})"
                )
            elif ans is not None:
                recorded = clock.utc(ans.recorded_at)
                # The deadline this digest saw: its own printed one included, though
                # it was saved after it read the ledger.
                tip = deadline_in_effect(deadlines.get((pid, ans.game_day), []), saved_at)
                made_by = min(recorded, tip) if tip is not None else recorded
                if made_by > ran_at:
                    continue  # the decision may still have been open
                if recorded <= ran_at:
                    detail = (
                        f"locked {date_of(ans.game_day)},"
                        " recorded before this digest but not banked"
                    )
                else:
                    detail = (
                        f"locked {date_of(ans.game_day)} before his next tip,"
                        " recorded after this digest"
                    )
            else:
                detail = f"banked {banked[pid]:.1f}, but the final answer is not a lock"
            summary.state_misses += 1
            report.misses.append(
                StateMiss(
                    summary.week,
                    run["roster_id"],
                    pid,
                    run["as_of"],
                    banked.get(pid),
                    expected,
                    detail,
                    evidence=LEDGER_EVIDENCE,
                )
            )


def _game_scores(
    conn: sqlite3.Connection, season: str, week: int, pids: set[str]
) -> dict[tuple[str, int], float]:
    """(player, day) -> that game's score, as `truths` scores it; a DNP is 0."""
    if not pids:
        return {}
    scoring = scoring_settings(conn)
    seq = game_sequence(conn, season)
    out: dict[tuple[str, int], float] = {}
    for pid in pids:
        for g in seq.get((pid, week), []):
            out[(pid, day_index(g["game_date"]))] = (
                score_recorded(json.loads(g["raw_stats"]), scoring) if g["played"] else 0.0
            )
    return out


def _deadlines(
    conn: sqlite3.Connection, run_ids: list[str]
) -> dict[tuple[str, int], list[tuple[datetime, datetime]]]:
    """(player, game day) -> each deadline a call printed, with when, oldest first.

    Kept per run rather than reduced to one: a postponed tip moves the deadline,
    and each morning is judged by the one in effect then.
    """
    if not run_ids:
        return {}
    marks = ",".join("?" * len(run_ids))
    out: dict[tuple[str, int], list[tuple[datetime, datetime]]] = defaultdict(list)
    for pid, day, published, expires in conn.execute(
        f"SELECT c.sleeper_id, c.for_day, r.generated_at, c.expires_utc"
        f"  FROM recommendations c JOIN digest_runs r ON r.run_id = c.run_id"
        f" WHERE c.run_id IN ({marks}) AND c.action IN ('LOCK', 'PASS')"
        f"   AND c.expires_utc IS NOT NULL ORDER BY r.generated_at",
        run_ids,
    ):
        if clock.aware_utc(expires) is not None:
            out[(pid, day)].append((clock.utc(published), clock.utc(expires)))
    return out


def deadline_in_effect(published: list[tuple[datetime, datetime]], at: datetime) -> datetime | None:
    """The deadline a morning knew: the latest published by then, else the first after.

    A tip moved from Thursday to Friday evening is Friday's deadline for Friday's
    digest, which published it, and Thursday's for Thursday's.
    """
    known = [tip for when, tip in published if when <= at]
    if known:
        return known[-1]
    return published[0][1] if published else None


def _state(
    conn: sqlite3.Connection,
    report: ShadowReport,
    summary: WeekSummary,
    runs: list[sqlite3.Row],
    truth: dict[tuple[int, int, str], Truth],
) -> None:
    """Each poll-read BANKED list against the locks knowable that morning.

    Every starter is checked or reported unverified. Skipping the ones the final
    scores cannot settle let one checkable starter a morning pass a week, and a
    wrong banked score went unseen along with its evidence (review 2026-09-26,
    finding 2). Unverified is reported once per morning, however many runs.

    Every starter of the final poll, that is: one it dropped is here only if a
    run banked him. That is the week's `final_incomplete`, not this reading's.
    """
    unsettled: set[tuple[str, str]] = set()
    for run in runs:
        if run["state_source"] != "inferred":
            # Supplied by hand, read from the ledger, or no poll: nothing of the
            # poll reading's to check.
            continue
        known_through = day_index(run["as_of"]) - 1
        banked = {
            r["sleeper_id"]: r["score"]
            for r in conn.execute(
                "SELECT sleeper_id, score FROM digest_banked WHERE run_id = ?", (run["run_id"],)
            )
        }
        starters = {pid for (w, rid, pid) in truth if w == summary.week and rid == run["roster_id"]}
        for pid in sorted(starters | set(banked)):
            t = truth.get((summary.week, run["roster_id"], pid))
            expected = expected_banked(t, known_through) if t else None
            if expected is False:
                if (run["as_of"], pid) not in unsettled:
                    unsettled.add((run["as_of"], pid))
                    summary.state_unverified += 1
                    report.unverified.append(
                        Unverified(
                            summary.week,
                            run["roster_id"],
                            pid,
                            run["as_of"],
                            banked.get(pid),
                            t.reason or "tied games either side of this morning",
                        )
                    )
                continue
            summary.state_checked += 1
            have = banked.get(pid)
            if have is None and expected is None:
                continue
            if have is not None and expected is not None and abs(have - expected) < 0.005:
                continue
            if t is None:
                detail = "banked, but not a starter when the week ended"
            elif have is None:
                detail = f"missed: he had banked {expected:.1f}"
            elif expected is None:
                detail = f"banked {have:.1f}, but nothing was banked yet"
            else:
                detail = f"banked {have:.1f}, but the lock was {expected:.1f}"
            summary.state_misses += 1
            report.misses.append(
                StateMiss(summary.week, run["roster_id"], pid, run["as_of"], have, expected, detail)
            )


def _forecasts(conn: sqlite3.Connection, report: ShadowReport, runs: list[sqlite3.Row]) -> None:
    """The last advising run of each morning, against the week's result."""
    last: dict[tuple[int, str], sqlite3.Row] = {}
    for run in runs:
        if run["p_win"] is not None and run["opponent_roster_id"] is not None:
            last[(run["roster_id"], run["as_of"])] = run
    for run in last.values():
        from lockin.results import confirmed

        row = confirmed(conn, run["week"], run["roster_id"], run["opponent_roster_id"])
        if row:
            mine, theirs = row[:2]
        else:
            mine = _final_points(conn, run["week"], run["roster_id"])
            theirs = _final_points(conn, run["week"], run["opponent_roster_id"])
        if mine is None or theirs is None:
            continue
        outcome = 1.0 if mine > theirs else 0.0 if mine < theirs else 0.5
        report.forecasts.append(
            Forecast(run["week"], run["roster_id"], run["as_of"], run["p_win"], outcome)
        )


# ------------------------------------------------------------------ rendering


BINS = ((0.0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.01))


def render(report: ShadowReport) -> str:
    if not any(w.runs for w in report.weeks):
        scored = f"weeks 1-{report.finalized}" if report.finalized else "no week"
        return (
            f"SHADOW  {scored} finalized, and no live digest runs in them.\n"
            "Nothing to compare yet: runs count once the league has scored their week."
        )
    name = report.names.get
    out = ["SHADOW  what the digest said, against what was done", ""]
    for w in report.weeks:
        kinds = (FOLLOWED, OVERRIDDEN, MOOT, UNKNOWN) + ((UNANSWERED,) if w.ledger else ())
        calls = ", ".join(f"{w.calls[k]} {k}" for k in kinds)
        out.append(
            f"week {w.week:>2}  {'clean' if w.clean else 'NOT CLEAN'}  {w.runs} run(s);"
            f" calls: {calls}; state: {w.state_misses} miss(es) in {w.state_checked} checks,"
            f" {w.state_unverified} unverified;"
            f" flips: {w.flips} ({w.same_input_flips} on the same inputs)"
        )
        if w.ledger:
            out.append("          banked state from the lock ledger; calls judged by its answers")
        if w.partial:
            out.append("          partial first week: a full week is required")
        if w.final_incomplete:
            out.append(
                "          incomplete final poll: a starting slot is unaccounted for,"
                " so its starter is unverified"
            )
        for label, entries in (
            ("failed inference", w.failed_inference),
            ("supplied-only", w.supplied_only),
            ("uncheckable evidence", w.uncheckable),
            ("verified exemption", w.exemptions),
        ):
            for entry in entries:
                out.append(f"          {label}: {entry}")
        for missing in w.mornings_missing:
            out.append(f"          no run: {missing}")

    poll_misses = [m for m in report.misses if m.evidence != LEDGER_EVIDENCE]
    ledger_misses = [m for m in report.misses if m.evidence == LEDGER_EVIDENCE]
    if poll_misses:
        out += [
            "",
            "STATE READING — each is a morning the BANKED list disagreed with the final poll",
            "  (Sleeper keeps rewriting finished weeks, so the poll may be the one that is wrong;",
            "  the lock ledger replaces both readings)",
        ]
        out += [
            f"  wk {m.week} {m.as_of}  {name(m.sleeper_id) or m.sleeper_id}: {m.detail}"
            for m in poll_misses
        ]
    if ledger_misses:
        out += [
            "",
            "LEDGER STATE — each is a morning the BANKED list disagreed with the week's final",
            "  answers in the lock ledger and their box scores (check what was recorded, and when)",
        ]
        out += [
            f"  wk {m.week} {m.as_of}  {name(m.sleeper_id) or m.sleeper_id}: {m.detail}"
            for m in ledger_misses
        ]
    if report.unverified:
        out += ["", "UNVERIFIED — the final scores cannot settle these mornings' readings"]
        out += [
            f"  wk {u.week} {u.as_of}  {name(u.sleeper_id) or u.sleeper_id}: {u.detail}"
            + ("" if u.run_banked is None else f" (read as banked {u.run_banked:.1f})")
            for u in report.unverified
        ]
    unanswered = [c for c in report.calls if c.verdict == UNANSWERED]
    if unanswered:
        out += ["", "UNANSWERED — LOCK calls with nothing recorded in the ledger"]
        out += [
            f"  wk {c.week} LOCK {name(c.sleeper_id) or c.sleeper_id} on {date_of(c.for_day)}"
            for c in unanswered
        ]
    overridden = [c for c in report.calls if c.verdict in (OVERRIDDEN, MOOT)]
    if overridden:
        out += ["", "CALLS NOT TAKEN — your decision, or a stale call"]
        out += [
            f"  wk {c.week} {c.action:<4} {name(c.sleeper_id) or c.sleeper_id}"
            f" on {date_of(c.for_day)}: {c.verdict}, {c.detail}"
            for c in overridden
        ]
    if report.flips:
        out += ["", "FLIPS — a call that changed between runs"]
        out += [
            f"  wk {f.week} {name(f.sleeper_id) or f.sleeper_id} on {date_of(f.for_day)}:"
            f" {f.before} -> {f.after}, {f.detail}"
            for f in report.flips
        ]

    out += ["", f"CALIBRATION  {len(report.forecasts)} morning(s) — reported, not gated"]
    if report.forecasts:
        out.append(f"  Brier {report.brier():.3f}  (0.25 is a coin flip)")
        for lo, hi in BINS:
            inside = [f for f in report.forecasts if lo <= f.p_win < hi]
            if inside:
                won = sum(f.outcome for f in inside) / len(inside)
                mean = sum(f.p_win for f in inside) / len(inside)
                out.append(
                    f"  P(win) {lo:.0%}-{min(hi, 1):.0%}: {len(inside):>3} morning(s),"
                    f" said {mean:.0%}, won {won:.0%}"
                )

    passed, why = report.gate()
    out += ["", f"GATE  {'passed' if passed else 'not yet'} — {why}"]
    if passed:
        out.append("  The daily --locked cross-check can stop (day-one.md step 7).")
    return "\n".join(out)
