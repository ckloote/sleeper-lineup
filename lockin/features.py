"""Single-factor, offline sensitivity tests. These are uncalibrated hypotheses."""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing

import numpy as np

from lockin.backtest import stream
from lockin.core.scoring import COMPONENT_INDEX, score_matrix
from lockin.projections import date_of, day_index, load_panel, observed_scores
from lockin.store import db, identity


def prior_scores(path, ctx):
    """Read returning players by stable player ID, rescored for today's league."""
    with closing(db.connect_readonly(path)) as source:
        previous = identity.read(source)
        if not previous or int(previous.season) != int(ctx.season) - 1:
            raise ValueError("The prior must be the immediately preceding season.")
        panel = load_panel(source, previous.season)
        scores = observed_scores(panel, ctx.source.scoring)
        return {
            p: float(scores[panel.offsets[p] : panel.offsets[p] + len(h)][h.played].mean())
            for p, h in panel.histories.items()
            if h.played.any()
        }


class Trial:
    """Change one feature at a time on the same player streams."""

    def __init__(self, market, feature, prior_db=None):
        self.feature = feature
        self.market = market
        ctx = market.ctx
        self.prior = prior_scores(prior_db, ctx) if prior_db else {}
        self.team = dict(ctx.conn.execute("SELECT sleeper_id,team FROM players"))
        self.pace = defaultdict(list)
        self.allowed = defaultdict(list)
        self.opponent = {}
        self.out = defaultdict(int)
        for pid, tag in market.tags.items():
            if tag.lower() == "out" and pid in ctx.panel.histories:
                h = ctx.panel.history(pid).before(market.day)
                if h.played.any() and h.minutes[h.played][-10:].mean() > 20:
                    self.out[self.team.get(pid)] += 1
        for team, opp, poss, pts in ctx.conn.execute(
            """SELECT b.team,b.opponent,
            b.fga+.44*b.fta-b.oreb+b.tov,b.pts FROM box_scores b JOIN game_links g
            USING(sleeper_game_id) WHERE is_team_row AND b.game_date<? AND g.state='final'
            AND NOT coalesce(g.is_exhibition,0)""",
            (market.report.as_of,),
        ):
            if poss and pts:
                self.pace[team].append(poss)
                self.allowed[opp].append(pts / poss)
        for day, a, b in ctx.conn.execute(
            "SELECT game_date,home_team,away_team FROM nba_schedule "
            "WHERE season=? AND game_date BETWEEN ? AND ?",
            (ctx.season, market.report.as_of, date_of(market.day + 6)),
        ):
            self.opponent[a, day_index(day)] = b
            self.opponent[b, day_index(day)] = a
        self.applied = {}

    def uniforms(self, pid, days, n, seed):
        if self.feature != "shared-absence":
            return None
        # Mixture copula. Keep marginal uniform draws while sharing a small
        # fraction of game-day availability shocks among teammates.
        week = self.market.mine[0]
        own = stream(seed, 41, week, pid)
        draws = own.random((n, len(days)))
        for k, day in enumerate(days):
            rng = stream(seed, 42, week, f"{self.team.get(pid) or pid}/{day}")
            shared = rng.random(n) < 0.1
            draws[shared, k] = rng.random(shared.sum())
        return draws

    @staticmethod
    def relative(groups, key):
        league = [x for v in groups.values() for x in v]
        values = groups.get(key, [])
        if not league or not values:
            return 1.0
        return (sum(values) / np.mean(league) + 10) / (len(values) + 10)

    def apply(self, pid, days, scores, played):
        ctx = self.market.ctx
        h = ctx.panel.history(pid).before(self.market.day)
        own = score_matrix(h.components[h.played], ctx.source.scoring)
        team = self.team.get(pid)
        for i, day in enumerate(days):
            opp = self.opponent.get((team, day))
            scale, delta = 1.0, 0.0
            if self.feature == "prior" and pid in self.prior:
                center = own.mean() if len(own) else 30.0
                delta = (self.prior[pid] - center) * 5 / (5 + len(own))
            if self.feature == "usage" and len(own) >= 5:
                attempts = h.components[h.played][
                    :, [COMPONENT_INDEX[k] for k in ("fga", "fta", "tov")]
                ]
                volume = attempts @ np.array([1.0, 0.44, 1.0])
                scale = (volume[-4:].mean() + 10) / (volume.mean() + 10)
            if self.feature == "teammates" and day == self.market.day:
                scale += 0.025 * min(self.out[team], 3)
            if self.feature == "pace":
                scale = (self.relative(self.pace, team) + self.relative(self.pace, opp)) / 2
            if self.feature == "opponent":
                scale = self.relative(self.allowed, opp)
            if self.feature == "rest" and len(h) > 1 and len(own):
                previous = days[i - 1] if i else h.day[-1]
                if day - previous == 1:
                    short = (np.diff(h.day, prepend=h.day[0] - 7) == 1)[h.played]
                    delta = (own[short].sum() - own.mean() * short.sum()) / (short.sum() + 10)
            if scale != 1 or delta != 0:
                self.applied[f"{pid}/{date_of(day)}"] = (float(scale), float(delta))
                scores[:, i] = np.where(
                    played[:, i], np.rint(2 * (scores[:, i] * scale + delta)) / 2, 0.0
                )
