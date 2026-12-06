---
name: full-stack-verification
description: "Verify a shipped feature through the real UI, API, and persisted state when a change spans client and server or requires browser evidence."
mode: pull
---

# Full-stack verification

## Bind the verification to the user path
- Write the shortest journey from the visible entry point to the expected persisted result.
- Read the actual request and response schemas before preparing the probe.
- Identify the default path, one representative failure, and a reopen or reload check.
- Use synthetic or authorized project data and an isolated account for mutations.
- Confirm the build, server version, base URL, and database belong to the same checkout.

## Establish reproducible conditions
- Use the repository's supported lockfile, browser driver, and launch instructions.
- Build the client when verification depends on production rendering or asset URLs.
- Wait for a health check instead of assuming the service is ready.
- Record browser engine, viewport, theme, and fixture seed.
- Use a real browser action and observe the request it issues.
- If a scenario uses a deterministic model or mocked upstream, note the dependency and keep the application path real.

## Inspect the contract in motion
- Verify the action works with keyboard controls where applicable.
- Confirm the request method, destination, and payload match the expected contract.
- Record success and intended failure statuses and visible recovery.
- For streaming work, check the activity state, completion, and reconnection when relevant.
- Correlate the returned ID or event with persisted state.
- Reload or reopen the view and verify the state hydrates correctly.
- Check a second scope when data isolation is the feature's central promise.

## Collect visual and operational evidence
- Capture the resulting state at a readable viewport and stable scroll position.
- Exercise both application themes when touched UI relies on semantic colors.
- Check focus, overflow, and action reachability for the new surface.
- Inspect console errors, page exceptions, failed requests, and accessibility findings.
- If unrelated traffic fails, identify the request and whether it affects the tested path.
- Preserve screenshots and concise measurements alongside the command used.

## Close the loop
- If a check fails, identify whether the application, environment, or probe caused the failure.
- Fix within the authorized slice and rerun the identical conditions.
- Report each exercised outcome and any path that could not run.
- Stop services created solely for the verification after preserving evidence.

Load `references/browser-evidence.md` when running a real browser or sharing screenshots.
