"""Regression tests for the December review, frozen inputs and gated research."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from live_fixture import advising_morning, connect

from lockin import advice, digest, evaluate, ledger, lineups, reconcile, results, serve, strategy
from lockin.challengers import Evidence, coherent, conditioned
from lockin.cli import digest_json
from lockin.core.joint import Futures, alternatives, exact_probability, optimize, validate
from lockin.core.scoring import COMPONENT_INDEX as I
from lockin.core.winprob import apply_base_policy, evaluate_lock, lock_threshold
from lockin.store import frozen, snapshots


def test_half_wins_and_played_flags():
    args = dict(
        banked=0,
        contributions=np.full((1, 2000), 30.0),
        player=0,
        opponent=np.repeat([20.0, 30.0, 45.0], [563, 1, 1436]),
    )
    verdict = evaluate_lock(**args, lock_value=30)
    assert verdict.close and not verdict.lock and verdict.p_win_lock == verdict.p_win_pass
    assert lock_threshold(**args) == 30.5
    assert (
        apply_base_policy(np.array([[0.0, 24.0]]), [-1, np.inf], np.array([[False, True]])).item()
        == 24
    )


def test_allen_unresolved_not_eliminated():
    dec = evaluate_lock(175.5, np.array([[30.0, 40.0, 45.0]]), 0, 56.5, np.full(3, 387.5))
    assert dec.lock and dec.close and dec.points_delta > 0
    c = digest.LockCall(
        "a", "Allen", 739955, 56.5, True, 0, 0, np.inf, close=True, points_delta=dec.points_delta
    )
    report = digest.Digest("2026-12-06", 7, 4, 5, 739955, calls=[c], p_win=0, p_win_pass_all=0)
    text = digest.render(report, compact=True)
    assert "Elimination is unproven" in text and "unresolved" in text and "212" not in text
    assert digest_json(report)["calls"][0]["break_even"] is None


@pytest.mark.parametrize(
    "day,passing,following,points,median",
    [
        ("2026-10-30", 0.042, 0.2615, 278.20225, -18.5),
        ("2026-12-03", 0.021, 0.1035, 281.65075, -57.5),
        ("2026-12-06", 0.0, 0.0, 232.0, -155.5),
        ("2026-12-09", 0.38075, 0.54025, 243.11925, 5.5),
        ("2026-12-11", 0.8055, 0.919, 281.9315, 68.5),
    ],
)
def test_recorded_morning(day, passing, following, points, median):
    """Reconstruct the review's rosters from the private, read-only archive."""
    if not Path("data/lockin-2026.db").exists():
        pytest.skip("requires the December review archive")
    from docs.review_2026_12_14 import database
    from lockin.backtest import greedy_thresholds
    from lockin.rollout import SimulationCache, opponent_totals
    from lockin.state import infer_state

    db = database(Path("data"), "2026")
    try:
        run = db.execute(
            "SELECT * FROM digest_runs WHERE as_of=? AND p_win IS NOT NULL "
            "AND generated_at<'2026-12-15' AND roster_id=4 ORDER BY generated_at LIMIT 1",
            (day,),
        ).fetchone()
        if not run:
            pytest.skip("no saved morning in the review period")
        db.execute("UPDATE cutoff SET stamp=?", (run["generated_at"],))
        ctx = digest.load_context(db, "2026")
        bank = dict(
            db.execute(
                "SELECT sleeper_id,score FROM digest_banked WHERE run_id=?", (run["run_id"],)
            )
        )
        w, n = run["week"], run["n_sims"]
        r = digest.build(
            ctx, 4, day, locked=bank, n_sims=n, n_paths=n, seed=run["seed"], forward_nights=0
        )
        assert (r.p_win_pass_all, r.p_win, r.my_total, r.margin["q50"]) == pytest.approx(
            (passing, following, points, median)
        )
        if day == "2026-12-06":
            assert r.calls[0].close and not np.isfinite(r.calls[0].break_even)
        if day in ("2026-12-09", "2026-10-30"):
            mine, theirs = [
                digest.lineup_as_of(ctx, ctx.lineup_ids(w, rid), w, r.known_through)
                for rid in (4, r.opponent_roster_id)
            ]
            cache = SimulationCache(ctx.source, n, ctx.dnp_scale)
            rng = np.random.default_rng(r.seed)
            limits = {p: greedy_thresholds(ctx.source, p, g, w, rng, n) for p, g in theirs.items()}
            known = infer_state(
                db, w, r.opponent_roster_id, theirs, r.known_through, before=run["generated_at"]
            )
            y = opponent_totals(
                theirs,
                limits,
                w,
                r.known_through,
                cache,
                rng,
                known=known.banked if known.usable else None,
            )
            xs = {
                p: cache.contribution(p, g, w, rng, known_through=r.known_through)
                for p, g in mine.items()
                if p not in bank
            }
            market = Futures(
                sum(xs.values()) + sum(bank.values()),
                {c.sleeper_id: c.score - xs[c.sleeper_id] for c in r.calls},
                y,
            )
            plan, effects = optimize(market)
            assert plan.chosen == ("2055", "2136")
            assert plan.probability == (0.3415 if w == 2 else 0.54025)
            assert "2136" not in effects["2136"]["alternative"]
    finally:
        db.close()


def test_frozen_survives_changes_and_detects_corruption(tmp_path):
    _, cfg, report, now = advising_morning(tmp_path, ledger=True)
    with connect(cfg) as conn:
        digest.persist(conn, report, now=now)
        original = report.run_id
        chunks = conn.execute("SELECT count(*) FROM decision_chunks").fetchone()[0]
        digest.persist(conn, report, now=now + timedelta(seconds=1))
        assert chunks == conn.execute("SELECT count(*) FROM decision_chunks").fetchone()[0]
        ledger.record(
            conn,
            week=report.week,
            roster_id=1,
            sleeper_id=report.calls[0].sleeper_id,
            game_day=report.calls[0].day,
            decision="PASS",
            source="cli",
            recorded_at=(now + timedelta(minutes=1)).isoformat(),
        )
        assert "Forecast outdated" in advice.render(advice.latest_run(conn, 1))
        conn.execute("UPDATE players SET team='xxx',positions='[]'")
        conn.execute("DELETE FROM weekly_matchups")
        conn.execute("UPDATE nba_schedule SET tipoff_utc=NULL")
        conn.execute("UPDATE box_scores SET pts=555")
        got = frozen.replay(conn, original)
        assert got.retrospective and got.calls == report.calls and got.margin == report.margin
        assert got.banked == report.banked and got.rules == report.rules
        record = strategy.run(conn, original, initial=40, refine=80)
        assert record["strategy"]["paths"] in (40, 80)
        json.dumps(record, allow_nan=False)
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM decision_chunks")
        # Simulate loss of a chunk on a damaged backup.
        conn.execute("DROP TRIGGER decision_chunks_no_delete")
        conn.execute("DELETE FROM decision_chunks")
        with pytest.raises(ValueError, match="Missing"):
            frozen.replay(conn, original)


def test_disputed_confirmed_and_corrected(tmp_path):
    season, cfg, report, now = advising_morning(tmp_path, ledger=True)
    today = (now + timedelta(days=10)).date().isoformat()
    w = report.week
    src = serve.Sources(cfg.db_path, cfg.db_path, 1, season.season, lambda: today)
    with connect(cfg) as c:
        c.execute(
            "UPDATE league_settings SET payload_json=json_set(payload_json,"
            "'$.settings.last_scored_leg',?)",
            (w,),
        )
        for i, mine in enumerate([200.0, 300.0]):
            for rid, score in [(1, mine), (report.opponent_roster_id, 250.0)]:
                c.execute(
                    """INSERT INTO weekly_matchup_teams
                    (week,roster_id,matchup_id,points,poll_complete,observed_at)
                    VALUES(?,?,1,?,1,?)""",
                    (w, rid, score, today + f"T1{i}:00:00+00:00"),
                )

        def outcome():
            return results.resolve(c, season.season, w, 1, report.opponent_roster_id)

        assert outcome().status == "disputed" and outcome().scores is None
    for score in ["302.5", "301"]:
        serve.record_result(
            src, f"week={w}&mine={score}&theirs=250&notes=%3Ct%3E&override=1".encode()
        )
    with connect(cfg) as c:
        assert outcome().status == "confirmed" and outcome().scores == (301.0, 250.0)
        assert outcome().override and len(outcome().alternatives) == 2
        assert c.execute("SELECT count(*) FROM weekly_results").fetchone()[0] == 2
        page = results.forms(c, season.season, 1, today)
        assert "&lt;t&gt;" in page and "Save correction" in page
    with pytest.raises(serve.Refused):
        serve.record_result(src, b"week=2&mine=NaN&theirs=2&notes=")


def test_drift_includes_reversions(tmp_path):
    folder = snapshots.week_dir(tmp_path, "matchups", "2026", 2)
    folder.mkdir(parents=True)
    snapshots.mark_finalized(tmp_path, "matchups", "2026", 2, stamp="02")
    for stamp, score in [("01", 0), ("02", 1), ("03", 3), ("04", 1)]:
        (folder / f"{stamp}.json").write_text(
            json.dumps(
                [
                    dict(roster_id=r, matchup_id=1, points=x, starters=["p"], starters_points=[x])
                    for r, x in [(1, score), (2, 2)]
                ]
            )
        )
    check = reconcile.check_snapshot_drift("2026", tmp_path)
    assert "1 variable starter values, 1 winner reversals" in check.detail


def test_wait_has_deadline_fallback_and_missed_check():
    now = datetime(2026, 12, 6, 14, tzinfo=UTC)
    calls = [SimpleNamespace(sleeper_id="p", expires_utc=now.isoformat())]
    assert not strategy.waitable(calls, now, {"p"})
    assert not strategy.waitable(calls, now - timedelta(days=1), set())
    assert strategy.waitable(calls, now - timedelta(days=1), {"p"}) == {"p"}
    x = np.repeat([-1.0, 1.0], 500)
    # Locking wins on low paths, costs a win on high paths.
    f = Futures(x, {"p": -2 * x}, np.zeros(len(x)))
    plan, _ = validate(f, f, x, x, {"p"}, np.ones(len(x), bool))
    assert plan["actions"]["p"] == {"action": "WAIT", "fallback": "PASS"}
    assert plan["validation_win"] == 1 and plan["missed_win"] == 0.5
    missed, _ = validate(f, f, x, x, {"p"}, np.zeros(len(x), bool))
    assert missed["actions"]["p"]["action"] == "PASS"
    assert exact_probability([np.array([1.0, 2.0]), np.array([-1.0, -2.0])]) == 0.5
    assert len(alternatives(Futures(x, {str(i): x for i in range(6)}, x))) == 64


def test_rotation_returns_idle_starter_and_never_uses_a_tipped_score():
    n = 100
    plays = np.ones((n, 1), bool)
    base = np.full(n, 30.0)
    paths = {
        "a": strategy.Path([11], base[:, None], plays, base, base),
        "b": strategy.Path([10], (base + 20)[:, None], plays, base + 20, base + 20),
    }

    def run(tipped, bank):
        return lineups.rotate(
            ["UTIL"],
            ["a"],
            {"a": ["C"], "b": ["G"]},
            bank,
            set(),
            tipped,
            {"b"},
            paths,
            base + 10,
            np.ones(n, bool),
            10,
        )

    assert run(set(), {})["swap"] == ("a", "b")
    assert not run({"b"}, {})["swap"]
    assert not run(set(), {"a": 30.0})["swap"]
    paths["b"].after_today = np.full(n, 12.0)
    move = run(set(), {})
    assert move["return_if_unlocked"] == "a"
    truth = {
        ("b", 10): SimpleNamespace(played=True, score=55),
        ("a", 11): SimpleNamespace(played=True, score=34),
    }
    assert evaluate.rotation_grade(move, truth) == (21, False)
    assert evaluate.rotation_grade(move | {"swap": []}, truth) == (0, True)
    truth["b", 10].score = 24
    assert evaluate.rotation_grade(move, truth) == (0, False)
    del truth["a", 11]
    assert evaluate.rotation_grade(move, truth) is None


def test_challengers_and_uncertainty():
    x = np.random.default_rng(2).uniform(0, 20, (50, len(I)))
    y = coherent(x)
    assert np.all(y[:, I["pts"]] == 2 * y[:, I["fgm"]] + y[:, I["tpm"]] + y[:, I["ftm"]])
    assert np.all(y[:, I["fga"]] - y[:, I["tpa"]] >= y[:, I["fgm"]] - y[:, I["tpm"]])
    assert Evidence(8, 20).adjust(0.1) == 0.3
    train = np.array([[50.0, 25.0], [5.0, 25.0]])
    flags = np.ones_like(train, bool)
    assert np.allclose(conditioned(train, flags, train, flags), [50, 25])
    assert evaluate.uncertainty({1: [0, 1] * 100}) is None
    assert evaluate.uncertainty({1: [0] * 100, 2: [1]}) == pytest.approx(0.5)


def test_recorded_evaluation_needs_a_real_week(tmp_path):
    from live_fixture import OPENING, SyntheticSeason, config_for, ingest
    from test_shadow import nine_am

    from lockin.core.projections import ProjectionParams

    season = SyntheticSeason()
    cfg = config_for(tmp_path, season)
    for k in range(6, 14):
        day = OPENING + timedelta(days=k)
        season.play_through(day - timedelta(days=1))
        ingest(season, cfg, weeks=range(1, 4))
        if k == 13:
            break
        with connect(cfg) as conn:
            report = digest.morning(
                conn,
                season.season,
                1,
                day.isoformat(),
                n_sims=40,
                live=True,
                now=nine_am(day),
                ledger=True,
                params=ProjectionParams(min_pool_rows=15),
            )
            digest.persist(conn, report, now=nine_am(day))
    with connect(cfg) as conn:
        results.append(conn, season.season, 1, day.isoformat(), 2, 180.0, 100.0, False, "")
        r = evaluate.evaluate(conn, season.season, 1, tmp_path, first=2, last=2, paths=40)
        assert r["samples"] == 1 and r["results"][2]["status"] == "confirmed"
        assert r["reliability"]["reproduced"] == 7
        assert r["promotion"] == "inconclusive"
        assert all(x["n"] == 1 for x in r["policies"].values())
        assert not any(x["minimum_sample"] for x in r["evidence"].values())
        assert r["availability"] and len(r["conditional_scores"]) == 3
        assert r["policies"]["oracle"]["points"] >= r["policies"]["joint"]["points"]
        json.dumps(r, allow_nan=False)


def test_doubtful_start_and_changed_notifications(tmp_path):
    from dataclasses import replace

    from live_fixture import SCALED

    season, cfg, r, now = advising_morning(tmp_path, ledger=True)
    with connect(cfg) as conn:
        digest.persist(conn, r, now=now)
        assert not digest.material_change(conn, r, now)
        first = r.calls[0]
        changed = replace(r, calls=[replace(first, lock=not first.lock)])
        assert digest.material_change(conn, changed, now)
        assert not digest.material_change(conn, changed, now + timedelta(days=8))
        conn.execute(
            "UPDATE weekly_matchups SET counted_points=NULL WHERE sleeper_id=?", (first.sleeper_id,)
        )
        rerun = digest.morning(
            conn,
            season.season,
            1,
            r.as_of,
            live=True,
            now=now,
            params=SCALED,
            ledger=True,
            n_sims=40,
        )
        assert not any(c.sleeper_id == first.sleeper_id for c in rerun.calls)
        assert any(w.kind == "unknown lock eligibility" for w in rerun.warnings)


def test_multi_day_bridge_uses_only_future_eligible_games():
    n = 20
    mask = np.ones((n, 1), bool)
    regular = np.full(n, 30.0)
    reserve = np.full(n, 55.0)
    paths = {
        "a": strategy.Path([14], regular[:, None], mask, regular, regular),
        "b": strategy.Path([12], reserve[:, None], mask, reserve, reserve),
    }
    values, moves = lineups.bridge("C", 10, paths["a"], ["b"], paths, {"b": ["C"]})
    assert values.mean() == 55 and moves[0]["day"] == 12
    values, moves = lineups.bridge("C", 10, paths["a"], ["b"], paths, {"b": ["PG"]})
    assert values.mean() == 30 and not moves
