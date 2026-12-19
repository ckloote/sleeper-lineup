"""Observed state, open windows, and deadlines (review findings 2, 6 and 7).

Three things the morning digest got wrong about time, each reproduced here on a
synthetic season whose schedule is built to expose it:

- **Finding 2.** With no `--locked` it replayed its own advice through
  yesterday, so last night's recommended locks were counted as banked and left
  out of the calls meant to announce them. State now comes from the poll.
- **Finding 6.** It chose one "last night" for the whole team. A player who
  played Monday and next plays Thursday can still bank Monday on Wednesday,
  whatever his teammates did on Tuesday.
- **Finding 7.** A call stays actionable only until that player's next tip,
  and a run before last night's slate is final must not read it as final.

And one that followed from finding 6 and was seen live on 2026-10-29: a window
open across two mornings is called on both, and a lock made after the first
call cannot show in the poll on the second. The repeat is named, not assumed
taken.

The week built below is week 2 (Mon 26 Oct to Sun 1 Nov). The digest is read
on Wednesday morning, so Tuesday is the last night observed.
"""

from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from live_fixture import OPENING, TEAMS, Fixture, SyntheticSeason, config_for, connect, ingest

from lockin import advice
from lockin import digest as digest_mod
from lockin.core.policy import Game
from lockin.core.projections import ProjectionParams
from lockin.state import AMBIGUOUS, BANKED, OPEN, UNRESOLVED, infer_state, reading

MON, TUE, WED, THU, FRI = (date(2026, 10, 26) + timedelta(days=i) for i in range(5))


PLANNED = {"ATL", "BOS", "CHI", "DAL", "DEN", "DET"}
"""The teams whose weeks the tests control; never borrowed as someone's opponent."""


def fixture_week(
    season: SyntheticSeason, team: str, days: list[date], ids: itertools.count
) -> list[Fixture]:
    """Give ``team`` exactly these games in week 2, against opponents free that day."""
    end = MON + timedelta(days=6)
    season.fixtures = [
        f for f in season.fixtures if not (team in f.teams() and MON <= f.date <= end)
    ]
    out = []
    for day in days:
        busy = {t for f in season.fixtures if f.date == day for t in f.teams()}
        opponent = next(t for t in TEAMS if t not in PLANNED | busy)
        n = next(ids)
        game = Fixture(f"00229{n:05d}", f"88{n:08d}", day, team, opponent)
        season.fixtures.append(game)
        out.append(game)
    return out


class Week:
    """Roster 1's starters A-E and roster 2's F, on schedules built for the test."""

    def __init__(self) -> None:
        self.season = s = SyntheticSeason(n_rosters=2, per_roster=8)
        self.ids = itertools.count(1)  # per week, so every instance is the same season
        mine, theirs = s.rosters[1], s.rosters[2]
        self.a, self.b, self.c, self.d, self.e = mine[:5]
        self.f = theirs[0]
        plan = {
            self.a: ("ATL", [MON, THU]),  # played Monday; open until Thursday
            self.b: ("BOS", [TUE, FRI]),  # played Tuesday; open until Friday
            self.c: ("CHI", [MON, TUE, THU]),  # Monday, a DNP Tuesday, then Thursday
            self.d: ("DAL", [TUE, WED]),  # played Tuesday; closes at tonight's tip
            self.e: ("DEN", [MON, TUE, THU]),  # locked Monday, sat Tuesday
            self.f: ("DET", [MON, TUE, THU]),  # the opponent's own Monday lock
        }
        assert {team for team, _ in plan.values()} == PLANNED
        # Clear every planned team's week first, so no later team's fixtures
        # can be matched against one already built.
        for team, _ in plan.values():
            fixture_week(s, team, [], self.ids)
        self.games = {}
        for pid, (team, days) in plan.items():
            s.players[pid].team = team
            s.players[pid].dnp_rate = 0.0
            self.games[pid] = fixture_week(s, team, days, self.ids)
        s.dnp.add((self.games[self.c][1].sleeper_game_id, self.c))
        s.dnp.add((self.games[self.e][1].sleeper_game_id, self.e))
        s.dnp.add((self.games[self.f][1].sleeper_game_id, self.f))
        s.locks[(2, 1, self.e)] = MON
        s.locks[(2, 2, self.f)] = MON
        s.play_through(TUE)

    def ingest(self, tmp_path, **kwargs):
        self.cfg = config_for(tmp_path, self.season)
        ingest(self.season, self.cfg, weeks=[1, 2], **kwargs)
        return self

    def digest(self, *, now: str = "2026-10-28T13:00:00+00:00", **kwargs):
        conn = connect(self.cfg)
        ctx = digest_mod.load_context(conn, "2026", params=ProjectionParams(min_pool_rows=20))
        return digest_mod.build(
            ctx,
            1,
            WED.isoformat(),
            n_sims=100,
            n_paths=100,
            live=True,
            now=datetime.fromisoformat(now),
            **kwargs,
        )

    def score(self, pid: str, n: int) -> float:
        return self.season.score(self.games[pid][n], pid)


@pytest.fixture
def week(tmp_path):
    return Week().ingest(tmp_path)


# ------------------------------------------------------------- finding 6


def test_each_player_is_called_on_his_own_open_window(week):
    """Monday's game is still bankable on Wednesday; the team's Tuesday is irrelevant."""
    report = week.digest()

    calls = {c.sleeper_id: c for c in report.calls}
    assert not report.abstained, report.note
    assert date.fromordinal(calls[week.a].day) == MON
    assert calls[week.a].score == week.score(week.a, 0)
    assert date.fromordinal(calls[week.b].day) == TUE
    assert week.d in calls


def test_a_dnp_between_two_games_closes_the_earlier_window(week):
    """Tuesday's DNP tipped after Monday's game: Monday cannot be banked, and a 0.0
    is nothing to bank."""
    report = week.digest()
    assert week.c not in {c.sleeper_id for c in report.calls}


def test_each_call_carries_the_tip_that_closes_it(week):
    report = week.digest()
    calls = {c.sleeper_id: c for c in report.calls}
    assert calls[week.a].expires_utc == week.games[week.a][1].tipoff_utc  # Thursday
    assert calls[week.d].expires_utc == week.games[week.d][1].tipoff_utc  # tonight


# ------------------------------------------------------------- finding 7


def test_a_call_whose_tip_has_passed_is_gone(week):
    """Re-run after tonight's tip: D's window shut, A's and B's are still open."""
    report = week.digest(now="2026-10-28T23:45:00+00:00")
    called = {c.sleeper_id for c in report.calls}
    assert week.d not in called
    assert {week.a, week.b} <= called


def test_a_run_before_last_nights_slate_is_final_waits(week):
    report = week.digest(now="2026-10-28T03:00:00+00:00")
    assert report.abstained
    assert "still be in progress" in report.note


def test_before_seven_utc_it_says_to_wait_not_to_ingest_again(tmp_path):
    """Its ingest ran before 07:00 too, so the stats request predates the slate's
    end. "Run ingest again" would fail the same way until 07:00."""
    w = Week().ingest(tmp_path, at="2026-10-28T05:30:00")

    report = w.digest(now="2026-10-28T06:00:00+00:00")

    assert report.abstained
    assert "Re-run after 07:00 UTC" in report.note


def test_a_game_the_nba_has_finished_but_sleeper_has_not_scored_waits(tmp_path):
    w = Week()
    blank = w.games[w.b][0]  # Tuesday, final on the NBA side
    real = w.season.stats
    w.season.stats = lambda f, sid: {} if f is blank else real(f, sid)
    w.ingest(tmp_path)

    report = w.digest()

    assert report.abstained
    assert "last night is not final yet" in report.note


# ------------------------------------------------------------- finding 2


def test_last_nights_calls_are_delivered_not_assumed_taken(week):
    """No `--locked`: the poll says what is banked, and last night is a call."""
    report = week.digest()
    assert report.state_source == "inferred"
    assert week.b not in report.banked and week.d not in report.banked
    assert {week.b, week.d} <= {c.sleeper_id for c in report.calls}


def test_a_closed_window_lock_is_read_from_the_poll(week):
    """E locked Monday and sat Tuesday: his counted value froze on Monday's game."""
    report = week.digest()
    assert report.banked == {week.e: week.score(week.e, 0)}
    assert week.e not in {c.sleeper_id for c in report.calls}


def test_the_opponents_locks_are_read_too(week):
    report = week.digest()
    assert report.opponent_state == "inferred"
    with connect(week.cfg) as conn:
        ctx = digest_mod.load_context(conn, "2026", params=ProjectionParams(min_pool_rows=20))
        theirs = digest_mod.lineup_as_of(ctx, ctx.lineup_ids(2, 2), 2, WED.toordinal() - 1)
        state = infer_state(conn, 2, 2, theirs, WED.toordinal() - 1, before="2026-10-28T13:00Z")
    assert state.banked == {week.f: week.score(week.f, 0)}


def test_a_poll_nothing_explains_is_refused(week):
    with connect(week.cfg) as conn:
        conn.execute(
            "UPDATE weekly_matchups SET counted_points = 999.5"
            " WHERE sleeper_id = ? AND week = 2"
            "   AND observed_at = (SELECT MAX(observed_at) FROM weekly_matchups WHERE week = 2)",
            (week.a,),
        )
    report = week.digest()
    assert report.abstained
    assert "lock state unclear" in report.note


def test_an_ingest_from_before_last_nights_games_is_not_fresh(tmp_path):
    """Finding 9, live: the newest complete ingest must post-date the slate it reads."""
    w = Week().ingest(tmp_path, at="2026-10-27T20:00:00")  # Tuesday evening, before the games

    report = w.digest()

    assert report.abstained
    assert "started before last night's games finished" in report.note


def test_no_poll_since_last_night_means_no_live_advice(tmp_path):
    """A fresh ingest whose matchups poll lacks this roster: state unknown, not guessed."""
    w = Week()
    w.cfg = config_for(tmp_path, w.season)
    ingest(w.season, w.cfg, weeks=[1, 2], at="2026-10-27T20:00:00")
    ingest(w.season, w.cfg, weeks=[1, 2])
    with connect(w.cfg) as conn:
        latest = conn.execute(
            "SELECT MAX(observed_at) FROM weekly_matchup_teams WHERE week = 2 AND roster_id = 1"
        ).fetchone()[0]
        for table in ("weekly_matchups", "weekly_matchup_teams"):
            conn.execute(
                f"DELETE FROM {table} WHERE week = 2 AND roster_id = 1 AND observed_at = ?",
                (latest,),
            )

    report = w.digest()

    assert report.abstained
    assert "lock state unknown" in report.note and "--locked" in report.note


def test_what_you_supply_still_wins(week):
    report = week.digest(locked={week.a: week.score(week.a, 0)})
    assert report.state_source == "supplied"
    assert report.banked == {week.a: week.score(week.a, 0)}
    assert week.a not in {c.sleeper_id for c in report.calls}


def test_the_rendered_calls_name_their_deadline(week):
    text = digest_mod.render(week.digest())
    assert "BEFORE WED 7:30PM TIP" in text, text
    assert all(len(line) <= digest_mod.WIDTH for line in text.splitlines())


# ------------------------------------------------- a call made the morning before

TUESDAY_RUN = "2026-10-27T13:00:00+00:00"


def said_on(week, as_of: date = TUE, *, lock=True, at=TUESDAY_RUN, retrospective=False):
    """Record a digest run for the morning of ``as_of`` that called A's Monday game."""
    earlier = digest_mod.Digest(
        as_of=as_of.isoformat(),
        week=2,
        roster_id=1,
        opponent_roster_id=2,
        known_through=as_of.toordinal() - 1,
        retrospective=retrospective,
        calls=[
            digest_mod.LockCall(
                sleeper_id=week.a,
                name="A",
                day=MON.toordinal(),
                score=week.score(week.a, 0),
                lock=lock,
                p_win_lock=0.6,
                p_win_pass=0.4,
                break_even=0.0,
            )
        ],
    )
    with connect(week.cfg) as conn:
        digest_mod.persist(conn, earlier, now=datetime.fromisoformat(at))


def test_a_lock_called_the_morning_before_is_named_not_assumed_taken(week):
    """Monday's game was called on Tuesday too. The poll cannot show a Tuesday lock
    before Thursday, so Wednesday still calls it and says it is a repeat."""
    said_on(week)

    report = week.digest()

    calls = {c.sleeper_id: c for c in report.calls}
    assert calls[week.a].said_lock_on == TUE.isoformat()
    assert week.a not in report.banked, "a printed call is not evidence it was taken"
    assert calls[week.b].said_lock_on is None and calls[week.d].said_lock_on is None


@pytest.mark.parametrize(
    "earlier",
    [
        pytest.param({"lock": False}, id="it said pass"),
        pytest.param({"retrospective": True}, id="a replay, never advice"),
        pytest.param({"as_of": WED, "at": "2026-10-28T12:00:00+00:00"}, id="this morning"),
        pytest.param({"at": "2026-10-28T14:00:00+00:00"}, id="made after this run"),
    ],
)
def test_only_an_earlier_mornings_live_lock_call_is_a_repeat(week, earlier):
    said_on(week, **earlier)

    report = week.digest()

    assert {c.sleeper_id: c.said_lock_on for c in report.calls}[week.a] is None


def test_a_supplied_state_already_says_what_was_taken(week):
    said_on(week)

    report = week.digest(locked={})

    assert week.a in {c.sleeper_id for c in report.calls}
    assert all(c.said_lock_on is None for c in report.calls)


def test_the_notification_names_the_repeat_and_the_digest_its_cost(week):
    said_on(week)
    report = week.digest()

    full, compact = digest_mod.render(report), digest_mod.render(report, compact=True)

    for text in (full, compact):
        assert "Tue said LOCK; ignore if you locked" in text, text
        assert all(len(line) <= digest_mod.WIDTH for line in text.splitlines())
    assert "counts as unlocked in every number here" in " ".join(full.split())
    assert "counts as unlocked" not in compact, "the phone has no totals to qualify"


def test_the_page_marks_the_call_the_notification_marked(week):
    said_on(week)
    report = week.digest()
    with connect(week.cfg) as conn:
        digest_mod.persist(conn, report, now=datetime.fromisoformat("2026-10-28T13:00:00+00:00"))
        run = advice.latest_run(conn, 1)

    page = advice.render(run, today=WED.isoformat(), now=datetime(2026, 10, 28, 14, tzinfo=UTC))

    assert {i.sleeper_id: i.said_lock_on for i in run.calls} == {
        c.sleeper_id: c.said_lock_on for c in report.calls
    }
    assert "Tuesday&rsquo;s digest said LOCK" in page
    assert "counted as unlocked until he plays again" in page


def test_a_night_whose_only_locks_are_repeats_says_so_in_the_heading(week):
    said_on(week)
    report = week.digest()
    with connect(week.cfg) as conn:
        digest_mod.persist(conn, report, now=datetime.fromisoformat("2026-10-28T13:00:00+00:00"))
        run = advice.latest_run(conn, 1)
    now = datetime(2026, 10, 28, 14, tzinfo=UTC)

    def heading(lock: set[str]):
        items = tuple(
            replace(i, action="LOCK" if i.sleeper_id in lock else "PASS") if i.is_call else i
            for i in run.items
        )
        return advice.render(replace(run, items=items), today=WED.isoformat(), now=now)

    assert "Lock now &mdash; unless you already did" in heading({week.a})
    assert "Lock now &mdash; before each player" in heading({week.a, week.b})


def test_week_uses_real_team_codes():
    assert {"ATL", "BOS", "CHI", "DAL", "DEN", "DET"} <= set(TEAMS)
    assert OPENING < MON
    assert datetime(2026, 10, 28, tzinfo=UTC).weekday() == 2


# --------------------------------------------------- reading one poll value


def games(*scores):
    """Played games on consecutive days, scores as given (None: a DNP)."""
    return [
        Game(index=i, day=100 + i, played=x is not None, score=x or 0.0)
        for i, x in enumerate(scores)
    ]


@pytest.mark.parametrize(
    ("counted", "seen", "verdict"),
    [
        (30.0, games(30.0, 45.0), BANKED),  # froze on Monday
        (45.0, games(30.0, 45.0), OPEN),  # riding, or locked last night
        (0.0, games(30.0, None), OPEN),  # sat his latest: counts 0.0 so far
        (30.0, games(30.0, 30.0), AMBIGUOUS),  # locked Monday, or riding Tuesday's 30
        (30.0, games(30.0, 30.0, 12.0), BANKED),  # one of the two 30s: banked either way
        (99.5, games(30.0, 45.0), UNRESOLVED),  # nothing he played explains it
        (7.0, [], UNRESOLVED),  # no game, yet a score
    ],
)
def test_each_reading_of_a_poll_value(counted, seen, verdict):
    assert reading(counted, seen) == verdict


def test_a_tie_between_two_games_warns_rather_than_blocking_advice(tmp_path):
    """A 41 on Monday and a 41 on Tuesday: locked Monday, or riding? Say so; keep going."""
    w = Week()
    pid = w.season.rosters[1][5]
    assert not any("WAS" in f.teams() for gs in w.games.values() for f in gs)
    mon, tue, _ = fixture_week(w.season, "WAS", [MON, TUE, THU], w.ids)
    w.season.players[pid].team, w.season.players[pid].dnp_rate = "WAS", 0.0
    real = w.season.stats
    w.season.stats = lambda f, sid: real(mon, sid) if (sid == pid and f is tue) else real(f, sid)
    w.season.play_through(TUE)
    w.ingest(tmp_path)

    report = w.digest()

    assert not report.abstained, report.note
    assert pid in {c.sleeper_id for c in report.calls}
    assert any(x.sleeper_id == pid and x.kind == "lock state ambiguous" for x in report.warnings)


def test_a_poll_silent_about_a_player_who_has_only_sat_is_not_a_mystery(tmp_path):
    """Sparse `players_points`: C's only games so far are Monday and a DNP. Drop him
    from the poll and nothing is unexplained — a DNP cannot be banked. Drop A, who
    played, and it is."""
    w = Week()
    w.season.dnp.add((w.games[w.c][0].sleeper_game_id, w.c))  # Monday too: all DNPs
    w.ingest(tmp_path)

    def silence(pid):
        with connect(w.cfg) as conn:
            conn.execute(
                "UPDATE weekly_matchups SET counted_points = NULL WHERE sleeper_id = ?"
                "   AND week = 2 AND observed_at ="
                "   (SELECT MAX(observed_at) FROM weekly_matchups WHERE week = 2)",
                (pid,),
            )

    silence(w.c)
    assert not w.digest().abstained
    silence(w.a)
    report = w.digest()
    assert report.abstained and "lock state unclear" in report.note


def decision_poll(conn, player, stamp, *, starter, slot, score):
    conn.execute(
        """INSERT OR IGNORE INTO weekly_matchup_teams
        (week,roster_id,matchup_id,poll_complete,observed_at) VALUES(2,1,1,1,?)""",
        (stamp,),
    )
    conn.execute(
        """INSERT INTO weekly_matchups
        (week,roster_id,matchup_id,sleeper_id,counted_points,is_starter,slot,observed_at)
        VALUES(2,1,1,?,?,?,?,?)""",
        (player, score, starter, slot, stamp),
    )


def test_ambiguous_start_confirmation_and_late_report(week):
    from lockin import ledger
    from lockin.cli import digest_json
    from lockin.store import frozen

    monday = MON.toordinal()
    morning = datetime(2026, 10, 28, 13, tzinfo=UTC)
    score = week.score(week.a, 0)
    with connect(week.cfg) as conn:
        decision_poll(conn, week.a, "2026-10-26T16:00:00+00:00", starter=False, slot="BN", score=0)
    before = week.digest(ledger=True)
    status = next(s for s in before.decision_state.statuses if s.sleeper_id == week.a)
    assert status.evidence.state == "ambiguous" and status.comparison
    assert week.a not in {c.sleeper_id for c in before.calls}
    assert "CHECK IN SLEEPER" in digest_mod.render(before, compact=True)
    assert "CHECK IN SLEEPER" in status.message(morning)
    assert digest_json(before)["decision_state"]["statuses"]
    with connect(week.cfg) as conn:
        digest_mod.persist(conn, before, now=morning)
        assert frozen.replay(conn, before.run_id).decision_state == before.decision_state
        games = ledger.reportable_games(conn, "2026", 1, 2, WED.isoformat(), morning.isoformat())
        option = next(g for g in games if g.sleeper_id == week.a and g.day == monday)
        assert option.can_confirm and option.score == score
        stamp = (morning + timedelta(minutes=1)).isoformat()
        ledger.record_report(
            conn,
            "2026",
            1,
            2,
            WED.isoformat(),
            week.a,
            monday,
            option.receipt,
            "STARTED",
            before=stamp,
        )
        assert not ledger.answers(conn, 2, 1)
        saved = advice.latest_run(conn, 1)
        assert saved.outdated
        page = advice.render(
            saved,
            today=WED.isoformat(),
            now=morning,
            interactive=True,
            report_options=games,
            confirm_starts=True,
        )
        assert "Started before tip" in page and "Recorded locked" in page
        assert "/game-report" not in advice.render(saved)
    after = week.digest(ledger=True, now=(morning + timedelta(minutes=2)).isoformat())
    assert week.a in {c.sleeper_id for c in after.calls} and week.a not in after.banked
    with connect(week.cfg) as conn:
        digest_mod.persist(conn, after, now=morning + timedelta(minutes=2))
        assert frozen.replay(conn, after.run_id).decision_state == after.decision_state
        late = "2026-10-29T23:45:00+00:00"
        option = next(
            g
            for g in ledger.reportable_games(conn, "2026", 1, 2, THU.isoformat(), late)
            if g.sleeper_id == week.a and g.day == monday
        )
        assert not option.can_confirm
        for roster, game_day, receipt, today, action in (
            (2, monday, option.receipt, THU.isoformat(), "LOCK"),
            (1, monday - 2, option.receipt, THU.isoformat(), "LOCK"),
            (1, monday, "forged", THU.isoformat(), "LOCK"),
            (1, monday, option.receipt, "2026-11-02", "LOCK"),
            (1, monday, option.receipt, THU.isoformat(), "STARTED"),
        ):
            with pytest.raises(ledger.NotACall):
                ledger.record_report(
                    conn, "2026", roster, 2, today, week.a, game_day, receipt, action, before=late
                )
        for _ in range(2):
            ledger.record_report(
                conn,
                "2026",
                1,
                2,
                THU.isoformat(),
                week.a,
                monday,
                option.receipt,
                "LOCK",
                before=late,
            )
        entries = conn.execute(
            "SELECT decision,source,run_id,recorded_at FROM lock_ledger"
        ).fetchall()
        assert [tuple(row) for row in entries] == [("LOCK", "reported", None, late)]
        entry = ledger.answers(conn, 2, 1)[(week.a, monday)]
        ledger.record_report(
            conn,
            "2026",
            1,
            2,
            THU.isoformat(),
            week.a,
            monday,
            ledger.token(2, 1, entry.entry_id),
            "UNDO",
            before=late,
        )
        assert not ledger.answers(conn, 2, 1)
        with pytest.raises(ledger.NotACall, match="changed"):
            ledger.record_report(
                conn,
                "2026",
                1,
                2,
                THU.isoformat(),
                week.a,
                monday,
                option.receipt,
                "LOCK",
                before=late,
            )


def test_starting_slot_swap_and_later_benching(week):
    monday = MON.toordinal()
    game = Game(0, monday, True, week.score(week.a, 0))
    with connect(week.cfg) as conn:
        decision_poll(conn, week.a, "2026-10-26T16:00:00+00:00", starter=True, slot="G", score=0)
        proof = digest_mod.lock_eligible(conn, 2, 1, week.a, game, "2026-10-28T13:00:00+00:00")
        assert proof.state == "eligible" and proof.pre_tip and proof.post_game
        decision_poll(conn, week.a, "2026-10-28T15:00:00+00:00", starter=False, slot="BN", score=0)
        proof = digest_mod.lock_eligible(conn, 2, 1, week.a, game, "2026-10-28T16:00:00+00:00")
        assert proof.state == "ineligible" and "15:00" in proof.reason


@pytest.mark.parametrize("case", ["score", "zero", "dnp", "postponed"])
def test_last_game_shows_the_score_at_risk(week, case):
    from lockin.cli import digest_json
    from lockin.core.scoring import COMPONENT_ORDER

    pid = week.d
    earlier, later = week.games[pid]
    with connect(week.cfg) as conn:
        conn.execute("DELETE FROM nba_schedule WHERE nba_game_id=?", (later.nba_game_id,))
        if case in ("zero", "dnp"):
            components = ", ".join(f"{column}=0" for column in COMPONENT_ORDER)
            conn.execute(
                f"UPDATE box_scores SET {components}, played=?"
                " WHERE sleeper_id=? AND sleeper_game_id=?",
                (case == "zero", pid, earlier.sleeper_game_id),
            )
            conn.execute(
                "UPDATE weekly_matchups SET counted_points=0"
                " WHERE week=2 AND roster_id=1 AND sleeper_id=?",
                (pid,),
            )
            decision_poll(
                conn, pid, "2026-10-27T16:00:00+00:00", starter=True, slot="UTIL", score=0
            )
        if case == "postponed":
            conn.execute(
                """INSERT INTO game_links (sleeper_game_id, game_date, team_a, team_b, state)
                VALUES (?,?,?,?, 'postponed')""",
                (later.sleeper_game_id, WED.isoformat(), later.home, later.away),
            )
            conn.execute(
                """INSERT INTO box_scores
                (sleeper_game_id,sleeper_id,season,season_type,fantasy_week,game_date,
                 played,raw_stats,ingested_at) VALUES (?,?,'2026','regular',2,?,0,'{}','t')""",
                (later.sleeper_game_id, pid, WED.isoformat()),
            )
    report = week.digest(ledger=True)
    status = next(s for s in report.decision_state.statuses if s.sleeper_id == pid)
    phrase = {
        "zero": "KEEP 0",
        "dnp": "FINAL DNP",
        "score": "Benching him risks",
        "postponed": "postponed",
    }[case]
    assert phrase in status.message()
    assert phrase in digest_mod.render(report, compact=True).replace("\n  ", " ")
    assert any(s["sleeper_id"] == pid for s in digest_json(report)["decision_state"]["statuses"])
    assert not any(c.sleeper_id == pid for c in report.calls)
    with connect(week.cfg) as conn:
        digest_mod.persist(conn, report)
        page = advice.render(advice.latest_run(conn, 1), today=WED.isoformat())
        assert phrase in page
    if case == "postponed":
        with connect(week.cfg) as conn:
            conn.execute(
                """INSERT INTO start_confirmations
                (week,roster_id,sleeper_id,game_day,state,recorded_at)
                VALUES(2,1,?,?,'BENCHED','2026-10-28T12:59:00+00:00')""",
                (pid, TUE.toordinal()),
            )
        revised = week.digest(ledger=True)
        check = next(s for s in revised.decision_state.statuses if s.sleeper_id == pid)
        assert "postponed" in check.message() and "benched" in check.message()
        assert revised.my_total == pytest.approx(report.my_total - status.score)


def test_report_correction_replaces_only_the_selected_game(week):
    from lockin import ledger

    now = "2026-10-30T13:01:00+00:00"
    week.season.play_through(THU)
    ingest(week.season, week.cfg, weeks=[1, 2])
    with connect(week.cfg) as conn:
        ledger.record(
            conn,
            week=2,
            roster_id=1,
            sleeper_id=week.a,
            game_day=MON.toordinal(),
            decision=ledger.PASS,
            source="cli",
            recorded_at="2026-10-28T13:01:00+00:00",
        )

        def option(on):
            return next(
                g
                for g in ledger.reportable_games(conn, "2026", 1, 2, FRI.isoformat(), now)
                if g.sleeper_id == week.a and g.day == on.toordinal()
            )

        first, second = option(MON), option(THU)
        ledger.record(
            conn,
            week=2,
            roster_id=1,
            sleeper_id=week.a,
            game_day=first.day,
            decision=ledger.PASS,
            source="cli",
            recorded_at=now,
        )
        with pytest.raises(ledger.NotACall, match="changed"):
            ledger.record_report(
                conn,
                "2026",
                1,
                2,
                FRI.isoformat(),
                week.a,
                first.day,
                first.receipt,
                "LOCK",
                before=now,
            )
        first = option(MON)
        ledger.record_report(
            conn,
            "2026",
            1,
            2,
            FRI.isoformat(),
            week.a,
            second.day,
            second.receipt,
            "LOCK",
            before=now,
        )
        with pytest.raises(ledger.NotACall, match="changed"):
            ledger.record_report(
                conn,
                "2026",
                1,
                2,
                FRI.isoformat(),
                week.a,
                first.day,
                first.receipt,
                "LOCK",
                before=now,
            )
        first = option(MON)
        with pytest.raises(ledger.NotACall, match="Explicitly correct"):
            ledger.record_report(
                conn,
                "2026",
                1,
                2,
                FRI.isoformat(),
                week.a,
                first.day,
                first.receipt,
                "LOCK",
                before=now,
            )
        ledger.record_report(
            conn,
            "2026",
            1,
            2,
            FRI.isoformat(),
            week.a,
            first.day,
            first.receipt,
            "CORRECT",
            before=now,
        )
        state = ledger.state(
            conn,
            2,
            1,
            {
                week.a: [
                    Game(0, first.day, True, first.score),
                    Game(1, second.day, True, second.score),
                ]
            },
            THU.toordinal(),
            before=None,
        )
        assert state.banked == {week.a: first.score} and not state.problems
        assert [(k[1], v.decision) for k, v in state.answers.items()] == [(first.day, "LOCK")]


def test_restoring_a_starter_does_not_restore_live_advice(week):
    from lockin import serve

    report = week.digest(ledger=True)
    src = serve.Sources(week.cfg.db_path, week.cfg.db_path, 1, "2026", WED.isoformat)
    with connect(week.cfg) as conn:
        digest_mod.persist(conn, report, now=datetime(2026, 10, 28, 13, tzinfo=UTC))
        for hour in (14, 15):
            for status in report.decision_state.statuses:
                starting = hour == 15 or status.sleeper_id != week.a
                decision_poll(
                    conn,
                    status.sleeper_id,
                    f"2026-10-28T{hour}:00:00+00:00",
                    starter=starting,
                    slot="UTIL" if starting else "BN",
                    score=0,
                )
        conn.execute(
            "UPDATE weekly_matchup_teams SET poll_complete=0 WHERE observed_at=?",
            ("2026-10-28T14:00:00+00:00",),
        )
    assert "Forecast outdated" not in serve._advice_page(src)
    with connect(week.cfg) as conn:
        conn.execute(
            "UPDATE weekly_matchup_teams SET poll_complete=1 WHERE observed_at=?",
            ("2026-10-28T14:00:00+00:00",),
        )
    assert "Forecast outdated" in serve._advice_page(src)


@pytest.mark.parametrize("digest_ledger,server_ledger", [(False, True), (True, False)])
def test_lock_reporting_requires_ledger_in_digest_and_server(
    week, monkeypatch, digest_ledger, server_ledger
):
    from urllib.parse import urlencode

    from lockin import ledger, serve

    morning = datetime(2026, 10, 28, 13, tzinfo=UTC)
    monkeypatch.setattr(serve, "now_iso", morning.isoformat)
    src = serve.Sources(week.cfg.db_path, week.cfg.db_path, 1, "2026", WED.isoformat, server_ledger)
    with connect(week.cfg) as conn:
        decision_poll(conn, week.a, "2026-10-26T16:00:00+00:00", starter=False, slot="BN", score=0)
    report = week.digest(ledger=digest_ledger)
    with connect(week.cfg) as conn:
        digest_mod.persist(conn, report, now=morning)
        games = ledger.reportable_games(conn, "2026", 1, 2, WED.isoformat(), morning.isoformat())
        game = next(g for g in games if g.sleeper_id == week.a)
    page = serve._advice_page(src)
    assert "Started before tip" in page
    assert "Recorded locked" not in page and 'action="/ledger"' not in page
    fields = dict(
        week=2,
        sleeper_id=week.a,
        game_day=game.day,
        receipt=game.receipt,
        decision="LOCK",
        confirm=1,
    )
    with pytest.raises(serve.Refused, match="ledger digest"):
        serve.record_game_report(src, urlencode(fields).encode())
    with connect(week.cfg) as conn:
        assert not ledger.answers(conn, 2, 1)


def test_stale_open_call_does_not_announce_expiration(week):
    from lockin import ledger

    now = datetime(2026, 10, 28, 13, tzinfo=UTC)
    report = week.digest(ledger=True)
    report.calls = [replace(c, lock=True) for c in report.calls[:2]]
    assert len(report.calls) == 2
    first = report.calls[0]
    with connect(week.cfg) as conn:
        digest_mod.persist(conn, report, now=now)
        ledger.record(
            conn,
            week=2,
            roster_id=1,
            sleeper_id=first.sleeper_id,
            game_day=first.day,
            decision="LOCK",
            source="cli",
            recorded_at=(now + timedelta(minutes=1)).isoformat(),
        )
        run = advice.latest_run(conn, 1)
    page = advice.render(run, today=WED.isoformat(), now=now + timedelta(minutes=2))
    assert "Review open decisions" in page and "REVIEW" in page
    assert "windows have closed" not in page and "Lock now" not in page
