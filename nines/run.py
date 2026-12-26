from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, as_completed

from .cost import accumulate, remaining
from .solver.call import MAX_WORKERS, solve_once
from .solver.diverse import diversity_configs
from .stats.bound import best_possible_bound, check_target, lower_bound
from .stats.wilson import wilson_interval
from .types import Attempt, Budget, Receipt, Task
from .verifier.execute import check_output_detailed
from .verifier.synthesize import synthesize_with_cost
from .verifier.tiers import VerifierTier

# Attempt limit when the budget sets none.
OPEN_ENDED_CAP = 5000
# With no attempt limit set, give up after this many failed calls in a row.
OUTAGE_CALLS = 20


def run(
    task: Task | str,
    *,
    target: float = 0.8,
    budget: Budget | None = None,
    **ports,
) -> Receipt:
    check_target(target)
    t = task if isinstance(task, Task) else Task(prompt=task)
    b = budget or Budget(max_cost_usd=5.0, max_attempts=40)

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
    max_attempts = OPEN_ENDED_CAP if b.max_attempts is None else b.max_attempts
    if not escalate:
        max_attempts = min(first_batch, max_attempts)
    cap = best_possible_bound(max_attempts)
    if target > cap:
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
                f"unreachable: target {target} exceeds the best possible lower bound "
                f"{cap:.4f} for {max_attempts} attempts, all passing"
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
                error=str(exc) or type(exc).__name__,
                fail_reason=str(exc) or type(exc).__name__,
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

    bound = 0.0
    calls_failed_in_a_row = 0
    outage = False
    batch_size = first_batch
    while len(attempts) < max_attempts:
        left = remaining(b.max_cost_usd, total_cost)
        if left <= 1e-9:  # float dust, not money
            break
        batch_size = min(batch_size, max_attempts - len(attempts))
        # The first batch reveals the price; later ones are sized to what is left.
        solver_cost = total_cost - checker_cost
        if solver_cost > 0:
            affordable = left / (solver_cost / len(attempts)) + 1e-9
            if affordable < batch_size:
                batch_size = max(1, int(affordable))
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
            if attempt.output is None:
                calls_failed_in_a_row += 1
            else:
                calls_failed_in_a_row = 0

        trials = len(attempts)
        wilson_low, wilson_high = wilson_interval(passes, trials)
        bound = lower_bound(passes, trials)
        met = bound >= target
        outage = b.max_attempts is None and calls_failed_in_a_row >= OUTAGE_CALLS
        if met or outage:
            break
        batch_size *= 2

    trials = len(attempts)
    if outage:
        detail = (
            f"stopped: the last {calls_failed_in_a_row} solver calls failed "
            f"({attempts[-1].error})"
        )
    elif attempts and all(a.output is None for a in attempts):
        detail = f"every solver call failed ({attempts[-1].error})"
    elif passes == 0:
        detail = "zero passing candidates; refusing silent best-guess"
    elif met:
        detail = f"target met: lower bound {bound:.4f} >= {target}"
    elif not escalate:
        detail = "fixed batch complete; lower bound did not clear target"
    else:
        detail = "budget exhausted before the lower bound cleared target"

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
        lower_bound=bound if attempts else None,
    )


def json_key(config: dict) -> tuple:
    return (
        config.get("model"),
        config.get("effort"),
        config.get("framing"),
        config.get("trial"),
    )
