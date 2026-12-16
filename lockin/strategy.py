"""Prospective research only. No experimental action writes to the ledger."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np

from lockin import clock, digest, lineups, rotation
from lockin.backtest import stream
from lockin.challengers import SOURCES, Availability, conditioned, training
from lockin.core.eligibility import NoValidLineup, assign_slots
from lockin.core.joint import Futures, exact_probability, optimize, validate
from lockin.core.winprob import apply_base_policy, base_policy_thresholds, win_probability
from lockin.ingest.sleeper import designations_as_of
from lockin.slate import week_slate
from lockin.store import frozen


@dataclass
class Path:
    days: list
    scores: np.ndarray
    played: np.ndarray
    value: np.ndarray
    after_today: np.ndarray


def draw(
    source, pid, games, week, day, scale, n, seed, availability=None, conditional=False, trial=None
):
    """A stream is independent of roster order and which branches are visited."""
    days = [g.day for g in games if g.day >= day]
    mask = np.empty((n, len(days)), dtype=bool)
    if not days:
        last = games[-1].score if games and games[-1].played else 0.0
        x = np.full(n, last)
        return Path(days, np.empty((n, 0)), mask, x, x)

    def simulate(key, played):
        draws = source.project_path(
            pid,
            day,
            days,
            [week] * len(days),
            rng=stream(seed, key, week, f"{pid}/{day}/{days}"),
            n_paths=n,
            dnp_scale=scale,
            played_out=played,
            availability=availability,
            uniforms=trial.uniforms(pid, days, n, seed + key) if trial else None,
        )
        if trial:
            trial.apply(pid, days, draws, played)
        return draws

    scores = simulate(10, mask)
    rules = base_policy_thresholds(scores)
    value = apply_base_policy(scores, rules, mask)
    if conditional and len(days) > 1:
        flags = np.empty_like(mask)
        value = conditioned(simulate(11, flags), flags, scores, mask)
    rules[0] = np.inf
    return Path(days, scores, mask, value, apply_base_policy(scores, rules, mask))


def waitable(calls, next_check, retain):
    return {
        c.sleeper_id
        for c in calls
        if c.sleeper_id in retain and (tip := clock.aware_utc(c.expires_utc)) and tip > next_check
    }


class Market:
    """One decision instant. Draw both sides and every alternative from this state."""

    def __init__(self, ctx, report, stamp):
        self.ctx, self.report, self.stamp = ctx, report, stamp
        w = report.week
        self.day = report.as_of_day
        self.mine = (w, report.roster_id)
        self.theirs = (w, report.opponent_roster_id)
        players = []
        self.usable = set()
        shares = {}
        self.roles = {}
        for key in (self.mine, self.theirs):
            _, rid = key
            ids = ctx.lineups[key] + ctx.benches.get(key, [])
            usage = rotation.lineup_usage(ctx.conn, ctx.panel, rid, through_day=self.day - 1)
            shares.update({p: v.share for p, v in usage.items()})
            players += ids
            self.roles.update({p: (rid, p in ctx.lineups[key]) for p in ids})
            self.usable.update(
                r[0]
                for r in ctx.conn.execute(
                    """
                SELECT sleeper_id FROM rosters WHERE roster_id=? AND reserve=0 AND
                observed_at=(SELECT max(observed_at) FROM rosters WHERE roster_id=?
                    AND observed_at<?)""",
                    (rid, rid, stamp),
                )
            )
        self.slate = week_slate(
            ctx.conn, ctx.panel, ctx.scores, ctx.season, w, players, self.day - 1, live=True
        )
        self.names = digest.player_names(ctx.conn, players)
        self.positions = {
            pid: json.loads(pos or "[]")
            for pid, pos in ctx.conn.execute("SELECT sleeper_id,positions FROM players")
            if pid in self.roles
        }
        tags = designations_as_of(ctx.conn, stamp)
        self.tags = tags or {}
        self.tipped = set()
        self.blocked = {p for p, _ in self.slate.warnings + self.slate.unsettled}
        for p in players:
            if not self.positions.get(p) or self.tags.get(p, "").lower() in digest.UNAVAILABLE:
                self.blocked.add(p)
            for g in self.slate.games.get(p, []):
                if g.day == self.day:
                    tip = clock.aware_utc(self.slate.tipoff.get((p, g.day)))
                    if not tip or tip <= clock.utc(stamp):
                        self.tipped.add(p)
        self.usable -= self.blocked | self.tipped
        # Unknown membership or IR status is not permission to promote.
        if tags is None:
            self.usable.clear()
        self.health = Availability(
            stamp,
            tags,
            training(ctx.conn, w),
            {p for p, (_, s) in self.roles.items() if s},
            self.slate.tipoff,
            shares,
        )
        self.calls = {c.sleeper_id: c for c in report.calls}
        self.eligible = {}
        for p in ctx.lineups[self.theirs]:
            self.eligible[p] = [
                g
                for g in self.slate.games.get(p, [])
                if g.day < self.day and g.played and self.was_start(p, g)
            ]

    def was_start(self, p, g):
        # Only a known starting stint may contribute to an opposing lock.
        row = self.ctx.conn.execute(
            """SELECT m.is_starter FROM weekly_matchup_teams t
            LEFT JOIN weekly_matchups m ON m.week=t.week AND m.roster_id=t.roster_id
            AND m.observed_at=t.observed_at AND m.sleeper_id=?
            WHERE t.week=? AND t.roster_id=? AND t.observed_at>=? AND t.observed_at<?
            ORDER BY t.observed_at LIMIT 1""",
            (p, *self.theirs, digest.slate_final_at(g.day), self.stamp),
        ).fetchone()
        return (
            bool(row and row[0])
            and not self.ctx.conn.execute(
                """
            SELECT 1 FROM weekly_matchup_teams t LEFT JOIN weekly_matchups m
            ON m.week=t.week AND m.roster_id=t.roster_id AND m.observed_at=t.observed_at
            AND m.sleeper_id=? WHERE t.week=? AND t.roster_id=? AND t.observed_at>=?
            AND t.observed_at<? AND NOT coalesce(m.is_starter,0) LIMIT 1""",
                (p, *self.theirs, digest.slate_final_at(g.day), self.stamp),
            ).fetchone()
        )

    def sample(self, n, seed, model="ewma", adjust=True, conditional=False, trial=None):
        ctx = self.ctx
        source = SOURCES[model](ctx.panel, ctx.source.scoring, ctx.source.params)
        return {
            p: draw(
                source,
                p,
                self.slate.games.get(p, []),
                self.mine[0],
                self.day,
                ctx.dnp_scale.get(self.mine[0], 1.0) if starter else 1.0,
                n,
                seed,
                self.health if adjust else None,
                conditional,
                trial,
            )
            for p, (_, starter) in sorted(self.roles.items())
        }

    def opponents(self, paths):
        lineup = self.ctx.lineups[self.theirs]

        def count(p, style):
            path = paths[p]
            seen = self.eligible[p]
            if style == "early":
                if seen:
                    return seen[0].score
                if path.days:
                    return apply_base_policy(path.scores, [-np.inf] * len(path.days), path.played)
            if style == "missed":
                return path.scores[:, -1] if path.days else path.value
            bonus = 10 if style == "upside" else 0
            for g in seen:
                if g.score > path.value.mean() + bonus:
                    return g.score
            if path.days and bonus:
                return apply_base_policy(
                    path.scores,
                    np.asarray(base_policy_thresholds(path.scores)) + bonus,
                    path.played,
                )
            return path.value

        n = len(next(iter(paths.values())).value)
        states = {
            k: sum((count(p, k) for p in lineup), np.zeros(n))
            for k in ("early", "greedy", "upside", "missed")
        }
        pool = sorted(
            set(lineup)
            | {
                p
                for p in self.ctx.benches.get(self.theirs, [])
                if p in self.usable and paths[p].days
            }
        )
        if (
            not self.tipped.intersection(lineup)
            and len(lineup) == 6
            and any(p not in lineup for p in pool)
        ):
            try:
                field = assign_slots(
                    self.ctx.slot_names[self.theirs],
                    pool,
                    self.positions,
                    {p: paths[p].value.mean() for p in pool},
                )
            except NoValidLineup:
                pass
            else:
                states["active"] = sum(paths[p].value for p in field.values())
        return states

    def futures(self, paths, seed):
        opp = self.opponents(paths)
        n = len(next(iter(opp.values())))
        mixed = np.empty(n)
        indices = stream(seed, 17, self.mine[0], self.day).integers(len(opp), size=n)
        for i, x in enumerate(opp.values()):
            mixed[indices == i] = x[indices == i]
        bank = self.report.banked
        base = sum(
            (paths[p].value for p in self.ctx.lineups[self.mine] if p not in bank),
            np.full(n, sum(bank.values()), dtype=float),
        )
        replacements = {p: c.score - paths[p].value for p, c in self.calls.items()}
        # This observable signal contains tonight's scores only.
        signal = sum(
            (
                sign * paths[p].scores[:, 0]
                for key, sign in [(self.mine, 1), (self.theirs, -1)]
                for p in self.ctx.lineups[key]
                if p not in bank and paths[p].days[:1] == [self.day]
            ),
            np.zeros(n),
        )
        return Futures(base, replacements, mixed), opp, signal

    def forecast(self, paths, baseline):
        out = []
        for pid, path in paths.items():
            for k, day in enumerate(path.days):
                row = dict(
                    pid=pid,
                    day=day,
                    role=self.roles[pid],
                    tag=self.tags.get(pid, "clear"),
                    horizon=day - self.day,
                    baseline=float((~baseline[pid].played[:, k]).mean()),
                    adjusted=float((~path.played[:, k]).mean()),
                )
                out.append(row)
        return out

    def plan(
        self,
        seed=20260815,
        model="ewma",
        adjust=True,
        conditional=False,
        miss=0.1,
        budget=1.0,
        initial=2000,
        refine=20000,
        feature=None,
        prior_db=None,
    ):
        report = self.report

        from lockin.features import Trial

        trial = Trial(self, feature, prior_db) if feature else None

        def sample(n, s):
            return self.sample(n, s, model, adjust, conditional, trial)

        n = initial
        train, _, signal = self.futures(sample(n, seed), seed)
        _, effects = optimize(train)
        if any(row["close"] for row in effects.values()):
            n = refine
            train, _, signal = self.futures(sample(n, seed), seed)
        paths = sample(n, seed + 1)
        test, opp, tomorrow = self.futures(paths, seed + 1)
        next_day = date.fromisoformat(report.as_of) + timedelta(days=1)
        next_check = clock.utc(clock.scheduled_run(next_day.isoformat()))
        retain = set(self.ctx.lineups[self.mine]) - self.tipped - self.blocked
        wait = waitable(report.calls, next_check, retain)
        attend = stream(seed, 19, report.week, self.day).random(n) >= miss
        summary, winner = validate(train, test, signal, tomorrow, wait, attend)
        scenarios = {}
        for name, total in opp.items():
            scenario = Futures(test.base, test.replacements, total)
            pick, _ = optimize(scenario)
            scenarios[name] = dict(win=win_probability(winner.total, total), locks=pick.chosen)
        probs = [x["win"] for x in scenarios.values()]
        sensitive = [
            p for p in self.calls if len({p in x["locks"] for x in scenarios.values()}) > 1
        ]
        summary.update(
            model=model,
            paths=n,
            miss=miss,
            availability=adjust,
            conditioned=conditional,
            seed=seed,
            feature=feature,
            adjustments=trial.applied if trial else {},
            opponents=scenarios,
            win_range=[min(probs), max(probs)],
            sensitive=sensitive,
            check_at=next_check.isoformat(),
        )
        if all(not x.days or x.days == [self.day] for x in paths.values()):
            bank = report.banked | {p: self.calls[p].score for p in winner.chosen}
            # Independent empirical player PMFs against a non-locking opponent.
            cols = [paths[p].value for p in self.ctx.lineups[self.mine] if p not in bank]
            cols.extend(-paths[p].value for p in self.ctx.lineups[self.theirs])
            summary["exact_vs_missed"] = exact_probability(cols, sum(bank.values()))
        locks = {p: self.calls[p].score for p in winner.chosen}
        hold = {p for p, e in summary["actions"].items() if e["action"] == "WAIT"}
        pinned = self.tipped | set(report.banked)
        for p in self.ctx.lineups[self.mine]:
            if not paths[p].days:
                history = self.slate.games.get(p, [])
                if not history or history[-1].played:
                    pinned.add(p)
        selected = []
        summary["names"] = self.names
        summary["rotation"] = lineups.rotate(
            self.ctx.slot_names[self.mine],
            self.ctx.lineups[self.mine],
            self.positions,
            report.banked | locks,
            hold,
            pinned,
            set(self.ctx.benches.get(self.mine, [])) & self.usable,
            paths,
            test.opponent,
            attend,
            self.day,
            budget,
            plan_total=winner.total,
            selected=selected,
        )
        if len(self.ctx.lineups[self.mine]) != 6:
            summary["rotation"] = {"abstained": "Empty starting slot. Verify the lineup."}
            selected.clear()
        if selected and selected[0].chosen:
            combined = selected[0]
            summary.update(
                validation_win=combined.probability, expected_points=float(combined.total.mean())
            )
            for name, total in opp.items():
                scenarios[name]["win"] = win_probability(combined.total, total)
            probabilities = [s["win"] for s in scenarios.values()]
            summary["win_range"] = [min(probabilities), max(probabilities)]
            summary.pop("exact_vs_missed", None)
        for pid, action in summary["actions"].items():
            c = self.calls[pid]
            action.update(
                name=c.name,
                score=c.score,
                deadline=c.expires_utc,
                continuation=float(paths[pid].value.mean()),
            )
        return summary


def run(conn, run_id, **opts):
    """Experiments can only see the original, frozen inputs."""
    report = frozen.replay(conn, run_id)
    if report.note:
        return {"schema_version": 1, "abstained": report.note}
    with frozen.restore(conn, run_id) as (memory, season, params, args, _):
        if not args["live"]:
            raise ValueError("Strategy shadow requires a live, frozen morning")
        ctx = digest.load_context(memory, season, params=params)
        market = Market(ctx, report, clock.run_moment(report.as_of, args["now"]))
        seed = report.seed
        base = market.sample(2000, seed, adjust=False)
        tagged = market.sample(2000, seed)
        record = {"schema_version": 1, "availability": market.forecast(tagged, base)}
        record["strategy"] = market.plan(seed=seed, **opts)
        return record


def render(record):
    lines = ["EXPERIMENTAL REPLAY · manual review only"]
    if "abstained" in record:
        return lines[0] + "\n" + record["abstained"]
    plan = record["strategy"]
    names = plan.get("names", {})

    def name(pid):
        return names.get(pid, pid)

    def slots(mapping):
        return ", ".join(f"{k} {name(p)}" for k, p in mapping.items())

    if plan.get("feature"):
        lines.append("Uncalibrated sensitivity trial · " + plan["feature"])
    lo, hi = plan["win_range"]
    lines.append(
        f"Plan {plan['validation_win']:.1%} · pass all {plan['pass_all']:.1%} · "
        f"{plan['expected_points']:.1f} pts · opponent scenarios {lo:.1%}–{hi:.1%}"
    )
    if plan["rotation"].get("flexibility_gain"):
        lines.append("Reposition before locking · " + slots(plan["rotation"]["prelock"]))
    for verb in ("LOCK", "WAIT", "PASS"):
        for p, row in plan["actions"].items():
            if row["action"] != verb:
                continue
            edge = plan["immediate"][p]
            lines.append(
                f"{verb} {row['name']} {row['score']:g} before "
                f"{digest.deadline_label(row['deadline'])} · continuation {row['continuation']:.1f}"
                f" · immediate edge {edge['win_delta']:+.1%} ± {2 * edge['paired_se']:.1%}"
            )
            if verb == "WAIT":
                lines.append(
                    f"  Keep in slot. Recheck {plan['check_at']}. "
                    f"If unavailable tomorrow, {row['fallback']} now."
                )
    move = plan["rotation"]
    if "abstained" in move:
        lines.append(move["abstained"])
    elif move["swap"] or move["flexibility_gain"]:
        lines.append(f"Tonight {slots(move['lineup'])}.")
        if move["swap"]:
            out, incoming = move["swap"]
            lines.append(
                f"Bench {name(out)} and start {name(incoming)}. "
                f"Bank above {move['lock_above']:.2f} pts."
            )
            for future in move["later_if_unlocked"]:
                lines.append(
                    f"If still unlocked on {digest.date_of(future['day'])}, "
                    f"start {name(future['player'])} and bank above {future['lock_above']:.2f} pts."
                )
        if move["return_if_unlocked"]:
            lines.append(
                f"Return {name(move['return_if_unlocked'])} before his next game if unlocked."
            )
        lines.append(move["missed_check"])
    else:
        lines.append("Keep current lineup.")
    lines.extend(
        f"Check {name(r['pid'])} · {r['tag']} · {r['adjusted']:.0%} absence"
        for r in record["availability"]
        if r["horizon"] == 0 and r["adjusted"] >= 0.25
    )
    if plan["sensitive"]:
        lines.append("Opponent-sensitive calls " + ", ".join(map(name, plan["sensitive"])))
    lines.append(
        f"Missed check {plan['missed_win']:.1%} · fallback locks "
        + (", ".join(map(name, plan["immediate_locks"])) or "none")
    )
    return "\n".join(lines)
