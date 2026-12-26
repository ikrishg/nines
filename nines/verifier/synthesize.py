from __future__ import annotations

import re
from typing import Any, Callable, Literal, overload

from nines.types import Task, VerifierMeta
from nines.verifier.canary import canary_ok
from nines.verifier.preamble import extract_checker_source
from nines.verifier.tiers import VerifierTier

NO_CHECKER = "unverifiable: synthesis returned no checker"

Synthesizer = Callable[..., VerifierMeta | None]


@overload
def synthesize_verifier(
    task: Task,
    *,
    llm: Any = None,
    synthesizer: Synthesizer | None = None,
    return_detail: Literal[False] = False,
) -> VerifierMeta | None: ...


@overload
def synthesize_verifier(
    task: Task,
    *,
    llm: Any = None,
    synthesizer: Synthesizer | None = None,
    return_detail: Literal[True],
) -> tuple[VerifierMeta | None, str]: ...


def synthesize_verifier(
    task: Task,
    *,
    llm: Any = None,
    synthesizer: Synthesizer | None = None,
    return_detail: bool = False,
) -> VerifierMeta | None | tuple[VerifierMeta | None, str]:
    """Produce an independent checker from the task alone.

    Returns None when the task is unverifiable or canary fails after retry.
    With return_detail=True, also returns a canary_detail string.
    """
    meta, detail, _ = synthesize_with_cost(task, llm=llm, synthesizer=synthesizer)
    return (meta, detail) if return_detail else meta


def synthesize_with_cost(
    task: Task,
    *,
    llm: Any = None,
    synthesizer: Synthesizer | None = None,
) -> tuple[VerifierMeta | None, str, float]:
    """Return (checker or None, canary detail, USD spent on synthesis)."""
    if _looks_subjective(task):
        detail = "unverifiable: task appears subjective / not mechanically checkable"
        return None, detail, 0.0

    synthesize = synthesizer or _default_synthesize
    meta = synthesize(task, llm=llm)
    cost = meta.cost_usd if meta else 0.0
    if meta is None or not meta.source_code:
        return None, NO_CHECKER, cost

    ok, detail = canary_ok(meta, task)
    if ok:
        meta.canary_passed = True
        return meta, detail, cost

    # Regenerate once, then unverifiable.
    meta = synthesize(task, llm=llm, regenerate=True)
    cost += meta.cost_usd if meta else 0.0
    if meta is None or not meta.source_code:
        return None, "canary failed: regeneration returned no checker", cost

    ok, detail = canary_ok(meta, task)
    if ok:
        meta.canary_passed = True
        return meta, detail + " after regenerate", cost
    return None, detail + " after retry", cost


def _default_synthesize(
    task: Task,
    *,
    llm: Any = None,
    regenerate: bool = False,
) -> VerifierMeta | None:
    """Live path: ask LLM for a check(output) script. Optional for unit tests."""
    if llm is None:
        return None
    prompt = (
        "From the following task description only, write a Python function "
        "`def check(output: str) -> bool` that returns True iff the candidate "
        "output solves the task. Prefer Hypothesis properties or deterministic "
        "assertions. Call `_nines_strip_fences(output)` before exec (helper is "
        "pre-defined). Do not write markdown fence characters. Do not solve "
        "the task. Return only the function source.\n\n"
        f"Task:\n{task.prompt}"
    )
    if task.context:
        prompt += f"\n\nContext:\n{task.context}"
    if regenerate:
        prompt += (
            "\n\nPrevious checker failed canary (accepted known-bad or rejected "
            "known-good). Emit a stricter, correct check with concrete examples."
        )
    text = llm(prompt)
    if not text:
        return None
    source = extract_checker_source(text)
    if not source:
        return None
    tier = VerifierTier.DETERMINISTIC
    if "hypothesis" in source.lower():
        tier = VerifierTier.HYPOTHESIS
    if "rubric" in source.lower() or getattr(llm, "tier", None) == 3:
        tier = VerifierTier.LLM_RUBRIC
    return VerifierMeta(
        tier=int(tier),
        source_code=source,
        rubric=None,
        canary_passed=False,
    )


_SUBJECTIVE_MARKERS = (
    "poem",
    "poetry",
    "haiku",
    "essay",
    "story",
    "opinion",
    "review a movie",
    "what do you feel",
    "creative writing",
    "love letter",
)


def _looks_subjective(task: Task) -> bool:
    text = f"{task.prompt} {task.context or ''}".lower()
    # Whole words: "history" is not a story.
    return re.search(rf"\b({'|'.join(_SUBJECTIVE_MARKERS)})s?\b", text) is not None
