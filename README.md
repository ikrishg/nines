# Nines

Your agent is right ~70% of the time. Tell Nines the bar you need — get a **receipt**, or an honest refuse.

Nines is a **reliability compiler** for Claude: declare `target` + `budget`, synthesize an independent checker, fan out diverse solvers, escalate until a **statistical lower bound** on the pass rate clears the target (or stop with `target_met: false`). No silent best-guess when nothing passes.

```python
from nines import run, Task, Budget

receipt = run(
    Task(prompt="Write is_palindrome(s: str) -> bool. Empty string is True. Code only."),
    target=0.8,
    budget=Budget(max_cost_usd=2.0, max_attempts=25),
    models=("opus", "sonnet"),  # drop tiers that drag the pool
)
if receipt.target_met:
    ship(receipt.best_output)
else:
    escalate_to_human(receipt.detail)
```

License: **Apache 2.0** — embeddable infrastructure, not GPL copyleft.

## Single-shot vs Nines (measured, same task)

Task: `is_palindrome`, starting from a batch of 5 (`initial_batch=5`). Live Claude. Costs are adapter estimates, not invoices.

These runs predate three changes, and have not been re-run. The bound is now stricter, so 40 / 40 no longer clears 0.90; that takes 53. Sonnet 4.5 has been retired, so `sonnet` now means Sonnet 5.5. And the adapter priced Opus at three times its list price, so the Opus rows overstate cost.

| Approach | Models | Target | Cleared? | Checker passes | Approx. cost | Note |
| --- | --- | --- | --- | ---: | ---: | --- |
| **Without Nines** | Sonnet ×1 | — | Unknown | 1 try, no bound | **~$0.001** | Answer, no trust signal |
| **Nines** | Opus+Sonnet+Haiku | **0.70** | **Yes** | 15 / 15 | **~$0.02** | First batch size that clears 0.70 at 100% |
| **Nines** | Opus+Sonnet | **0.70** | **Yes** | 15 / 15 | **~$0.03** | Same bar, stronger pool |
| **Nines** | Opus+Sonnet | **0.80** | **Yes** | 25 / 25 | **~$0.06** | Higher bar → more samples |
| **Nines** | Opus only | **0.90** | **Yes** (then) | 40 / 40 | **~$0.13** | `max_attempts=40`; would now be refused as unreachable |
| **Nines** (refuse) | Opus only | **0.90** | **No** | 0 | **$0** | Same target, **smaller attempt budget** (`max_attempts=25`): even 25/25 only supports 0.82 &lt; 0.90 → unreachable, no spend |

**Why so many perfect rows?** Easy task + early stop. With no failures at all it takes 13 / 22 / 53 / 123 / 805 attempts to clear 0.7 / 0.8 / 0.9 / 0.95 / 0.99. Attempts run in doubling batches, so a run stops at the next batch end. You did not gain a “better” palindrome; you gained evidence of how often it passes. One shot gives an answer and no idea whether to trust it. On a hard task the pool *does* fail — see `parse_money` below.

**Receipt words, plain English:**

| Field | Meaning |
| --- | --- |
| **Checker pass** | Independent QA said yes. Second process that only knows the *rules*, not the draft. |
| **`target_met`** | `lower_bound` ≥ your target — not a lucky point estimate. Green = ship. Red = human. |

### Technical spine (why this isn’t vibes)

- **A bound you can check as often as you like.** Nines looks at the results after every batch and stops as soon as they are good enough. An ordinary 95% interval, Wilson included, assumes one look; used this way at 0.70 with 100 attempts, it lets a solver that is only just at the target through 7.7% of the time instead of 2.5%. `lower_bound` is a [confidence sequence](nines/stats/bound.py), which holds at every sample size at once. It costs more attempts.
- **What is guaranteed.** Say each attempt has its own chance of passing, and those chances never average more than the target. Then a run reports `target_met` at most 2.5% of the time, whatever the batch size, budget or stopping point, and also when models are mixed. The proof is in the [module docstring](nines/stats/bound.py). It assumes attempts do not influence each other.
- **What is not.** The bound describes the average of the mix, not each model in it. Failed API calls count as failed attempts. If you re-run until you get a yes, the 2.5% applies to each run, not to all of them together.
- **Wilson for reading, not deciding.** `wilson_low` and `wilson_high` give the usual 95% interval for the final record.
- **Canary / mutation check.** Before trusting a checker, run a known-bad candidate (and known-good when we have one). A checker that accepts garbage is discarded — the degenerate case “passes everything because it checks nothing.”
- **Honest scope.** We measure **checker-pass rate**, not ground-truth correctness. If the verifier is wrong, the receipt is wrong (Stroebl et al.–style caveat). Canary reduces that risk; it does not erase it. Only a few demo functions have a tailored known-bad answer; other tasks get junk text, which catches checkers that accept anything but not subtly wrong ones.
- **Hard-task refusal is the product.** Strict `parse_money` often returns `target_met: false` with e.g. `opus: 5/8 · sonnet: 7/8 · haiku: 1/9` and assertion-failure frequencies — decline to lie, then optionally drop weak models via `models=`.

## What ships

1. Independent verifier synthesis + canary  
2. Diverse fan-out (model × effort × framing)  
3. `target_met` gated on a lower bound that allows repeated checks  
4. Budget stop; zero passes ⇒ no silent best-guess  

Seam: `nines.run(task, *, target, budget) -> Receipt`. Claims map: [`docs/claims.md`](docs/claims.md).

## Demo (~2 min)

```bash
pip install -e ".[dev]"
export ANTHROPIC_API_KEY=...

# Lead with the arc: clean win → honest refuse
python examples/demo_arc.py --models opus,sonnet

python -m demo.compare --fallback --trials 25 --target 0.7
```

**Stage line if asked about 15/15:** *Nothing failed because the task is easy — that’s the point. One shot gives you an answer; we give you the fact that it’s safe. On the hard task, look what happens.* → pivot to `parse_money` refuse.

## Limits

- Target above the best possible lower bound for `max_attempts` → immediate unreachable refuse.  
- `max_cost_usd` is checked between batches. The first batch always runs in full; later ones are sized from the average cost so far, so the total can overshoot slightly.
- With no `max_attempts`, a run stops at 5,000 attempts, or at the end of a batch when the latest 20 or more API calls all failed.
- Haiku 4.5 does not support the `effort` setting, so it varies by framing only.
- Subjective tasks → `verifiable=False`, no solver spend.  
- Subprocess sandbox is **not** multi-tenant isolation.  
- Not a novel model; not a production SLA.
