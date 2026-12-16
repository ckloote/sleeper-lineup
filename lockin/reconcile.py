"""Phase 0 reconciliation report.

The architecture doc asks for a report that "flags unmapped rostered players"
because a silent ID or coverage gap produces confident wrong recommendations.
This is that report, extended to the rest of the Phase 0 exit criteria.

Read-only. Every check returns a Check so the CLI can render it and tests can
assert on it.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from lockin import calendar
from lockin.store import identity, snapshots

EXPECTED_WEEKS = set(range(1, 26))
GAME_LINK_THRESHOLD = 0.99

# A fixture's state, falling back to `occurred` for rows written before `state`.
STATE = "COALESCE(state, CASE occurred WHEN 1 THEN 'final' WHEN 0 THEN 'postponed' END)"


def season_progress(conn: sqlite3.Connection) -> tuple[int, int | None, bool]:
    """(first matchup week, current week, complete) from the league payload.

    Historical gates and live-readiness gates differ in one number: how many
    weeks should exist. On a finished season it is all 25. On day one it is the
    one being played, and demanding 25 made the checklist's own gate
    unpassable (review finding 11). No league payload — a test database, or one
    ingested before the league was — is treated as historical.
    """
    try:
        league = identity.league_payload(conn)
    except (RuntimeError, identity.IdentityMismatch):
        return min(EXPECTED_WEEKS), None, True
    settings = league.get("settings") or {}
    start = settings.get("start_week", min(EXPECTED_WEEKS))
    if not isinstance(start, int) or start not in EXPECTED_WEEKS:
        start = min(EXPECTED_WEEKS)
    leg = settings.get("leg")
    complete = league.get("status") == "complete" or not isinstance(leg, int)
    # `leg` can lag the configured start week while a league is pre-draft or
    # rolling over on Monday. The first configured matchup week is still the
    # relevant week for the live readiness checks.
    current = max(leg, start) if isinstance(leg, int) else None
    return start, current, complete


def completed_weeks(conn: sqlite3.Connection) -> set[int]:
    """Weeks that must be fully ingested: all of them, or those before this one."""
    start, leg, complete = season_progress(conn)
    if complete:
        return {w for w in EXPECTED_WEEKS if w >= start}
    if leg is None:
        return set()
    return {w for w in EXPECTED_WEEKS if start <= w < leg}


def started_weeks(conn: sqlite3.Connection) -> set[int]:
    """Weeks with matchups by now: every completed week, and the current one."""
    start, leg, complete = season_progress(conn)
    if complete:
        return {w for w in EXPECTED_WEEKS if w >= start}
    if leg is None:
        return set()
    return {w for w in EXPECTED_WEEKS if start <= w <= leg}


@dataclass
class Check:
    name: str
    passed: bool
    detail: str
    offenders: list[str] = field(default_factory=list)


def check_weeks_present(conn: sqlite3.Connection, season: str) -> Check:
    expected = completed_weeks(conn)
    weeks = {
        r["fantasy_week"]
        for r in conn.execute(
            "SELECT DISTINCT fantasy_week FROM box_scores WHERE season = ?", (season,)
        )
    }
    missing = sorted(expected - weeks)
    scope = "all 25 fantasy weeks" if expected == EXPECTED_WEEKS else "every completed week"
    return Check(
        name=f"{scope} ingested",
        passed=not missing,
        detail=f"{len(weeks & expected)}/{len(expected)} weeks present"
        + (f", missing {missing}" if missing else ""),
    )


def check_matchups_present(conn: sqlite3.Connection) -> Check:
    expected = started_weeks(conn)
    weeks = {r["week"] for r in conn.execute("SELECT DISTINCT week FROM weekly_matchups_latest")}
    missing = sorted(expected - weeks)
    scope = "all 25 weeks" if expected == EXPECTED_WEEKS else "every week so far"
    return Check(
        name=f"{scope} of matchups ingested",
        passed=not missing,
        detail=f"{len(weeks & expected)}/{len(expected)} weeks present"
        + (f", missing {missing}" if missing else ""),
    )


def check_starter_coverage(conn: sqlite3.Connection, season: str) -> Check:
    """Every started player-week must have box-score rows, or be a genuine no-games week.

    A starter with no scheduled game scores 0.0 and cannot be locked, so the
    distinction between "we failed to ingest him" and "his team was idle" is
    exactly the distinction that matters.
    """
    weeks = sorted(completed_weeks(conn))
    marks = ",".join("?" * len(weeks)) or "NULL"
    # Completed weeks only. Mid-week, a starter whose team has not played yet
    # has no rows for a reason, and the schedule — not the box scores — is what
    # knows his games (lockin/slate.py).
    rows = conn.execute(
        f"""
        SELECT m.week, m.roster_id, m.sleeper_id,
               COALESCE(p.full_name, '?') AS name,
               (SELECT COUNT(*) FROM box_scores b
                 WHERE b.sleeper_id = m.sleeper_id
                   AND b.fantasy_week = m.week
                   AND b.season = ?) AS n_games
          FROM weekly_matchups_latest m
          LEFT JOIN players p ON p.sleeper_id = m.sleeper_id
         WHERE m.is_starter = 1 AND m.week IN ({marks})
         GROUP BY m.week, m.roster_id, m.sleeper_id
        """,
        (season, *weeks),
    ).fetchall()

    total = len(rows)
    gaps = [r for r in rows if r["n_games"] == 0]
    offenders = [
        f"week {r['week']} roster {r['roster_id']} {r['name']} ({r['sleeper_id']})"
        for r in gaps[:20]
    ]
    return Check(
        name="every started player-week has box-score rows",
        passed=not gaps,
        detail=f"{total - len(gaps)}/{total} starter player-weeks covered"
        + (f", {len(gaps)} with no scheduled games" if gaps else ""),
        offenders=offenders,
    )


def check_game_links(conn: sqlite3.Connection) -> Check:
    """Link rate over fixtures that actually happened.

    Postponed fixtures are excluded rather than counted as failures: the NBA
    schedule files a moved game under its new date, so a postponed fixture has
    no counterpart on its old one by construction. Games not played yet are not
    in the denominator either — and a season with none played yet has nothing to
    link, which is a pass, not a 0% link rate.
    """
    real = f"{STATE} = 'final' AND COALESCE(is_exhibition, 0) = 0"
    total = conn.execute(f"SELECT COUNT(*) c FROM game_links WHERE {real}").fetchone()["c"]
    linked = conn.execute(
        f"SELECT COUNT(*) c FROM game_links WHERE {real} AND nba_game_id IS NOT NULL"
    ).fetchone()["c"]
    offenders = [
        f"{r['game_date']} {r['team_a']}/{r['team_b']} ({r['sleeper_game_id']})"
        for r in conn.execute(
            f"SELECT * FROM game_links WHERE {real} AND nba_game_id IS NULL"
            " ORDER BY game_date LIMIT 20"
        )
    ]
    if not total:
        return Check(
            name=f"played fixtures link to NBA schedule (>={GAME_LINK_THRESHOLD:.0%})",
            passed=True,
            detail="no fixtures played yet",
        )
    rate = linked / total
    return Check(
        name=f"played fixtures link to NBA schedule (>={GAME_LINK_THRESHOLD:.0%})",
        passed=rate >= GAME_LINK_THRESHOLD,
        detail=f"{linked}/{total} linked ({rate:.2%})",
        offenders=offenders,
    )


def check_postponements(conn: sqlite3.Connection) -> Check:
    """Every fixture's evidence agrees with itself.

    Two ways it can fail. A fixture in state ``unknown`` is due or NBA-final
    with nobody's stat line: usually an incomplete Sleeper feed, and the lock
    engine would read every player in it as a DNP. And a fixture called
    postponed that the NBA still has a game for means the team-pair join, or
    the ingest, is wrong.
    """
    unknown = conn.execute(
        f"SELECT * FROM game_links WHERE {STATE} = 'unknown' ORDER BY game_date"
    ).fetchall()
    contradicted = conn.execute(
        f"SELECT * FROM game_links WHERE {STATE} = 'postponed' AND nba_game_id IS NOT NULL"
    ).fetchall()
    counts = dict(conn.execute(f"SELECT {STATE}, COUNT(*) FROM game_links GROUP BY 1").fetchall())
    return Check(
        name="every fixture is final, scheduled or genuinely postponed",
        passed=not unknown and not contradicted,
        detail=f"{counts.get('postponed', 0)} postponed, {counts.get('scheduled', 0)} scheduled,"
        f" {len(unknown)} unknown, {len(contradicted)} disagreeing with the NBA",
        offenders=[
            f"{r['game_date']} {r['team_a']}/{r['team_b']} unknown: no stat lines, but due"
            for r in unknown[:10]
        ]
        + [
            f"{r['game_date']} {r['team_a']}/{r['team_b']} has NBA game {r['nba_game_id']}"
            for r in contradicted[:10]
        ],
    )


def check_player_coverage(conn: sqlite3.Connection) -> Check:
    """Any player who appears in a lineup but not in the player table."""
    rows = conn.execute(
        """
        SELECT DISTINCT m.sleeper_id
          FROM weekly_matchups_latest m
          LEFT JOIN players p ON p.sleeper_id = m.sleeper_id
         WHERE p.sleeper_id IS NULL
        """
    ).fetchall()
    return Check(
        name="every rostered player resolves in the player table",
        passed=not rows,
        detail=f"{len(rows)} unresolved" if rows else "all resolved",
        offenders=[r["sleeper_id"] for r in rows[:20]],
    )


def check_exhibitions(conn: sqlite3.Connection) -> Check:
    """Surface non-NBA fixtures so they are never silently scored.

    Advisory: finding the All-Star Game here is the expected, correct outcome.
    The check exists so that a NEW kind of exhibition (or a tricode change that
    makes a real team look fake) shows up as something a human looks at rather
    than as silently dropped games.
    """
    rows = conn.execute(
        "SELECT * FROM game_links WHERE is_exhibition = 1 ORDER BY game_date"
    ).fetchall()
    return Check(
        name="non-NBA fixtures identified and excluded from scoring",
        passed=True,
        detail=f"{len(rows)} exhibition fixture(s)",
        offenders=[f"{r['game_date']} {r['team_a']}/{r['team_b']}" for r in rows[:20]],
    )


def check_team_rows(conn: sqlite3.Connection) -> Check:
    """Rows classified as team aggregates must actually look like teams.

    `is_team_row` is set by "the id does not resolve in `players`", which is
    self-maintaining but would also silently reclassify a real player who went
    missing from the player table. Asserting that every such row carries the
    TEAM_ prefix turns that failure mode into a visible one.
    """
    strays = conn.execute(
        "SELECT DISTINCT sleeper_id FROM box_scores"
        " WHERE is_team_row = 1 AND sleeper_id NOT LIKE 'TEAM_%'"
    ).fetchall()
    n_team = conn.execute("SELECT COUNT(*) c FROM box_scores WHERE is_team_row = 1").fetchone()["c"]
    return Check(
        name="team-aggregate rows are identified and excluded from scoring",
        passed=not strays,
        detail=f"{n_team} team-aggregate rows, {len(strays)} unrecognised",
        offenders=[r["sleeper_id"] for r in strays[:20]],
    )


def check_snapshot_drift(season: str, snapshot_root: Path) -> Check:
    """Count reversions too. Never compare in-progress readings with final scores."""
    from collections import defaultdict

    details = []
    varied = flips = covered = measured = 0
    for week in sorted(EXPECTED_WEEKS):
        paths = snapshots.final_snapshots(snapshot_root, snapshots.MATCHUPS, season, week)
        if not paths:
            continue
        covered += 1
        starters = defaultdict(list)
        winners = defaultdict(set)
        rosters = set()
        for path in paths:
            payload = snapshots.load_snapshot(path)
            values = snapshots.counted_values(payload)
            rosters.add(frozenset(values))
            for key, value in values.items():
                if value is not None:
                    starters[key].append(value)
            pairs = defaultdict(list)
            for team in payload:
                if team.get("matchup_id") is not None and team.get("points") is not None:
                    pairs[team["matchup_id"]].append((team["roster_id"], team["points"]))
            for teams in pairs.values():
                if len(teams) == 2:
                    (a, x), (b, y) = sorted(teams)
                    if x != y:
                        winners[a, b].add(x > y)
        changes = sum(len(set(v)) > 1 for v in starters.values())
        compared = sum(len(v) > 1 for v in starters.values())
        reversals = sum(len(v) > 1 for v in winners.values())
        measured += bool(compared)
        varied += changes
        flips += reversals
        label = f"{changes}/{compared} values varied" if compared else "unmeasured"
        details.append(
            f"week {week}: {len(paths)} versions, {label}, "
            f"{len(rosters)} lineups, {reversals} winner reversals"
        )
    return Check(
        name="post-final drift (advisory)",
        passed=True,
        detail=f"{covered} weeks with final snapshots, {measured} comparable, "
        f"{varied} variable starter values, {flips} winner reversals",
        offenders=details,
    )


def check_tipoffs(conn: sqlite3.Connection, season: str) -> Check:
    """Advisory only — no Phase 0-2 gate depends on tipoff times."""
    total = conn.execute(
        "SELECT COUNT(*) c FROM nba_schedule WHERE season = ?", (season,)
    ).fetchone()["c"]
    filled = conn.execute(
        "SELECT COUNT(*) c FROM nba_schedule WHERE season = ? AND tipoff_utc IS NOT NULL", (season,)
    ).fetchone()["c"]
    return Check(
        name="tipoff times present (advisory, needed from Phase 6)",
        passed=True,
        detail=f"{filled}/{total} games have tipoff_utc",
    )


def check_current_week_tipoffs(conn: sqlite3.Connection, season: str) -> Check:
    """Live readiness: every game this week has a tipoff, which is when a call expires.

    A finished season needs none, and passes.
    """
    _, leg, complete = season_progress(conn)
    opening = calendar.opening_night(conn, season)
    name = "this week's games have tipoff times"
    if complete or leg is None or opening is None:
        return Check(name=name, passed=True, detail="season not in progress")
    monday, sunday = calendar.week_bounds(leg, opening)
    missing = conn.execute(
        "SELECT game_date, home_team, away_team FROM nba_schedule"
        " WHERE season = ? AND game_date BETWEEN ? AND ? AND tipoff_utc IS NULL",
        (season, monday.isoformat(), sunday.isoformat()),
    ).fetchall()
    total = conn.execute(
        "SELECT COUNT(*) FROM nba_schedule WHERE season = ? AND game_date BETWEEN ? AND ?",
        (season, monday.isoformat(), sunday.isoformat()),
    ).fetchone()[0]
    return Check(
        name=name,
        passed=not missing,
        detail=f"{total - len(missing)}/{total} week {leg} games have tipoff_utc",
        offenders=[f"{r[0]} {r[2]} @ {r[1]}" for r in missing[:20]],
    )


def run(conn: sqlite3.Connection, season: str, snapshot_root: Path | None = None) -> list[Check]:
    extra = [check_snapshot_drift(season, snapshot_root)] if snapshot_root else []
    return extra + [
        check_weeks_present(conn, season),
        check_matchups_present(conn),
        check_player_coverage(conn),
        check_starter_coverage(conn, season),
        check_game_links(conn),
        check_postponements(conn),
        check_exhibitions(conn),
        check_team_rows(conn),
        check_tipoffs(conn, season),
        check_current_week_tipoffs(conn, season),
    ]
