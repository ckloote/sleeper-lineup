"""Win probability, and the rollout policy that maximises it.

Pure. Takes simulated score samples and returns decisions.

**The objective is P(win), not points** (architecture doc §4). The two agree
early in the week, when the remaining variance is wide and the win-probability
curve is locally linear in margin. They come apart in the last day or two:
trailing badly, the correct policy takes variance and passes on safe scores;
leading comfortably, it banks everything. A points-maximising policy cannot do
either, because it never looks at the opponent.

**Rollout, not exact optimisation.** The true state is (unlocked slots, unlocked
players and their schedules, banked points, opponent belief, day) and backward
induction over it is intractable. Rollout policy improvement (§11) sidesteps
that: at each real decision, estimate V(lock) and V(pass) by simulating the rest
of the week under the cheap Phase 4 base policy, score win probability, and take
the higher. It is guaranteed in expectation to be no worse than the base policy,
which is the property that makes it worth preferring to something cleverer.

**Players are treated as independent within a week.** Measured rather than
assumed: teammates' standardised scores correlate −0.012 across 34,198
same-game pairs, and decomposing the variance of real team totals puts the
within-week component at 0.86 — independence is if anything mildly conservative.
The apparent excess is a *between-week* slate effect, and the simulator is given
each player's actual remaining fixtures, so it models that explicitly rather
than assuming it away. See implementation-plan.md §15.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from lockin.core.policy import continuation_value


def win_probability(mine: np.ndarray, theirs: np.ndarray) -> float:
    """P(my total beats theirs), counting a tie as half a win.

    Sleeper matchups can tie, and a policy that treated a tie as a loss would
    shade its decisions for no reason.
    """
    if len(mine) != len(theirs):
        raise ValueError(f"paired samples required, got {len(mine)} and {len(theirs)}")
    return int(half_wins(mine, theirs).sum()) / (2 * len(mine))


def half_wins(mine: np.ndarray, theirs: np.ndarray) -> np.ndarray:
    """Exact units keep a tied decision tied on every sample size."""
    return (mine > theirs).astype(np.int8) + (mine >= theirs)


def paired_error(delta: np.ndarray) -> float:
    """Monte Carlo standard error in probability units, given paired half-wins."""
    return float(delta.std(ddof=1) / (2 * np.sqrt(len(delta)))) if len(delta) > 1 else 0.5


def base_policy_thresholds(paths: np.ndarray) -> list[float]:
    """Thresholds the base policy would apply to each game of a simulated week.

    ``thresholds[k]`` is what game *k* must beat: the expected value of riding
    on and stopping optimally from *k+1*. The last game gets ``+inf`` because
    banking it and riding it are the same outcome, so calling it a lock would
    only distort the lock-rate diagnostics.
    """
    horizon = paths.shape[1]
    out = [continuation_value(paths[:, k + 1 :]) for k in range(horizon - 1)]
    return [*out, float("inf")]


def apply_base_policy(
    paths: np.ndarray, thresholds: Sequence[float], played: np.ndarray | None = None
) -> np.ndarray:
    """What each simulated week counts under the base policy. ``(n_paths,)``.

    Banks the first game beating its threshold, otherwise rides to the last —
    the same walk as ``lockin.core.policy.replay``, vectorised over paths.

    A DNP arrives as a 0.0 and cannot be banked by accident: thresholds are
    continuation values and so are never negative, and a score must *exceed*
    its threshold to fire.
    """
    if paths.shape[1] != len(thresholds):
        raise ValueError(f"{paths.shape[1]} games but {len(thresholds)} thresholds")
    counted = paths[:, -1].copy()
    done = np.zeros(len(paths), dtype=bool)
    for k, threshold in enumerate(thresholds):
        fires = ~done & (paths[:, k] > threshold)
        if played is not None:
            fires &= played[:, k]
        counted[fires] = paths[fires, k]
        done |= fires
    return counted


@dataclass(frozen=True, slots=True)
class RolloutDecision:
    lock: bool
    p_win_lock: float
    p_win_pass: float
    close: bool = False
    paired_se: float = 0.0
    points_delta: float = 0.0

    @property
    def edge(self) -> float:
        """Absolute difference in the paired win forecasts."""
        return abs(self.p_win_lock - self.p_win_pass)


def evaluate_lock(
    banked: float,
    contributions: np.ndarray,
    player: int,
    lock_value: float,
    opponent: np.ndarray,
    *,
    others_if_locked: np.ndarray | None = None,
) -> RolloutDecision:
    """Should this player's score be banked now?

    ``contributions`` is ``(n_unlocked, n_sims)`` — what each still-unlocked
    starter goes on to count under the base policy, including the one deciding.
    ``opponent`` is ``(n_sims,)`` simulated opponent totals.

    Locking replaces this player's simulated future with the certain
    ``lock_value``. Everything else is held fixed across the two branches,
    including the random draws, so the comparison is paired and the Monte Carlo
    noise largely cancels — which matters, because the edge being measured is
    often under a percentage point.

    ``others_if_locked`` is what the rest of the team counts **if he is banked**,
    when that differs from the pass branch's rows. It does once bench players
    are in play (`lockin.rollout.Bench`): passing keeps his slot open for a
    bench player, locking closes it and frees that bench player for another
    slot, so the two branches field different lineups. Omitted, both branches
    share ``contributions`` exactly as before.
    """
    others = contributions.sum(axis=0) - contributions[player]
    rest = others if others_if_locked is None else others_if_locked
    passing = banked + others + contributions[player]
    locking = banked + rest + lock_value
    a, b = half_wins(locking, opponent), half_wins(passing, opponent)
    delta = a - b
    n = len(delta)
    se = paired_error(delta)
    gap = int(delta.sum())
    close = abs(gap) <= 4 * n * se
    points = float((locking - passing).mean())
    return RolloutDecision(
        points > 0 if close else gap > 0,
        int(a.sum()) / (2 * n),
        int(b.sum()) / (2 * n),
        close,
        se,
        points,
    )


SCORE_STEP = 0.5
"""Fantasy scores in this league are multiples of half a point (fgm 0.5, oreb
1.5, everything else whole), so a threshold between two of them is a number
nobody can score."""


def lock_threshold(
    banked: float,
    contributions: np.ndarray,
    player: int,
    opponent: np.ndarray,
    *,
    others_if_locked: np.ndarray | None = None,
) -> float:
    """Search the half-point grid with the very same paired decision rule.

    No win target is displayed when passing already wins on every path.
    An immediate close call is explained by its points comparison instead.
    """
    others = contributions.sum(axis=0) - contributions[player]
    rest = others if others_if_locked is None else others_if_locked
    passing = banked + others + contributions[player]
    if np.all(passing > opponent):
        return float("inf")
    deficit = opponent - banked - rest
    points = float((passing - banked - rest).mean())
    low = int(np.floor(min(points, deficit.min()) / SCORE_STEP)) - 1
    high = int(np.ceil(max(points, deficit.max()) / SCORE_STEP)) + 1
    while high - low > 1:
        mid = (high + low) // 2
        if evaluate_lock(
            banked, contributions, player, mid * SCORE_STEP, opponent, others_if_locked=rest
        ).lock:
            high = mid
        else:
            low = mid
    return high * SCORE_STEP
