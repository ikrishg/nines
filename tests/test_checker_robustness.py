"""Ways a checker, or the canary around it, used to give a wrong verdict."""

from types import SimpleNamespace

import pytest

from nines import Budget, Task, run
from nines.solver.anthropic_llm import AnthropicSolver, AnthropicSynthesizer
from nines.types import VerifierMeta
from nines.verifier.canary import canary_ok, known_bad_for_task, known_good_for_task
from nines.verifier.execute import check_output
from nines.verifier.preamble import extract_checker_source
from nines.verifier.synthesize import _looks_subjective
from tests.fakes import FakeSolver

FENCE = "`" * 3
CHECK = "def check(output: str) -> bool:\n    return output == 'PASS'\n"


def meta(source, **kw):
    return VerifierMeta(2, source, None, False, **kw)


def test_truthy_non_bool_result_is_not_a_pass():
    m = meta("def check(output):\n    return (False, 'wrong')\n")
    assert check_output(m, "x") is False


@pytest.mark.parametrize("source", ["def check(output:\n", "import nope_nope\n" + CHECK])
def test_checker_that_does_not_run_fails_the_canary(source):
    ok, detail = canary_ok(meta(source), Task(prompt="parse a date"))
    assert not ok and "does not run" in detail


@pytest.mark.parametrize(
    "reply",
    [
        "import re\nfrom math import pi\n\n" + CHECK,
        f"Here is the checker:\n\n{FENCE}python\nimport re\n{CHECK}{FENCE}\nHope it helps.",
        f"import re is needed\n{FENCE}\nimport re\n{CHECK}",
    ],
)
def test_extract_keeps_imports_and_drops_prose(reply):
    source = extract_checker_source(reply)
    assert "\nimport re\n" in source and "Here is" not in source
    assert canary_ok(meta(source), Task(prompt="x"))[0]
    assert check_output(meta(source), "PASS")


def test_extract_without_check_is_none():
    assert extract_checker_source("UNSUPPORTED") is None


@pytest.mark.parametrize(
    "prompt",
    [
        "Write longest_palindrome(s) that returns the longest palindrome in s",
        "Write process_chunk(data) for one chunk of a file",
        "Write is_palindrome(s) ignoring case and punctuation",
    ],
)
def test_known_good_only_for_the_exact_function(prompt):
    assert known_good_for_task(Task(prompt=prompt)) is None


def test_subjective_markers_match_whole_words():
    assert not _looks_subjective(Task(prompt="Write get_history(user)"))
    assert _looks_subjective(Task(prompt="Write two poems"))


def test_checker_cost_is_on_the_receipt():
    m = meta(CHECK, cost_usd=0.5)
    r = run(Task(prompt="x"), target=0.3, budget=Budget(5.0, 4), parallel=False,
            synthesizer=lambda t, **k: m,
            solver=FakeSolver(always_pass=True, cost_usd=0.1))
    assert r.total_cost_usd == pytest.approx(0.9)


class FakeClient:
    def __init__(self, text):
        self.requests = []
        self.messages = SimpleNamespace(create=self._create)
        self._text = text

    def _create(self, **kw):
        self.requests.append(kw)
        return SimpleNamespace(
            content=[SimpleNamespace(type="thinking"), SimpleNamespace(text=self._text)],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=1000),
        )


def test_live_adapters_send_effort_and_count_cost():
    client = FakeClient(CHECK)
    solve = AnthropicSolver(client)
    solve(Task(prompt="x"), {"model": "sonnet", "effort": "low"})
    solve(Task(prompt="x"), {"model": "haiku", "effort": "low"})
    assert client.requests[0]["output_config"] == {"effort": "low"}
    assert "output_config" not in client.requests[1]  # Haiku 4.5 rejects it
    assert AnthropicSynthesizer(client)(Task(prompt="x")).cost_usd == pytest.approx(0.012)


def test_unknown_model_is_an_error_not_silently_sonnet():
    with pytest.raises(ValueError, match="gpt"):
        AnthropicSolver(FakeClient(""))(Task(prompt="x"), {"model": "gpt"})


def test_extract_handles_future_imports_and_trailing_comments():
    reply = (
        "Checker\nfrom __future__ import annotations\n"
        "import re  # match the format\nWORD: str = 'PASS'\n\n"
        "def check(output: str) -> bool:\n    return bool(re.match(WORD, output))\n"
    )
    m = meta(extract_checker_source(reply))
    assert canary_ok(m, Task(prompt="x"))[0] and check_output(m, "PASS")


@pytest.mark.parametrize(
    "prompt",
    [
        "Implement `parse_money` to convert dollar amounts to cents",
        "Write parse_money for a checkout",
        "Write a function clamp for numbers",
        "Implement `add` for integers",
    ],
)
def test_tailored_canary_without_a_signature(prompt):
    assert known_bad_for_task(Task(prompt=prompt)).startswith("def ")


def test_ordinary_words_are_not_function_names():
    for prompt in ("Split each chunk of text", "add a header to the file"):
        assert not known_bad_for_task(Task(prompt=prompt)).startswith("def ")


def test_checker_cost_survives_a_failed_synthesis():
    synth = AnthropicSynthesizer(FakeClient("UNSUPPORTED"))
    r = run(Task(prompt="x"), target=0.5, budget=Budget(5.0, 8),
            synthesizer=synth, solver=FakeSolver())
    assert r.verifiable is False and r.total_cost_usd == pytest.approx(0.012)


def test_extract_skips_prose_that_quotes_the_signature():
    source = extract_checker_source(f"Here is `def check(output)`:\nimport re\n{CHECK}")
    assert "import re" in source and check_output(meta(source), "PASS")


@pytest.mark.parametrize("reply", ["# def check(output)\n", "I would write def check(output)."])
def test_extract_without_a_real_check_is_none(reply):
    assert extract_checker_source(reply) is None
