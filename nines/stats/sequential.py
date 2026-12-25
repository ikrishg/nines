"""Repeated-look correction for the escalation loop.

``run`` tests the Wilson bound after every batch and stops at the first success.
Testing several times at the same z gives a lucky streak several chances to
clear the target, so the error rate is split evenly over the looks that could
possibly succeed (Bonferroni). With only one such look, z stays at 1.96.
"""

from __future__ import annotations

from statistics import NormalDist

from nines.stats.wilson import max_achievable_lower_bound

Z = 1.96
_NORMAL = NormalDist()
_ALPHA = 1.0 - _NORMAL.cdf(Z)  # one-sided


def batch_ends(first: int, max_attempts: int) -> list[int]:
    """Attempt counts after each doubling batch, ending at ``max_attempts``.

    A small remainder joins the last batch instead of costing an extra look.
    """
    ends: list[int] = []
    done, size = 0, max(1, first)
    while done < max_attempts:
        room = max_attempts - done
        done += room if 2 * room < 3 * size else size
        ends.append(done)
        size *= 2
    return ends


def plan_looks(ends: list[int], target: float) -> tuple[set[int], float]:
    """Return (attempt counts at which to test the bound, z for every test).

    Early looks where even a perfect record would miss the target are dropped
    and cost nothing.
    """
    for i in range(len(ends)):
        looks = ends[i:]
        z = -_NORMAL.inv_cdf(_ALPHA / len(looks))
        if max_achievable_lower_bound(looks[0], z=z) >= target:
            return set(looks), z
    return set(), Z


def open_ended_z(look: int) -> float:
    """z for the ``look``-th test (from 1) when the number of looks is unbounded."""
    return -_NORMAL.inv_cdf(_ALPHA / (look * (look + 1)))
