import math

import pytest

from nines import Budget, Task, run
from nines.stats.sequential import batch_ends, open_ended_z, plan_looks
from nines.stats.wilson import wilson_interval
from tests.fakes import FakeSolver, FakeSynthesizer

TASK = Task(prompt="implement add(a,b)")


def false_clear_rate(ends, looks, z, p):
    """Exact chance that a solver with true pass rate p clears target p."""
    dist, prev, cleared = {0: 1.0}, 0, 0.0
    for n in ends:
        k, nxt = n - prev, {}
        for passes, prob in dist.items():
            for x in range(k + 1):
                q = prob * math.comb(k, x) * p**x * (1 - p) ** (k - x)
                nxt[passes + x] = nxt.get(passes + x, 0.0) + q
        dist = {}
        for passes, q in nxt.items():
            if n in looks and wilson_interval(passes, n, z=z)[0] >= p:
                cleared += q
            else:
                dist[passes] = q
        prev = n
    return cleared


def test_batches_double_and_absorb_a_small_remainder():
    assert batch_ends(8, 25) == [8, 25]
    assert batch_ends(5, 25) == [5, 15, 25]
    assert batch_ends(8, 40) == [8, 24, 40]
    assert batch_ends(8, 5) == [5]
    assert batch_ends(8, 0) == []


def test_looks_that_cannot_succeed_cost_nothing():
    assert plan_looks([8, 25], 0.8) == ({25}, pytest.approx(1.96))
    looks, z = plan_looks([5, 15, 25], 0.7)
    assert looks == {15, 25}
    assert z == pytest.approx(2.24, abs=0.01)
    assert plan_looks([5], 0.9)[0] == set()


@pytest.mark.parametrize("target", [0.5, 0.6, 0.7, 0.8, 0.9])
@pytest.mark.parametrize("first,cap", [(5, 25), (8, 40), (5, 100), (8, 400)])
def test_false_clear_rate_stays_near_nominal(first, cap, target):
    ends = batch_ends(first, cap)
    looks, z = plan_looks(ends, target)
    # Nominal 2.5%; Wilson itself runs slightly over at small n.
    assert false_clear_rate(ends, looks, z, target) < 0.045


def test_uncorrected_looks_would_roughly_triple_the_error():
    ends = batch_ends(5, 100)
    assert false_clear_rate(ends, set(ends), 1.96, 0.7) > 0.07


def test_open_ended_error_budget_never_exceeds_one_look():
    tail = lambda z: 0.5 * math.erfc(z / math.sqrt(2))  # noqa: E731
    assert sum(tail(open_ended_z(j)) for j in range(1, 200)) < tail(1.96)


@pytest.mark.parametrize("target", [0, -0.1, 1.1, float("nan"), 95])
def test_target_out_of_range_is_an_error(target):
    with pytest.raises(ValueError):
        run(TASK, target=target)


def test_target_one_is_unreachable_without_attempt_cap():
    solver = FakeSolver(always_pass=True)
    r = run(TASK, target=1.0, budget=Budget(max_cost_usd=1), solver=solver,
            synthesizer=FakeSynthesizer.ok_checker())
    assert solver.calls == 0 and "unreachable" in r.detail


def test_later_batches_fit_the_remaining_money():
    solver = FakeSolver(pass_rate=0.0, cost_usd=0.1)
    r = run(TASK, target=0.8, budget=Budget(max_cost_usd=1.0, max_attempts=40),
            synthesizer=FakeSynthesizer.ok_checker(), solver=solver,
            initial_batch=5, parallel=False)
    assert solver.calls == 10
    assert r.total_cost_usd == pytest.approx(1.0)


def test_failing_api_stops_instead_of_looping_forever():
    def down(task, config, **kw):
        raise ConnectionError("api down")

    r = run(TASK, target=0.8, budget=Budget(max_cost_usd=1.0),
            synthesizer=FakeSynthesizer.ok_checker(), solver=down)
    assert r.trials == 8 and "api down" in r.detail
