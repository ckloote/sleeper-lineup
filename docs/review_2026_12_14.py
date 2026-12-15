"""Offline probes for the December review. Run from the project root.

The source connections are read-only. TEMP views limit roster membership to
polls before a cutoff. Historical stats, schedules and positions are still
subject to later revisions. The script never ingests, persists advice or sends.
"""

import argparse
import itertools
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from lockin import backtest, digest
from lockin.core.policy import replay
from lockin.core.winprob import evaluate_lock, lock_threshold, win_probability
from lockin.ingest.sleeper import designations_as_of
from lockin.rollout import SimulationCache, opponent_totals
from lockin.state import infer_state
from lockin.store import snapshots

END = "2026-12-15"
ME = 4
WEEKS = range(2, 9)


def database(folder, season):
    path = (folder / f"lockin-{season}.db").resolve()
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TEMP TABLE cutoff (stamp TEXT);
        CREATE TEMP VIEW weekly_matchup_teams_latest AS
          SELECT t.* FROM main.weekly_matchup_teams t JOIN (
            SELECT week, roster_id, MAX(observed_at) AS observed_at
            FROM main.weekly_matchup_teams WHERE observed_at < (SELECT stamp FROM cutoff)
            GROUP BY week, roster_id
          ) USING (week, roster_id, observed_at);
        CREATE TEMP VIEW weekly_matchups_latest AS
          SELECT m.* FROM main.weekly_matchups m JOIN temp.weekly_matchup_teams_latest
          USING (week, roster_id, observed_at);
    """)
    db.execute("INSERT INTO cutoff VALUES (?)", (END,))
    return db


def audit(db, root):
    ctx = digest.load_context(db, "2026")
    runs = pd.read_sql_query(
        """
        SELECT * FROM digest_runs WHERE week BETWEEN 2 AND 8 AND roster_id=4
        AND p_win IS NOT NULL AND NOT COALESCE(retrospective,0)
        AND generated_at < ? ORDER BY as_of
    """,
        db,
        params=(END,),
    )
    first, last = {}, {}
    for w in WEEKS:
        paths = snapshots.final_snapshots(root, "matchups", "2026", w)
        saved = [snapshots.load_snapshot(p) for p in paths if p.stem < END.replace("-", "")]
        totals = pd.DataFrame([{t["roster_id"]: t["points"] for t in v} for v in saved])
        values = pd.DataFrame([snapshots.counted_values(v) for v in saved])
        changes = 0
        for i in totals:
            j = ctx.opponents[w, i]
            if i < j:
                margin = totals[i] - totals[j]
                changes += int(margin.min() < 0 < margin.max())
        margin = totals[ME] - totals[ctx.opponents[w, ME]]
        first[w], last[w] = (np.sign(margin.iloc[[0, -1]]) + 1) / 2
        print(
            w,
            len(saved),
            "snapshots, variable starter values",
            (values.nunique() > 1).sum(),
            "matchups with both winners",
            changes,
            "margin",
            margin.min(),
            margin.max(),
        )
    for label in (first, last):
        print("Morning Brier", ((runs.p_win - runs.week.map(label)) ** 2).mean())

    calls = (
        pd.read_sql_query(
            """
        SELECT run_id,sleeper_id,for_day,action,ev_pass,win_prob_delta,expires_utc
        FROM recommendations WHERE action IN ('LOCK','PASS')
    """,
            db,
        )
        .merge(runs, on="run_id")
        .sort_values("as_of")
    )
    print(
        "Calls, P(pass) = headline, exact ties, edges under .01",
        len(calls),
        (calls.ev_pass == calls.p_win).sum(),
        (calls.win_prob_delta == 0).sum(),
        (calls.win_prob_delta.abs() < 0.01).sum(),
    )
    distinct = calls.drop_duplicates(["week", "sleeper_id", "for_day"], keep="last")
    print("Distinct windows", len(distinct))
    zone = ZoneInfo("America/New_York")
    later = [
        r.action
        for r in calls.itertuples()
        if r.expires_utc
        and datetime.fromisoformat(r.expires_utc)
        > datetime.fromisoformat(r.as_of).replace(hour=9, tzinfo=zone) + timedelta(days=1)
    ]
    print("Open past next check, of which LOCK", len(later), later.count("LOCK"))
    # Exact indifference on the half-point lattice, at the production sample size.
    opponent = np.repeat([20.0, 30.0, 45.0], [563, 1, 1436])
    same = np.full((1, 2000), 30.0)
    print(
        "Tie at 30",
        evaluate_lock(0, same, 0, 30, opponent),
        "threshold",
        lock_threshold(0, same, 0, opponent),
    )
    pairs = []
    for r in distinct.itertuples():
        games = backtest.player_games(ctx.panel, ctx.scores, r.sleeper_id, r.week)
        later = [g for g in games if g.day > r.for_day]
        if len(later) == 1:
            score = next(g.score for g in games if g.day == r.for_day)
            pairs.append((r.state_source, r.action, score - later[0].score))
    print(
        pd.DataFrame(pairs, columns=["source", "action", "lock_minus_ride"])
        .groupby(["source", "action"])
        .lock_minus_ride.agg(["size", "sum", lambda x: sum(x > 0)])
    )

    polls = pd.read_sql_query(
        """
        SELECT week, roster_id, sleeper_id, observed_at FROM weekly_matchups
        WHERE is_starter AND week BETWEEN 2 AND 8 AND observed_at < ? ORDER BY observed_at
    """,
        db,
        params=(END,),
    )
    diffs = []
    for (w, rid), rows in polls.groupby(["week", "roster_id"]):
        sets = [set(v.sleeper_id) for _, v in rows.groupby("observed_at")][:7]
        for players in sets:
            diffs.append((rid, players != set(ctx.lineups[w, rid])))
    print(
        "Different from final six, league and own",
        sum(v for _, v in diffs),
        len(diffs),
        sum(v for i, v in diffs if i == ME),
    )
    for day in ["2026-12-06", "2026-12-09"]:
        h = digest.build(ctx, ME, day, ledger=True, forward_nights=0)
        print("Default replay", day, h.p_win, [(c.name, c.lock) for c in h.calls])
    return runs


def joint(ctx, run, n, seed):
    """Keep the model and draws fixed and enumerate the immediate decisions."""
    w, opp = run.week, run.opponent_roster_id
    d = date.fromisoformat(run.as_of).toordinal() - 1
    mine, theirs = [digest.lineup_as_of(ctx, ctx.lineup_ids(w, rid), w, d) for rid in (ME, opp)]
    cache = SimulationCache(ctx.source, n, ctx.dnp_scale)
    rng = np.random.default_rng(seed)
    limits = {p: backtest.greedy_thresholds(ctx.source, p, g, w, rng, n) for p, g in theirs.items()}
    known = infer_state(ctx.conn, w, opp, theirs, d, before=run.generated_at)
    y = opponent_totals(
        theirs, limits, w, d, cache, rng, known=known.banked if known.usable else None
    )
    bank = dict(
        ctx.conn.execute("SELECT sleeper_id,score FROM digest_banked WHERE run_id=?", (run.run_id,))
    )
    xs = {
        p: cache.contribution(p, g, w, rng, known_through=d)
        for p, g in mine.items()
        if p not in bank
    }
    calls = dict(
        ctx.conn.execute(
            """
        SELECT sleeper_id,action FROM recommendations
        WHERE run_id=? AND action IN ('LOCK','PASS')
    """,
            (run.run_id,),
        )
    )
    delta = {p: [g.score for g in mine[p] if g.day <= d][-1] - xs[p] for p in calls}
    base = sum(xs.values()) + sum(bank.values())
    values = {
        s: win_probability(base + sum(delta[p] for p in s), y)
        for k in range(len(calls) + 1)
        for s in itertools.combinations(sorted(calls), k)
    }
    best = max(values, key=values.get)
    sent = tuple(sorted(p for p in calls if calls[p] == "LOCK"))
    single = tuple(sorted(p for p in calls if values[(p,)] > values[()]))
    print(
        run.as_of,
        n,
        seed,
        "saved, all pass, sent set, best set",
        run.p_win,
        values[()],
        values[sent],
        values[best],
        "sent",
        sent,
        "best",
        best,
        "independent",
        single,
    )
    if run.as_of == "2026-12-06":
        print("Continuation mean", {p: xs[p].mean() for p in calls})
    return values[()], values[best] - values[sent], single == sent


def mornings(db, runs):
    rng = np.random.default_rng(42)
    samples = []
    comparisons = []
    for r in runs.itertuples():
        db.execute("UPDATE cutoff SET stamp=?", (r.generated_at,))
        ctx = digest.load_context(db, "2026")
        w = r.week
        d = date.fromisoformat(r.as_of).toordinal()
        # A live opening morning has no panel rows yet for this week.
        if not any(((h.week == w) & (h.day < d)).any() for h in ctx.panel.histories.values()):
            ctx.dnp_scale.pop(w, None)
        if db.execute(
            "SELECT 1 FROM recommendations WHERE run_id=? AND action!='THRESHOLD'", (r.run_id,)
        ).fetchone():
            baseline, gain, agrees = joint(ctx, r, r.n_sims, r.seed)
            comparisons.append((baseline == r.p_win, gain > 1e-9, agrees))
            if r.as_of in {"2026-10-30", "2026-12-03", "2026-12-06", "2026-12-09"}:
                for seed in [1, 2, 3]:
                    joint(ctx, r, 20000, seed)
        if w < 3:
            continue
        tags = designations_as_of(db, r.generated_at)
        for rid, p, start in db.execute(
            """
            SELECT roster_id,sleeper_id,is_starter FROM weekly_matchups_latest
            WHERE week=? ORDER BY roster_id,sleeper_id
        """,
            (w,),
        ):
            history = ctx.panel.histories.get(p)
            if history is None or d not in history.day:
                continue
            h = history.before(d)
            k = len(h)
            offset = ctx.panel.offsets[p]
            hazard = ctx.source._project_dnp(h, d, w)
            if start:
                hazard *= ctx.dnp_scale.get(w, 1)
            draws = ctx.source._draw_played_scores(p, h, d, rng, 2000)
            own = ctx.scores[offset : offset + k][h.played]
            samples.append(
                (
                    w,
                    rid,
                    bool(start),
                    tags.get(p, "clear"),
                    hazard,
                    int(not history.played[k]),
                    ctx.scores[offset + k],
                    draws.mean(),
                    (own.sum() + 150) / (len(own) + 5),
                    np.mean(draws >= 50),
                )
            )
    print(
        "Decision days, counts matching baseline, better set, matching calls",
        len(comparisons),
        np.sum(comparisons, axis=0),
    )
    frame = pd.DataFrame(
        samples, columns="week rid starter tag p dnp score model simple p50".split()
    )
    print(frame.groupby(["starter", "tag"]).agg({"dnp": ["size", "mean"], "p": "mean"}))
    for start, group in frame.groupby("starter"):
        test = group[group.week >= 5].copy()
        for (w, tag), part in test.groupby(["week", "tag"]):
            train = group[(group.week < w) & (group.tag == tag)]
            test.loc[part.index, "adjusted"] = (train.dnp.sum() + 10 * part.p) / (len(train) + 10)
        errors = test[["p", "adjusted"]].sub(test.dnp, axis=0) ** 2
        print("Starter", start, len(test), "Brier", errors.mean(), errors.groupby(test.week).mean())
        played = test[test.dnp == 0]
        for x in (played, played[played.rid == ME]):
            print(
                "Played",
                len(x),
                "actual, model, simple",
                x[["score", "model", "simple"]].mean(),
                "absolute error",
                x[["model", "simple"]].sub(x.score, axis=0).abs().mean(),
                "50+ actual, model",
                (x.score >= 50).mean(),
                x.p50.mean(),
            )


def policies(db, season):
    ctx = digest.load_context(db, season)
    result = backtest.run_backtest(db, season, bench_aware=True, panel=ctx.panel)
    result.rows = [
        r
        for r in result.rows
        if "rollout" in r.points and (r.week in WEEKS if season == "2026" else r.week >= 18)
    ]
    for r in result.rows:
        r.points["simple"] = r.zeroed["simple"] = 0
        for p in ctx.lineups[r.week, r.roster_id]:
            games = backtest.player_games(ctx.panel, ctx.scores, p, r.week)
            thresholds = {}
            for i, g in enumerate(games[:-1]):
                offset = ctx.panel.offsets[p]
                scores = ctx.scores[offset : offset + g.index + 1]
                played = ctx.panel.history(p).played[: g.index + 1]
                thresholds[g.index] = (scores[played].sum() + 150) / (played.sum() + 5) + 5 * (
                    len(games) - 2 - i
                )
            out = replay(games, thresholds)
            r.points["simple"] += out.counted
            r.zeroed["simple"] += int(out.zeroed)
    for policy in (
        "never_lock",
        "lock_first",
        "simple",
        "greedy",
        "rollout",
        "rollout+bench",
        "oracle",
    ):
        pairs = backtest.head_to_head(result, policy, "greedy")
        print(
            season,
            policy,
            len(result.rows),
            result.points(policy).mean(),
            result.zeroed(policy),
            "strict wins vs greedy",
            pairs[:, 0].sum(),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--snapshots", type=Path, default=Path("snapshots"))
    parser.add_argument("--mornings", action="store_true")
    parser.add_argument("--policies", action="store_true")
    args = parser.parse_args()
    db = database(args.data, "2026")
    runs = audit(db, args.snapshots)
    if args.mornings:
        mornings(db, runs)
    if args.policies:
        for season in ["2026", "2025"]:
            policies(database(args.data, season), season)


if __name__ == "__main__":
    main()
