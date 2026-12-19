"""Phase 6: the daily digest.

The product. Everything before this phase exists to make five lines of a phone
notification correct; this is where they get assembled.

**Read in the morning, which is the whole design constraint.** Architecture doc
§11 lists the contents, and every one of them is a statement about a day that has
not happened yet. That makes the digest the first consumer in the project that
must distinguish *what is known* from *what is still bankable* — the backtest
never had to, because it only ever asked about the end of a completed day. The
distinction is carried in ``lockin.rollout`` as ``known_through`` / ``act_from``
and threaded through every simulation here.

Live runs freeze their inputs for exact replay. Date reconstruction uses
revised schedules, team metadata and rosters. Experimental daily rotations
and joint plans are recorded separately in lockin.strategy.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import textwrap
import uuid
from collections import defaultdict
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime

import numpy as np

from lockin import __version__, calendar, clock, rotation
from lockin import ledger as ledger_mod
from lockin.backtest import (
    DEFAULT_PATHS,
    greedy_thresholds,
    starter_dnp_scale,
    starter_rows,
    voided_weeks,
)
from lockin.core.policy import Game
from lockin.core.projections import (
    EWMAProjectionSource,
    InsufficientHistory,
    ProjectionParams,
    SeasonPanel,
)
from lockin.core.winprob import win_probability
from lockin.decision_state import DecisionState, Evidence, Status, eligibility
from lockin.projections import NoGamesYet, date_of, day_index, load_panel, observed_scores
from lockin.rollout import (
    Bench,
    Branches,
    SimulationCache,
    bench_rows,
    decision_for,
    opponent_totals,
    standing_thresholds,
    walk_locks,
    with_bench,
)
from lockin.slate import WeekSlate, week_slate
from lockin.state import (
    SOURCE_ASSUMED,
    SOURCE_INFERRED,
    SOURCE_LEDGER,
    SOURCE_STAND_IN,
    SOURCE_SUPPLIED,
    infer_state,
    slate_final_at,
)
from lockin.store import frozen as archive
from lockin.store import runs
from lockin.verify import scoring_settings

FORWARD_NIGHTS = 3
"""How many nights of standing rules to print, tonight included.

§11 asks for two to three. Three is the upper end because the marginal night is
nearly free — the simulation is cached across nights — and because the failure
this output exists to survive is a check-in missed for longer than expected.
"""

WARN_DNP_ABOVE = 0.25
"""Flag an unlocked starter whose last game of the week is this likely to be a
DNP. Not tuned: it is the point where the downside — a zeroed slot, the single
most consequential outcome in the format (§12) — is likelier than one in four.
"""


@dataclass(frozen=True, slots=True)
class LockCall:
    """A lock/pass call on a game that has finished."""

    sleeper_id: str
    name: str
    day: int
    score: float
    lock: bool
    p_win_lock: float
    p_win_pass: float
    break_even: float
    """The lowest actionable grid score. Infinity suppresses the target
    when wins are unresolved. See close, paired_se and points_delta."""
    expires_utc: str | None = None
    """His next tipoff: when this window closes and the call stops meaning
    anything (review finding 7). None when the schedule has no time for it."""
    said_lock_on: str | None = None
    """The first earlier morning whose digest said LOCK on this same game, if one
    did. The poll cannot show that lock until he plays again, so this call and
    every number around it treat him as unlocked; the digest says so rather than
    assuming the earlier call was taken."""
    via: tuple[str, ...] = ()
    """Bench players the modeled pass lineup starts and the modeled lock lineup
    leaves on the bench (`lockin.rollout.Branches.brought_in`). The lock lineup
    is the solver's choice, not the only legal one, so this is never a claim
    that locking rules them out: with two equal guards it can be a tie. Empty
    when the call did not turn on the bench, or the bench was not considered."""
    bench_in: tuple[str, ...] = ()
    """Every bench player the pass lineup starts: ``via`` plus any the lock
    lineup would start too. Recorded whenever the bench was in play, even with
    ``via`` empty, because ``p_win_pass`` assumes that lineup. Instructions for
    fielding it name all of them, or following them would leave a slot empty;
    what *passing* makes possible is ``via`` alone."""
    bench_out: tuple[str, ...] = ()
    """Starters the pass lineup sends to the bench, recorded as ``bench_in`` is.
    Read from the lineup the model fielded, not assumed to be him: re-solving
    the slots can keep him and bench someone else."""
    moves: tuple[tuple[str, str], ...] = ()
    """``(player, slot)`` for every slot change the pass lineup needs."""

    close: bool = False
    paired_se: float = 0.0
    points_delta: float = 0.0

    @property
    def explanation(self) -> str:
        if self.close:
            return (
                f"Close · win edge unresolved · lock {self.points_delta:+.1f} expected points"
                if self.points_delta
                else "Close · wins and expected points tied · keep flexibility"
            )
        if np.isfinite(self.break_even):
            return f"break-even: score {self.break_even:g} or more"
        return "ride"

    @property
    def edge(self) -> float:
        return abs(self.p_win_lock - self.p_win_pass)


@dataclass(frozen=True, slots=True)
class StandingRule:
    """ "Lock him on this night if he clears X"."""

    sleeper_id: str
    name: str
    night: int
    threshold: float
    p_clear: float
    """P(he clears it), from the marginal projection. A rule he will meet one
    time in fifty is arithmetically correct and operationally noise."""
    idle_nights: int
    """Decision nights between now and this one, assumed idle per §7.2.

    Counted in *nights you would have had a call on*, not calendar days: a night
    on which nobody plays is not an assumption about your behaviour. Zero for
    tonight. Printed, because the assumption is what makes the number
    conditional, and the user is the one who knows whether it held.
    """
    games_after: int


@dataclass(frozen=True, slots=True)
class Warning:
    sleeper_id: str
    name: str
    kind: str
    detail: str
    short: str
    """The same thing in a phone's worth of characters. Carried rather than
    derived by slicing `detail`, so the notification cannot be broken by
    rewording the long form."""


@dataclass(slots=True)
class Digest:
    as_of: str
    week: int
    roster_id: int
    opponent_roster_id: int | None
    known_through: int
    """Proleptic Gregorian ordinal of the last day whose games are observed."""
    banked: dict[str, float] = field(default_factory=dict)
    calls: list[LockCall] = field(default_factory=list)
    rules: list[StandingRule] = field(default_factory=list)
    warnings: list[Warning] = field(default_factory=list)
    p_win: float | None = None
    p_win_pass_all: float | None = None
    run_id: str | None = None
    frozen: archive.Snapshot | None = field(default=None, repr=False, compare=False)
    margin: dict[str, float] = field(default_factory=dict)
    my_total: float | None = None
    opponent_total: float | None = None
    names: dict[str, str] = field(default_factory=dict)
    note: str | None = None
    """Why the digest is empty, when it is. A week with nothing to decide is a
    normal outcome — light-slate weeks are real (§7.7) — not an error."""
    abstained: bool = False
    """True when the digest declined to advise, as opposed to having nothing to
    decide. `note` says why."""
    state_source: str | None = None
    ledger_read_at: str | None = None
    """The cutoff the ledger was read at, when it was: a live run's start, not
    when it was saved, so a tap made while it computed is not counted as seen."""
    """Where `banked` came from: supplied, inferred from a poll, or assumed."""
    opponent_state: str | None = None
    """Where the opponent's banked scores came from: inferred, or the stand-in."""
    ingest_run_id: int | None = None
    stats_fetch_started_at: str | None = None
    stats_fetch_finished_at: str | None = None
    verified_no_matchup: bool | None = None
    retrospective: bool = False
    poll_observed_at: str | None = None
    n_sims: int | None = None
    seed: int | None = None
    model: str | None = None
    """Which engine produced it: lockin's version and a hash of the projection
    parameters. Recomputing later gives a different answer (§20), so the record
    must say what it was computed with."""
    shadow: Digest | None = None
    """The same morning priced bench-aware, recorded but never sent
    (`Config.bench_shadow`). None when it was not run or failed."""
    shadow_error: str | None = None
    """Why the shadow failed. A failed shadow never stops the digest."""
    candidates: tuple[str, ...] = ()
    """The bench regulars a bench-aware run could field. Empty otherwise."""

    decision_state: DecisionState | None = None

    @property
    def as_of_day(self) -> int:
        return self.known_through + 1


# ------------------------------------------------------------------ point in time


def lineup_as_of(
    ctx: DigestContext,
    sleeper_ids: list[str],
    week: int,
    known_through: int,
    *,
    live: bool = False,
) -> dict[str, list[Game]]:
    """The week's games for each starter, as known the morning after the cutoff.

    Games on or before ``known_through`` come from the panel with their real
    scores; games after it come from the NBA schedule, unplayed and scoreless
    (`lockin.slate`). The future is not blanked out of the data — it was never
    read — so a leak is not a discipline the callers have to maintain.

    Which nights a player has a game is known in advance, and the schedule is
    what knows it. Trimming instead would turn a Thursday-Saturday-Sunday week
    into a week that ends on Wednesday and make every threshold wrong in the
    safe-looking direction.
    """
    return week_slate(
        ctx.conn, ctx.panel, ctx.scores, ctx.season, week, sleeper_ids, known_through, live=live
    ).games


def resolve_week(conn: sqlite3.Connection, season: str, as_of: str) -> int | None:
    """Which fantasy week contains this date. See `lockin.calendar`."""
    return calendar.resolve_week(conn, season, as_of)


def roster_for_user(conn: sqlite3.Connection, user_id: str) -> int | None:
    row = conn.execute(
        "SELECT roster_id FROM rosters WHERE owner_id = ? LIMIT 1", (user_id,)
    ).fetchone()
    return int(row["roster_id"]) if row else None


def player_names(conn: sqlite3.Connection, sleeper_ids: list[str]) -> dict[str, str]:
    if not sleeper_ids:
        return {}
    marks = ",".join("?" * len(sleeper_ids))
    return {
        row["sleeper_id"]: row["full_name"]
        for row in conn.execute(
            f"SELECT sleeper_id, full_name FROM players WHERE sleeper_id IN ({marks})",
            sleeper_ids,
        )
    }


# ---------------------------------------------------------------------- assembly


@dataclass(slots=True)
class DigestContext:
    """Everything a digest needs that does not depend on the date.

    Split out because building it costs a panel load and a hazard fit, and both
    `digest` and `explain` want it. Also because the season-wide fit has to
    happen *before* the as-of cutoff is applied, and doing that in the same
    function that enforces the cutoff is how the two get confused.
    """

    conn: sqlite3.Connection
    season: str
    panel: SeasonPanel
    source: EWMAProjectionSource
    scores: np.ndarray
    lineups: dict[tuple[int, int], list[str]]
    opponents: dict[tuple[int, int], int]
    dnp_scale: dict[int, float]
    whole: dict[tuple[int, int], bool] = field(default_factory=dict)
    """Whether the poll each lineup was read from accounts for every starting
    slot, as ingest recorded it (`poll_complete`). See `partial_lineup`."""

    slot_names: dict[tuple[int, int], list[str | None]] = field(default_factory=dict)
    """Each lineup's slots, in the same order as `lineups`."""
    benches: dict[tuple[int, int], list[str]] = field(default_factory=dict)
    """The same poll's non-starters: bench and reserve alike — the poll does not
    tell them apart, so `bench_for` drops anyone designated out."""

    def lineup_ids(self, week: int, roster_id: int) -> list[str]:
        return self.lineups.get((week, roster_id), [])


def load_context(
    conn: sqlite3.Connection,
    season: str,
    *,
    params: ProjectionParams | None = None,
    panel: SeasonPanel | None = None,
) -> DigestContext:
    scoring = scoring_settings(conn)
    panel = panel or load_panel(conn, season, params=params)
    source = EWMAProjectionSource(panel, scoring, params)
    scores = observed_scores(panel, scoring)

    lineups: dict[tuple[int, int], list[str]] = defaultdict(list)
    slot_names: dict[tuple[int, int], list[str | None]] = defaultdict(list)
    matchups: dict[tuple[int, int], int | None] = {}
    for row in conn.execute(
        """
        SELECT week, roster_id, matchup_id, sleeper_id, slot
          FROM weekly_matchups_latest
         WHERE is_starter = 1
         ORDER BY week, roster_id, slot_index
        """
    ):
        key = (row["week"], row["roster_id"])
        lineups[key].append(row["sleeper_id"])
        slot_names[key].append(row["slot"])
        matchups[key] = row["matchup_id"]
    benches: dict[tuple[int, int], list[str]] = defaultdict(list)
    for row in conn.execute(
        "SELECT week, roster_id, sleeper_id FROM weekly_matchups_latest"
        " WHERE is_starter = 0 ORDER BY week, roster_id, sleeper_id"
    ):
        benches[(row["week"], row["roster_id"])].append(row["sleeper_id"])
    # The same poll per roster-week as the lineup: both views take the latest
    # `observed_at` in weekly_matchup_teams. NULL — a poll written before the
    # column existed — does not vouch for itself.
    whole = {
        (row["week"], row["roster_id"]): row["poll_complete"] == 1
        for row in conn.execute(
            "SELECT week, roster_id, poll_complete FROM weekly_matchup_teams_latest"
        )
    }

    opponents: dict[tuple[int, int], int] = {}
    by_matchup: dict[tuple[int, int], list[int]] = defaultdict(list)
    for (week, roster_id), matchup_id in matchups.items():
        if matchup_id is not None:
            by_matchup[(week, matchup_id)].append(roster_id)
    for (week, _), members in by_matchup.items():
        if len(members) == 2:
            opponents[(week, members[0])] = members[1]
            opponents[(week, members[1])] = members[0]

    # The started-player hazard correction, fit per week on strictly earlier
    # weeks. Live this is where the real injury feed replaces the proxy (§15).
    # A voided week's lineups were filled after its games and are not evidence.
    started = starter_rows(panel, lineups, voided_weeks(conn))

    panel_weeks = np.concatenate([h.week for h in panel.histories.values()])
    dnp_scale = {
        int(week): starter_dnp_scale(
            panel, source, started, int(week), int(panel.day[panel_weeks == week].min())
        )
        for week in np.unique(panel_weeks)
        if (panel_weeks == week).any()
    }

    if opening := calendar.opening_night(conn, season):
        for week in sorted({w for w, _ in lineups} - dnp_scale.keys()):
            monday, _ = calendar.week_bounds(week, opening)
            dnp_scale[week] = starter_dnp_scale(panel, source, started, week, monday.toordinal())

    return DigestContext(
        conn=conn,
        season=season,
        panel=panel,
        source=source,
        scores=scores,
        lineups=lineups,
        opponents=opponents,
        dnp_scale=dnp_scale,
        whole=whole,
        slot_names=dict(slot_names),
        benches=dict(benches),
    )


def clearing_chance(
    ctx: DigestContext,
    sleeper_id: str,
    games: list[Game],
    week: int,
    known_through: int,
    night: int,
    threshold: float,
    rng: np.random.Generator,
) -> float:
    """P(he clears the threshold on ``night``), as of this morning.

    A rule he meets one night in fifty is arithmetically correct and
    operationally noise, so the threshold is printed with the chance of it
    firing. Two things this must not do, both of which the obvious one-line
    version does:

    **It must not project from ``night``.** ``project(as_of=night)`` would
    condition on every game between now and then — games that have not been
    played. The cutoff is ``known_through + 1`` like everything else here, and
    the intervening fixtures are *simulated* into the path rather than read.

    **It must carry the same DNP correction as the threshold.** The hazard
    over-predicts absence for started players by roughly two to one (§15).
    Without the correction this number would disagree with the simulation that
    produced the threshold it describes, in the alarming direction.
    """
    remaining = [g for g in games if g.day > known_through]
    if not remaining or all(g.day != night for g in remaining):
        return float("nan")
    try:
        played = np.ones((2000, len(remaining)), dtype=bool)
        paths = ctx.source.project_path(
            sleeper_id,
            known_through + 1,
            [g.day for g in remaining],
            [week] * len(remaining),
            rng=rng,
            n_paths=2000,
            played_out=played,
            dnp_scale=ctx.dnp_scale.get(week, 1.0),
        )
    except InsufficientHistory:
        return float("nan")
    column = next(i for i, g in enumerate(remaining) if g.day == night)
    return float((played[: len(paths), column] & (paths[:, column] >= threshold)).mean())


def durability_warnings(
    ctx: DigestContext,
    lineup: dict[str, list[Game]],
    locked: dict[str, float],
    week: int,
    known_through: int,
    names: dict[str, str],
    cache: SimulationCache | None = None,
) -> list[Warning]:
    """§11's fifth item: unlocked starters facing a final game with DNP risk.

    The exposure is asymmetric and that is why it is worth a line of its own. An
    unlocked starter whose last game of the week is still to come has no floor:
    if he does not play, the slot counts 0.0, and there is no later game to make
    it back. Everyone else at least gets another draw.

    The hazard is corrected by the same per-week ``dnp_scale`` the simulator
    uses, for the reason §15 gives: uncorrected it predicts 17.2% absence for
    started players against a realised 8.5%, and a warning that fires on half the
    roster every night is one nobody reads.
    """
    out: list[Warning] = []
    rng = np.random.default_rng(0)
    scale = ctx.dnp_scale.get(week, 1.0)
    for sleeper_id, games in lineup.items():
        if sleeper_id in locked:
            continue
        ahead = [g for g in games if g.day > known_through]
        if len(ahead) != 1:
            continue  # not his last, or nothing left at all
        p_dnp = cache.final_absence.get((sleeper_id, known_through)) if cache else None
        if p_dnp is None:
            played = np.empty((2000, 1), dtype=bool)
            try:
                ctx.source.project_path(
                    sleeper_id,
                    known_through + 1,
                    [ahead[0].day],
                    [week],
                    rng=rng,
                    n_paths=2000,
                    dnp_scale=scale,
                    played_out=played,
                )
            except InsufficientHistory:
                continue
            p_dnp = float((~played).mean())
        if p_dnp >= WARN_DNP_ABOVE:
            out.append(
                Warning(
                    sleeper_id=sleeper_id,
                    name=names.get(sleeper_id, sleeper_id),
                    kind="final-game DNP risk",
                    detail=(
                        f"unlocked, last game {date_of(ahead[0].day)},"
                        f" P(does not play) {p_dnp:.0%} — the slot counts 0.0 if he sits"
                    ),
                    short=f"{date_of(ahead[0].day)[5:]} last, {p_dnp:.0%} DNP",
                )
            )
    return sorted(out, key=lambda w: w.name)


# Defined in `lockin.clock`, so the page can ask the same question without the model.
DIGEST_RUN_UTC = clock.DIGEST_RUN_UTC
run_moment = clock.run_moment


def unfinished_slate(
    mine: WeekSlate, theirs: WeekSlate, as_of: str, now: datetime | None, names: dict[str, str]
) -> str | None:
    """Why a live run cannot yet treat last night as final, if it cannot.

    The digest reads every game dated yesterday as complete. Run shortly after
    midnight, that reads a half-played slate as final (review finding 7). The
    fixture states say directly whether a starter's game is in; the fixed
    completion hour in `lockin.clock` is the backstop when nothing else is known.
    """
    stuck = sorted({f"{names.get(p, p)} ({d})" for p, d in mine.unsettled + theirs.unsettled})
    if stuck:
        return (
            f"last night is not final yet: no final result for {', '.join(stuck)}."
            " Re-run once the morning ingest has it."
        )
    return slate_in_progress(as_of, now)


def slate_in_progress(as_of: str, now: datetime | None) -> str | None:
    """Why last night cannot be final yet by the clock alone, if it cannot.

    Asked before `stats_evidence`: before 07:00 UTC no ingest can have requested
    a final slate, so that check fails too, and its "run ingest again" would
    fail the same way until 07:00.
    """
    if now is not None and clock.too_early_for(as_of, now):
        return "last night's games may still be in progress. Re-run after 07:00 UTC."
    return None


def model_id(ctx: DigestContext, *, bench_aware: bool = False, version: str = __version__) -> str:
    params = hashlib.sha1(repr(ctx.source.params).encode()).hexdigest()[:10]
    suffix = "; bench-aware" if bench_aware else ""
    return f"lockin {version}; projection params {params}{suffix}"


UNAVAILABLE = frozenset({"out", "ir", "suspended", "sus"})
"""Designations that keep a bench player out of consideration. Reserve is not
in the poll, and IR needs an Out-type designation, so this also drops IR."""


def bench_for(
    ctx: DigestContext,
    week: int,
    roster_id: int,
    known_through: int,
    *,
    before: str,
    live: bool,
) -> Bench | None:
    """This roster's bench as `lockin.rollout.Bench`, or None if it can't be built.

    Only rotation regulars are candidates (`lockin.rotation`): players this
    manager starts on most of their game nights, who played their last game.
    The rest of the bench was the source of the failed 2025-26 backtest, and is
    left out rather than corrected.

    None is never a reason to abstain: the digest then prices calls exactly as
    it did before bench players were considered.
    """
    conn = ctx.conn
    key = (week, roster_id)
    slots, starters = ctx.slot_names.get(key, []), ctx.lineup_ids(week, roster_id)
    if not starters or any(s is None for s in slots):
        return None
    designation = {
        row[0]: (row[1] or "").strip().lower()
        for row in conn.execute(
            """
            SELECT sleeper_id, designation FROM (
                SELECT sleeper_id, designation,
                       ROW_NUMBER() OVER (PARTITION BY sleeper_id ORDER BY observed_at DESC) AS n
                  FROM player_status_events WHERE observed_at < ?
            ) WHERE n = 1
            """,
            (before,),
        )
    }
    ids = [
        pid
        for pid in ctx.benches.get(key, [])
        if pid not in starters and designation.get(pid, "") not in UNAVAILABLE
    ]
    ids = rotation.regulars(conn, ctx.panel, roster_id, ids, through_day=known_through)
    if not ids:
        return None
    slate = week_slate(conn, ctx.panel, ctx.scores, ctx.season, week, ids, known_through, live=live)
    # A bench player whose last fixture is unsettled has an outcome the panel
    # does not hold. He is dropped rather than letting him stop the digest.
    unsettled = {pid for pid, _ in slate.unsettled}
    games = {pid: g for pid, g in slate.games.items() if pid not in unsettled}
    positions: dict[str, list[str]] = {}
    for pid in [*starters, *games]:
        row = conn.execute("SELECT positions FROM players WHERE sleeper_id = ?", (pid,)).fetchone()
        positions[pid] = json.loads(row[0]) if row and row[0] else []
    return Bench.from_lineup(
        [str(s) for s in slots],
        starters,
        games,
        positions,
        regulars=ids,
        promotable_from=tipped(slate, games, known_through, before=before, live=live),
    )


def starts_from(bench: Bench, sleeper_id: str, known_through: int) -> str:
    """When the projection first counts a fielded bench player: "tonight",
    unless tonight's game has already tipped (`tipped`), then that date."""
    first = bench.promotable_from.get(sleeper_id, known_through + 1)
    return "tonight" if first <= known_through + 1 else date_of(first)


def tipped(
    slate: WeekSlate,
    games: dict[str, list[Game]],
    known_through: int,
    *,
    before: str,
    live: bool,
) -> dict[str, int]:
    """Bench players whose next game has tipped by ``before``: the day after it.

    A live rerun after a bench player's tip still has ``known_through`` at
    yesterday, so today's game is ahead of the cutoff. But a player has to be
    in a slot at tipoff for a game to count, so moving him in now cannot count
    it. The game stays in his week, to be simulated for his availability, and
    he is promotable only from the day after. Live, a tipoff that is missing or
    cannot be placed in time counts as passed, as it does for a call
    ("tipoff unknown; no call"), but only for a game dated today: a later one
    cannot have tipped yet. A replay's run moment is before any tip.
    """
    moment = clock.aware_utc(before)
    out: dict[str, int] = {}
    for pid, week in games.items():
        nxt = next((g for g in week if g.day > known_through), None)
        if nxt is None:
            continue
        tip = clock.aware_utc(slate.tipoff.get((pid, nxt.day)))
        # An unknown tip time can only have passed once the game's date has
        # arrived; a game later in the week is promotable whatever its hour.
        unknown_today = tip is None and live and nxt.day <= known_through + 1
        if unknown_today or (tip is not None and moment is not None and tip <= moment):
            out[pid] = nxt.day + 1
    return out


@dataclass(frozen=True, slots=True)
class StatsEvidence:
    """The ingest a live digest reads and when it requested the week's stats —
    or, as ``problem``, why no ingest can be trusted for them."""

    problem: str | None
    run_id: int | None = None
    started_at: str | None = None
    finished_at: str | None = None


def stats_evidence(conn: sqlite3.Connection, week: int, known_through: int) -> StatsEvidence:
    """Require the newest covering ingest and a post-boundary stats request.

    Completion alone cannot certify stats requested before the slate was final.
    A newer partial run may already have replaced inputs, so an older complete
    run cannot vouch for them. Legacy evidence is deliberately not fabricated.
    What passes is what the digest records as its provenance.
    """
    run = runs.latest_covering(conn, week)
    if run is None or run["status"] != "complete":
        return StatsEvidence(
            f"no complete newest ingest covering week {week}. Run `lockin ingest --weeks current`."
        )
    if runs.skipped(run) & runs.LIVE_REQUIRES:
        return StatsEvidence(
            "the last ingest skipped the NBA schedule (--skip-nba). Run ingest without it."
        )
    fetch = runs.stats_fetch(conn, run["run_id"], week)
    if fetch is None:
        return StatsEvidence("no stats-fetch evidence for this week; run ingest again.")
    started = clock.aware_utc(fetch["started_at"])
    finished = clock.aware_utc(fetch["finished_at"])
    if started is None or finished is None or finished < started:
        return StatsEvidence("invalid stats-fetch evidence; run ingest again.")
    if started < clock.utc(slate_final_at(known_through)):
        return StatsEvidence(
            "the stats request started before last night's games finished; run ingest again."
        )
    return StatsEvidence(None, run["run_id"], fetch["started_at"], fetch["finished_at"])


def partial_lineup(ctx: DigestContext, week: int, roster_id: int) -> str | None:
    """Why this morning's lineups cannot be simulated, if they cannot.

    Each lineup is the starters of its roster's latest poll. A poll that leaves
    a starting slot unaccounted for drops that starter from the simulation and
    from the lock-state reading together, and the advice looked no different
    (review 2026-09-26, finding 1). So both teams' polls must be whole — the
    polls the lineups are read from: a lock state read from some earlier whole
    poll would leave the lineup read from the newer partial one. An empty slot
    ("0") accounts for its slot.
    """
    rosters = [roster_id]
    if (opponent := ctx.opponents.get((week, roster_id))) is not None:
        rosters.append(opponent)
    partial = [r for r in rosters if not ctx.whole.get((week, r))]
    if not partial:
        return None
    which = " and ".join(f"roster {r}" for r in partial)
    return (
        f"lineup incomplete: the latest week {week} poll of {which} does not account for"
        " every starting slot. No advice until an ingest records a whole one."
    )


def cold_start(
    ctx: DigestContext,
    mine: dict[str, list[Game]],
    theirs: dict[str, list[Game]],
    week: int,
    known_through: int,
    names: dict[str, str],
) -> str | None:
    """Why this morning's projections cannot be trusted, if they cannot.

    Two reasons, both about the cold start. The league pool is below the size
    the cold-start gate certified (`ProjectionParams.min_pool_rows`), so every
    distribution's right tail is known to be too thin. Or a starter with games
    left cannot be projected at all. Either way the answer is to say so: the
    alternative the code used to take counted an unprojectable player's final
    game, which live has not been played, and turned "no information" into
    "certain to score nothing" (review finding 3).

    Probes on a generator of its own, so a digest that does advise draws
    exactly the numbers it drew before this check existed.
    """
    as_of = known_through + 1
    pool, need = ctx.panel.pool_size(as_of), ctx.source.params.min_pool_rows
    if pool < need:
        return (
            f"insufficient history: {pool} player-games played so far, and"
            f" projections are not calibrated until {need}. No advice today."
        )
    probe = np.random.default_rng(0)
    stuck = []
    for pid, games in (*mine.items(), *theirs.items()):
        if not any(g.day > known_through for g in games):
            continue
        try:
            ctx.source.project(pid, as_of, fantasy_week=week, rng=probe, n_draws=8)
        except InsufficientHistory:
            stuck.append(names.get(pid, pid))
    if stuck:
        return f"insufficient history: cannot project {', '.join(sorted(stuck))}. No advice today."
    return None


def abstain(conn: sqlite3.Connection, season: str, roster_id: int, as_of: str, note: str) -> Digest:
    """A digest that declines to advise, for mornings with nothing to project from.

    Persisted and sent like any other, so the page and the notification say why
    there is no advice rather than looking like a cron that did not run.
    """
    return Digest(
        as_of=as_of,
        week=resolve_week(conn, season, as_of) or 0,
        roster_id=roster_id,
        opponent_roster_id=None,
        known_through=day_index(as_of) - 1,
        note=note,
        abstained=True,
    )


def morning(
    conn: sqlite3.Connection,
    season: str,
    roster_id: int,
    as_of: str,
    *,
    n_sims: int = DEFAULT_PATHS,
    locked: dict[str, float] | None = None,
    live: bool = False,
    now: datetime | None = None,
    params: ProjectionParams | None = None,
    bench_aware: bool = False,
    shadow: bool = False,
    ledger: bool = False,
    engine_version: str = __version__,
) -> Digest:
    """The digest the cron runs: load, then build — or abstain before any game.

    One function for `lockin digest` and for the lifecycle rehearsal
    (`tests/test_lifecycle.py`), so the rehearsal exercises the sequence the
    cron runs rather than a copy of it.

    ``shadow`` also builds the bench-aware digest for the same morning, from the
    same context and seed, and attaches it as ``shadow``. It is skipped when
    ``bench_aware`` is already on or the digest made no calls and no rules.
    """
    if live and now is None:
        now = datetime.now(UTC)

    def decline(reason):
        report = abstain(conn, season, roster_id, as_of, reason)
        report.retrospective = not live
        report.frozen = archive.capture(
            conn,
            season,
            params or ProjectionParams(),
            early=True,
            roster_id=roster_id,
            as_of=as_of,
            n_sims=n_sims,
            locked=locked,
            live=live,
            now=now,
            bench_aware=bench_aware,
            ledger=ledger,
            engine_version=engine_version,
        )
        return report

    if live and (problem := calendar.disagreement(conn, season, as_of)):
        return decline(problem)
    try:
        ctx = load_context(conn, season, params=params)
    except NoGamesYet as exc:
        return decline(f"insufficient history: {exc}")
    args = dict(
        n_sims=n_sims,
        n_paths=n_sims,
        locked=locked,
        live=live,
        now=now,
        ledger=ledger,
        engine_version=engine_version,
    )
    digest = build(ctx, roster_id, as_of, bench_aware=bench_aware, freeze=True, **args)
    if digest.note:
        digest.retrospective = not live
    if digest.frozen is None and digest.note:
        digest.frozen = archive.capture(
            conn,
            season,
            ctx.source.params,
            roster_id=roster_id,
            as_of=as_of,
            bench_aware=bench_aware,
            **args,
        )
    if shadow and not bench_aware and (digest.calls or digest.rules):
        try:
            digest.shadow = build(ctx, roster_id, as_of, bench_aware=True, freeze=False, **args)
        except Exception as exc:  # noqa: BLE001 - the shadow must never cost the digest
            digest.shadow_error = f"{type(exc).__name__}: {exc}"
    return digest


def lock_eligible(conn, week, roster_id, pid, game, before) -> Evidence:
    return eligibility(conn, week, roster_id, pid, game.day, game.score, before)


def _legacy_lock_eligible(conn, week, roster_id, pid, game, before):
    """Require a complete post-game reading matching this start.

    If there was a pre-tip poll, a benching or acquisition across the
    interval makes credit ambiguous even if the new lineup names him.
    """
    row = conn.execute(
        """SELECT n.tipoff_utc FROM box_scores b JOIN game_links g
        USING(sleeper_game_id) JOIN nba_schedule n USING(nba_game_id)
        WHERE b.sleeper_id=? AND b.game_date=? AND b.fantasy_week=?""",
        (pid, date_of(game.day), week),
    ).fetchone()
    tip = clock.aware_utc(row[0]) if row else None
    if tip is None or tip >= clock.utc(before):
        return False
    polls = conn.execute(
        """SELECT t.observed_at,t.poll_complete,m.is_starter,m.counted_points
        FROM weekly_matchup_teams t LEFT JOIN weekly_matchups m
        ON t.week=m.week AND t.roster_id=m.roster_id AND t.observed_at=m.observed_at
        AND m.sleeper_id=? WHERE t.week=? AND t.roster_id=? AND t.observed_at<?
        ORDER BY t.observed_at DESC""",
        (pid, week, roster_id, before),
    ).fetchall()
    if not polls or polls[0][0] < slate_final_at(game.day):
        return False
    latest = polls[0]
    if latest[3] is None or abs(latest[3] - game.score) > 0.005:
        return False
    for stamp, whole, started, _ in polls:
        if not whole or not started:
            return False
        if clock.utc(stamp) <= tip:
            return True
    return game.score != 0


def build(
    ctx: DigestContext,
    roster_id: int,
    as_of: str,
    *,
    n_sims: int = DEFAULT_PATHS,
    n_paths: int = DEFAULT_PATHS,
    seed: int = 20260815,
    freeze: bool | None = None,
    forward_nights: int = FORWARD_NIGHTS,
    locked: dict[str, float] | None = None,
    live: bool = False,
    now: datetime | None = None,
    bench_aware: bool = False,
    ledger: bool = False,
    engine_version: str = __version__,
) -> Digest:
    """Assemble the digest for the morning of ``as_of``.

    ``locked`` is the state the week is already in, as you know it. Left None it
    is **read from the matchup poll** (`lockin.state`): every closed-window lock,
    on both teams. It used to be reconstructed by replaying this engine's own
    policy through yesterday, which assumed last night's recommendations had
    been taken and then dropped them from the calls meant to deliver them
    (review finding 2). A printed recommendation is not evidence it was acted on.

    Without a usable poll, a live run abstains and asks for ``--locked``. A
    replay of a past date — where no poll from that morning exists — falls back
    to reconstructing the closed windows only, and says it is an assumption.

    ``live`` is a run for today: the player-to-team join reads today's rosters,
    and the run refuses to read a slate that has not finished. ``now`` is the
    moment of the run, which closes any call whose next tipoff has passed.

    ``bench_aware`` prices every call with the roster's bench in play: each
    branch fields the best lineup it can from the starters and the bench, and
    locking pins the player to his slot (`lockin.rollout.Bench`). Off, the
    calls are exactly as before.

    ``ledger`` reads banked state from the manager's answers (`lockin.ledger`)
    instead of the poll, which cannot show a lock. It applies to a live run, and
    to a replay of a morning whose live run read it (`ledger.replays_ledger`):
    a morning that ran on the poll replays on the poll. ``locked`` still
    overrides it. An earlier LOCK call with no answer is taken as not locked and
    is marked, as the poll path marks every repeat.
    """
    legacy = engine_version == "0.4.0"
    supplied = locked
    conn = ctx.conn
    if live and now is None:
        # One clock for every deadline in the run. Left None, the calls would
        # read the real clock while the run moment, and with it the bench's
        # tipoff checks, fell back to a replay's morning (review of PR #3).
        now = datetime.now(UTC)
    if live and (problem := calendar.disagreement(conn, ctx.season, as_of)):
        return abstain(conn, ctx.season, roster_id, as_of, problem)
    day = day_index(as_of)
    known_through = day - 1
    week = resolve_week(conn, ctx.season, as_of)
    if week is None:
        note = "no scheduled games on or after this date; the season is over"
        if calendar.opening_night(conn, ctx.season) is None:
            # Without the schedule a week is found from box scores dated on or
            # after this morning, which a season in progress does not have yet.
            note = (
                "no NBA schedule ingested, so this morning's week cannot be found."
                " Run `lockin ingest` without --skip-nba."
            )
        return Digest(
            as_of=as_of,
            week=0,
            roster_id=roster_id,
            opponent_roster_id=None,
            known_through=known_through,
            note=note,
        )

    evidence = None
    if live:
        evidence = stats_evidence(conn, week, known_through)
        reason = (
            slate_in_progress(as_of, now)
            or evidence.problem
            or partial_lineup(ctx, week, roster_id)
        )
        if reason:
            return abstain(conn, ctx.season, roster_id, as_of, reason)

    starters = ctx.lineup_ids(week, roster_id)
    if not starters:
        return Digest(
            as_of=as_of,
            week=week,
            roster_id=roster_id,
            opponent_roster_id=None,
            known_through=known_through,
            note=f"no starters recorded for roster {roster_id} in week {week}",
        )

    opponent_id = ctx.opponents.get((week, roster_id))
    names = player_names(conn, starters + ctx.lineup_ids(week, opponent_id or -1))

    mine_slate = week_slate(
        conn, ctx.panel, ctx.scores, ctx.season, week, starters, known_through, live=live
    )
    mine = mine_slate.games
    digest = Digest(
        as_of=as_of,
        week=week,
        roster_id=roster_id,
        opponent_roster_id=opponent_id,
        known_through=known_through,
        names=names,
        n_sims=n_sims,
        seed=seed,
        model=model_id(ctx, bench_aware=bench_aware, version=engine_version),
        retrospective=not live,
    )
    if evidence is not None:
        digest.ingest_run_id = evidence.run_id
        digest.stats_fetch_started_at = evidence.started_at
        digest.stats_fetch_finished_at = evidence.finished_at
    if opponent_id is None:
        # Weeks 23-24 drop eliminated teams and week 25 is unscored (§7.7).
        # Without an opponent there is no win probability to maximise, so there
        # is no recommendation to make rather than a worse one to invent. Live,
        # `partial_lineup` has already required this poll to be whole.
        poll = conn.execute(
            "SELECT matchup_id, observed_at FROM weekly_matchup_teams"
            " WHERE week = ? AND roster_id = ? ORDER BY observed_at DESC LIMIT 1",
            (week, roster_id),
        ).fetchone()
        digest.verified_no_matchup = bool(
            live
            and poll
            and poll["matchup_id"] is None
            and slate_final_at(known_through) <= poll["observed_at"] < run_moment(as_of, now)
        )
        if live and not digest.verified_no_matchup:
            digest.abstained = True
            digest.note = "opponent data missing; no verified no-matchup poll"
            return digest
        digest.poll_observed_at = poll["observed_at"] if poll else None
        digest.note = f"roster {roster_id} has no matchup in week {week}; nothing to decide"
        return digest
    theirs_slate = week_slate(
        conn,
        ctx.panel,
        ctx.scores,
        ctx.season,
        week,
        ctx.lineup_ids(week, opponent_id),
        known_through,
        live=live,
    )
    theirs = theirs_slate.games
    # Where Sleeper and the NBA disagree about a starter's week. Surfaced with the
    # other warnings — in the notification and on the page — not preferred silently.
    for pid, detail in mine_slate.warnings + theirs_slate.warnings:
        digest.warnings.append(
            Warning(
                sleeper_id=pid,
                name=names.get(pid, pid),
                kind="schedule disagreement",
                detail=detail,
                short="schedule? check",
            )
        )
    if not (mine_slate.scheduled and theirs_slate.scheduled):
        digest.warnings.append(
            Warning(
                sleeper_id="",
                name="schedule",
                kind="no schedule",
                detail="no NBA schedule ingested; the rest of the week was read from box scores",
                short="no NBA schedule",
            )
        )
    if not mine or not theirs:
        digest.note = f"week {week} has no countable games for one of the two teams"
        return digest

    if live and (reason := unfinished_slate(mine_slate, theirs_slate, as_of, now, names)):
        digest.note, digest.abstained = reason, True
        return digest

    reason = cold_start(ctx, mine, theirs, week, known_through, names)
    if reason:
        digest.note, digest.abstained = reason, True
        return digest

    rng = np.random.default_rng(seed)
    cache = SimulationCache(source=ctx.source, n_sims=n_sims, dnp_scale=ctx.dnp_scale)
    opponent_thresholds = {
        pid: greedy_thresholds(ctx.source, pid, theirs[pid], week, rng, n_paths) for pid in theirs
    }

    before = run_moment(as_of, now)
    opponent_state = infer_state(conn, week, opponent_id, theirs, known_through, before=before)
    opponent_known = opponent_state.banked if opponent_state.usable else None
    digest.opponent_state = SOURCE_INFERRED if opponent_known is not None else SOURCE_STAND_IN

    answered: dict[tuple[str, int], ledger_mod.Answer] = {}
    if locked is not None:
        # A banked score for someone who is not in the lineup would be added to
        # the total *and* leave him counted among the unlocked, double-counting
        # him and flattering every number downstream. Silence is the wrong
        # failure here: a typo'd id looks exactly like a comfortable lead.
        strangers = sorted(set(locked) - set(mine))
        if strangers:
            named = ", ".join(f"{names.get(s, s)} ({s})" for s in strangers)
            raise ValueError(
                f"locked contains players who are not week {week} starters"
                f" for roster {roster_id}: {named}"
            )
        digest.state_source = SOURCE_SUPPLIED
    elif ledger and (live or ledger_mod.replays_ledger(conn, roster_id, as_of, before=before)):
        # A replay reads the answers the live morning saw, cut at its real time.
        asked = before if live else ledger_mod.replay_moment(conn, roster_id, as_of)
        recorded = ledger_mod.state(conn, week, roster_id, mine, known_through, before=asked)
        digest.ledger_read_at = asked
        locked, digest.state_source = dict(recorded.banked), SOURCE_LEDGER
        answered = recorded.answers
        for pid, why, counted in recorded.problems:
            digest.warnings.append(
                Warning(
                    sleeper_id=pid,
                    name=names.get(pid, pid),
                    kind="lock record",
                    detail=(
                        f"{why}, as banked. Undo the wrong one on the advice page."
                        if counted
                        else f"{why}; not counted as banked. Undo it on the advice page."
                    ),
                    short="two locks recorded" if counted else "lock record unusable",
                )
            )
    else:
        state = infer_state(conn, week, roster_id, mine, known_through, before=before)
        if state.source == SOURCE_INFERRED and state.unresolved:
            unclear = ", ".join(sorted(names.get(p, p) for p in state.unresolved))
            digest.note = (
                f"lock state unclear: the latest poll matches none of the games for"
                f" {unclear}. Pass --locked with what you have banked."
            )
            digest.abstained = True
            return digest
        if state.source == SOURCE_INFERRED:
            locked, digest.state_source = dict(state.banked), SOURCE_INFERRED
            digest.poll_observed_at = state.poll_observed_at
            for pid in state.ambiguous:
                digest.warnings.append(
                    Warning(
                        sleeper_id=pid,
                        name=names.get(pid, pid),
                        kind="lock state ambiguous",
                        detail="his counted score matches his latest game and an earlier one;"
                        " if you locked the earlier one, ignore his call and pass --locked",
                        short="locked earlier? check",
                    )
                )
        elif live:
            digest.note = (
                f"lock state unknown: {state.reason}. Pass --locked with what you have"
                " banked, or run after the morning ingest."
            )
            digest.abstained = True
            return digest
        else:
            locked, _ = walk_locks(
                mine,
                theirs,
                opponent_thresholds,
                week,
                cache,
                rng,
                through_day=known_through,
            )
            digest.state_source = SOURCE_ASSUMED
    digest.banked = dict(locked)

    bench = (
        bench_for(ctx, week, roster_id, known_through, before=before, live=live)
        if bench_aware
        else None
    )
    if bench is not None:
        names.update(player_names(conn, list(bench.games)))
        digest.candidates = tuple(bench.games)

    # -- 1. calls on games whose lock window is still open ----------------
    # One per player, not one night per team (review finding 6): a player who
    # played Monday and next plays Thursday can still bank Monday on Wednesday,
    # whatever his teammates did on Tuesday. The window closes at his next tip.
    #
    # So Tuesday's digest called it too, and a lock made on Tuesday cannot show
    # in the poll before Thursday. The earlier call is named, not assumed taken:
    # assuming it would drop the call on the morning after a missed check-in.
    # A supplied state already says what was taken.
    said_lock = (
        {}
        if digest.state_source == SOURCE_SUPPLIED
        else runs.earlier_lock_calls(conn, roster_id, week, as_of, before)
    )
    if digest.state_source == SOURCE_LEDGER:
        # Answered either way, it is no longer a repeat to warn about: a LOCK
        # is banked above, and a PASS means this is simply tonight's call. A
        # PASS from before the latest earlier LOCK call answered an older one.
        said_lock = ledger_mod.unanswered(
            said_lock,
            answered,
            runs.earlier_lock_cutoffs(conn, roster_id, week, as_of, before),
        )
    if not legacy:
        banked_games = {}
        for (pid, game_day), answer in answered.items():
            if pid in locked and game_day <= known_through and answer.decision == ledger_mod.LOCK:
                banked_games[pid] = max(game_day, banked_games.get(pid, game_day))
        digest.decision_state = DecisionState([], banked_games, before)
    statuses = digest.decision_state.statuses if digest.decision_state else []
    candidates = []
    mine = dict(mine)
    for sleeper_id in mine if legacy else starters:
        if sleeper_id in locked:
            continue
        games = mine.get(sleeper_id, [])
        seen = [g for g in games if g.day <= known_through]
        ahead = [g for g in games if g.day > known_through]
        name = names.get(sleeper_id, sleeper_id)
        game = seen[-1] if seen else None
        if not game or not ahead or not game.played:
            if legacy:
                continue
            schedule_problem = (
                mine_slate.final_schedule_problem(
                    conn,
                    ctx.season,
                    week,
                    sleeper_id,
                    game.day if game else known_through,
                    known_through,
                    live=live,
                )
                if not ahead
                else None
            )
            if game and not ahead:
                proof = (
                    lock_eligible(conn, week, roster_id, sleeper_id, game, before)
                    if game.played
                    else Evidence("ineligible", "Player did not play.")
                )
                if live and game.played and proof.state == "ineligible":
                    # Keep the actual box score in the status. The credited
                    # score on the existing fixed lineup is zero.
                    mine[sleeper_id] = [
                        replace(g, played=False, score=0.0) if g == game else g for g in games
                    ]
            if schedule_problem:
                statuses.append(
                    Status(
                        sleeper_id,
                        name,
                        "check",
                        game.day if game else None,
                        game.score if game else None,
                        replace(proof, reason=f"{schedule_problem} {proof.reason}")
                        if game and game.played and proof.state == "ineligible"
                        else Evidence("unresolved", schedule_problem),
                    )
                )
            elif game and not ahead:
                statuses.append(
                    Status(
                        sleeper_id,
                        name,
                        "final" if game.played else "dnp",
                        game.day,
                        game.score,
                        proof,
                    )
                )
            else:
                reason = (
                    f"Next game {date_of(ahead[0].day)}."
                    if ahead
                    else "No completed or upcoming games in the schedule."
                )
                if game:
                    reason = f"DNP on {date_of(game.day)}. {reason}"
                statuses.append(
                    Status(sleeper_id, name, "pending", None, None, Evidence("pending", reason))
                )
            continue
        candidates.append((sleeper_id, name, game, ahead[0].day))

    for sleeper_id, name, game, next_day in candidates:
        expires = mine_slate.tipoff.get((sleeper_id, next_day))
        deadline = clock.aware_utc(expires)
        proof = (
            lock_eligible(conn, week, roster_id, sleeper_id, game, before)
            if live and not legacy
            else None
        )
        if live and deadline is None:
            digest.warnings.append(
                Warning(
                    sleeper_id,
                    name,
                    "unknown deadline",
                    "call suppressed: next tipoff is missing or is not a timezone-aware timestamp",
                    "tipoff unknown; no call",
                )
            )
            if proof:
                detail = Evidence(
                    proof.state,
                    f"Next tipoff is unknown. {proof.reason}",
                    proof.pre_tip,
                    proof.post_game,
                    proof.confirmation,
                )
                statuses.append(Status(sleeper_id, name, "check", game.day, game.score, detail))
            continue
        if (
            deadline is not None
            and (now is not None or live)
            and deadline <= (now or datetime.now(UTC))
        ):
            if proof:
                statuses.append(
                    Status(sleeper_id, name, "closed", game.day, game.score, proof, expires)
                )
            continue
        if live and (
            (legacy and not _legacy_lock_eligible(conn, week, roster_id, sleeper_id, game, before))
            or (proof and proof.state != "eligible")
        ):
            digest.warnings.append(
                Warning(
                    sleeper_id,
                    name,
                    "unknown lock eligibility",
                    "Start unverified. Check Sleeper before locking." if legacy else proof.reason,
                    "unverified · skip",
                )
            )
            if not proof:
                continue
            if proof.state != "ambiguous":
                statuses.append(
                    Status(sleeper_id, name, "check", game.day, game.score, proof, expires)
                )
                continue
        via: list[str] = []
        plans: list[Branches] = []
        call, break_even = decision_for(
            mine,
            theirs,
            opponent_thresholds,
            week,
            known_through,
            sleeper_id,
            game.score,
            locked,
            cache,
            rng,
            opponent_known=opponent_known,
            bench=bench,
            brought_in=via,
            plans=plans,
        )
        call = LockCall(
            sleeper_id=sleeper_id,
            name=names.get(sleeper_id, sleeper_id),
            day=game.day,
            score=game.score,
            lock=call.lock,
            p_win_lock=call.p_win_lock,
            p_win_pass=call.p_win_pass,
            break_even=float("inf") if call.close else break_even,
            close=call.close,
            paired_se=call.paired_se,
            points_delta=call.points_delta,
            expires_utc=expires,
            said_lock_on=said_lock.get((sleeper_id, game.day)),
            via=tuple(via),
            **pass_lineup(plans, bench),
        )
        if proof:
            comparison = None
            if proof.state == "ambiguous":
                comparison = dict(
                    action="LOCK" if call.lock else "PASS",
                    explanation=call.explanation,
                    break_even=call.break_even if np.isfinite(call.break_even) else None,
                    p_win_lock=call.p_win_lock,
                    p_win_pass=call.p_win_pass,
                    close=call.close,
                    paired_se=call.paired_se,
                    points_delta=call.points_delta,
                )
            statuses.append(
                Status(
                    sleeper_id,
                    name,
                    "check" if comparison else "call",
                    game.day,
                    game.score,
                    proof,
                    expires,
                    comparison,
                )
            )
            if comparison:
                continue
        digest.calls.append(call)
    digest.calls.sort(key=lambda c: -c.score)

    # -- 2. standing rules, tonight and the nights after -------------------
    nights = sorted(
        {g.day for pid, games in mine.items() if pid not in locked for g in games if g.day >= day}
    )[:forward_nights]
    for night in nights:
        rules = standing_thresholds(
            mine,
            theirs,
            opponent_thresholds,
            week,
            night,
            locked,
            cache,
            rng,
            known_through=known_through,
            opponent_known=opponent_known,
            bench=bench,
        )
        for sleeper_id, threshold in rules.items():
            if not legacy and live:
                tip = clock.aware_utc(mine_slate.tipoff.get((sleeper_id, night)))
                if tip is None or tip <= now:
                    continue
            if not np.isfinite(threshold):
                continue  # passing already wins every simulation: no score to name
            digest.rules.append(
                StandingRule(
                    sleeper_id=sleeper_id,
                    name=names.get(sleeper_id, sleeper_id),
                    night=night,
                    threshold=threshold,
                    p_clear=clearing_chance(
                        ctx,
                        sleeper_id,
                        mine[sleeper_id],
                        week,
                        known_through,
                        night,
                        threshold,
                        rng,
                    ),
                    idle_nights=sum(1 for n in nights if day <= n < night),
                    games_after=sum(1 for g in mine[sleeper_id] if g.day > night),
                )
            )

    # -- 3. where the matchup stands ---------------------------------------
    opponent = opponent_totals(
        theirs, opponent_thresholds, week, known_through, cache, rng, known=opponent_known
    )
    rows = {
        pid: cache.contribution(pid, games, week, rng, known_through=known_through)
        for pid, games in mine.items()
        if pid not in locked
    }
    extra = (
        bench_rows(
            cache, bench, mine, week, rng, known_through=known_through, start=known_through + 1
        )
        if bench is not None
        else {}
    )

    def forecast(bank: dict[str, float]) -> tuple[np.ndarray, Branches | None]:
        remaining = {pid: value for pid, value in rows.items() if pid not in bank}
        plan = (
            with_bench(bench, remaining, extra, list(bank), None, n_sims)
            if remaining and bench is not None
            else None
        )
        total = np.full(n_sims, sum(bank.values()), dtype=float)
        return (total + plan.passing if plan else sum(remaining.values(), total)), plan

    pass_total, _ = forecast(locked)
    digest.p_win_pass_all = win_probability(pass_total, opponent)
    recommended = locked | {c.sleeper_id: c.score for c in digest.calls if c.lock}
    my_total, plan = forecast(recommended)
    if plan is not None and bench is not None:
        # The totals above field the best lineup the bench allows. When that is
        # not the one on file, say so: the numbers assume a change only the
        # manager can make.
        out = [names.get(p, p) for p in plan.sent_out]
        for pid in plan.arriving:
            when = starts_from(bench, pid, known_through)
            digest.warnings.append(
                Warning(
                    sleeper_id=pid,
                    name=names.get(pid, pid),
                    kind="bench assumption",
                    detail=f"the projection and P(win) assume he starts from {when}"
                    + (f", in place of {', '.join(out)}" if out else ""),
                    short="assumed to start",
                )
            )
    digest.p_win = win_probability(my_total, opponent)
    digest.my_total = float(my_total.mean())
    digest.opponent_total = float(opponent.mean())
    margin = my_total - opponent
    digest.margin = {f"q{int(q * 100):02d}": float(np.quantile(margin, q)) for q in (0.1, 0.5, 0.9)}

    # -- 4. warnings --------------------------------------------------------
    if live:
        from lockin.ingest.sleeper import designations_as_of

        tags = designations_as_of(conn, before) or {}
        for pid in starters:
            if (
                pid in tags
                and pid not in recommended
                and any(g.day == day for g in mine.get(pid, []))
            ):
                digest.warnings.append(
                    Warning(
                        pid,
                        names.get(pid, pid),
                        "injury designation",
                        f"{tags[pid]} for today's game. Check availability before tip.",
                        f"{tags[pid]} · check",
                    )
                )
    digest.warnings += durability_warnings(
        ctx, mine, recommended, week, known_through, names, cache
    )
    if freeze is True or (freeze is None and live):
        digest.frozen = archive.capture(
            conn,
            ctx.season,
            ctx.source.params,
            roster_id=roster_id,
            as_of=as_of,
            n_sims=n_sims,
            n_paths=n_paths,
            seed=seed,
            forward_nights=forward_nights,
            locked=supplied,
            live=live,
            now=now,
            bench_aware=bench_aware,
            ledger=ledger,
            engine_version=engine_version,
        )
    return digest


# --------------------------------------------------------------------- rendering

WIDTH = 44
"""Characters. A push notification on a phone wraps past roughly this, and a
wrapped table is an unreadable table — which would fail the phase's exit
criterion however correct the numbers behind it were."""


def _short(name: str, width: int) -> str:
    """ "Karl-Anthony Towns" -> "K-A Towns". Surname is what identifies him."""
    if len(name) <= width:
        return name
    first, _, last = name.rpartition(" ")
    if not first:
        return name[:width]
    initials = "-".join(part[0] for part in first.replace("-", " ").split())
    return f"{initials} {last}"[:width]


def deadline_day(tipoff_utc: str | None) -> str | None:
    """The local date a window closes on, for grouping."""
    if clock.aware_utc(tipoff_utc) is None:
        return None
    return clock.utc(tipoff_utc).astimezone(clock.zone()).date().isoformat()


def deadline_label(tipoff_utc: str) -> str:
    """ "THU 7:30PM" — in the schedule's timezone, which is the one on the TV."""
    local = datetime.fromisoformat(tipoff_utc.replace("Z", "+00:00")).astimezone(clock.zone())
    return local.strftime("%a %-d %b at %-I:%M %p %Z")


def names_of(digest: Digest, sleeper_id: str) -> str:
    return digest.names.get(sleeper_id, sleeper_id)


def render(digest: Digest, *, compact: bool = False) -> str:
    """The digest as text, in the order §11 asks for it.

    Ordering is the whole design. What must happen *before tonight's tip* comes
    with the plan's win estimate and pass-all comparison. Group calls by deadline
    and keep the fallback standing rules available for a missed check-in.
    """
    day_name = datetime.fromordinal(digest.as_of_day).strftime("%a %-d %b")
    out = [f"LOCK-IN  {day_name}  wk {digest.week}"]
    if digest.retrospective:
        out.append("HISTORICAL REPLAY — not live advice")
        if digest.frozen is not None or digest.run_id is None:
            out.append("Date reconstruction uses revised inputs.")
    if digest.note:
        out.extend(textwrap.wrap(digest.note, WIDTH))
        return "\n".join(out)

    banked = sum(digest.banked.values())
    out.append(
        f"roster {digest.roster_id} v {digest.opponent_roster_id}   P(win) {digest.p_win:.1%}"
    )

    if digest.p_win_pass_all is not None:
        out.append(f"Recommended plan · pass all {digest.p_win_pass_all:.1%}")
    if digest.decision_state and digest.decision_state.forecast_assumption:
        out.extend(textwrap.wrap(digest.decision_state.forecast_assumption, WIDTH))
    if digest.p_win == 0:
        out.append("No simulated wins or ties.")
        out.append("Elimination is unproven.")

    # Grouped by the day each window closes — his next tip — under that day's
    # earliest tip. A phone line has no room for a time per player, and a
    # deadline stated early is one that is met; the exact one is on the page.
    by_day: dict[str | None, list[LockCall]] = defaultdict(list)
    for call in digest.calls:
        by_day[deadline_day(call.expires_utc)].append(call)
    for key in sorted(by_day, key=lambda d: (d is None, d or "")):
        calls = by_day[key]
        if key is None:
            night = datetime.fromordinal(calls[0].day).strftime("%a")
            out.append(f"\nLAST NIGHT ({night}) — deadline unknown")
            out.append("Historical advice; unavailable live")
        else:
            first = min(c.expires_utc for c in calls if c.expires_utc)
            local = clock.utc(first).astimezone(clock.zone())
            out.append(f"\nBEFORE {local.strftime('%a %-I:%M%p').upper()} TIP — lock or pass")
        for call in calls:
            verb = "LOCK" if call.lock else "PASS"
            need = (
                "ride" if not np.isfinite(call.break_even) else f"score {call.break_even:g} or more"
            )
            out.append(f"  {verb}  {_short(call.name, 18):<18}{call.score:>6.1f}")
            out.append(f"        {date_of(call.day)} game")
            if call.expires_utc:
                out.append(f"        Before {deadline_label(call.expires_utc)}")
            if call.close:
                out.append("        Close · win edge unresolved")
                out.append(
                    f"        Lock {call.points_delta:+.1f} expected pts"
                    if call.points_delta
                    else "        Points tied · stay flexible"
                )
            else:
                out.append(f"        Break-even {need}" if need != "ride" else "        Ride")
            if call.via:
                # The two modeled lineups, as they are: the pass lineup to field,
                # and who of it the lock lineup leaves out. Never "locking rules
                # him out": the lock lineup is the solver's pick, not the only one.
                short = lambda ps: ", ".join(_short(names_of(digest, p), 16) for p in ps)  # noqa: E731
                out.append(f"        pass: start {short(call.bench_in or call.via)}")
                if call.bench_out:
                    out.append(f"        and bench {short(call.bench_out)}")
                out.append(f"        lock lineup sits {short(call.via)}")
            if call.said_lock_on:
                said = datetime.fromisoformat(call.said_lock_on).strftime("%a")
                if digest.state_source == SOURCE_LEDGER:
                    out.append(f"        {said} said LOCK; not recorded")
                else:
                    out.append(f"        {said} said LOCK; ignore if you locked")

    if digest.decision_state:
        for kind, heading in (
            ({"check", "closed"}, "CHECK IN SLEEPER"),
            ({"final", "dnp"}, "FINAL SCORES"),
            ({"pending"}, "OTHER STARTERS"),
        ):
            statuses = [s for s in digest.decision_state.statuses if s.kind in kind]
            if statuses:
                out.append(f"\n{heading}")
                for status in statuses:
                    message = status.message(actionable=not digest.retrospective)
                    out.extend(
                        textwrap.wrap(
                            f"{status.name} · {message}",
                            WIDTH,
                            subsequent_indent="  ",
                        )
                    )
    if digest.banked or not compact:
        out.append(f"\nBANKED {banked:.1f} across {len(digest.banked)} of 6")
        if digest.decision_state:
            for player, game_day in digest.decision_state.banked_games.items():
                out.append(
                    f"  {_short(names_of(digest, player), 22)}"
                    f" {digest.banked[player]:g} · {date_of(game_day)}"
                )

    by_night: dict[int, list[StandingRule]] = defaultdict(list)
    for rule in digest.rules:
        by_night[rule.night].append(rule)
    for night in sorted(by_night):
        label = datetime.fromordinal(night).strftime("%a %-d")
        when = "TONIGHT" if night == digest.as_of_day else f"{label.upper()}"
        idle = by_night[night][0].idle_nights
        suffix = f" ({idle} idle)" if idle else ""
        out.append(f"\n{when} — UPCOMING GAME ONLY{suffix}")
        for rule in sorted(by_night[night], key=lambda r: -r.threshold):
            chance = "" if np.isnan(rule.p_clear) else f"  {rule.p_clear:.0%}"
            out.append(f"  {_short(rule.name, 20)}{chance}")
            out.append(f"    Lock at score {rule.threshold:g} or more")
            if any(c.sleeper_id == rule.sleeper_id and c.lock for c in digest.calls) or (
                digest.decision_state
                and any(
                    status.sleeper_id == rule.sleeper_id
                    and status.comparison
                    and status.comparison["action"] == "LOCK"
                    for status in digest.decision_state.statuses
                )
            ):
                out.append("    If you leave the current game unlocked")

    if digest.warnings:
        out.append("\nWATCH")
        for warn in digest.warnings:
            out.extend(
                textwrap.wrap(
                    f"  {_short(warn.name, 20)} — {warn.short}", WIDTH, subsequent_indent="    "
                )
            )

    if not compact:
        out.append(
            f"\nPROJECTED {digest.my_total:.0f} v {digest.opponent_total:.0f}"
            f"\nmargin p10/p50/p90"
            f"  {digest.margin['q10']:+.0f} / {digest.margin['q50']:+.0f}"
            f" / {digest.margin['q90']:+.0f}"
        )
        # The calls say what to do; this says what the totals above do not know.
        if repeats := [_short(c.name, 20) for c in digest.calls if c.said_lock_on]:
            *rest, last = repeats
            who, verb = (f"{', '.join(rest)} and {last}", "count") if rest else (last, "counts")
            out.append("")
            out.extend(
                textwrap.wrap(
                    (
                        f"No answer is recorded for an earlier LOCK, so {who} {verb}"
                        " as unlocked in every number here. Tap Locked on the page"
                        " if you took it."
                    )
                    if digest.state_source == SOURCE_LEDGER
                    else "A lock shows in the poll only once he has played again, so"
                    f" {who} {verb} as unlocked in every number here.",
                    WIDTH,
                )
            )
        out.append(
            "\nForward nights assume you act on none of"
            "\nthe nights in between (§7.2) — the point"
            "\nis to survive a missed check-in."
        )
    return "\n".join(out)


# ------------------------------------------------------------------- persistence


def persist(
    conn: sqlite3.Connection,
    digest: Digest,
    *,
    state_supplied: bool = False,
    now: datetime | None = None,
) -> int:
    """Write the digest: one immutable run, and every row it produced.

    **Inserted, never replaced.** `generated_at` used to resolve to the second
    and every write was INSERT OR REPLACE, so two runs for one roster inside a
    second overwrote each other's header and kept each other's stale rows — a
    page could then show half of each (review finding 12). Every run now has
    its own `run_id`, its rows are keyed to it, and a collision is an error
    rather than a merge.

    Enough is kept to audit a call later without recomputing it — which §20
    says would give a different answer and §12 says the inputs no longer
    support: where the banked state came from and what it was, per player; the
    poll and the ingest it read, and how old the schedule and designations were;
    the simulation count, seed and model; and the warnings the notification
    carried.

    Written even when there are no calls — "no matchup this week" and "no
    advice today, and why" are real answers, and a page that showed nothing at
    all would be indistinguishable from a cron that never ran.

    ``now`` stamps the run; the clock by default. A rehearsal passes its
    synthetic morning, so `lockin shadow` can tell a run made that morning from
    a replay made afterwards.
    """
    digest.run_id = run_id = uuid.uuid4().hex
    generated_at = (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="microseconds")
    conn.execute(
        """
        INSERT INTO digest_runs
            (generated_at, roster_id, as_of, week, opponent_roster_id, p_win,
             projected, opponent_projected, margin_p10, margin_p50, margin_p90,
             banked_total, banked_slots, state_supplied, last_ingest_at, note,
             run_id, state_source, opponent_state, poll_observed_at, ingest_run_id,
             n_sims, seed, model, abstained, schedule_at, status_at,
             stats_fetch_started_at, stats_fetch_finished_at, verified_no_matchup, retrospective,
             ledger_read_at, p_win_pass_all)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            generated_at,
            digest.roster_id,
            digest.as_of,
            digest.week,
            digest.opponent_roster_id,
            digest.p_win,
            digest.my_total,
            digest.opponent_total,
            digest.margin.get("q10"),
            digest.margin.get("q50"),
            digest.margin.get("q90"),
            sum(digest.banked.values()),
            len(digest.banked),
            int(state_supplied or digest.state_source == SOURCE_SUPPLIED),
            digest.stats_fetch_finished_at,
            digest.note,
            run_id,
            digest.state_source,
            digest.opponent_state,
            digest.poll_observed_at,
            digest.ingest_run_id,
            digest.n_sims,
            digest.seed,
            digest.model,
            int(digest.abstained),
            runs.schedule_fetched_at(conn),
            runs.designations_read_at(conn),
            digest.stats_fetch_started_at,
            digest.stats_fetch_finished_at,
            digest.verified_no_matchup,
            int(digest.retrospective),
            digest.ledger_read_at,
            digest.p_win_pass_all,
        ),
    )

    def finite(x: float) -> float | None:
        return x if np.isfinite(x) else None

    rows = [
        (
            generated_at,
            digest.week,
            digest.roster_id,
            call.sleeper_id,
            "LOCK" if call.lock else "PASS",
            call.day,
            finite(call.break_even),
            call.p_win_lock,
            call.p_win_pass,
            call.p_win_lock - call.p_win_pass,
            f"{call.name} scored {call.score:.1f} on {date_of(call.day)};"
            + " "
            + call.explanation
            + swap_text(digest, call),
            run_id,
            call.expires_utc,
            None,
            None,
            int(call.close),
            call.paired_se,
            call.points_delta,
            call.score,
        )
        for call in digest.calls
    ] + [
        (
            generated_at,
            digest.week,
            digest.roster_id,
            rule.sleeper_id,
            "THRESHOLD",
            rule.night,
            rule.threshold,
            None,
            None,
            None,
            f"{rule.name}: lock on {date_of(rule.night)} if he scores"
            f" {rule.threshold:g} or more ({rule.idle_nights} idle night(s) assumed, §7.2)",
            run_id,
            None,
            finite(rule.p_clear),
            rule.games_after,
            None,
            None,
            None,
            None,
        )
        for rule in digest.rules
    ]
    conn.executemany(
        """
        INSERT INTO recommendations
            (generated_at, week, roster_id, sleeper_id, action, for_day, threshold,
             ev_lock, ev_pass, win_prob_delta, rationale, run_id, expires_utc,
             p_clear, games_after, close_call, paired_se, points_delta, score)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.executemany(
        "INSERT INTO digest_banked (run_id, sleeper_id, score) VALUES (?, ?, ?)",
        [(run_id, pid, score) for pid, score in digest.banked.items()],
    )
    # One row per (player, kind), the table's key. A second warning under the
    # same key used to abort the whole insert — run header, calls and all — so
    # the first is kept and the repeat dropped.
    warnings: dict[tuple[str, str], Warning] = {}
    for w in digest.warnings:
        warnings.setdefault((w.sleeper_id, w.kind), w)
    conn.executemany(
        "INSERT INTO digest_warnings (run_id, sleeper_id, kind, detail, short)"
        " VALUES (?, ?, ?, ?, ?)",
        [(run_id, w.sleeper_id, w.kind, w.detail, w.short) for w in warnings.values()],
    )
    if digest.decision_state is not None:
        conn.execute(
            "INSERT INTO digest_decision_state VALUES (?,?)",
            (run_id, json.dumps(asdict(digest.decision_state), allow_nan=False)),
        )
    if digest.frozen:
        digest.frozen.save(conn, digest)
    persist_shadow(conn, run_id, digest)
    return len(rows)


def persist_shadow(conn: sqlite3.Connection, run_id: str, digest: Digest) -> None:
    """Record the bench-aware shadow of run ``run_id``, if one was attempted."""
    shadow = digest.shadow
    if shadow is None and digest.shadow_error is None:
        return
    if shadow is None:
        conn.execute(
            "INSERT INTO bench_shadow_runs (run_id, error) VALUES (?, ?)",
            (run_id, digest.shadow_error),
        )
        return
    conn.execute(
        "INSERT INTO bench_shadow_runs (run_id, model, p_win, projected, candidates)"
        " VALUES (?, ?, ?, ?, ?)",
        (run_id, shadow.model, shadow.p_win, shadow.my_total, json.dumps(shadow.candidates)),
    )

    def finite(x: float) -> float | None:
        return x if np.isfinite(x) else None

    conn.executemany(
        "INSERT INTO bench_shadow (run_id, sleeper_id, action, for_day, score, threshold,"
        " p_win_lock, p_win_pass, via, bench_in, bench_out)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                run_id,
                c.sleeper_id,
                "LOCK" if c.lock else "PASS",
                c.day,
                c.score,
                finite(c.break_even),
                c.p_win_lock,
                c.p_win_pass,
                json.dumps(c.via),
                json.dumps(c.bench_in),
                json.dumps(c.bench_out),
            )
            for c in shadow.calls
        ]
        + [
            (
                run_id,
                r.sleeper_id,
                "THRESHOLD",
                r.night,
                None,
                r.threshold,
                None,
                None,
                None,
                None,
                None,
            )
            for r in shadow.rules
        ],
    )


def pass_lineup(plans: list[Branches], bench: Bench | None) -> dict[str, tuple]:
    """A call's ``bench_in``, ``bench_out`` and ``moves``: the pass lineup's
    changes against the current slots.

    Kept whether or not passing is what makes them possible, so with ``via``
    empty too: ``p_win_pass`` assumes that lineup either way, and the shadow
    row is how it can be reconstructed later.
    """
    if not plans or bench is None:
        return {}
    plan = plans[0]
    return {
        "bench_in": plan.arriving,
        "bench_out": plan.sent_out,
        "moves": plan.moves(bench.slot_of),
    }


def swap_text(digest: Digest, call: LockCall) -> str:
    """The two modeled lineups behind a call that turned on the bench; "" otherwise.

    "; the pass lineup starts X, Z in place of Y, W; the lock lineup leaves X
    on the bench". It describes what the solver chose for each branch and
    claims nothing more. Saying passing "lets you" start X, or that locking
    "rules him out", would overstate it: the lock lineup is one legal choice,
    and with two equal guards X could start there too. Who goes out is read
    from the lineup the model fielded (``bench_out``), never assumed to be the
    player deciding.
    """
    if not call.via:
        return ""
    names = lambda ps: ", ".join(names_of(digest, p) for p in ps)  # noqa: E731
    text = "; the pass lineup starts " + names(call.bench_in or call.via)
    if call.bench_out:
        text += " in place of " + names(call.bench_out)
    return text + "; the lock lineup leaves " + names(call.via) + " on the bench"


def render_shadow(digest: Digest) -> str | None:
    """One line per call the bench-aware shadow would make differently.

    For the log, not the notification: the shadow is evidence being collected,
    not advice.
    """
    if digest.shadow_error:
        return f"bench shadow failed: {digest.shadow_error}"
    shadow = digest.shadow
    if shadow is None:
        return None
    live = {(c.sleeper_id, c.day): c for c in digest.calls}
    lines = []
    for c in shadow.calls:
        was = live.get((c.sleeper_id, c.day))
        if was is None or was.lock == c.lock:
            continue
        line = f"  {c.name}: {'LOCK' if was.lock else 'PASS'} -> {'LOCK' if c.lock else 'PASS'}"
        if c.via:
            line += " (" + swap_text(shadow, c).removeprefix("; ") + ")"
        lines.append(line)
    pool = ", ".join(names_of(shadow, p) for p in shadow.candidates) or "none"
    odds = "" if shadow.p_win is None else f"P(win) {shadow.p_win:.0%}, "
    head = f"bench shadow: {odds}regulars on the bench: {pool}"
    return "\n".join([head, *(lines or ["  every call agrees"])])


def material_change(conn, report, now):
    """New actionable calls or new availability risks since today's last run."""
    previous = conn.execute(
        """SELECT run_id FROM digest_runs WHERE as_of=? AND roster_id=?
        AND NOT coalesce(retrospective,0) AND p_win IS NOT NULL ORDER BY generated_at DESC
        LIMIT 1""",
        (report.as_of, report.roster_id),
    ).fetchone()
    if previous is None or report.note:
        return False
    prior = {
        (p, d): a
        for p, d, a in conn.execute(
            "SELECT sleeper_id,for_day,action FROM recommendations WHERE run_id=?", (previous[0],)
        )
    }
    for c in report.calls:
        tip = clock.aware_utc(c.expires_utc)
        old = prior.get((c.sleeper_id, c.day))
        if tip and tip > now and ((old == "LOCK") != c.lock):
            return True
    if report.decision_state:
        row = conn.execute(
            "SELECT payload FROM digest_decision_state WHERE run_id=?", (previous[0],)
        ).fetchone()
        prior_state = DecisionState.from_dict(json.loads(row[0])) if row else DecisionState([], {})

        def visible(state):
            return {
                (s.sleeper_id, s.day, s.kind): (
                    s.score,
                    s.evidence.state,
                    s.evidence.reason,
                    s.expires_utc,
                    (s.comparison or {}).get("action"),
                )
                for s in state.statuses
                if s.kind in {"check", "final", "dnp"}
                and (not clock.aware_utc(s.expires_utc) or clock.utc(s.expires_utc) > now)
            }

        if visible(prior_state) != visible(report.decision_state):
            return True
    risks = {
        (p, k): s
        for p, k, s in conn.execute(
            "SELECT sleeper_id,kind,short FROM digest_warnings WHERE run_id=?", (previous[0],)
        )
    }
    return any(
        w.kind in ("final-game DNP risk", "injury designation")
        and (
            (w.sleeper_id, w.kind) not in risks
            or (
                w.kind == "injury designation"
                and w.short != risks[w.sleeper_id, w.kind]
                and w.short.lower().startswith(("out", "doubtful", "ir", "suspended"))
            )
        )
        for w in report.warnings
    )
