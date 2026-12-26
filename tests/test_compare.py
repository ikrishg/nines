import pytest

from nines import Budget, Task
from nines.types import VerifierMeta
from tests.fakes import FakeSolver, FakeSynthesizer
from demo.compare import compare


def test_compare_returns_both_paths():
    result = compare(
        Task(prompt="add"),
        trials=6,
        target=0.4,
        single_shot=FakeSolver(pass_indices={0}),
        nines_ports={
            "synthesizer": FakeSynthesizer.ok_checker(),
            "solver": FakeSolver(pass_indices={0, 1, 2, 3}),
            "initial_batch": 6,
            "escalate": False,  # fixed batch for deterministic counts
            "parallel": False,
        },
        budget=Budget(max_cost_usd=10.0, max_attempts=6),
    )
    assert "single_shot" in result and "nines" in result
    assert result["nines"].trials == 6
    assert result["nines"].passes == 4
    assert result["single_shot_passes"] == 1
    assert result["single_shot_trials"] == 6
    assert result["single_shot"].verifiable is True


ALWAYS_TRUE_FOR_CODE = "def check(output):\n    return output.startswith('def ')\n"
STRICT = (
    "def check(output):\n    ns = {}\n    exec(output, ns)\n    return ns['add'](2, 3) == 5\n"
)


@pytest.mark.parametrize("explicit", [False, True])
def test_both_sides_share_one_checker(explicit):
    """The first checker fails the tailored canary; neither side may keep it."""
    def meta(source):
        return VerifierMeta(2, source, None, False, cost_usd=0.25)

    def synth(task, *, regenerate=False, **kw):
        return meta(STRICT if regenerate else ALWAYS_TRUE_FOR_CODE)

    def wrong(task, config, **kw):
        return "def add(a, b):\n    return a - b\n", 0.0

    result = compare(
        Task(prompt="implement add(a, b)"), trials=6, target=0.4, single_shot=wrong,
        nines_ports={"synthesizer": synth, "solver": wrong, "parallel": False},
        checker=meta(ALWAYS_TRUE_FOR_CODE) if explicit else None,
    )
    ss, nines = result["single_shot"], result["nines"]
    assert ss.verifiable == nines.verifiable == (not explicit)
    assert not ss.target_met and not nines.target_met
    assert nines.total_cost_usd == pytest.approx(0.0 if explicit else 0.5)


def test_invalid_target_costs_nothing():
    solver = FakeSolver()
    with pytest.raises(ValueError):
        compare(Task(prompt="x"), trials=3, target=1.1, single_shot=solver)
    assert solver.calls == 0


def test_checker_cost_is_kept_when_nines_refuses_the_target():
    checker = VerifierMeta(2, STRICT, None, False, cost_usd=0.25)
    result = compare(
        Task(prompt="implement add(a, b)"), trials=2, target=0.9,
        single_shot=FakeSolver(), nines_ports={"synthesizer": lambda t, **kw: checker},
    )
    assert "unreachable" in result["nines"].detail
    assert result["nines"].total_cost_usd == pytest.approx(0.25)
    assert checker.cost_usd == 0.25


def test_refusal_reason_survives_without_a_synthesizer(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    result = compare(Task(prompt="x"), trials=8, target=0.4, single_shot=FakeSolver())
    assert "no checker" in result["nines"].detail
