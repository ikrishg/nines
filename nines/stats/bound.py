"""Lower bound on the pass rate that stays valid however often you check it.

A Wilson interval covers one look at a fixed sample size. ``run`` looks after
every batch and stops when it likes the answer (or runs out of money), so it
needs a bound that holds at every sample size at once.

For a candidate rate p, ask how much better the record fits rates above p, drawn
from a Beta(a, 1) prior, than it fits p itself:

    M(p) = integral over r in [p, 1] of prior(r) * L(r) / L(p)
    L(r) = r**passes * (1 - r)**fails

Every p with M(p) >= 1/ALPHA is ruled out; the bound is the smallest p that is not.

Why this holds, even when attempts have different chances q_1, q_2, ... (as they
do when models are mixed): fix r > p and let k = log(r(1-p) / (p(1-r))) > 0. Then
L(r)/L(p) = exp(k * passes - n * g(p)) with g(q) = log(1 - q + q * e**k). g is
increasing and concave, so while the average of q_1..q_n is at most p,
n * g(p) >= g(q_1) + ... + g(q_n). That makes L(r)/L(p) at most
prod exp(k * x_i - g(q_i)), a martingale starting at 1. Averaging over r keeps
it one that starts at 1 or less, so by Ville's inequality the chance that M(p)
*ever* reaches 1/ALPHA is at most ALPHA.
"""

from __future__ import annotations

import math

ALPHA = 0.025

# Favors high pass rates, which makes near-perfect records conclusive sooner.
# The guarantee holds for any choice, provided it is fixed before the run.
PRIOR = 10  # the ``a`` in Beta(a, 1)


def _log_evidence(p: float, passes: int, fails: int) -> float:
    """log M(p)."""
    a, n = PRIOR + passes, PRIOR + passes + fails
    log_p, log_q = math.log(p), math.log1p(-p)
    log_choose = [
        math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
        for k in range(a, n + 1)
    ]
    # Share of the posterior Beta(a, fails + 1) above p, as a binomial tail.
    below = math.fsum(
        math.exp(c + k * log_p + (n - k) * log_q)
        for k, c in enumerate(log_choose, start=a)
    )
    if below >= 1.0:
        return -math.inf
    log_posterior = math.lgamma(a) + math.lgamma(fails + 1) - math.lgamma(n + 1)
    return (
        math.log(PRIOR)
        + log_posterior
        + math.log1p(-below)
        - passes * log_p
        - fails * log_q
    )


def lower_bound(passes: int, trials: int) -> float:
    """Pass rate that the record supports, at 97.5% confidence over the whole run."""
    if passes <= 0:
        return 0.0
    fails = trials - passes
    # M(p) falls as p rises towards passes/trials, so bisect below that.
    low, high = 0.0, passes / trials
    for _ in range(60):
        mid = (low + high) / 2
        if _log_evidence(mid, passes, fails) >= -math.log(ALPHA):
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
