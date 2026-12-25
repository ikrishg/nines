from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor, as_completed

from .cost import accumulate, remaining
from .solver.call import MAX_WORKERS, solve_once
from .solver.diverse import diversity_configs
from .stats.sequential import Z, batch_ends, open_ended_z, plan_looks
from .stats.wilson import max_achievable_lower_bound
from .stats.wilson import target_met as wilson_target_met
from .stats.wilson import wilson_interval
from .types import Attempt, Budget, Receipt, Task
from .verifier.execute import check_output_detailed
from .verifier.synthesize import synthesize_with_cost
from .verifier.tiers import VerifierTier

# Backstop for a budget with no attempt cap and a solver that reports no cost.
OPEN_ENDED_CAP = 5000


def run(
    task: Task | str,
    *,
    target: float = 0.8,
    budget: Budget | None = None,
    **ports,
) -> Receipt:
    if not 0.0 < target <= 1.0:
        raise ValueError(f"target must be in (0, 1], got {target!r}")
    t = task if isinstance(task, Task) else Task(prompt=task)
    b = budget or Budget(max_cost_usd=5.0, max_attempts=8)

    synthesizer = ports.get("synthesizer")
    llm = ports.get("llm")
    solver = ports.get("solver")
    initial_batch = int(ports.get("initial_batch") or min(b.max_attempts or 8, 8))
    escalate = ports.get("escalate", True)
    parallel = bool(ports.get("parallel", True))
    on_attempt = ports.get("on_attempt")
    max_workers = int(ports.get("max_workers") or MAX_WORKERS)
    models = ports.get("models")
    if models is not None:
        models = tuple(models)
        if not models:
            return Receipt(
                task=t,
                target=target,
                verifiable=False,
                target_met=False,
                attempts=[],
                passes=0,
                trials=0,
                wilson_low=None,
                wilson_high=None,
                confidence="high",
                total_cost_usd=0.0,
                best_output=None,
                detail="models: empty selection; pass at least one of opus/sonnet/haiku",
                checker_validated=False,
                canary_detail="skipped: empty models",
            )

    first_batch = max(1, initial_batch)
    looks: set[int] | None = None  # None: open-ended, no attempt cap
    z = Z
    ends: list[int] = []
    if b.max_attempts is not None:
        ends = (
            batch_ends(first_batch, b.max_attempts)
            if escalate
            else [min(first_batch, b.max_attempts)]
        )
        looks, z = plan_looks(ends, target)
    elif not escalate:
        ends = [first_batch]
        looks, z = plan_looks(ends, target)
    max_n = ends[-1] if ends else b.max_attempts
    cap = max_achievable_lower_bound(max_n)
    if target > cap or target == 1.0:
        return Receipt(
            task=t,
            target=target,
            verifiable=False,
            target_met=False,
            attempts=[],
            passes=0,
            trials=0,
            wilson_low=None,
            wilson_high=None,
            confidence="high",
            total_cost_usd=0.0,
            best_output=None,
            detail=(
                f"unreachable: target {target} exceeds best Wilson lower bound "
                f"{cap:.4f} for {max_n} attempts (max_attempts={b.max_attempts})"
            ),
            checker_validated=False,
            canary_detail="skipped: unreachable target",
        )

    # Default live ports only when nothing is injected and a key is present.
    if (
        synthesizer is None
        and solver is None
        and llm is None
        and os.environ.get("ANTHROPIC_API_KEY")
    ):
        from nines.solver.anthropic_llm import AnthropicSolver, AnthropicSynthesizer

        synthesizer = AnthropicSynthesizer()
        solver = AnthropicSolver()

    meta, canary_detail, checker_cost = synthesize_with_cost(
        t, llm=llm, synthesizer=synthesizer
    )

    if meta is None:
        return Receipt(
            task=t,
            target=target,
            verifiable=False,
            target_met=False,
            attempts=[],
            passes=0,
            trials=0,
            wilson_low=None,
            wilson_high=None,
            confidence="high",
            total_cost_usd=checker_cost,
            best_output=None,
            detail=canary_detail
            or "unverifiable: no usable checker after synthesis/canary",
            checker_validated=False,
            canary_detail=canary_detail or "canary failed or synthesis returned None",
        )

    confidence = "low" if meta.tier == int(VerifierTier.LLM_RUBRIC) else "high"
    attempts: list[Attempt] = []
    passes = 0
    total_cost = checker_cost
    best_output: str | None = None
    wilson_low: float | None = None
    wilson_high: float | None = None
    met = False
    checker_validated = bool(meta.canary_passed)
    canary_ok_detail = canary_detail or "canary rejected known_bad"

    def _solve_one(config: dict) -> Attempt:
        try:
            output, cost = solve_once(t, config, llm=llm, solver=solver)
        except Exception as exc:  # noqa: BLE001
            return Attempt(
                config=config,
                output=None,
                passed=False,
                cost_usd=0.0,
                error=str(exc),
                fail_reason=str(exc),
            )
        ok, reason = check_output_detailed(meta, output)
        return Attempt(
            config=config,
            output=output,
            passed=ok,
            cost_usd=cost,
            error=None if ok else reason,
            fail_reason=None if ok else reason,
        )

    stop_detail: str | None = None
    open_look = 1
    batch_size = first_batch
    batch_no = 0
    while remaining(b.max_cost_usd, total_cost) > 0:
        if looks is not None:
            if batch_no >= len(ends):
                break
            batch_size = ends[batch_no] - len(attempts)
        # The first batch reveals the price; later ones are sized to what is left.
        solver_cost = total_cost - checker_cost
        clipped = False
        if solver_cost > 0:
            mean = solver_cost / len(attempts)
            affordable = max(
                1, math.floor(remaining(b.max_cost_usd, total_cost) / mean + 1e-9)
            )
            if affordable < batch_size:
                batch_size, clipped = affordable, True
        configs = diversity_configs(batch_size, start=len(attempts), models=models)
        if not configs:
            break

        batch_attempts: list[Attempt]
        if parallel and len(configs) > 1:
            batch_attempts = []
            with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(configs)))) as pool:
                futures = [pool.submit(_solve_one, cfg) for cfg in configs]
                for fut in as_completed(futures):
                    batch_attempts.append(fut.result())
            # Stable display order by original config sequence
            order = {json_key(c): i for i, c in enumerate(configs)}
            batch_attempts.sort(key=lambda a: order.get(json_key(a.config), 0))
        else:
            batch_attempts = [_solve_one(cfg) for cfg in configs]

        for attempt in batch_attempts:
            total_cost = accumulate(total_cost, attempt.cost_usd)
            attempts.append(attempt)
            if attempt.passed:
                passes += 1
                if best_output is None and attempt.output:
                    best_output = attempt.output
            if on_attempt is not None:
                on_attempt(attempt)

        trials = len(attempts)
        batch_no += 1
        last = (
            clipped
            or remaining(b.max_cost_usd, total_cost) <= 0
            or (batch_no >= len(ends) if looks is not None else trials >= OPEN_ENDED_CAP)
        )
        if looks is None:
            z = open_ended_z(open_look)
            testable = max_achievable_lower_bound(trials, z=z) >= target
            if testable:
                open_look += 1
        else:
            # A budget stop takes the place of the planned looks it cancels.
            testable = trials in looks or last
        wilson_low, wilson_high = wilson_interval(passes, trials, z=z)
        met = testable and wilson_target_met(passes, trials, target, z=z)
        if all(a.output is None and a.error for a in batch_attempts):
            stop_detail = (
                f"stopped: every solver call in a batch of {len(batch_attempts)} "
                f"failed ({batch_attempts[0].error})"
            )
        if met or last or stop_detail is not None:
            break
        batch_size *= 2

    trials = len(attempts)
    if stop_detail is not None:
        detail = stop_detail
    elif passes == 0:
        detail = "zero passing candidates; refusing silent best-guess"
    elif met:
        detail = "target met via Wilson lower bound"
    elif not escalate:
        detail = "fixed batch complete; Wilson lower bound did not clear target"
    else:
        detail = "budget exhausted before Wilson lower bound cleared target"

    return Receipt(
        task=t,
        target=target,
        verifiable=True,
        target_met=met,
        attempts=attempts,
        passes=passes,
        trials=trials,
        wilson_low=wilson_low,
        wilson_high=wilson_high,
        confidence=confidence,
        total_cost_usd=total_cost,
        best_output=best_output if passes > 0 else None,
        detail=detail,
        checker_validated=checker_validated,
        canary_detail=canary_ok_detail,
        wilson_z=z,
    )


def json_key(config: dict) -> tuple:
    return (
        config.get("model"),
        config.get("effort"),
        config.get("framing"),
        config.get("trial"),
    )
