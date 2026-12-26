from __future__ import annotations

from nines.sandbox import run_python
from nines.types import VerifierMeta


def check_output(meta: VerifierMeta, candidate: str) -> bool:
    """Run the checker against candidate output only (no solver reasoning)."""
    ok, _ = check_output_detailed(meta, candidate)
    return ok


def checker_loads(meta: VerifierMeta) -> bool:
    """True iff the checker source runs and defines ``check``.

    A checker that crashes on import rejects everything, known-bad included, so
    without this it would pass the canary and then fail every candidate.
    """
    if not meta.source_code:
        return False
    probe = "\n\ndef _nines_probe():\n    return callable(check)\n"
    try:
        return run_python(meta.source_code + probe, "_nines_probe", []) is True
    except Exception:  # noqa: BLE001
        return False


def check_output_detailed(
    meta: VerifierMeta, candidate: str
) -> tuple[bool, str | None]:
    """Return (passed, fail_reason). fail_reason is set when not passed."""
    if meta.tier == 3 and not meta.source_code:
        return False, "no checker source (tier-3 stub)"
    if not meta.source_code:
        return False, "no checker source"
    try:
        result = run_python(meta.source_code, "check", [candidate], timeout_s=5.0)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc).strip().splitlines()[-1] if str(exc).strip() else type(exc).__name__
        # Prefer AssertionError message when present in sandbox stderr text.
        text = str(exc)
        if "AssertionError" in text:
            for line in text.splitlines():
                if "AssertionError" in line:
                    msg = line.strip()
                    break
        return False, msg[:200]
    if result is True:  # a truthy (False, 'reason') tuple must not pass
        return True, None
    return False, "check returned False"
