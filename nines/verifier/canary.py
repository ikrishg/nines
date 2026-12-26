from __future__ import annotations

import re

from nines.types import Task, VerifierMeta
from nines.verifier.execute import check_output, checker_loads

KNOWN_BAD = "__NINES_CANARY_BAD__"


def _asks_for(prompt: str, name: str) -> bool:
    """True iff the prompt asks for a function called exactly ``name``."""
    if "_" in name:  # not an ordinary word, so any mention is the function
        return re.search(rf"\b{name}\b", prompt) is not None
    return (
        re.search(rf"\b{name}\s*\(|`{name}`|\b(function|def|called|named) {name}\b", prompt)
        is not None
    )


def _mentions(prompt: str, *words: str) -> bool:
    return re.search(rf"\b({'|'.join(words)})\b", prompt) is not None


def known_bad_for_task(task: Task) -> str:
    """Deliberately wrong candidate output shaped by the task text.

    Never calls a solver — independence preserved.
    """
    prompt = (task.prompt or "").lower()
    if _asks_for(prompt, "is_palindrome"):
        return (
            "def is_palindrome(s: str) -> bool:\n"
            "    return True  # always-true canary\n"
        )
    if _asks_for(prompt, "clamp"):
        return "def clamp(x, lo, hi):\n    return x  # identity canary\n"
    if _asks_for(prompt, "chunk"):
        return "def chunk(lst, n):\n    return [lst]  # no split canary\n"
    if _asks_for(prompt, "parse_money"):
        return (
            "def parse_money(text: str) -> int:\n"
            "    return 0  # always-zero canary\n"
        )
    if _asks_for(prompt, "add"):
        return "def add(a, b):\n    return a - b  # off-by-sign canary\n"
    if _mentions(prompt, "sort", "sorted"):
        return "[3, 1, 2]"
    if _asks_for(prompt, "reverse_string"):
        return "def reverse_string(s):\n    return s  # identity canary\n"
    if _mentions(prompt, "flatten", "dict", "json", "transform"):
        return "{}"
    if not prompt.strip():
        return ""
    return KNOWN_BAD


def known_good_for_task(task: Task) -> str | None:
    """Trivial correct candidate for positive canary (optional)."""
    prompt = (task.prompt or "").lower()
    if _asks_for(prompt, "is_palindrome") and not re.search(
        r"ignor|insensitive|alphanumeric|punctuation", prompt
    ):
        return "def is_palindrome(s: str) -> bool:\n    return s == s[::-1]\n"
    if _asks_for(prompt, "clamp"):
        return (
            "def clamp(x, lo, hi):\n"
            "    if lo > hi:\n"
            "        lo, hi = hi, lo\n"
            "    return min(max(x, lo), hi)\n"
        )
    if _asks_for(prompt, "chunk"):
        return (
            "def chunk(lst, n):\n"
            "    if n < 1:\n"
            "        raise ValueError('n')\n"
            "    return [lst[i:i+n] for i in range(0, len(lst), n)]\n"
        )
    if _asks_for(prompt, "reverse_string"):
        return "def reverse_string(s: str) -> str:\n    return s[::-1]\n"
    return None


def canary_rejects(meta: VerifierMeta, known_bad: str = KNOWN_BAD) -> bool:
    """Return True if the checker correctly fails known-bad output."""
    try:
        return check_output(meta, known_bad) is False
    except Exception:
        return False


def canary_accepts_good(meta: VerifierMeta, known_good: str) -> bool:
    """Return True if the checker accepts a known-correct candidate."""
    try:
        return check_output(meta, known_good) is True
    except Exception:
        return False


def canary_ok(meta: VerifierMeta, task: Task) -> tuple[bool, str]:
    """Full canary: reject known_bad, and accept known_good when available."""
    if not checker_loads(meta):
        return False, "canary failed: checker source does not run"
    bad = known_bad_for_task(task)
    if not canary_rejects(meta, bad):
        return False, f"canary failed: checker accepted known_bad {bad!r}"
    good = known_good_for_task(task)
    if good is not None and not canary_accepts_good(meta, good):
        return False, f"canary failed: checker rejected known_good {good!r}"
    detail = f"canary rejected known_bad {bad!r}"
    if good is not None:
        detail += " and accepted known_good"
    return True, detail
