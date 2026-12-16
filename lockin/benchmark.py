"""Historical tag experiment. Revised statistics are allowed only in this track."""

from __future__ import annotations

from collections import defaultdict

import numpy as np

from lockin import digest
from lockin.challengers import training
from lockin.ingest.sleeper import designations_as_of
from lockin.projections import day_index


def calibration(rows):
    if not rows:
        return {"n": 0}
    base, model, y = np.asarray(rows).T
    a = float(np.mean((base - y) ** 2))
    b = float(np.mean((model - y) ** 2))
    return dict(
        n=len(y),
        observed=float(y.mean()),
        forecast=float(model.mean()),
        baseline_brier=a,
        brier=b,
        reduction=1 - b / a if a else None,
    )


def tag_review(conn, season, roster, first=5, last=8):
    """Reproduce the December review. Limit roster membership to polls before each run."""
    groups = defaultdict(list)
    days = conn.execute(
        """SELECT week,as_of,min(generated_at) FROM digest_runs
        WHERE roster_id=? AND week BETWEEN ? AND ? AND p_win IS NOT NULL
        AND NOT coalesce(retrospective,0) GROUP BY week,as_of ORDER BY as_of""",
        (roster, first, last),
    ).fetchall()
    evidence = {}
    conn.execute("CREATE TEMP TABLE benchmark_clock(stamp TEXT)")
    conn.execute("""CREATE TEMP VIEW weekly_matchup_teams_latest AS
        SELECT t.* FROM main.weekly_matchup_teams t JOIN (
        SELECT week,roster_id,max(observed_at) AS observed_at
        FROM main.weekly_matchup_teams WHERE observed_at<(SELECT stamp FROM benchmark_clock)
        GROUP BY week,roster_id) USING(week,roster_id,observed_at)""")
    conn.execute("""CREATE TEMP VIEW weekly_matchups_latest AS
        SELECT m.* FROM main.weekly_matchups m JOIN temp.weekly_matchup_teams_latest
        USING(week,roster_id,observed_at)""")
    try:
        for w, day, stamp in days:
            conn.execute("DELETE FROM benchmark_clock")
            conn.execute("INSERT INTO benchmark_clock VALUES (?)", (stamp,))
            if w not in evidence:
                evidence[w] = training(conn, w)
            ctx = digest.load_context(conn, season)
            tags = designations_as_of(conn, stamp)
            if tags is None:
                continue
            d = day_index(day)
            # Preserve the original Monday behavior for this benchmark alone.
            scale = (
                ctx.dnp_scale.get(w, 1.0)
                if any(((h.week == w) & (h.day < d)).any() for h in ctx.panel.histories.values())
                else 1.0
            )
            for pid, started in conn.execute(
                "SELECT sleeper_id,is_starter FROM weekly_matchups_latest WHERE week=?", (w,)
            ):
                h = ctx.panel.history(pid)
                if d not in h.day:
                    continue
                past = h.before(d)
                p = ctx.source._project_dnp(past, d, w) * (scale if started else 1)
                tag = tags.get(pid, "clear")
                q = evidence[w][bool(started), tag].adjust(p)
                role = "starter" if started else "bench"
                for key in (role, f"{role}/{tag}", f"{role}/week {w}"):
                    groups[key].append((p, q, int(not h.played[len(past)])))
    finally:
        conn.execute("DROP VIEW temp.weekly_matchups_latest")
        conn.execute("DROP VIEW temp.weekly_matchup_teams_latest")
        conn.execute("DROP TABLE temp.benchmark_clock")
    return {key: calibration(rows) for key, rows in groups.items()}
