"""Shadow rolling lineup search. No prior bench score enters any branch."""

from __future__ import annotations

from itertools import combinations
from time import monotonic

import numpy as np

from lockin.core.eligibility import InvalidPin, NoValidLineup, _slot_key, assign_slots, eligible
from lockin.core.joint import Plan, best
from lockin.core.winprob import base_policy_thresholds, half_wins


def assignment(slots, current, positions, players, pinned):
    """Use an exact solve, retaining already valid slots where possible."""
    pins = {s: p for s, p in current.items() if p in pinned}
    if set(pins.values()) != set(pinned) or len(players) != len(slots):
        return None
    # Avoid gratuitous repositioning if the direct swap is legal.
    removed = set(current.values()) - players
    new = players - set(current.values())
    if len(removed) == len(new) == 1:
        key = next(k for k, p in current.items() if p in removed)
        incoming = next(iter(new))
        if key not in pins and eligible(
            key.split("#")[0], positions.get(incoming, ()), sleeper_id=incoming
        ):
            return current | {key: incoming}
    try:
        assigned = assign_slots(slots, sorted(players), positions, {}, locked=pins)
    except (NoValidLineup, InvalidPin):
        return None
    if set(assigned.values()) != set(players):
        return None
    return assigned


def reposition(slots, current, positions, pinned, locks, reserves):
    """Maximize remaining eligible bench-to-slot edges before committing locks."""

    def flexibility(mapping):
        return sum(
            eligible(k.split("#")[0], positions[p], sleeper_id=p)
            for k, v in mapping.items()
            if v not in locks | pinned
            for p in reserves
        )

    start = flexibility(current)
    value, chosen = start, current
    # Local exchanges among starters. A previously locked or tipped slot never moves.
    for a, b in combinations(current, 2):
        x, y = current[a], current[b]
        if x in pinned or y in pinned:
            continue
        swapped = current | {a: y, b: x}
        if assignment(slots, swapped, positions, set(swapped.values()), set(swapped.values())):
            if (score := flexibility(swapped)) > value:
                value, chosen = score, swapped
    return chosen, value - start


def bridge(slot, day, regular, ranked, paths, positions):
    """Play optional bench games before the idle starter returns.

    Work backwards through the idle nights. Each choice uses one mean
    continuation, never a per-path choice of which player to start.
    """
    value = regular.value
    nights = []
    for night in reversed(range(day + 1, regular.days[0])):
        best_value = value
        best_move = None
        threshold = float(value.mean())
        for pid in ranked:
            sub = paths[pid]
            if night not in sub.days or not eligible(slot, positions[pid], sleeper_id=pid):
                continue
            k = sub.days.index(night)
            x = sub.scores[:, k]
            take = sub.played[:, k] & (x > threshold)
            candidate = np.where(take, x, value)
            if candidate.mean() > best_value.mean():
                best_value = candidate
                best_move = dict(day=night, player=pid, lock_above=threshold)
        if best_move:
            nights.append(best_move)
            value = best_value
    return value, nights[::-1]


def standing(pid, path):
    """Freeze a slot's future stopping rule for later box-score evaluation."""
    if not path.days:
        return []  # Only a completed DNP can be replaced here.
    thresholds = base_policy_thresholds(path.scores)
    return [
        dict(player=pid, day=day, lock_above=threshold if np.isfinite(threshold) else None)
        for day, threshold in zip(path.days, thresholds, strict=True)
    ]


def rotate(
    slots,
    starters,
    positions,
    locked,
    keep,
    tipped,
    available,
    paths,
    opponent,
    attend,
    day,
    budget=1.0,
    plan_total=None,
    selected=None,
):
    """Price a one-night rental against returning the original starter.

    A morning re-solves the horizon on its own data. If the check is missed
    the substitute stays in, without credit for a lock at that check.
    """
    until = monotonic() + budget
    if len(slots) != len(starters) or len(set(starters)) != len(starters) or not all(slots):
        return {"abstained": "Empty or ambiguous starting slots"}
    current = {_slot_key(slots, i): p for i, p in enumerate(starters)}
    if not assignment(slots, current, positions, set(starters), set(starters)):
        return {"abstained": "Unverified positions or exception"}
    fixed = set(keep) | set(locked) | set(tipped).intersection(starters)
    eligible_bench = sorted(set(available) - set(starters) - set(tipped))
    chosen, gain = reposition(
        slots,
        current,
        positions,
        set(tipped).intersection(starters) | set(keep),
        set(locked),
        eligible_bench,
    )
    base = sum(
        (paths[p].value for p in starters if p not in locked),
        np.full(len(opponent), sum(locked.values()), dtype=float),
    )
    if plan_total is not None:
        base = plan_total
    baseline = Plan((), base, half_wins(base, opponent))
    candidates = [baseline]
    mapping = {(): chosen}
    returns = {}
    schedules = {}
    thresholds = {}
    comparisons = []
    # Keep top options by projected remaining contribution and free slots.
    ranked = sorted(eligible_bench, key=lambda p: -paths[p].value.mean())[:8]
    for out in starters:
        if out in fixed:
            continue
        future = paths[out]
        for incoming in ranked:
            if monotonic() >= until:
                break
            sub = paths[incoming]
            if not sub.days or sub.days[0] != day:
                continue
            players = set(starters) - {out} | {incoming}
            fill = assignment(slots, chosen, positions, players, fixed)
            if fill is None:
                continue
            # The return and subsequent bridge moves must fit the same slot
            # even if every other starter locks in the meantime.
            key = next(k for k, p in fill.items() if p == incoming)
            slot = key.split("#")[0]
            # Only idle starters with *future* games may return for credit.
            # Already completed final DNPs can be replaced outright.
            can_return = bool(future.days and future.days[0] > day)
            if not can_return and (future.days or future.value.any()):
                continue
            schedule = []
            if can_return:
                if not eligible(slot, positions[out], sleeper_id=out):
                    continue
                continuation, schedule = bridge(slot, day, future, ranked, paths, positions)
            else:
                continuation = sub.after_today
            if can_return and sub.after_today.mean() > continuation.mean():
                can_return = False
                continuation = sub.after_today
            first = sub.scores[:, 0]
            bank = sub.played[:, 0] & (first > continuation.mean())
            replacement = np.where(attend, np.where(bank, first, continuation), sub.after_today)
            total = base - future.value + replacement
            key = (out, incoming)
            candidates.append(Plan(key, total, half_wins(total, opponent)))
            mapping[key] = fill
            returns[key] = out if can_return else None
            thresholds[key] = float(continuation.mean())
            schedules[key] = schedule if can_return else []
            # Save legal candidates before any outcome arrives. A future label
            # may price a frozen rule but may never choose its threshold.
            stay = standing(out, future)
            start = standing(incoming, sub)
            if can_return:
                start = start[:1] + schedule + stay
            if len(start) > 1:
                start[0]["lock_above"] = thresholds[key]
            comparisons.append(dict(swap=key, stay=stay, start=start))
    winner = best(candidates)
    if selected is not None:
        selected.append(winner)
    return dict(
        before=current,
        prelock=chosen,
        lineup=mapping[winner.chosen],
        flexibility_gain=gain,
        swap=winner.chosen,
        opportunities=len(candidates) - 1,
        comparisons=comparisons,
        return_if_unlocked=returns.get(winner.chosen),
        missed_check="Keep the substitute until the next check.",
        later_if_unlocked=schedules.get(winner.chosen, []),
        lock_above=thresholds.get(winner.chosen),
        projected_gain=float((winner.total - base).mean()),
        win=winner.probability,
        no_move=baseline.probability,
        timeout=monotonic() >= until,
    )
