from __future__ import annotations

import os
from typing import Any

from nines.solver.call import RateLimitError
from nines.types import Task, VerifierMeta
from nines.verifier.preamble import extract_checker_source

_MODEL_MAP = {
    "haiku": "claude-haiku-4-5-20251001",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-4-6",
}

# Approximate USD per token (input, output). Not a billing API.
_RATE_USD = {
    "haiku": (1e-6, 5e-6),
    "sonnet": (2e-6, 10e-6),
    "opus": (5e-6, 25e-6),
}

# Haiku 4.5 rejects the effort parameter.
_EFFORT_MODELS = {"sonnet", "opus"}

# Thinking tokens count towards this, so leave room beyond the answer itself.
_MAX_TOKENS = 16000


def _estimate_cost(alias: str, in_tok: int, out_tok: int) -> float:
    inn, out = _RATE_USD.get(alias, _RATE_USD["sonnet"])
    return in_tok * inn + out_tok * out


def _message_cost(alias: str, msg: Any) -> float:
    usage = getattr(msg, "usage", None)
    return _estimate_cost(
        alias,
        getattr(usage, "input_tokens", 0) or 0,
        getattr(usage, "output_tokens", 0) or 0,
    )


def strip_code_fences(text: str) -> str:
    """Extract code from markdown fences when the whole reply is fenced."""
    text = text.strip()
    fence = "`" * 3
    if not text.startswith(fence):
        return text
    # Drop opening fence line, then cut at closing fence if present.
    rest = text[len(fence) :]
    if rest.startswith("python") or rest.startswith("py"):
        rest = rest.split("\n", 1)[1] if "\n" in rest else ""
    elif rest.startswith("\n"):
        rest = rest[1:]
    close = rest.rfind(fence)
    if close >= 0:
        rest = rest[:close]
    return rest.strip()


def _client():
    import anthropic

    return anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])


def _unwrap_rate_limit(exc: Exception) -> None:
    name = type(exc).__name__
    status = getattr(exc, "status_code", None)
    if status == 429 or "RateLimit" in name or "rate_limit" in str(exc).lower():
        raise RateLimitError(str(exc)) from exc


class AnthropicSolver:
    """Live Claude solver. Costs are approximate token-based estimates."""

    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def __call__(self, task: Task, config: dict, **kwargs) -> tuple[str, float]:
        client = self._client or _client()
        alias = config.get("model", "sonnet")
        if alias not in _MODEL_MAP:
            raise ValueError(f"unknown model {alias!r}; use {', '.join(_MODEL_MAP)}")
        extra: dict[str, Any] = {}
        if alias in _EFFORT_MODELS and config.get("effort"):
            extra["output_config"] = {"effort": config["effort"]}
        framing = config.get("framing", "direct")
        prompt = task.prompt
        if task.context:
            prompt = f"{prompt}\n\nContext:\n{task.context}"
        if framing.startswith("decompose"):
            prompt = f"Decompose then answer.\n\n{prompt}"
        elif framing.startswith("checklist"):
            prompt = f"Solve with a final checklist.\n\n{prompt}"
        prompt += (
            "\n\nRespond with ONLY the Python function source. No markdown "
            "fences, no explanation, no main(), no API client imports."
        )
        try:
            msg = client.messages.create(
                model=_MODEL_MAP[alias],
                max_tokens=_MAX_TOKENS,
                messages=[{"role": "user", "content": prompt}],
                **extra,
            )
        except Exception as exc:  # noqa: BLE001
            _unwrap_rate_limit(exc)
            raise
        text = "".join(
            getattr(block, "text", "") for block in msg.content if hasattr(block, "text")
        )
        text = strip_code_fences(text)
        return text, _message_cost(alias, msg)


class AnthropicSynthesizer:
    """Ask Claude for an independent check(output) script from the task alone."""

    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def __call__(self, task: Task, **kwargs) -> VerifierMeta | None:
        client = self._client or _client()
        prompt = (
            "From the following task description only, write a Python function "
            "`def check(output: str) -> bool` that returns True iff the candidate "
            "output solves the task.\n"
            "Rules:\n"
            "- Prefer exec + example calls; on failure raise AssertionError('short reason') "
            "or assert condition, 'short reason' — so failures are attributable\n"
            "- Call `_nines_strip_fences(output)` before exec (helper is pre-defined)\n"
            "- Do NOT write markdown fence characters in your source\n"
            "- MUST reject empty output, syntax errors, missing function, "
            "identity/no-op wrong answers, and off-by-one bugs\n"
            "- Do NOT solve the task yourself\n"
            "- Return ONLY Python source: any imports, then def check\n\n"
            f"Task:\n{task.prompt}"
        )
        if task.context:
            prompt += f"\n\nContext:\n{task.context}"
        if kwargs.get("regenerate"):
            prompt += (
                "\n\nCRITICAL: Previous checker accepted a known-bad canary "
                "(identity/wrong implementation). Write a NEW stricter check with "
                "concrete example assertions that that wrong answer fails."
            )
        try:
            msg = client.messages.create(
                model=_MODEL_MAP["sonnet"],
                max_tokens=_MAX_TOKENS,
                messages=[{"role": "user", "content": prompt}],
            )
        except Exception as exc:  # noqa: BLE001
            _unwrap_rate_limit(exc)
            raise
        text = "".join(
            getattr(block, "text", "") for block in msg.content if hasattr(block, "text")
        )
        source = extract_checker_source(text)
        if source is None:
            return None
        return VerifierMeta(
            tier=2,
            source_code=source,
            rubric=None,
            canary_passed=False,
            cost_usd=_message_cost("sonnet", msg),
        )
