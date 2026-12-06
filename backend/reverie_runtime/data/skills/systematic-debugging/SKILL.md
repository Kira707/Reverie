---
name: systematic-debugging
description: "Investigate a failure by reproducing it, isolating the first divergent boundary, and testing one causal hypothesis before changing behavior."
mode: pull
---

# Systematic debugging

## Establish the failure
- Capture expected behavior, observed behavior, and the smallest known trigger.
- Keep the exact error signature, input shape, and environment that matter to reproduction.
- Check if the failure appeared after a revision, dependency change, or data transition.
- Verify that observed logs describe the same request or run as the failure.
- If reproduction is destructive or not authorized, use a safe test instance or leave that path unverified.

## Reproduce with control
- Run the smallest test through the actual failing entry point.
- Compare a working request or prior state that differs in one meaningful way.
- If the issue is intermittent, record attempt counts and correlation with concurrency or timing.
- Preserve the failed output and a stable marker for the next retry.
- If the failure is upstream, isolate the dependency response before changing consumer logic.
- If the symptom is a UI state, correlate the click, request, response, and event on the same timeline.

## Narrow the boundary
- Trace backward from the symptom until actual state first differs from expected state.
- At each boundary, compare input, output, and durable side effects.
- When several steps could cause failure, pick a midpoint that disproves half the candidates.
- Check stale cache, partial state, and replay if a fresh environment works.
- Inspect concurrent paths when timing changes whether the bug appears.
- Check whether fallback behavior hides the original failure or starts a second one.

## Test a causal hypothesis
- State one proposed cause and one observable prediction.
- Choose a probe that can disprove the prediction.
- Change one variable per probe and keep independent inputs stable.
- If the prediction fails, revise the hypothesis using that observation.
- Once a cause is confirmed, fix the earliest owning boundary.
- Preserve existing callers and avoid widening the change to incidental defects.

## Verify and close
- Re-run the original reproduction under the same conditions.
- Re-run a nearby known-working case and any relevant error/retry branch.
- Add a narrowly scoped regression check when existing tests lack the trigger.
- Report the observed cause, fix, and verification output in that order.
- If reproduction remains incomplete, list the confirmed evidence and smallest missing input.

Load `references/reproduction.md` for a probe log when attempts need to be compared across runs.
