"""What the engine last advised, as a page — a reader of `recommendations`.

The digest is delivered by push notification, which is the right shape for
something with a deadline and the wrong shape for something you want to check
twice. Miss the notification and the advice is out of view; the numbers exist in
`recommendations` and `digest_runs` and nothing surfaced them.

**Reads, never recomputes.** This is not the same rule as the dashboard's, where
recomputing would merely be slow. Here it would be *wrong*:

- Recomputing gives a different answer. The reconstructed banked state is a
  chain of near-tied calls, and thresholds carry 1-3 points of Monte Carlo noise
  (§20). A page that recomputed would disagree with the notification you acted
  on, with no way to tell which was which.
- The inputs are rewritten upstream. §12 — Sleeper changed 38% of week-12
  starter values on a completed season. "What did it say on the day" stops being
  recoverable the moment the day passes.

**Staleness is the headline, not a footnote.** A recommendations page whose
whole failure mode is showing yesterday's calls as though they were today's must
say how old it is before it says anything else. If the run is not from today,
that is the first thing on the page and it is coloured.

This renders the last run for one roster. It is deliberately not a history
browser: the question is "what am I supposed to do", and offering a date picker
would invite reading a stale answer on purpose.
"""

from __future__ import annotations

import html
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

from lockin import clock
from lockin import ledger as ledger_mod
from lockin.decision_state import DecisionState, table_exists, token
from lockin.projections import date_of, day_index
from lockin.store import runs


@dataclass(frozen=True, slots=True)
class Item:
    sleeper_id: str
    name: str
    action: str
    for_day: int
    threshold: float | None
    ev_lock: float | None
    ev_pass: float | None
    rationale: str
    expires_utc: str | None = None
    """When the call stops meaning anything: his next tip."""
    p_clear: float | None = None
    """A standing rule's chance of firing, as the notification printed it."""
    said_lock_on: str | None = None
    """For a call, the first earlier morning whose digest said LOCK on this same
    game, as the notification printed it (`LockCall.said_lock_on`)."""
    run_id: str | None = None
    """The digest that made this call, which is what an answer to it names."""
    answer: str | None = None
    """LOCK or PASS as recorded in the ledger, or None if unanswered."""
    answered_at: str | None = None
    close: bool = False
    points_delta: float | None = None
    score: float | None = None
    entry_id: int | None = None

    def target(self) -> str:
        if self.close:
            points = (
                f"Lock {self.points_delta:+.1f} expected pts"
                if self.points_delta
                else "Points tied · stay flexible"
            )
            return "Close · win edge unresolved<br>" + points
        return "ride" if self.threshold is None else f"score {self.threshold:g} or more"

    def expired(self, now: datetime) -> bool:
        return self.deadline_status(now) == "closed"

    def deadline_status(self, now: datetime) -> str:
        deadline = clock.aware_utc(self.expires_utc)
        if deadline is None:
            return "unknown deadline"
        return "closed" if deadline <= now else "open"

    @property
    def is_call(self) -> bool:
        return self.action in ("LOCK", "PASS")

    @property
    def edge(self) -> float | None:
        if self.ev_lock is None or self.ev_pass is None:
            return None
        return abs(self.ev_lock - self.ev_pass)


@dataclass(frozen=True, slots=True)
class Run:
    generated_at: str
    roster_id: int
    as_of: str
    week: int
    opponent_roster_id: int | None
    p_win: float | None
    projected: float | None
    opponent_projected: float | None
    margin_p10: float | None
    margin_p50: float | None
    margin_p90: float | None
    banked_total: float | None
    banked_slots: int | None
    state_supplied: bool
    last_ingest_at: str | None
    note: str | None
    items: tuple[Item, ...] = ()
    run_id: str | None = None
    state_source: str | None = None
    poll_observed_at: str | None = None
    abstained: bool = False
    banked: tuple[tuple[str, float], ...] = ()
    """(name, score) for each banked player."""
    warnings: tuple[tuple[str, str, str], ...] = ()
    """(name, kind, detail) — what the notification carried."""
    availability_days: int = 0
    """Distinct days with an availability capture, on or before this morning."""
    recent_availability_days: int = 0
    """The same, within the last 30 days — the number that says whether the
    capture is still *running*, as opposed to having run once in October."""
    schedule_at: str | None = None
    """When the NBA schedule was last fetched, as of this run."""
    ingest_run_id: int | None = None
    verified_no_matchup: bool | None = None
    retrospective: bool = False
    stats_fetch_started_at: str | None = None
    stats_fetch_finished_at: str | None = None
    status_at: str | None = None
    """When designations were last read, as of this run."""
    unanswered: tuple[Item, ...] = ()
    """Calls from earlier live runs this week that are no longer on the page and
    have no answer. A lock left unrecorded there is missing from every banked
    total for the rest of the week, so they stay answerable."""
    recorded: tuple[Item, ...] = ()
    """Every standing answer this week, newest first, for undoing."""
    ledger: bool = False
    """The week's answers belong on this page: the run read the ledger, or it
    abstained before reading any state while the ledger is in use. An abstention
    is exactly the morning a lock still needs recording."""
    p_win_pass_all: float | None = None
    outdated: bool = False
    decision_state: DecisionState | None = None
    ledger_read_at: str | None = None
    """The moment this run's advice reflects the ledger as of."""

    def answered_since(self, item: Item) -> bool:
        """Whether ``item`` was answered after this run read the ledger.

        Only such an answer settles tonight's call. One from before it is what the
        run already knew: a PASS on Tuesday does not answer Wednesday's LOCK.
        """
        if not (self.ledger and item.answered_at and self.ledger_read_at):
            return False
        return clock.utc(item.answered_at) >= clock.utc(self.ledger_read_at)

    @property
    def calls(self) -> list[Item]:
        return [i for i in self.items if i.is_call]

    @property
    def rules(self) -> list[Item]:
        return [i for i in self.items if i.action == "THRESHOLD"]

    def age_days(self, today: str | None = None) -> int:
        """How many days since the morning this describes.

        Measured against `as_of` rather than `generated_at`: what matters is
        whether the advice is about today, not when the process happened to run.

        "Today" comes from :mod:`lockin.clock`, in the schedule's timezone. It
        used to come from `datetime.now(UTC)`, which on an Eastern machine rolls
        over at 7pm — so a digest generated that morning was labelled a day old
        the moment you opened the page after dinner, in red, telling you to
        re-run something that had already run.
        """
        return day_index(today or clock.today_iso()) - day_index(self.as_of)


def _rows(conn: sqlite3.Connection, sql: str, args: tuple) -> list[sqlite3.Row]:
    """A query against a table a database may be too old to have: none is empty.

    `lockin serve` holds a read-only connection and never applies the schema,
    so a page must degrade on an old file rather than return a 500.
    """
    try:
        return conn.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        return []


def latest_run(conn: sqlite3.Connection, roster_id: int) -> Run | None:
    """The most recent digest for this roster, with everything it recorded.

    Rows are gathered by `run_id`, one run's and no other's. Before runs had
    ids they were matched on `generated_at`, which two runs inside one second
    shared — so a page could show the header of one and the calls of both.
    Rows from then still attach the old way.
    """
    row = conn.execute(
        """
        SELECT * FROM digest_runs
         WHERE roster_id = ?
         ORDER BY generated_at DESC
         LIMIT 1
        """,
        (roster_id,),
    ).fetchone()
    if row is None:
        return None
    keys = set(row.keys())

    def get(name: str):
        return row[name] if name in keys else None

    run_id = get("run_id")
    if run_id is not None:
        where, args = "c.run_id = ?", (run_id,)
    else:
        # Older rows predate the columns; roster_id NULL belongs to the only
        # roster that existed when they were written.
        where, args = (
            "c.generated_at = ? AND (c.roster_id = ? OR c.roster_id IS NULL)",
            (
                row["generated_at"],
                roster_id,
            ),
        )
    # Looked up as the digest looked it up, from the runs before this one, so the
    # page marks the calls the notification marked. They are inserted, never
    # replaced, so the answer cannot have moved since.
    said_lock: dict[tuple[str, int], str] = {}
    if not (row["state_supplied"] or get("state_source") == "supplied"):
        try:
            said_lock = runs.earlier_lock_calls(
                conn, roster_id, row["week"], row["as_of"], row["generated_at"]
            )
        except sqlite3.OperationalError:
            pass  # a database too old to have the columns has no earlier calls to name
    # Answers as they stand now, for the buttons; as of the run, for which of its
    # repeats the notification called unanswered.
    # A replay is made afterwards, so it reads the ledger as of the morning it
    # replays: answers recorded since are not what that morning knew.
    replayed = (
        ledger_mod.replay_moment(conn, roster_id, row["as_of"]) if get("retrospective") else None
    )
    # An abstention returns before the state step, so it has no state source; the
    # ledger still applies once any live run has read it.
    ledger_on = get("state_source") == "ledger" or (
        bool(get("abstained"))
        and not get("retrospective")
        and ledger_mod.began(conn, roster_id) is not None
    )
    answers = ledger_mod.answers(conn, row["week"], roster_id, before=replayed) if ledger_on else {}
    # As of when the run read the ledger, not when it was saved: a tap made while
    # it computed is the reason it repeated the call.
    known = replayed or get("ledger_read_at") or row["generated_at"]
    if ledger_on and said_lock:
        said_lock = ledger_mod.unanswered(
            said_lock,
            ledger_mod.answers(conn, row["week"], roster_id, before=known),
            runs.earlier_lock_cutoffs(
                conn, roster_id, row["week"], row["as_of"], row["generated_at"]
            ),
        )
    items = [
        Item(
            sleeper_id=r["sleeper_id"],
            name=r["full_name"] or r["sleeper_id"],
            action=r["action"],
            for_day=r["for_day"],
            threshold=r["threshold"],
            close=bool(dict(r).get("close_call")),
            points_delta=dict(r).get("points_delta"),
            score=dict(r).get("score"),
            ev_lock=r["ev_lock"],
            ev_pass=r["ev_pass"],
            rationale=r["rationale"] or "",
            expires_utc=r["expires_utc"] if "expires_utc" in r.keys() else None,
            p_clear=r["p_clear"] if "p_clear" in r.keys() else None,
            said_lock_on=(
                said_lock.get((r["sleeper_id"], r["for_day"]))
                if r["action"] in ("LOCK", "PASS")
                else None
            ),
            run_id=run_id,
            **_answered(answers, r["sleeper_id"], r["for_day"]),
        )
        for r in conn.execute(
            f"""
            SELECT c.*, p.full_name
              FROM recommendations c
              LEFT JOIN players p ON p.sleeper_id = c.sleeper_id
             WHERE {where}
             ORDER BY c.for_day, c.action, c.threshold DESC
            """,
            args,
        )
    ]
    banked = tuple(
        (r["full_name"] or r["sleeper_id"], r["score"])
        for r in _rows(
            conn,
            "SELECT b.sleeper_id, b.score, p.full_name FROM digest_banked b"
            " LEFT JOIN players p ON p.sleeper_id = b.sleeper_id"
            " WHERE b.run_id = ? ORDER BY b.score DESC",
            (run_id,),
        )
    )
    warnings = tuple(
        # An empty id is a warning about the run itself, such as a missing schedule.
        (r["full_name"] or r["sleeper_id"] or "this run", r["kind"], r["detail"])
        for r in _rows(
            conn,
            "SELECT w.sleeper_id, w.kind, w.detail, p.full_name FROM digest_warnings w"
            " LEFT JOIN players p ON p.sleeper_id = w.sleeper_id"
            " WHERE w.run_id = ? ORDER BY p.full_name",
            (run_id,),
        )
    )
    saved = _rows(conn, "SELECT payload FROM digest_decision_state WHERE run_id=?", (run_id,))
    decision = DecisionState.from_dict(json.loads(saved[0]["payload"])) if saved else None
    decision_cutoff = decision.read_at if decision and decision.read_at else known
    start_changed = (
        table_exists(conn, "start_confirmations")
        and conn.execute(
            "SELECT 1 FROM start_confirmations WHERE week=? AND roster_id=?"
            " AND recorded_at>=? LIMIT 1",
            (row["week"], roster_id, decision_cutoff),
        ).fetchone()
    )
    return Run(
        generated_at=row["generated_at"],
        roster_id=row["roster_id"],
        as_of=row["as_of"],
        week=row["week"],
        opponent_roster_id=row["opponent_roster_id"],
        p_win=row["p_win"],
        p_win_pass_all=get("p_win_pass_all"),
        decision_state=decision,
        outdated=bool(
            not replayed
            and (
                start_changed
                or ledger_mod.has_table(conn)
                and conn.execute(
                    "SELECT 1 FROM lock_ledger WHERE week=? AND roster_id=?"
                    " AND recorded_at>=? LIMIT 1",
                    (row["week"], roster_id, known),
                ).fetchone()
            )
        ),
        projected=row["projected"],
        opponent_projected=row["opponent_projected"],
        margin_p10=row["margin_p10"],
        margin_p50=row["margin_p50"],
        margin_p90=row["margin_p90"],
        banked_total=row["banked_total"],
        banked_slots=row["banked_slots"],
        state_supplied=bool(row["state_supplied"]),
        last_ingest_at=row["last_ingest_at"],
        note=row["note"],
        items=tuple(items),
        run_id=run_id,
        state_source=get("state_source"),
        poll_observed_at=get("poll_observed_at"),
        abstained=bool(get("abstained")),
        schedule_at=get("schedule_at"),
        status_at=get("status_at"),
        ingest_run_id=get("ingest_run_id"),
        verified_no_matchup=get("verified_no_matchup"),
        retrospective=bool(get("retrospective")),
        stats_fetch_started_at=get("stats_fetch_started_at"),
        stats_fetch_finished_at=get("stats_fetch_finished_at"),
        banked=banked,
        warnings=warnings,
        ledger_read_at=known if ledger_on else None,
        unanswered=(
            _unanswered(conn, row, roster_id, items, answers)
            if ledger_on and not get("retrospective")
            else ()
        ),
        recorded=_recorded(conn, answers),
        ledger=ledger_on,
        **availability_coverage(conn, row["as_of"]),
    )


def _answered(answers: dict, sleeper_id: str, day: int) -> dict[str, str | None]:
    found = answers.get((sleeper_id, day))
    if found is None:
        return {"answer": None, "answered_at": None}
    return {"answer": found.decision, "answered_at": found.recorded_at}


def _unanswered(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    roster_id: int,
    items: list[Item],
    answers: dict,
) -> tuple[Item, ...]:
    """Earlier live calls this week, not on this run's page and not answered.

    The newest run's version of each (player, game) is the one shown, and only
    an answer recorded after that run read the ledger answers it: Tuesday's PASS
    does not answer Wednesday's LOCK, as in `shadow.ledger_verdict`. Such a call
    is listed with the earlier answer on show.
    """
    shown = {(i.sleeper_id, i.for_day) for i in items if i.is_call}
    columns = {c[1] for c in _rows(conn, "PRAGMA table_info(digest_runs)", ())}
    read_at = (
        "COALESCE(r.ledger_read_at, r.generated_at)"
        if "ledger_read_at" in columns
        else "r.generated_at"
    )
    latest: dict[tuple[str, int], sqlite3.Row] = {}
    for r in _rows(
        conn,
        f"""
        SELECT c.sleeper_id, c.for_day, c.action, c.run_id, r.as_of, p.full_name,
               {read_at} AS read_at
          FROM recommendations c
          JOIN digest_runs r ON r.run_id = c.run_id
          LEFT JOIN players p ON p.sleeper_id = c.sleeper_id
         WHERE r.roster_id = ? AND r.week = ? AND r.generated_at < ?
           AND COALESCE(r.retrospective, 0) = 0 AND c.action IN ('LOCK', 'PASS')
         ORDER BY r.generated_at
        """,
        (roster_id, row["week"], row["generated_at"]),
    ):
        latest[(r["sleeper_id"], r["for_day"])] = r

    out: list[Item] = []
    for key, r in sorted(latest.items(), key=lambda kv: kv[0][1]):
        if key in shown:
            continue
        found = answers.get(key)
        if found is not None:
            # Answered unless the answer is a PASS that predates this LOCK.
            predates = (
                r["action"] == "LOCK"
                and found.decision == ledger_mod.PASS
                and clock.utc(found.recorded_at) < clock.utc(r["read_at"])
            )
            if not predates:
                continue
        out.append(
            Item(
                sleeper_id=r["sleeper_id"],
                name=r["full_name"] or r["sleeper_id"],
                action=r["action"],
                for_day=r["for_day"],
                threshold=None,
                ev_lock=None,
                ev_pass=None,
                rationale="",
                said_lock_on=r["as_of"],
                run_id=r["run_id"],
                **_answered(answers, *key),
            )
        )
    return tuple(out)


def _recorded(conn: sqlite3.Connection, answers: dict) -> tuple[Item, ...]:
    if not answers:
        return ()
    ids = sorted({sid for sid, _ in answers})
    names = dict(
        _rows(
            conn,
            f"SELECT sleeper_id, full_name FROM players WHERE sleeper_id IN"
            f" ({','.join('?' * len(ids))})",
            tuple(ids),
        )
    )
    return tuple(
        Item(
            sleeper_id=a.sleeper_id,
            name=names.get(a.sleeper_id) or a.sleeper_id,
            action=a.decision,
            for_day=a.game_day,
            threshold=None,
            ev_lock=None,
            ev_pass=None,
            rationale="",
            run_id=a.run_id,
            answer=a.decision,
            answered_at=a.recorded_at,
            entry_id=a.entry_id,
        )
        for a in sorted(answers.values(), key=lambda a: a.recorded_at, reverse=True)
    )


def availability_coverage(conn: sqlite3.Connection, as_of: str) -> dict[str, int]:
    """How much injury-designation history exists as of this morning.

    Two numbers because they answer different questions. The total says whether
    there is enough history to attempt §19's start/sit gate; the recent count
    says whether the capture is still running at all. A capture that stopped in
    November still reports a healthy total forever, which is exactly the failure
    that made `ingest` drop its `--full` flag.
    """
    window = date_of(day_index(as_of) - 30)
    # Days with a capture, whether or not anyone was flagged: a healthy day is a
    # captured day. Legacy `player_status` dates count too, so history carries.
    row = conn.execute(
        """
        SELECT COUNT(DISTINCT day) total,
               COUNT(DISTINCT CASE WHEN day > ? THEN day END) recent
          FROM (SELECT substr(observed_at, 1, 10) AS day FROM status_captures
                UNION SELECT as_of FROM player_status)
         WHERE day <= ?
        """,
        (window, as_of),
    ).fetchone()
    return {
        "availability_days": int(row["total"]),
        "recent_availability_days": int(row["recent"]),
    }


REVISIT_WEEK = 10
"""When to start prompting for the start/sit modelling work (§19).

Not a deadline, an earliest-useful point: ten weeks is roughly 100 roster-weeks
of lineup decisions across the league, which is the sample §19 argues is needed
to build a gate rather than to ship on faith.
"""

CAPTURE_HEALTHY = 20
"""Days of designation capture in the last 30 that count as "still running".

Not 30. Cron misses days — a reboot, a Sleeper outage, a laptop asleep — and a
prompt that cried failure over one missed morning would be ignored by the time
it mattered.
"""


def modelling_prompt(run: Run) -> tuple[str, str] | None:
    """(css class, message) reminding you the start/sit question is reopenable.

    Deliberately reports *readiness* rather than counting weeks. Week 10 with a
    stalled capture is not "time to build the model", it is "your irreplaceable
    data stopped arriving" — the more urgent message, and the one a bare
    week-number reminder would bury under an invitation to do modelling that
    cannot be gated.

    This will show every day from week 10 onward, which is intended and will
    eventually be irritating. Silencing it means doing the work or raising
    `REVISIT_WEEK`; there is no dismiss button, because a reminder you can wave
    away is one you will wave away.
    """
    if run.week < REVISIT_WEEK:
        return None
    if run.recent_availability_days < CAPTURE_HEALTHY:
        return (
            "alarm",
            f"Only {run.recent_availability_days} of the last 30 days have injury"
            f" designations. <strong>The capture has stopped</strong> &mdash; check the"
            f" ingest cron. It cannot be backfilled, and start/sit can never be"
            f" gated without it (&sect;19).",
        )
    return (
        "prompt",
        f"Week {run.week}, and {run.availability_days} days of availability data have"
        f" accumulated. That is enough to attempt the start/sit gate &mdash; value every"
        f" rostered player point-in-time, pick the best legal six, and check whether it"
        f" now beats the managers it lost to by 20.4 points a week (&sect;19). Nothing"
        f" reads the designations yet, so this is real work, and it moves the"
        f" lock thresholds too.",
    )


INGEST_STALE_HOURS = 30
"""How old the ingest may be before the digest is reading yesterday's games.

A daily cron gives roughly 24 hours between runs; 30 allows a late or slow one
without crying wolf, while still catching a run that simply did not happen.
"""


def ingest_warning(run: Run) -> str | None:
    """Whether the digest was built on data the ingest failed to refresh.

    The failure this catches is quiet by construction: if the 6:30 ingest dies,
    the 9:00 digest still runs, still finds box scores, and still produces
    confident calls — on last night's data minus last night. Nothing else on this
    page would look wrong.

    Only a run that read box scores is judged. One that read none — an
    abstention, a morning with no week to decide, a replay — says so in its
    inputs line, and a live digest with no fresh ingest to read abstains with
    that as its note. Judging those too put "No ingest has been recorded" over
    every off-season morning and every abstention after a healthy ingest.
    """
    if run.stats_fetch_started_at is None or run.last_ingest_at is None:
        return None
    try:
        ingested = datetime.fromisoformat(run.last_ingest_at)
        generated = datetime.fromisoformat(run.generated_at)
    except ValueError:
        return None
    hours = (generated - ingested).total_seconds() / 3600
    if hours < INGEST_STALE_HOURS:
        return None
    return (
        f"The last successful ingest was {hours:.0f} hours before this digest."
        " Last night's games may not be in the data &mdash; check the ingest cron"
        " before acting on anything here."
    )


def _freshness(run: Run, today: str | None = None) -> tuple[str, str]:
    """(css class, sentence). The most important thing on the page."""
    age = run.age_days(today)
    if age <= 0:
        return "fresh", f"Advice for this morning, {run.as_of}."
    if age == 1:
        return "stale", "This is YESTERDAY's advice. Re-run `lockin digest`."
    return "stale", f"This is {age} days old ({run.as_of}). Re-run `lockin digest`."


def _local(stamp: str) -> str:
    """A UTC stamp as the weekday and time it was here: "Thu 7:30pm"."""
    local = clock.utc(stamp).astimezone(clock.zone())
    return f"{local.strftime('%a')} {local.strftime('%I:%M%p').lstrip('0').lower()}"


def _inputs(run: Run) -> str:
    """How old each input under the advice was, in one line.

    The banners judge only the box scores. The lineup poll, the schedule and the
    designations can each go stale on their own — a cron that stopped fetching
    one of them leaves the others fresh — so each one's age is shown.

    A missing age means this run did not read that input, not that the input is
    missing: a run with no week to decide reads no box scores and no poll. It
    used to say "not recorded", which on every off-season morning read like a
    failed ingest.
    """
    ages = [
        ("box scores", run.stats_fetch_started_at),
        ("lineup poll", run.poll_observed_at),
        ("NBA schedule", run.schedule_at),
        ("designations", run.status_at),
    ]
    return "Inputs: " + " &middot; ".join(
        f"{name} {_local(at) if at else 'not read by this run'}" for name, at in ages
    )


def _said_lock(item: Item, ledger: bool = False, since: bool = False) -> str:
    """The same call made on an earlier morning, which the poll cannot yet confirm."""
    if not item.said_lock_on:
        return ""
    day = datetime.fromisoformat(item.said_lock_on).strftime("%A")
    if ledger and since:
        # Recorded since this run read the ledger: the answer stands on the
        # buttons, and this is why the run priced him unlocked.
        return (
            f"<div class=said>{day}&rsquo;s digest said LOCK &mdash; not recorded"
            " when this digest ran, so it counted him unlocked</div>"
        )
    if ledger:
        return (
            f"<div class=said>{day}&rsquo;s digest said LOCK &mdash; not recorded;"
            " tap Locked if you took it</div>"
        )
    return f"<div class=said>{day}&rsquo;s digest said LOCK &mdash; ignore if you locked him</div>"


LEDGER_ROUTE = "/ledger"
"""Where the answer buttons post (`lockin.serve`)."""


GAME_REPORT_ROUTE = "/game-report"


def _report_form(week, pid, day, receipt, buttons, prompt=None):
    fields = {"week": week, "sleeper_id": pid, "game_day": day, "receipt": receipt}
    hidden = "".join(
        f'<input type=hidden name={k} value="{html.escape(str(v), quote=True)}">'
        for k, v in fields.items()
    )
    confirm = (
        f"<label><input type=checkbox required name=confirm value=1> {html.escape(prompt)}</label> "
        if prompt
        else "<input type=hidden name=confirm value=1>"
    )
    return (
        f'<form class=ans method=post action="{GAME_REPORT_ROUTE}">{hidden}{confirm}'
        + "".join(f"<button name=decision value={act}>{label}</button> " for act, label in buttons)
        + "</form>"
    )


def _game_forms(week, options, confirm_starts):
    checks, reports = [], []
    for g in options:
        if g.recorded:
            continue
        label = f"{g.name} · {date_of(g.day)} vs {g.opponent} · {g.score:g} points"
        fields = (week, g.sleeper_id, g.day, g.receipt)
        if g.can_confirm and confirm_starts and not g.conflicting_days:
            checks.append(
                f"<li><strong>{html.escape(label)}</strong><p>{html.escape(g.evidence.reason)}</p>"
                "<p>Was he starting before tip, did he stay in a starting slot, and is the "
                "score still available? Moving between starting slots is allowed.</p>"
                + _report_form(
                    *fields, [("STARTED", "Started before tip"), ("BENCHED", "Was benched")]
                )
                + "</li>"
            )
        if g.evidence.state not in ("eligible", "ambiguous"):
            continue
        act, button = (
            ("CORRECT", "Correct recorded lock")
            if g.conflicting_days
            else ("LOCK", "Recorded locked")
        )
        replaces = (
            " Replace the local record for "
            + ", ".join(date_of(d) for d in g.conflicting_days)
            + "."
            if g.conflicting_days
            else ""
        )
        reports.append(
            f"<li><details><summary>{html.escape(label)}</summary>"
            + _report_form(
                *fields, [(act, button)], f"I locked this exact game in Sleeper on time.{replaces}"
            )
            + "</details></li>"
        )
    return (
        "<details><summary>Confirm a start in Sleeper</summary><ul>"
        + "".join(checks)
        + "</ul></details>"
        if checks
        else "",
        "<details><summary>Record a lock already made in Sleeper</summary><ul>"
        + "".join(reports)
        + "</ul></details>"
        if reports
        else "",
    )


def _button(item: Item, decision: str, label: str) -> str:
    """One answer, as a form of its own: no JavaScript, any phone."""
    fields = {
        "run_id": item.run_id or "",
        "sleeper_id": item.sleeper_id,
        "game_day": str(item.for_day),
        "decision": decision,
    }
    hidden = "".join(
        f'<input type=hidden name={k} value="{html.escape(v, quote=True)}">'
        for k, v in fields.items()
    )
    return (
        f'<form method=post action="{LEDGER_ROUTE}" class=ans>{hidden}'
        f'<button class="{decision.lower()}btn">{label}</button></form>'
    )


def _controls(item: Item, interactive: bool, *, still_open: bool = False) -> str:
    """What was recorded for a call, and the buttons to answer or undo it.

    ``still_open`` is tonight's call answered only before this run read the
    ledger: Tuesday's PASS does not answer Wednesday's LOCK. The earlier answer is
    shown, and stays in the week's record, but the row offers Locked and Passed,
    not just an Undo of an answer that was right when given.
    """
    if item.answer is not None:
        verb = "locked" if item.answer == "LOCK" else "passed"
        when = _local(item.answered_at)
        if still_open:
            earlier = f"<span class=recorded>earlier: {verb} &middot; {when}</span>"
            if not interactive or not item.run_id:
                return f"<div class=answer>{earlier}</div>"
            return (
                f"<div class=answer>{earlier}"
                f"{_button(item, 'LOCK', 'Locked')}{_button(item, 'PASS', 'Passed')}</div>"
            )
        done = f"<span class=recorded>&#10003; {verb} &middot; {when}</span>"
        undo = _button(item, "UNDO", "Undo") if interactive and item.run_id else ""
        return f"<div class=answer>{done}{undo}</div>"
    if not interactive or not item.run_id:
        return "<div class=answer><span class=unrecorded>not answered</span></div>"
    return (
        "<div class=answer>"
        f"{_button(item, 'LOCK', 'Locked')}{_button(item, 'PASS', 'Passed')}</div>"
    )


def _deadline(item: Item, now: datetime) -> str:
    if item.deadline_status(now) == "unknown deadline":
        return "<div class=deadline>unknown deadline — unavailable historical advice</div>"
    when = _local(item.expires_utc)
    if item.expired(now):
        return f"<div class=deadline>closed at {when} tip</div>"
    return f"<div class=deadline>by {when} tip</div>"


def render(
    run: Run | None,
    *,
    today: str | None = None,
    now: datetime | None = None,
    interactive: bool = False,
    report_options=(),
    confirm_starts: bool = False,
    ledger_enabled: bool = True,
) -> str:
    """The page. ``interactive`` adds the answer buttons, for `lockin serve`
    only: a file written by `lockin advice` has nowhere to post them."""
    if run is None:
        return (
            "<!doctype html><meta charset=utf-8><title>Lock-in — tonight</title>"
            "<p>No digest has been run. Try <code>lockin digest</code>.</p>"
        )

    tone, sentence = _freshness(run, today)
    now = now or datetime.now(UTC)
    # A replay was never advice: nothing on its page may be answered or undone,
    # and an Undo would carry the original live run's id, which the route takes.
    interactive = interactive and not run.retrospective
    parts: list[str] = []

    # Said of the run, above everything it qualifies — the win probability too.
    # It used to be the heading of the calls, so a replay with none, only
    # standing rules or a note, read as tonight's advice (review 2026-09-26,
    # finding 3). A replay also skips the checks a live run must pass.
    replay = ""
    if run.retrospective:
        replay = (
            '<p class="banner stale" data-warning="retrospective">Historical replay'
            f" &mdash; a reconstruction of the morning of {html.escape(run.as_of)}, made"
            " afterwards without the checks a live run must pass. Not advice to act on.</p>"
        )

    # Directly under the staleness banner, because it is the same question asked
    # of the other input: that one says the advice is old, this says the data
    # under it is. Either makes the numbers below untrustworthy.
    stale_data = ingest_warning(run)
    if stale_data is not None:
        parts.append(f'<p class="banner stale" data-warning="ingest">{stale_data}</p>')

    if run.note:
        parts.append(f"<p class=note>{html.escape(run.note)}</p>")

    decisions = run.decision_state
    locked_ids = {i.sleeper_id for i in run.recorded if i.answer == "LOCK"}
    statuses = (
        [s for s in decisions.statuses if s.sleeper_id not in locked_ids] if decisions else []
    )
    lock_forms = ""
    if interactive:
        check_forms, lock_forms = _game_forms(run.week, report_options, confirm_starts)
        interactive = ledger_enabled and run.ledger
        if not interactive:
            lock_forms = ""
    else:
        check_forms = ""
    calls = run.calls if not decisions else [i for i in run.calls if i.sleeper_id not in locked_ids]
    current_advice = not (run.outdated or run.retrospective or run.age_days(today) != 0)
    if calls:

        def call_label(item):
            if not decisions or current_advice and item.deadline_status(now) == "open":
                return item.action
            return "CLOSED" if item.expired(now) else "REVIEW"

        rows = "".join(
            f"<tr{' class=expired' if i.deadline_status(now) != 'open' else ''}>"
            f'<td class=act><span class="tag {"lock" if i.action == "LOCK" else "pass"}">'
            f"{call_label(i)}</span></td>"
            f"<td class=who>{html.escape(i.name)}"
            f"<div class=game>{date_of(i.for_day)} game"
            f"{'' if i.score is None else f' · {i.score:g} pts'}</div>{_deadline(i, now)}"
            f"{_said_lock(i, run.ledger, run.answered_since(i))}"
            + (
                _controls(i, interactive, still_open=not run.answered_since(i))
                if run.ledger
                and not run.retrospective
                and (not decisions or run.age_days(today) == 0)
                else ""
            )
            + "</td>"
            "<td class=num>"
            f"{i.target()}</td>"
            f"<td class=num>{'' if i.edge is None else f'{i.edge:.1%}'}</td>"
            "</tr>"
            for i in sorted(calls, key=lambda x: (x.expired(now), -(x.edge or 0)))
        )
        # The heading carries the verdict, because it is the part that gets
        # scanned. A section of four PASS rows under "do these now" told the
        # reader to act when the correct action was to do nothing — passing *is*
        # inaction, and only a LOCK has a deadline. A LOCK whose deadline has
        # passed is no longer one to act on, so it does not count either.
        locks = [i for i in calls if i.action == "LOCK" and i.deadline_status(now) == "open"]
        # One answered since the run read the ledger is not one to ask about:
        # its row shows the answer and offers Undo.
        pending = [i for i in locks if not run.answered_since(i)]
        if run.retrospective:
            heading = "Historical replay &mdash; unavailable as live advice"
            hint = (
                "These calls reconstruct a past morning;"
                " their deadlines do not verify a live window."
            )
        elif (
            decisions
            and not current_advice
            and any(i.deadline_status(now) == "open" for i in calls)
        ):
            heading = "Review open decisions &mdash; advice is outdated"
            hint = "Refresh the digest and check Sleeper before each player's next tip."
        elif pending and all(i.said_lock_on for i in pending):
            heading = "Lock now &mdash; unless you already did"
            hint = (
                (
                    "Each LOCK below was called on an earlier morning too, and nothing"
                    " is recorded for it. If you took it, tap Locked."
                    " The rest are worth riding."
                )
                if run.ledger
                else "Each LOCK below was called on an earlier morning too, and a lock shows"
                " in the poll only once he has played again. If you took it, skip it."
                " The rest are worth riding."
            )
        elif pending:
            heading = "Lock now &mdash; before each player's next tip"
            hint = (
                "Marked LOCK: bank before his next game tips, or the score is gone."
                " The rest are worth riding."
            )
        elif locks:
            heading = "Nothing left to lock &mdash; your answers are recorded"
            hint = (
                "Each open LOCK below has an answer recorded since this digest ran;"
                " tap Undo if one is wrong. The rest are worth riding."
            )
        elif any(status.kind in {"check", "closed", "final", "dnp"} for status in statuses):
            heading = "Current game decisions"
            hint = "Review the checks and final scores below."
        elif any(i.deadline_status(now) == "unknown deadline" for i in calls):
            heading = "Nothing to lock now &mdash; advice unavailable"
            hint = "Unknown deadlines cannot verify a live lock window. Re-run ingest and digest."
        elif any(i.action == "LOCK" for i in calls):
            heading = "Nothing to lock now &mdash; the lock windows have closed"
            hint = "The LOCK calls below expired at their tips. Re-run the digest."
        else:
            heading = "Nothing to lock &mdash; ride them all"
            hint = "Every one of these is worth riding. No action needed tonight."
        parts.append(
            f"<h2>{heading}</h2>"
            f"<p class=hint>{hint} &lsquo;Break-even&rsquo; is the score he would have"
            " needed for locking to be correct.</p>"
            "<table><thead><tr><th></th><th>Player</th>"
            "<th class=num>Break-even</th><th class=num>Win gap</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>"
        )

    if run.unanswered:
        rows = "".join(
            "<tr>"
            f'<td class=act><span class="tag {"lock" if i.action == "LOCK" else "pass"}">'
            f"{i.action}</span></td>"
            f"<td class=who>{html.escape(i.name)}"
            f"<div class=game>{date_of(i.for_day)} game &middot; called"
            f" {datetime.fromisoformat(i.said_lock_on).strftime('%A')}</div>"
            f"{_controls(i, interactive, still_open=True)}</td>"
            "</tr>"
            for i in run.unanswered
        )
        parts.append(
            "<h2>Not answered from earlier this week</h2>"
            "<p class=hint>Calls no longer on the page. If you locked one, record it:"
            " until you do it counts as not locked in every number here.</p>"
            f"<table><tbody>{rows}</tbody></table>"
        )

    for kinds, heading in (
        ({"check", "closed"}, "Check in Sleeper"),
        ({"final", "dnp"}, "Final scores"),
        ({"pending"}, "Other starters"),
    ):
        entries = [s for s in statuses if s.kind in kinds]
        if entries:
            rows = "".join(
                f"<li><strong>{html.escape(s.name)}</strong> · "
                f"{html.escape(s.message(now, actionable=current_advice))}</li>"
                for s in entries
            )
            parts.append(f"<h2>{heading}</h2><ul class=watch>{rows}</ul>")
    parts.append(check_forms)
    if (
        run.recorded
        and run.calls
        and not calls
        and not any(s.kind in {"check", "closed", "final", "dnp"} for s in statuses)
    ):
        parts.append("<p>Nothing left to lock &mdash; your answers are recorded</p>")
    if run.recorded:
        rows = []
        for i in run.recorded:
            answered_call = next(
                (c for c in run.calls if (c.sleeper_id, c.for_day) == (i.sleeper_id, i.for_day)),
                None,
            )
            repeat = (
                _said_lock(answered_call, run.ledger, run.answered_since(answered_call))
                if answered_call
                else ""
            )
            score = next(
                (
                    g.score
                    for g in report_options
                    if (g.sleeper_id, g.day) == (i.sleeper_id, i.for_day)
                ),
                None,
            )
            if (
                score is None
                and decisions
                and decisions.banked_games.get(i.sleeper_id) == i.for_day
            ):
                score = dict(run.banked).get(i.name)
            status = f" · BANKED {score:g}" if i.answer == "LOCK" and score is not None else ""
            controls = _controls(i, interactive)
            if interactive and i.run_id is None:
                controls += _report_form(
                    run.week,
                    i.sleeper_id,
                    i.for_day,
                    token(run.week, run.roster_id, i.entry_id),
                    [("UNDO", "Undo")],
                )
            rows.append(
                f"<tr><td class=who>{html.escape(i.name)}"
                f"<div class=game>{date_of(i.for_day)} game{status}</div>{repeat}</td>"
                f"<td class=num>{controls}</td></tr>"
            )
        parts.append(
            "<h2>Recorded this week</h2><table><tbody>" + "".join(rows) + "</tbody></table>"
        )
    parts.append(lock_forms)
    if interactive:
        parts.append(
            "<p class=hint>Recorded locked saves a lock you already made in Sleeper. "
            "Undo corrects the local record only. Sleeper locks are irreversible. "
            '<a href="https://support.sleeper.com/en/articles/6522833-lock-in-mode-details">'
            "Sleeper Lock-In rules</a></p>"
        )

    by_night: dict[int, list[Item]] = {}
    for item in run.rules:
        if item.sleeper_id not in locked_ids and (not decisions or not run.outdated):
            by_night.setdefault(item.for_day, []).append(item)
    # A replay's night is always past, so it is never "Tonight", and its rule is
    # what that morning would have said rather than something to do.
    hint = (
        "The rule that morning would have given. Chance: how likely he was to clear it."
        if run.retrospective
        else "Use the score from the named upcoming game only. Assumes no intervening locks. "
        "If you have a current LOCK for this player, this target applies if you leave it unlocked."
    )
    for day in sorted(by_night):
        label = date_of(day) + " upcoming game only"
        if date_of(day) == run.as_of and not run.retrospective:
            label = "Tonight · " + label
        rows = "".join(
            "<tr>"
            f"<td class=who>{html.escape(i.name)}</td>"
            f"<td class=num><strong>score {i.threshold:g} or more</strong></td>"
            f"<td class=num>{'' if i.p_clear is None else f'{i.p_clear:.0%}'}</td>"
            "</tr>"
            for i in sorted(by_night[day], key=lambda x: -(x.threshold or 0))
        )
        parts.append(
            f"<h2>{html.escape(label)}</h2>"
            f"<p class=hint>{hint}</p>"
            "<table><thead><tr><th>Player</th>"
            "<th class=num>Clears</th><th class=num>Chance</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>"
        )

    if run.warnings:
        items_html = "".join(
            f"<li><strong>{html.escape(name)}</strong> &mdash; {html.escape(kind)}:"
            f" {html.escape(detail)}</li>"
            for name, kind, detail in run.warnings
        )
        parts.append(f"<h2>Watch</h2><ul class=watch>{items_html}</ul>")

    state = ""
    if run.p_win is not None:
        margin = ""
        if run.margin_p50 is not None:
            margin = (
                f"<div class=margin>margin {run.margin_p10:+.0f}"
                f" / <strong>{run.margin_p50:+.0f}</strong>"
                f" / {run.margin_p90:+.0f}</div>"
            )
        banked = ""
        if run.banked_slots:
            who = ", ".join(f"{html.escape(n)} {x:.1f}" for n, x in run.banked)
            banked = (
                f"<div>banked {run.banked_total:.1f} across {run.banked_slots} of 6"
                + (f" &mdash; {who}" if who else "")
                + "</div>"
            )
        # Beside the banked total, because it is the total they are missing from.
        unseen = ""
        if run.ledger:
            repeats = [i for i in run.calls if i.said_lock_on]
            open_ = [html.escape(i.name) for i in repeats if not run.answered_since(i)]
            since = [html.escape(i.name) for i in repeats if run.answered_since(i)]
            if open_:
                unseen += f"<div>counted as unlocked until recorded: {', '.join(open_)}</div>"
            if since:
                unseen += (
                    "<div>recorded since this digest ran, so counted as unlocked in it:"
                    f" {', '.join(since)}</div>"
                )
        elif repeats := [html.escape(i.name) for i in run.calls if i.said_lock_on]:
            until = "he plays" if len(repeats) == 1 else "each plays"
            unseen = f"<div>counted as unlocked until {until} again: {', '.join(repeats)}</div>"
        # Each line guarded on its own field rather than on `p_win` standing in
        # for all of them. A row carrying a win probability and nothing else is
        # not a shape `persist` produces, but this is rendered into an HTTP
        # response: a missing number must drop a line, not return a 500.
        projected = ""
        if run.projected is not None and run.opponent_projected is not None:
            projected = f"<div>projected {run.projected:.0f} v {run.opponent_projected:.0f}</div>"
        label = (
            f"<div>Following recommended locks · pass all {run.p_win_pass_all:.1%}</div>"
            if run.p_win_pass_all is not None
            else "<div>Legacy forecast · pass all</div>"
        )
        if run.p_win == 0:
            label += "<div>No simulated wins or ties. Elimination is unproven.</div>"
        if run.outdated:
            label = (
                '<p class="banner stale">Forecast outdated. The ledger or start evidence changed. '
                "Refresh the digest.</p>" + label
            )
        if decisions and decisions.forecast_assumption:
            label += f"<p>{html.escape(decisions.forecast_assumption)}</p>"
        precision = 1 if run.p_win_pass_all is not None else 0
        state = (
            f"<div class=state>{label}"
            f"<div class=pwin>{run.p_win:.{precision}%}</div>"
            f"<div class=pwinlabel>chance to win, roster {run.roster_id}"
            f" v {run.opponent_roster_id}</div>"
            f"{projected}{margin}{banked}{unseen}</div>"
        )

    prompt = ""
    if (found := modelling_prompt(run)) is not None:
        tone_class, message = found
        # Above the footer, below the advice. It is a standing invitation, not
        # something with a deadline, and putting it near the staleness banner
        # would make the two compete on a morning when only one of them expires.
        prompt = f'<p class="callout {tone_class}">{message}</p>'

    if run.state_supplied or run.state_source == "supplied":
        provenance = "State was supplied on the command line."
    elif run.ledger:
        provenance = (
            "Banked state is from your answers on this page (Locked / Passed). Sleeper&rsquo;s"
            " matchup poll cannot show a lock, so a call you have not answered counts as"
            " not locked."
        )
    elif run.state_source == "inferred":
        provenance = (
            f"Banked state was read from the matchup poll at"
            f" {html.escape(run.poll_observed_at or '?')}. A lock shows there only once he"
            " has played again, so every open window is a call above, whatever you did"
            " with it; a lock you made on one just makes its row moot."
        )
    else:
        provenance = (
            "Banked state was assumed by replaying the week under this engine's policy"
            " &mdash; the least stable number here (&sect;20). Pass <code>--locked</code>"
            " when you know it."
        )

    return f"""<!doctype html>
<meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Lock-in — what to do</title>
<style>
  :root {{ color-scheme: light dark; --fg:#111; --bg:#fff; --mute:#666;
           --line:#e3e3e3; --lock:#0b6b3a; --lockbg:#e6f4ec; --pass:#5a5a5a;
           --passbg:#eee; --freshbg:#e6f4ec; --freshfg:#0b6b3a;
           --stalebg:#fdecea; --stalefg:#a8261c;
           --promptbg:#eef2fb; --promptfg:#28456e; }}
  @media (prefers-color-scheme: dark) {{
    :root {{ --fg:#e8e8e8; --bg:#16181c; --mute:#9aa0a6; --line:#2c2f36;
             --lock:#6fd39b; --lockbg:#12331f; --pass:#b0b4b8; --passbg:#24272c;
             --freshbg:#12331f; --freshfg:#6fd39b;
             --stalebg:#3a1b18; --stalefg:#ff9a90;
             --promptbg:#1b2432; --promptfg:#a8c4ec; }}
  }}
  body {{ margin:0 auto; padding:1rem; max-width:34rem; background:var(--bg);
          color:var(--fg); font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",
          Roboto,sans-serif; }}
  h1 {{ font-size:1.2rem; margin:0 0 .6rem; }}
  h2 {{ font-size:.8rem; text-transform:uppercase; letter-spacing:.05em;
        color:var(--mute); margin:1.6rem 0 .2rem; }}
  .banner {{ border-radius:8px; padding:.7rem .85rem; margin:0 0 1rem;
             font-weight:600; }}
  .fresh {{ background:var(--freshbg); color:var(--freshfg); }}
  .stale {{ background:var(--stalebg); color:var(--stalefg); }}
  .hint {{ color:var(--mute); font-size:.82rem; margin:.1rem 0 .5rem; }}
  table {{ border-collapse:collapse; width:100%; }}
  th {{ font-size:.7rem; text-transform:uppercase; letter-spacing:.04em;
        color:var(--mute); font-weight:600; text-align:left;
        padding:.2rem .4rem; }}
  td {{ padding:.5rem .4rem; border-top:1px solid var(--line); }}
  td.num, th.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  td.act {{ width:4.4rem; }}
  .who {{ font-weight:600; }}
  .game, .deadline {{ font-weight:400; font-size:.75rem; color:var(--mute); }}
  .said {{ font-weight:400; font-size:.75rem; }}
  tr.expired td {{ opacity:.45; }}
  .answer {{ display:flex; gap:.4rem; align-items:center; margin-top:.35rem;
             font-weight:400; font-size:.8rem; }}
  td.num .answer {{ justify-content:flex-end; margin-top:0; }}
  form.ans {{ margin:0; }}
  form.ans button {{ font:inherit; font-size:.85rem; padding:.35rem .8rem;
                     border-radius:6px; border:1px solid var(--line);
                     background:var(--bg); color:var(--fg); min-height:2.2rem; }}
  form.ans button.lockbtn {{ background:var(--lockbg); color:var(--lock);
                             border-color:var(--lock); font-weight:600; }}
  form.ans button.undobtn {{ padding:.2rem .55rem; min-height:1.8rem; }}
  .recorded {{ color:var(--lock); }}
  .unrecorded {{ color:var(--mute); }}
  .watch {{ padding-left:1.1rem; margin:.3rem 0; font-size:.9rem; }}
  .tag {{ display:inline-block; padding:.12rem .45rem; border-radius:4px;
          font-size:.72rem; font-weight:700; letter-spacing:.04em; }}
  .lock {{ background:var(--lockbg); color:var(--lock); }}
  .pass {{ background:var(--passbg); color:var(--pass); }}
  /* Above the advice, not below it: where the matchup stands is the context
     everything else is read against, and it was doing no work at the bottom. */
  .state {{ margin:0 0 .5rem; padding-bottom:.9rem;
            border-bottom:1px solid var(--line);
            color:var(--mute); font-size:.85rem; }}
  .pwin {{ font-size:2.4rem; font-weight:700; color:var(--fg);
           font-variant-numeric:tabular-nums; line-height:1.1; }}
  .pwinlabel {{ margin-bottom:.5rem; }}
  .margin {{ font-variant-numeric:tabular-nums; }}
  .note {{ color:var(--mute); }}
  .callout {{ margin:2rem 0 0; padding:.75rem .9rem; border-radius:8px;
              font-size:.85rem; line-height:1.45; }}
  .callout.prompt {{ background:var(--promptbg); color:var(--promptfg); }}
  .callout.alarm {{ background:var(--stalebg); color:var(--stalefg); }}
  footer {{ margin-top:1.6rem; color:var(--mute); font-size:.75rem; }}
  code {{ font-size:.85em; }}
</style>

<h1>What to do &mdash; week {run.week}</h1>
<p class="banner {tone}" data-warning="age">{sentence}</p>
{replay}
{state}
{"".join(parts)}
{prompt}
<footer>
Read from <code>recommendations</code>, not recomputed &mdash; this is what the engine
actually said at {html.escape(run.generated_at)}.
<br>Run <code>{html.escape(run.run_id or "legacy")}</code>.
<br>{provenance}
<br>{_inputs(run)}.
<br>No start/sit advice: the model&rsquo;s lineup picks are worse than yours (&sect;16).
</footer>
"""
