"""Matched, chronological policy evaluation. Keep research and prospective data separate."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from time import monotonic

import numpy as np

from lockin import calendar, clock, digest, results, strategy
from lockin.backtest import player_games, voided_weeks
from lockin.benchmark import calibration
from lockin.challengers import SOURCES
from lockin.core.joint import Futures, optimize
from lockin.core.projections import InsufficientHistory, ScoreDistribution
from lockin.core.scoring import score_matrix
from lockin.core.winprob import evaluate_lock, win_probability
from lockin.projections import date_of
from lockin.store import frozen
from lockin.store.identity import league_payload

POLICIES = ("never", "first", "adaptive", "greedy", "legacy", "rollout", "joint", "oracle")


EXPERIMENTS = ("injury", "direct", "revised", "conditional", "wait")


@dataclass
class Walk:
    bank: dict = field(default_factory=dict)
    calls: dict = field(default_factory=dict)
    first_win: float | None = None

    waiting: set = field(default_factory=set)

    def step(self, policy, eligible, positions, values, opponent, simple, *, waiting=()):
        """One observation. All policies see the same opportunities and paths."""
        offered = {p: g for p, g in eligible.items() if p not in self.bank}
        rows = {p: values[p] for p in positions if p not in self.bank}
        base = sum(rows.values(), np.full(len(opponent), sum(self.bank.values()), dtype=float))
        market = Futures(base, {p: g.score - rows[p] for p, g in offered.items()}, opponent)
        picks = set()
        if policy in ("joint", "wait"):
            picks.update(optimize(market)[0].chosen)
            if policy == "wait":
                # Preserve every eligible window. Reprice only at a recorded
                # check, and retain the option until the last safe check.
                self.waiting = set(waiting) & set(offered)
                picks -= self.waiting
        for p, g in offered.items():
            if (
                policy == "first"
                or (policy == "greedy" and g.score > rows[p].mean())
                or (policy == "adaptive" and g.score > simple[p])
            ):
                picks.add(p)
            if policy in ("legacy", "rollout"):
                decision = evaluate_lock(
                    sum(self.bank.values()),
                    np.stack(list(rows.values())),
                    list(rows).index(p),
                    g.score,
                    opponent,
                )
                if (
                    decision.lock
                    if policy == "rollout"
                    else decision.p_win_lock > decision.p_win_pass
                ):
                    picks.add(p)
            self.calls[p, g.day] = "WAIT" if p in self.waiting else p in picks
        if self.first_win is None and offered:
            self.first_win = win_probability(market.totals(picks), opponent)
        self.bank.update({p: offered[p].score for p in picks})


def adaptive(ctx, p, day, games):
    hist = ctx.panel.history(p).before(day)
    scores = score_matrix(hist.components[hist.played], ctx.source.scoring)
    remaining = sum(g.day >= day for g in games)
    return float((scores.sum() + 150) / (len(scores) + 5) + 5 * max(0, remaining - 1))


def finish(walks, final, options, opponent):
    """Grade after the week ends. Absence and a played zero are distinct."""
    base = walks["rollout"]
    out = {}
    for name, state in walks.items():
        counted = {}
        avoidable = 0
        for pid, last in final.items():
            possible = options.get(pid, {})
            score = state.bank.get(pid, last.score)
            if name == "oracle":
                score = max([last.score, *possible.values()])
                if score > last.score:
                    state.calls[pid, max(possible, key=possible.get)] = True
            if (
                not last.played
                and pid not in state.bank
                and max(possible.values(), default=0) > 0
                and score == 0
            ):
                avoidable += 1
            counted[pid] = score
        total = sum(counted.values())
        result = float(total > opponent) + 0.5 * (total == opponent)
        changed = sum(
            state.calls[k] != base.calls[k] for k in state.calls.keys() & base.calls.keys()
        )
        out[name] = dict(
            points=total,
            win=result,
            changed=changed,
            avoidable=avoidable,
            calls=len(state.calls),
            forecast=state.first_win,
        )
    return out


def fixed(ctx, w, rid, n, seed):
    """Explicit final-six benchmark. Hide future outcomes while walking both sides."""
    opp = ctx.opponents[w, rid]
    sides = [ctx.lineups[w, r] for r in (rid, opp)]
    all_games = {p: player_games(ctx.panel, ctx.scores, p, w) for side in sides for p in side}
    if not all(all_games.values()):
        return None
    walks = {k: Walk() for k in POLICIES}
    rival = Walk()
    options = defaultdict(dict)
    for day in sorted({g.day + 1 for games in all_games.values() for g in games[:-1] if g.played}):
        eligible = {
            p: g
            for p, games in all_games.items()
            for g in games[:-1]
            if g.day == day - 1 and g.played
        }
        values = {
            p: strategy.draw(ctx.source, p, games, w, day, ctx.dnp_scale.get(w, 1.0), n, seed).value
            for p, games in all_games.items()
        }
        simple = {p: adaptive(ctx, p, day, all_games[p]) for p in eligible}
        for side, state in [(sides[1], rival), (sides[0], None)]:
            offered = {p: eligible[p] for p in side if p in eligible}
            if state is not None:
                state.step("greedy", offered, side, values, np.zeros(n), simple)
                continue
            target = sum(
                (values[p] for p in sides[1] if p not in rival.bank),
                np.full(n, sum(rival.bank.values()), dtype=float),
            )
            for p, g in offered.items():
                options[p][g.day] = g.score
            for policy, walk in walks.items():
                walk.step(policy, offered, side, values, target, simple)
    rival_total = sum(rival.bank.get(p, all_games[p][-1].score) for p in sides[1])
    return finish(walks, {p: all_games[p][-1] for p in sides[0]}, options, rival_total)


def uncertainty(weeks):
    """Standard error of equally weighted week means. Repeated seeds never add weeks."""
    values = [np.mean(x) for x in weeks.values() if x]
    return float(np.std(values, ddof=1) / np.sqrt(len(values))) if len(values) > 1 else None


def aggregate(sample, policies=POLICIES):
    rows = {}
    for name in policies:
        wins, points = defaultdict(list), defaultdict(list)
        summary = Counter()
        brier = []
        for w, _, scores in sample:
            current, base = scores[name], scores["rollout"]
            wins[w].append(current["win"] - base["win"])
            points[w].append(current["points"] - base["points"])
            summary.update(
                {k: current[k] for k in ("changed", "avoidable", "calls", "points", "win")}
            )
            summary["ties"] += current["win"] == 0.5
            summary["gained"] += max(0, points[w][-1])
            summary["sacrificed"] += max(0, -points[w][-1])
            if current["forecast"] is not None and name != "oracle":
                brier.append((current["forecast"] - current["win"]) ** 2)
        n = len(sample)
        rows[name] = dict(
            n=n,
            weeks=len(wins),
            calls=summary["calls"],
            changed=summary["changed"],
            points=summary["points"] / n if n else None,
            gained=summary["gained"],
            sacrificed=summary["sacrificed"],
            avoidable_zeroes=summary["avoidable"],
            win_credit=summary["win"],
            ties=summary["ties"],
            paired_win_delta=sum(map(sum, wins.values())),
            week_win_se=uncertainty(wins),
            mean_week_win_delta=float(np.mean([np.mean(x) for x in wins.values()])) if n else None,
            mean_week_points_delta=float(np.mean([np.mean(x) for x in points.values()]))
            if n
            else None,
            week_points_se=uncertainty(points),
            forecast_n=len(brier),
            brier=float(np.mean(brier)) if brier else None,
        )
    return rows


def conditional_scores(ctx, p, day, y, n, seed, sources, metrics):
    """Distribution accuracy conditional on actually playing."""
    hist = ctx.panel.history(p).before(day)
    values = {}
    for key, source in sources.items():
        x = source._draw_played_scores(p, hist, day, np.random.default_rng(seed), n)
        dist = ScoreDistribution(np.sort(x), 0.0, key, len(hist))
        values[key] = [
            dist.crps(y),
            abs(dist.mean - y),
            dist.mean - y,
            float((x >= 50).mean()),
            float(y >= 50),
            float((x >= 65).mean()),
            float(y >= 65),
        ]
    for key, row in values.items():
        metrics[key].append(row)


def outcomes(conn, season):
    """Outcomes only. Never expose this mapping to a policy."""
    from lockin.core.policy import Game
    from lockin.core.scoring import COMPONENT_ORDER
    from lockin.projections import day_index
    from lockin.verify import scoring_settings

    names = ",".join("b." + c for c in COMPONENT_ORDER)
    rows = conn.execute(
        f"""SELECT sleeper_id,b.game_date,played,{names}
        FROM box_scores b JOIN game_links g USING(sleeper_game_id)
        WHERE b.season=? AND g.state='final' AND NOT coalesce(g.is_exhibition,0)
        AND NOT coalesce(b.is_team_row,0)""",
        (season,),
    ).fetchall()
    if not rows:
        return {}
    scores = score_matrix(
        np.array([[x or 0 for x in row[3:]] for row in rows], float), scoring_settings(conn)
    )
    return {
        (r[0], day_index(r[1])): Game(
            i, day_index(r[1]), bool(r[2]), float(scores[i]) if r[2] else 0.0
        )
        for i, r in enumerate(rows)
    }


def rotation_grade(move, truth):
    """Score a single decision in isolation, assuming attended follow-up checks.

    Only schedules and stopping rules saved by the original shadow may be
    evaluated. A missing player-game prevents grading the whole candidate set.
    """

    def payoff(steps):
        for step in steps:
            game = truth.get((step["player"], step["day"]))
            if game is None:
                return None
            threshold = step["lock_above"]
            if threshold is None or (game.played and game.score > threshold):
                return game.score
        return 0.0

    deltas = {(): 0.0}
    for candidate in move.get("comparisons", []):
        before, after = (payoff(candidate[key]) for key in ("stay", "start"))
        if before is None or after is None:
            return None
        deltas[tuple(candidate["swap"])] = after - before
    chosen = tuple(move.get("swap", ()))
    if len(deltas) == 1 or chosen not in deltas:
        return None
    return deltas[chosen], max(deltas.values()) > deltas[chosen]


def recorded(conn, season, roster, weeks, n, seed, root, counts):
    """Replay complete frozen mornings. Refuse counterfactual lineup conflicts.

    A manager's later move may remove a simulated lock. Dropping that matchup
    for *every* policy avoids inventing a substitute or breaking the pin.
    """
    samples = []
    truth = outcomes(conn, season)
    tags, scoring = defaultdict(list), defaultdict(list)
    labels = {}
    outlook = []
    opening = calendar.opening_night(conn, season)
    gains = []
    grades = []
    for w in weeks:
        runs = {
            r["as_of"]: r
            for r in conn.execute(
                """
            SELECT d.*,f.checksum FROM digest_runs d LEFT JOIN decision_inputs f USING(run_id)
            WHERE week=? AND roster_id=? AND NOT coalesce(retrospective,0)
            ORDER BY generated_at DESC""",
                (w, roster),
            )
            if clock.utc(r["generated_at"]).astimezone(clock.zone()).date().isoformat()
            == r["as_of"]
        }
        # Even a week without decision inputs may have a confirmed result.
        opponent_ids = {r["opponent_roster_id"] for r in runs.values() if r["opponent_roster_id"]}
        if len(opponent_ids) == 1:
            labels[w] = asdict(results.resolve(conn, season, w, roster, opponent_ids.pop(), root))
        if not runs or not opening:
            counts["missing_weeks"] += 1
            continue
        monday, sunday = calendar.week_bounds(w, opening)
        walks = {p: Walk() for p in POLICIES + EXPERIMENTS}
        options = defaultdict(dict)
        pins = {}
        final = {}
        valid = True
        opponent = None
        for day in range(monday.toordinal(), sunday.toordinal() + 1):
            run = runs.get(date_of(day))
            if not run or not run["checksum"] or run["p_win"] is None:
                counts["missing_inputs" if not run or not run["checksum"] else "abstentions"] += 1
                valid = False
                continue
            run_id = run["run_id"]
            try:
                report = frozen.replay(conn, run_id)
                counts["reproduced"] += 1
            except (ValueError, RuntimeError) as exc:
                counts["reproduction_failures"] += 1
                counts[type(exc).__name__] += 1
                valid = False
                continue
            if opponent is None:
                opponent = report.opponent_roster_id
                result = results.resolve(conn, season, w, roster, opponent, root)
                labels[w] = asdict(result)
            if report.opponent_roster_id != opponent:
                valid = False
                continue
            if result.scores:
                a, b = result.scores
                outlook.append((report.p_win - (int(a > b) + 0.5 * (a == b))) ** 2)
            with frozen.restore(conn, run_id) as (memory, _, params, args, _):
                ctx = digest.load_context(memory, season, params=params)
                market = strategy.Market(ctx, report, clock.run_moment(report.as_of, args["now"]))
                paths = market.sample(n, seed, adjust=False)
                tagged = market.sample(n, seed)
                sources = {
                    key: cls(ctx.panel, ctx.source.scoring, params) for key, cls in SOURCES.items()
                }
                for row in market.forecast(tagged, paths):
                    p = row["pid"]
                    y = truth.get((p, row["day"]))
                    if not y:
                        counts["missing_labels"] += 1
                        continue
                    group = f"{row['tag']}/+{row['horizon']}d"
                    tags[group].append((row["baseline"], row["adjusted"], int(not y.played)))
                    if row["day"] == day and y.played:
                        conditional_scores(ctx, p, day, y.score, n, seed, sources, scoring)
                experiment = conn.execute(
                    "SELECT payload FROM strategy_experiments WHERE "
                    "run_id=? AND experiment='strategy'",
                    (run_id,),
                ).fetchone()
                if experiment:
                    move = json.loads(experiment[0]).get("rotation", {})
                    counts["legal_candidates"] += move.get("opportunities", 0)
                    if grade := rotation_grade(move, truth):
                        grades.append(grade)
                    elif move.get("opportunities"):
                        counts["ungraded_rotations"] += 1
                    if move.get("swap"):
                        gains.append(move["projected_gain"])
                if not valid:
                    continue
                if market.health.tags is None:
                    counts["missing_designations"] += 1
                    valid = False
                    continue
                starters = ctx.lineups[market.mine]
                if any(p not in starters or starters.index(p) != i for p, i in pins.items()):
                    counts["lineup_conflicts"] += 1
                    valid = False
                    continue
                # Recompute opportunities without assuming the user's actual prior locks.
                undecided = digest.build(
                    ctx,
                    roster,
                    report.as_of,
                    n_sims=n,
                    n_paths=n,
                    live=True,
                    locked={},
                    now=args["now"],
                    freeze=False,
                    forward_nights=0,
                    seed=seed,
                    engine_version=args["engine_version"],
                )
                if undecided.abstained:
                    counts["abstentions"] += 1
                    valid = False
                    continue
                all_open = {c.sleeper_id: c for c in undecided.calls}
                offered = {p: c for p, c in all_open.items() if c.day not in options[p]}
                simple = {p: adaptive(ctx, p, day, market.slate.games[p]) for p in offered}
                for p, c in offered.items():
                    options[p][c.day] = c.score
                target = market.futures(paths, seed)[0].opponent
                variants = {"injury": tagged}
                if offered:
                    for key in ("direct", "revised", "conditional"):
                        variants[key] = market.sample(
                            n,
                            seed,
                            model="ewma" if key == "conditional" else key,
                            adjust=False,
                            conditional=key == "conditional",
                        )
                for policy, state in walks.items():
                    current = variants.get(policy, paths)
                    values = {p: current[p].value for p in starters}
                    if policy == "wait":
                        available = offered | {
                            p: all_open[p] for p in state.waiting if p in all_open
                        }
                        check = clock.utc(clock.scheduled_run(date_of(day + 1)))
                        retain = set(starters) - market.blocked - market.tipped
                        waiting = strategy.waitable(list(available.values()), check, retain)
                        state.step(
                            policy, available, starters, values, target, simple, waiting=waiting
                        )
                    else:
                        state.step(
                            "rollout" if policy in EXPERIMENTS else policy,
                            offered,
                            starters,
                            values,
                            target,
                            simple,
                        )
                    pins.update({p: starters.index(p) for p in state.bank})
                if day == sunday.toordinal():
                    for p in starters:
                        games = market.slate.games.get(p, [])
                        if not games or (p, games[-1].day) not in truth:
                            valid = False
                            break
                        last = games[-1]
                        if (
                            last.day < day
                            and last.played
                            and not (
                                digest._legacy_lock_eligible(
                                    memory, w, roster, p, last, market.stamp
                                )
                                if args["engine_version"] == "0.4.0"
                                else digest.lock_eligible(
                                    memory, w, roster, p, last, market.stamp
                                ).state
                                == "eligible"
                            )
                        ):
                            valid = False
                            break
                        final[p] = truth[p, last.day]
        if valid and result.scores:
            samples.append((w, roster, finish(walks, final, options, result.scores[1])))
    names = ("crps", "mae", "bias", "forecast_50", "observed_50", "forecast_65", "observed_65")
    scores = {
        key: dict(n=len(x), **dict(zip(names, np.mean(x, axis=0).tolist(), strict=True)))
        for key, x in scoring.items()
    }
    return samples, dict(
        results=labels,
        availability={k: calibration(v) for k, v in tags.items()},
        conditional_scores=scores,
        forecast_n=len(outlook),
        forecast_brier=float(np.mean(outlook)) if outlook else None,
        lineups=dict(
            legal_candidates=counts["legal_candidates"],
            changed=len(gains),
            projected_gain=sum(gains),
            graded_mornings=len(grades),
            realized_gain=sum(d for d, _ in grades) if grades else None,
            missed_opportunities=sum(missed for _, missed in grades) if grades else None,
            basis="Isolated slot replay against staying put, assuming all checks attended. "
            "Overlapping horizons cannot be added to the team's weekly score.",
        ),
    )


def evaluate(
    conn, season, roster, root, track="recorded", first=1, last=25, paths=2000, seeds=(20260815,)
):
    start = monotonic()
    counts = Counter(reproduction_failures=0, abstentions=0, missing_inputs=0)
    scored = int(league_payload(conn).get("settings", {}).get("last_scored_leg") or 0)
    weeks = sorted(set(range(first, min(last, scored) + 1)) - voided_weeks(conn))
    extra = {}
    by_seed = {}
    if track == "fixed":
        ctx = digest.load_context(conn, season)
        # Before poll_complete was added, require all six distinct slots.
        complete = {
            (w, r)
            for w, r in conn.execute("""
            SELECT t.week,t.roster_id FROM weekly_matchup_teams_latest t
            JOIN weekly_matchups_latest m USING(week,roster_id,observed_at)
            WHERE t.points IS NOT NULL AND m.is_starter AND coalesce(t.poll_complete,1)
            GROUP BY t.week,t.roster_id HAVING count(distinct m.slot_index)=6
            AND count(distinct m.sleeper_id)=6""")
        }
    policies = POLICIES if track == "fixed" else POLICIES + EXPERIMENTS
    for seed in seeds:
        if track == "fixed":
            samples = []
            for w, r in sorted(ctx.opponents):
                if w not in weeks or not all((w, x) in complete for x in (r, ctx.opponents[w, r])):
                    continue
                try:
                    row = fixed(ctx, w, r, paths, seed)
                except InsufficientHistory:
                    row = None
                if row is None:
                    counts["abstentions"] += 1
                else:
                    samples.append((w, r, row))
        else:
            samples, more = recorded(conn, season, roster, weeks, paths, seed, root, counts)
            if not extra:
                extra = more
        by_seed[seed] = samples
    common = set.intersection(*({(w, r) for w, r, _ in data} for data in by_seed.values()))
    output = {
        seed: aggregate([x for x in data if x[:2] in common], policies)
        for seed, data in by_seed.items()
    }
    return dict(
        schema_version=1,
        track=track,
        paths=paths,
        samples=len(common),
        weeks=len({w for w, _ in common}),
        policies=output[seeds[0]],
        seeds={s: {k: v["paired_win_delta"] for k, v in a.items()} for s, a in output.items()},
        reliability=dict(counts),
        runtime_seconds=monotonic() - start,
        promotion="inconclusive",
        evidence={
            key: dict(
                prospective_weeks=row["weeks"] if track == "recorded" else 0,
                changed=row["changed"],
                requires_review=True,
                minimum_sample=bool(
                    track == "recorded"
                    and row["weeks"] >= 4
                    and row["changed"] >= 20
                    and not counts["reproduction_failures"]
                    and not counts["lineup_conflicts"]
                    and key not in ("oracle", "rollout")
                ),
            )
            for key, row in output[seeds[0]].items()
        },
        limitations=[
            "Uncertainty groups observations by week. Seed replays are numerical checks.",
            "Oracle is a diagnostic ceiling. No promotion without prospective review.",
            "Changes compare overlapping calls with rollout. Win credit gives ties half weight.",
            "WAIT in this benchmark defers to the last safe check. The price of a missed "
            "check is reported separately in the strategy shadow.",
            (
                "Final lineups and revised schedules. Both sides play a greedy opponent."
                if track == "fixed"
                else "Only complete frozen weeks with coherent pins and undisputed scores qualify. "
                "Observed lineup changes are held fixed. Rotation estimates are counterfactual."
            ),
        ],
        **extra,
    )


def render(report):
    out = [
        f"{report['track']} · {report['samples']} roster weeks in {report['weeks']} weeks",
        "policy       points    wins   ties   changes  avoidable DNPs  weekly SE",
    ]
    for key, row in report["policies"].items():
        pts = f"{row['points']:.1f}" if row["n"] else "—"
        se = f"{row['week_win_se']:.3f}" if row["week_win_se"] is not None else "—"
        out.append(
            f"{key:12} {pts:>6} {row['win_credit']:>7g} {row['ties']:>6} "
            f"{row['changed']:>9} {row['avoidable_zeroes']:>15} {se:>10}"
        )
    out += report["limitations"]
    out.append("Promotion " + report["promotion"])
    out.append(
        json.dumps(
            {
                k: v
                for k, v in report.items()
                if k not in {"policies", "limitations", "track", "samples", "weeks", "promotion"}
            },
            indent=2,
        )
    )
    return "\n".join(out)
