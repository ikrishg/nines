"""Lower bound on the pass rate that stays valid however often you check it.

A Wilson interval covers one look at a fixed sample size. ``run`` looks after
every batch and stops when it likes the answer (or runs out of money), so it
needs a bound that holds at every sample size at once.

For a candidate rate p, compare how well the record fits p with how well it fits
a mixture of rates drawn from Beta(PRIOR_PASSES, PRIOR_FAILS):

    M(p) = B(a + passes, b + fails) / B(a, b) / (p**passes * (1 - p)**fails)

If attempts pass independently with true rate p, M(p) is a martingale starting
at 1, so by Ville's inequality the chance that it *ever* reaches 1/ALPHA is at
most ALPHA. Every p that has reached 1/ALPHA is ruled out; the bound is the
smallest p that has not.
"""

from __future__ import annotations

import math

ALPHA = 0.025

# Favors high pass rates, which makes near-perfect records conclusive sooner.
# The guarantee holds for any choice, provided it is fixed before the run.
PRIOR_PASSES = 10.0
PRIOR_FAILS = 1.0


def _log_beta(a: float, b: float) -> float:
    return math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)


def lower_bound(passes: int, trials: int) -> float:
    """Pass rate that the record supports, at 97.5% confidence over the whole run."""
    if passes <= 0:
        return 0.0
    fails = trials - passes
    threshold = (
        _log_beta(PRIOR_PASSES + passes, PRIOR_FAILS + fails)
        - _log_beta(PRIOR_PASSES, PRIOR_FAILS)
        + math.log(ALPHA)
    )
    # The likelihood rises with p up to passes/trials, so bisect below that.
    low, high = 0.0, passes / trials
    for _ in range(60):
        mid = (low + high) / 2
        fit = passes * math.log(mid) + (fails * math.log1p(-mid) if fails else 0.0)
        if fit < threshold:
            low = mid
        else:
            high = mid
    return low


def best_possible_bound(max_attempts: int) -> float:
    """Bound if every one of ``max_attempts`` attempts passes."""
    return lower_bound(max_attempts, max_attempts)


def check_target(target: float) -> None:
    if not 0.0 < target <= 1.0:
        raise ValueError(f"target must be in (0, 1], got {target!r}")
