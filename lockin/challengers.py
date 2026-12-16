"""Experimental sources. All model inputs refer to the forecast time."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from lockin import clock
from lockin.core.projections import EWMAProjectionSource, _coerce_line
from lockin.core.scoring import COMPONENT_INDEX, score_matrix
from lockin.ingest.sleeper import designations_as_of


@dataclass(frozen=True)
class Evidence:
    missed: int = 0
    games: int = 0

    def adjust(self, baseline):
        return (self.missed + 10 * baseline) / (self.games + 10)


def training(conn, week):
    """Earlier weeks only. Pair each label with its own morning poll and tag."""
    counts = defaultdict(Evidence)
    rows = conn.execute(
        """SELECT DISTINCT week,as_of,min(generated_at) FROM digest_runs
        WHERE week>=3 AND week<? AND NOT coalesce(retrospective,0) AND p_win IS NOT NULL
        GROUP BY week,as_of ORDER BY as_of""",
        (week,),
    )
    for w, day, stamp in rows:
        tags = designations_as_of(conn, stamp)
        if tags is None:
            continue
        for pid, started, played in conn.execute(
            """
            SELECT m.sleeper_id,m.is_starter,b.played FROM weekly_matchups m JOIN (
              SELECT roster_id,max(observed_at) AS observed_at FROM weekly_matchup_teams
              WHERE week=? AND observed_at<? GROUP BY roster_id
            ) USING(roster_id,observed_at)
            JOIN box_scores b ON b.sleeper_id=m.sleeper_id AND b.game_date=?
            JOIN game_links g ON b.sleeper_game_id=g.sleeper_game_id
            WHERE m.week=? AND g.state='final' AND NOT coalesce(g.is_exhibition,0)
        """,
            (w, stamp, day, w),
        ):
            key = bool(started), tags.get(pid, "clear")
            old = counts[key]
            counts[key] = Evidence(old.missed + int(not played), old.games + 1)
    return counts


@dataclass
class Availability:
    stamp: str
    tags: dict | None
    evidence: dict
    starters: set
    tips: dict
    start_share: dict

    def adjust(self, pid, game_day, p):
        if self.tags is None:
            return p
        starter = pid in self.starters
        tag = self.tags.get(pid, "clear")
        # Shrink uncertain role membership toward observed starting frequency.
        share = self.start_share.get(pid, float(starter))
        started_weight = 0.75 * int(starter) + 0.25 * share
        tagged = sum(
            weight * self.evidence.get((group, tag), Evidence()).adjust(p)
            for group, weight in [(True, started_weight), (False, 1 - started_weight)]
        )
        tip = clock.aware_utc(self.tips.get((pid, game_day)))
        forecast = clock.utc(self.stamp)
        hours = (tip - forecast).total_seconds() / 3600 if tip else 24
        horizon = game_day - forecast.astimezone(clock.zone()).date().toordinal()
        # Same-day signal, then a trial 36-hour recovery half-life. Rest and
        # recent absence streaks already enter the logistic path hazard.
        weight = 1 if horizon == 0 else 2 ** (-max(hours, 0) / 36)
        return np.clip(p + (tagged - p) * weight, 0.0, 1.0)


class Direct(EWMAProjectionSource):
    """Role-sensitive empirical residuals around a partially pooled score mean."""

    def _draw_played_scores(self, sleeper_id, hist, as_of, rng, n, *, form=None):
        mask = hist.played
        own = score_matrix(hist.components[mask], self.scoring)
        minutes = hist.minutes[mask]
        recent = minutes[-4:].mean() if len(own) else self._cohort_minutes(as_of)
        pool = (self.panel.day < as_of) & self.panel.played
        same = pool & (np.abs(self.panel.minutes - recent) < 6)
        donors = score_matrix(
            self.panel.components[same if same.sum() >= 10 else pool], self.scoring
        )
        if not len(donors):
            return super()._draw_played_scores(sleeper_id, hist, as_of, rng, n, form=form)
        prior = donors.mean()
        level = (own.sum() + 5 * prior) / (len(own) + 5)
        draws = rng.choice(donors - prior, n)
        if len(own):
            level *= np.clip((recent + 15) / (minutes.mean() + 15), 0.8, 1.2)
            use = rng.random(n) < len(own) / (len(own) + 8)
            draws[use] = rng.choice(own - own.mean(), use.sum())
        return np.rint(2 * (level + draws)) / 2


def coherent(lines):
    out = _coerce_line(lines)
    i = COMPONENT_INDEX
    # Keep enough non-three attempts to account for every made two.
    out[:, i["fga"]] = np.maximum(
        out[:, i["fga"]], out[:, i["tpa"]] + out[:, i["fgm"]] - out[:, i["tpm"]]
    )
    out[:, i["pts"]] = 2 * out[:, i["fgm"]] + out[:, i["tpm"]] + out[:, i["ftm"]]
    return out


class Revised(EWMAProjectionSource):
    """Gradual donor weighting, recent minutes and coherent shooting lines."""

    def _own_weight(self, n_own):
        return n_own / (n_own + 5)

    def _draw_minutes(self, hist, own, as_of, rng, n):
        minutes = super()._draw_minutes(hist, own, as_of, rng, n)
        if len(own):
            minutes = 0.7 * minutes + 0.3 * rng.choice(hist.minutes[own[-5:]], n)
            if not hist.played[-1]:
                minutes *= 0.9
        return minutes

    def _line(self, lines):
        return coherent(lines)


SOURCES = {"ewma": EWMAProjectionSource, "direct": Direct, "revised": Revised}


def conditioned(train, train_played, paths, played):
    """Least-squares stopping with independent training and test trajectories."""
    payoff = train[:, -1].copy()
    result = paths[:, -1].copy()

    def features(x, mask, k):
        return np.column_stack(
            [np.ones(len(x)), mask[:, k], x[:, k], mask[:, : k + 1].mean(axis=1)]
        )

    for k in reversed(range(paths.shape[1] - 1)):
        design = features(train, train_played, k)
        beta = np.linalg.lstsq(design, payoff, rcond=None)[0]
        for x, mask, y in ((train, train_played, payoff), (paths, played, result)):
            take = mask[:, k] & (x[:, k] > features(x, mask, k) @ beta)
            y[take] = x[take, k]
    return result
