import math
import sys

import pytest

from nines import Budget, Task, run
from nines.stats.bound import ALPHA, best_possible_bound, lower_bound
from nines.stats.wilson import wilson_interval
from tests.fakes import FakeSolver, FakeSynthesizer

TASK = Task(prompt="implement add(a,b)")


def go(target, budget, solver, **kw):
    kw.setdefault("synthesizer", FakeSynthesizer.ok_checker())
    return run(TASK, target=target, budget=budget, solver=solver, **kw)


def ever_clears(bound, p, checks, trials):
    """Exact chance that bound(passes, n) >= p at any check, at true rate p.

    A tuple p is a cycle of models with those rates, tested against its mean.
    """
    mix = p if isinstance(p, tuple) else (p,)
    target = sum(mix) / len(mix)
    dist, cleared = {0: 1.0}, 0.0
    for n in range(1, trials + 1):
        p = mix[(n - 1) % len(mix)]
        nxt = {}
        for passes, prob in dist.items():
            nxt[passes + 1] = nxt.get(passes + 1, 0.0) + prob * p
            nxt[passes] = nxt.get(passes, 0.0) + prob * (1 - p)
        if n in checks:
            # Clearing is monotone in passes, so stop at the first that does not.
            for passes in sorted(nxt, reverse=True):
                if bound(passes, n) < target:
                    break
                cleared += nxt.pop(passes)
        dist = nxt
    return cleared


@pytest.mark.parametrize("p", [0.3, 0.5, 0.7, 0.8, 0.9, 0.95, 0.99])
def test_checking_after_every_attempt_keeps_the_error_under_alpha(p):
    """Covers every batch schedule and budget cut-off, since all check a subset."""
    assert ever_clears(lower_bound, p, range(1, 301), 300) <= ALPHA


@pytest.mark.parametrize("mix", [(0.65, 0.75), (0.5, 0.9), (0.4, 0.99, 0.99), (0.6, 0.7, 0.8)])
def test_the_same_holds_for_mixed_models(mix):
    assert ever_clears(lower_bound, mix, range(1, 301), 300) <= ALPHA


def test_plain_wilson_breaks_that_promise():
    def wilson(passes, n):
        return wilson_interval(passes, n)[0]

    assert ever_clears(wilson, 0.7, {5, 15, 35, 75, 100}, 100) > 3 * ALPHA


def test_bound_is_below_the_observed_rate_and_grows_with_evidence():
    assert lower_bound(0, 10) == 0.0
    assert lower_bound(8, 10) < 0.8
    assert lower_bound(14, 15) < lower_bound(15, 15) < lower_bound(30, 30) < 1.0


def test_fewest_perfect_attempts_quoted_in_the_readme():
    need = [
        next(n for n in range(1, 1000) if best_possible_bound(n) >= t)
        for t in (0.7, 0.8, 0.9, 0.95, 0.99)
    ]
    assert need == [13, 22, 53, 123, 805]


@pytest.mark.parametrize("target", [0, -0.1, 1.1, float("nan"), 95])
def test_target_out_of_range_is_an_error(target):
    with pytest.raises(ValueError):
        run(TASK, target=target)


class Scripted:
    """Solver that follows a list of (passed, cost) pairs. Label: mock."""

    def __init__(self, script):
        self.script, self.calls = script, 0

    def __call__(self, task, config, **kw):
        ok, cost = self.script[self.calls]
        self.calls += 1
        return ("PASS" if ok else "FAIL"), cost


def test_a_record_that_meets_a_target_meets_every_lower_one():
    record = [(i != 14, 0.0) for i in range(21)]  # 14/15, then 20/21
    met = [
        go(t, Budget(9, 21), Scripted(record), initial_batch=5, parallel=False).target_met
        for t in (0.5, 0.6, 0.65, 0.7, 0.745, 0.76)
    ]
    assert met == sorted(met, reverse=True) and met[0] and not met[-1]


def test_first_check_comes_after_the_first_batch():
    r = go(0.58, Budget(9, 11), FakeSolver(always_pass=True), initial_batch=8)
    assert r.target_met and r.trials == 8


def test_cheaper_later_calls_use_the_money_left():
    script = [(False, 0.10)] * 5 + [(False, 0.01)] * 35
    solver = Scripted(script)
    go(0.6, Budget(1.0, 40), solver, initial_batch=5, parallel=False)
    assert solver.calls == 40


def test_later_batches_fit_the_remaining_money():
    solver = FakeSolver(cost_usd=0.1)
    r = go(0.8, Budget(1.0, 40), solver, initial_batch=5, parallel=False)
    assert solver.calls == 10 and r.total_cost_usd == pytest.approx(1.0)


def test_unlimited_money_is_allowed():
    r = go(0.8, Budget(math.inf, 25), FakeSolver(cost_usd=0.1), parallel=False)
    assert r.trials == 25 and not r.target_met


def test_open_ended_runs_never_pass_the_cap(monkeypatch):
    monkeypatch.setattr(sys.modules["nines.run"], "OPEN_ENDED_CAP", 30)
    for first in (8, 100):
        solver = FakeSolver(cost_usd=0.0)
        r = go(0.5, Budget(1.0), solver, initial_batch=first, parallel=False)
        assert solver.calls == r.trials == 30


def test_unreachable_open_ended_target_is_refused_before_spending():
    for target in (0.9999, 1.0):
        solver, synth = FakeSolver(always_pass=True), FakeSynthesizer.ok_checker()
        r = go(target, Budget(1.0), solver, synthesizer=synth)
        assert "unreachable" in r.detail and solver.calls == synth.calls == 0


def test_one_failing_model_does_not_end_the_run():
    def solver(task, config, **kw):
        if config["model"] == "erring":
            raise ConnectionError("down")
        return "PASS", 0.01

    r = go(0.2, Budget(1.0), solver, models=("erring", "healthy"), initial_batch=1)
    assert r.target_met


@pytest.mark.parametrize("error", [ConnectionError("api down"), TimeoutError()])
def test_outage_ends_an_open_ended_run(error):
    def down(task, config, **kw):
        raise error

    r = go(0.8, Budget(1.0), down)
    assert r.trials == 24
    assert (str(error) or "TimeoutError") in r.detail


def test_outage_reason_is_reported_when_attempts_are_capped():
    def down(task, config, **kw):
        raise TimeoutError()

    r = go(0.5, Budget(1.0, 10), down)
    assert r.trials == 10 and "TimeoutError" in r.detail


def test_default_budget_can_reach_the_default_target():
    assert run(TASK, synthesizer=FakeSynthesizer.ok_checker(),
               solver=FakeSolver(always_pass=True)).target_met
