"""Shared-path optimization of currently open scores, with a held-out check."""

from __future__ import annotations

import itertools
from dataclasses import dataclass

import numpy as np

from lockin.core.winprob import half_wins, paired_error, win_probability


@dataclass
class Futures:
    base: np.ndarray
    replacements: dict[str, np.ndarray]
    opponent: np.ndarray

    def totals(self, chosen):
        return sum((self.replacements[p] for p in sorted(chosen)), self.base)


@dataclass
class Plan:
    chosen: tuple[str, ...]
    total: np.ndarray
    units: np.ndarray

    @property
    def probability(self):
        return int(self.units.sum()) / (2 * len(self.units))

    def close_to(self, other):
        delta = self.units - other.units
        return abs(int(delta.sum())) <= 4 * len(delta) * paired_error(delta)


def alternatives(futures):
    ids = sorted(futures.replacements)
    if len(ids) > 6:
        raise ValueError("More open scores than starting slots")
    out = []
    for size in range(len(ids) + 1):
        for subset in itertools.combinations(ids, size):
            x = futures.totals(subset)
            out.append(Plan(subset, x, half_wins(x, futures.opponent)))
    return out


def best(plans):
    top = max(plans, key=lambda a: int(a.units.sum()))
    # Compare to the same leader. Pairwise indistinguishability isn't transitive.
    return max(
        (a for a in plans if a is top or a.close_to(top)),
        key=lambda a: (a.total.mean(), -len(a.chosen)),
    )


def optimize(futures):
    plans = alternatives(futures)
    pick = best(plans)
    effects = {}
    for pid in futures.replacements:
        reverse = best([p for p in plans if (pid in p.chosen) != (pid in pick.chosen)])
        effects[pid] = dict(
            action="LOCK" if pid in pick.chosen else "PASS",
            alternative=reverse.chosen,
            win_delta=pick.probability - reverse.probability,
            points_delta=float((pick.total - reverse.total).mean()),
            paired_se=paired_error(pick.units - reverse.units),
            close=pick.close_to(reverse),
        )
    return pick, effects


def exact_probability(columns, offset=0.0):
    """Convolve independent empirical half-point PMFs, including negative scores."""
    mass = np.array([1.0])
    low = 0
    for x in columns:
        ticks = np.rint(x * 2).astype(int)
        if not np.allclose(ticks, x * 2):
            raise ValueError("Off-grid score")
        low += int(ticks.min())
        mass = np.convolve(mass, np.bincount(ticks - ticks.min()) / len(ticks))
    margin = (np.arange(len(mass)) + low) / 2 + offset
    return float(mass[margin > 0].sum() + 0.5 * mass[margin == 0].sum())


def wait_policy(train, test, training_signal, test_signal, waitable, attend):
    """Re-optimize retained windows at tomorrow's check, based only on tonight.

    Fit a contingent plan in three margin bands on the discovery draws.
    Validate on fresh paths. Missing the check forfeits all waiting scores.
    """
    edges = np.unique(np.quantile(training_signal, [1 / 3, 2 / 3]))
    labels = np.digitize(training_signal, edges)
    heldout = np.digitize(test_signal, edges)
    fixed = sorted(set(train.replacements) - set(waitable))
    plans = alternatives(train)
    groups = {}
    for plan in plans:
        key = tuple(p for p in fixed if p in plan.chosen)
        groups.setdefault(key, []).append(plan)
    candidates = []
    rules = {}
    for key, choices in groups.items():
        now = test.totals(key).copy()
        branches = {}
        for band in np.unique(labels):
            mask = labels == band
            policy = best([Plan(x.chosen, x.total[mask], x.units[mask]) for x in choices])
            branches[int(band)] = policy.chosen
            use = attend & (heldout == band)
            now[use] = test.totals(policy.chosen)[use]
        rules[key] = branches
        candidates.append(Plan(key, now, half_wins(now, test.opponent)))
    return candidates, rules, edges.tolist()


def validate(train, test, training_signal, test_signal, waitable, attend):
    """A WAIT must improve on the independently checked immediate plan."""
    leader, effects = optimize(train)
    total = test.totals(leader.chosen)
    baseline = Plan(leader.chosen, total, half_wins(total, test.opponent))
    winner = baseline
    branches = {}
    edges = []
    if waitable:
        candidates, rules, limits = wait_policy(
            train, test, training_signal, test_signal, waitable, attend
        )
        # Keep non-deferrable locks identical to the fallback. Never use
        # validation outcomes to choose among dozens of new lock subsets.
        immediate = tuple(p for p in leader.chosen if p not in waitable)
        contingent = next(c for c in candidates if c.chosen == immediate)
        winner = best([baseline, contingent])
        if winner is not baseline:
            branches = rules[winner.chosen]
            edges = limits
    actions = {}
    for pid, effect in effects.items():
        action = "LOCK" if pid in winner.chosen else "PASS"
        if branches and pid in waitable and any(pid in x for x in branches.values()):
            action = "WAIT"
        actions[pid] = dict(action=action, fallback=effect["action"])
    return dict(
        actions=actions,
        immediate=effects,
        immediate_locks=leader.chosen,
        validation_win=winner.probability,
        validation_immediate=baseline.probability,
        pass_all=win_probability(test.base, test.opponent),
        expected_points=float(winner.total.mean()),
        bands=edges,
        branches=branches,
        missed_win=win_probability(test.totals(winner.chosen), test.opponent),
    ), winner
