"""Weekly ground truth. Keep paired totals from each observation together."""

from __future__ import annotations

import html
import math
from dataclasses import dataclass
from datetime import date

from lockin import calendar
from lockin.backtest import voided_weeks
from lockin.store import snapshots
from lockin.store.db import now_iso


@dataclass(frozen=True)
class Result:
    status: str
    scores: tuple[float, float] | None
    alternatives: tuple[tuple[float, float], ...]
    override: bool = False
    notes: str = ""


def matchups(conn, season, roster, today):
    """Only completed, scored two-team matchups are confirmable."""
    opening = calendar.opening_night(conn, season) if season else None
    if opening is None:
        return {}
    row = conn.execute(
        "SELECT json_extract(payload_json,'$.settings.last_scored_leg') "
        "FROM league_settings WHERE season=?",
        (season,),
    ).fetchone()
    last = int(row[0] or 0) if row else 0
    void = voided_weeks(conn)
    return {
        w: opp
        for w, opp in conn.execute(
            """
        SELECT a.week,min(b.roster_id) FROM weekly_matchup_teams_latest a
        JOIN weekly_matchup_teams_latest b USING(week,matchup_id)
        WHERE a.roster_id=? AND b.roster_id<>? AND a.week BETWEEN 1 AND ?
        GROUP BY a.week HAVING count(*)=1 ORDER BY a.week DESC""",
            (roster, roster, last),
        )
        if w not in void and calendar.week_bounds(w, opening)[1] < date.fromisoformat(today)
    }


def confirmed(conn, week, roster, opp):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='weekly_results'").fetchone():
        return None
    return conn.execute(
        """SELECT mine,theirs,commissioner_override,notes FROM weekly_results
        WHERE week=? AND roster_id=? AND opponent_id=? ORDER BY entry_id DESC LIMIT 1""",
        (week, roster, opp),
    ).fetchone()


def resolve(conn, season, week, roster, opp, root=None):
    seen = set()
    if opening := calendar.opening_night(conn, season):
        end = calendar.week_bounds(week, opening)[1]
        # Only pair scores observed in the same final poll, after the slate closed.
        from lockin.state import slate_final_at

        seen.update(
            tuple(r)
            for r in conn.execute(
                """
            SELECT coalesce(a.custom_points,a.points), coalesce(b.custom_points,b.points)
            FROM weekly_matchup_teams a JOIN weekly_matchup_teams b
            USING(week,observed_at,matchup_id) WHERE a.week=? AND a.roster_id=?
            AND b.roster_id=? AND a.observed_at>=? AND a.poll_complete AND b.poll_complete
            AND a.points IS NOT NULL AND b.points IS NOT NULL""",
                (week, roster, opp, slate_final_at(end.toordinal())),
            )
        )
    if root:
        for path in snapshots.final_snapshots(root, snapshots.MATCHUPS, season, week):
            teams = {t["roster_id"]: t for t in snapshots.load_snapshot(path)}
            pair = [teams.get(r, {}) for r in (roster, opp)]
            points = tuple(
                t.get("points") if t.get("custom_points") is None else t["custom_points"]
                for t in pair
            )
            if None not in points and pair[0].get("matchup_id") == pair[1].get("matchup_id"):
                seen.add(points)
    alternatives = tuple(sorted(seen))
    if row := confirmed(conn, week, roster, opp):
        return Result("confirmed", tuple(row[:2]), alternatives, bool(row[2]), row[3])
    if len(seen) == 1:
        return Result("inferred", alternatives[0], alternatives)
    return Result("disputed" if seen else "unavailable", None, alternatives)


def append(conn, season, roster, today, week, mine, theirs, override, notes):
    opp = matchups(conn, season, roster, today).get(week)
    if opp is None:
        raise ValueError("No completed matchup")
    if not all(math.isfinite(x) and abs(x) < 1e6 for x in (mine, theirs)) or len(notes) > 240:
        raise ValueError("Invalid score or note")
    conn.execute(
        """INSERT INTO weekly_results
        (week,roster_id,opponent_id,mine,theirs,commissioner_override,notes,recorded_at)
        VALUES (?,?,?,?,?,?,?,?)""",
        (week, roster, opp, mine, theirs, int(override), notes, now_iso()),
    )


def forms(conn, season, roster, today):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='weekly_results'").fetchone():
        return ""
    parts = []
    for week, opp in matchups(conn, season, roster, today).items():
        result = resolve(conn, season, week, roster, opp)
        label = f"Week {week} vs roster {opp} · {result.status}"
        if result.scores:
            label += f" · {result.scores[0]:g} to {result.scores[1]:g}"
        if result.override:
            label += " · commissioner override"
        evidence = len(result.alternatives)
        conflict = any(p != result.scores for p in result.alternatives)
        detail = ""
        if conflict:
            totals = ", ".join(f"{a:g} to {b:g}" for a, b in result.alternatives)
            detail = f"{evidence} final poll versions ({totals}). Check Sleeper."
        button = "Save correction" if result.status == "confirmed" else "Confirm result"
        parts.append(f"""<details><summary>{label}</summary>
        <p>{detail} {html.escape(result.notes)}</p>
        <form action="/result" method="post">
        <input type=hidden name=week value="{week}">
        <label>Your final score <input type=number step=any name=mine required></label><br>
        <label>Opponent final score <input type=number step=any name=theirs required></label><br>
        <label><input type=checkbox name=override value=1> Commissioner override</label><br>
        <label>Correction notes <input maxlength=240 name=notes></label><br>
        <button type=submit>{button}</button>
        </form></details>""")
    return "<h2>Weekly results</h2>" + "".join(parts) if parts else ""
