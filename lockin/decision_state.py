"""Decision-time evidence for exact games, independent of the lock ledger."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime

from lockin import clock
from lockin.projections import date_of
from lockin.state import slate_final_at


@dataclass(frozen=True)
class Evidence:
    state: str
    reason: str
    pre_tip: str | None = None
    post_game: str | None = None
    confirmation: str | None = None


def table_exists(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone() is not None


def eligibility(
    conn, week, roster, player, day, score, before, *, until=None, use_confirmation=True
):
    """Read starters across the tip, treating starting-slot changes as continuous."""
    rows = conn.execute(
        """SELECT n.tipoff_utc FROM box_scores b JOIN game_links g USING(sleeper_game_id)
        LEFT JOIN nba_schedule n USING(nba_game_id)
        WHERE b.sleeper_id=? AND b.game_date=? AND b.fantasy_week=?
        AND NOT COALESCE(g.is_exhibition,0)""",
        (player, date_of(day), week),
    ).fetchall()
    tip = clock.aware_utc(rows[0][0]) if len(rows) == 1 else None
    if tip is None or tip >= clock.utc(before):
        return Evidence("unresolved", "Game tipoff is unverified.")
    polls = conn.execute(
        """SELECT t.observed_at,t.poll_complete,m.is_starter,m.counted_points
        FROM weekly_matchup_teams t LEFT JOIN weekly_matchups m
        ON t.week=m.week AND t.roster_id=m.roster_id AND t.observed_at=m.observed_at
        AND m.sleeper_id=? WHERE t.week=? AND t.roster_id=? AND t.observed_at<?
        ORDER BY t.observed_at DESC""",
        (player, week, roster, before),
    ).fetchall()
    polls = [p for p in polls if until is None or clock.utc(p[0]) < until]
    pre = next((p for p in polls if clock.utc(p[0]) <= tip and p[1]), None)
    after = [p for p in polls if clock.utc(p[0]) > tip]
    settled = [p for p in after if p[1] and p[0] >= slate_final_at(day)]
    post = settled[0] if settled else None
    pre_at, post_at = pre[0] if pre else None, post[0] if post else None
    confirmation = None
    if use_confirmation and table_exists(conn, "start_confirmations"):
        confirmation = conn.execute(
            """SELECT state,recorded_at FROM start_confirmations
            WHERE week=? AND roster_id=? AND sleeper_id=? AND game_day=? AND recorded_at<?
            ORDER BY entry_id DESC LIMIT 1""",
            (week, roster, player, day, before),
        ).fetchone()
    confirmed, confirmed_at = confirmation if confirmation else (None, None)

    def result(state, reason):
        return Evidence(state, reason, pre_at, post_at, confirmed_at)

    if confirmed == "BENCHED":
        return result("ineligible", "Manager confirmed the player was benched.")
    benched = next((p for p in after if p[1] and not p[2]), None)
    if benched:
        return result("ineligible", f"Post-tip poll at {benched[0]} shows him out of the lineup.")
    if pre and not pre[2] and clock.utc(pre[0]) == tip:
        return result("ineligible", "A complete poll at tipoff shows the player on the bench.")
    if pre and pre[2] is None:
        return result("unresolved", "The pre-tip poll did not show him on this roster.")
    if not post:
        return result("unresolved", "No complete settled-game lineup poll.")
    if post[3] is None or abs(post[3] - score) > 0.005:
        return result("unresolved", "The counted score conflicts with the box score.")
    if confirmed == "STARTED":
        return result("eligible", "Manager verified the start and score availability in Sleeper.")
    if pre and pre[2]:
        return result("eligible", "Pre-tip starter and matching post-game starter score.")
    if pre:
        return result("ambiguous", "The start time is unknown between lineup polls.")
    if score != 0 and all(p[1] and p[2] for p in after):
        return result("eligible", "A complete post-game poll credits the starter's box score.")
    return result("unresolved", "The available polls cannot verify the start.")


@dataclass(frozen=True)
class Status:
    sleeper_id: str
    name: str
    kind: str
    day: int | None
    score: float | None
    evidence: Evidence
    expires_utc: str | None = None
    comparison: dict | None = None

    def message(self, now: datetime | None = None, *, actionable: bool = True) -> str:
        from lockin.digest import deadline_label

        game = f" · {date_of(self.day)} game" if self.day else ""
        reason = self.evidence.reason
        score = f"{self.score:g}" if self.score is not None else ""
        deadline = clock.aware_utc(self.expires_utc)
        if now is not None and deadline is not None and now >= deadline:
            return (
                f"WINDOW CLOSED{game} · {score} points. "
                f"Closed at {deadline_label(self.expires_utc)}."
            )
        if self.comparison and deadline and actionable:
            c = self.comparison
            return (
                f"CHECK IN SLEEPER{game} · {score} points. {reason} If you started him "
                f"and Sleeper still offers the lock, {c['action']} {score} before "
                f"{deadline_label(self.expires_utc)}. {c['explanation']}."
            )
        if self.kind == "final":
            if self.evidence.state == "ineligible":
                return f"FINAL SCORE UNAVAILABLE{game} · {score} points. {reason}"
            if self.evidence.state != "eligible":
                guidance = (
                    "Verify that Sleeper credits this game before moving him. "
                    "Benching can cost the score if it is available."
                )
                if actionable and self.evidence.state == "ambiguous" and self.score > 0:
                    guidance += " If eligible, keep him starting and lock the score to secure it."
                return f"CHECK {score} — FINAL GAME{game} · No games left. {reason} {guidance}"
            if not actionable:
                return (
                    f"FINAL GAME{game} · {score} points. No games left. Verify the current lineup."
                )
            guidance = (
                f"Keep him starting to preserve the score. If you want to commit the slot, "
                f"lock {score} in Sleeper before changing your lineup. "
                "Benching him risks losing those points."
                if self.score > 0
                else "Check for a legal replacement before committing the slot."
            )
            return f"KEEP {score} — FINAL GAME{game} · No games left. {guidance}"
        if self.kind == "dnp":
            return f"0 — FINAL DNP{game} · No games left. Check for a legal replacement."
        if self.kind == "pending":
            return reason
        window = f" Next tip {deadline_label(self.expires_utc)}." if deadline else ""
        points = f" · {score} points" if score else ""
        return f"CHECK IN SLEEPER{game}{points}. {reason}{window}"


def token(*values):
    """Reject forms whose displayed game or standing record has changed."""
    return hashlib.sha256(repr(values).encode()).hexdigest()[:24]


@dataclass
class DecisionState:
    statuses: list[Status]
    banked_games: dict[str, int]
    read_at: str | None = None

    @classmethod
    def from_dict(cls, payload):
        statuses = [
            Status(**(row | {"evidence": Evidence(**row["evidence"])}))
            for row in payload["statuses"]
        ]
        return cls(statuses, payload["banked_games"], payload.get("read_at"))

    @property
    def forecast_assumption(self):
        finals = [
            status
            for status in self.statuses
            if status.kind == "final" and status.evidence.state != "ineligible"
        ]
        if not finals:
            return ""
        text = (
            "Forecast assumes final-game starters stay in the lineup. Locking commits the slot. "
            "Leaving them starting preserves flexibility. Replacement lineups are unevaluated."
        )
        if any(status.evidence.state != "eligible" for status in finals):
            text += " Verify the credit for final scores marked CHECK."
        return text
