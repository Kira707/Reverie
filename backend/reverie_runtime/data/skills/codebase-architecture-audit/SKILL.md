---
name: codebase-architecture-audit
description: "Trace real entry points, data contracts, and state ownership when auditing a repository or planning a compatibility-preserving refactor."
mode: pull
---

# Codebase architecture audit

## Establish scope
- Identify the user-facing behavior, callers, and deployment environments included in the audit.
- Read repository guidance and manifests, then locate a concrete entry point.
- Ask which environment is authoritative only when two supported environments imply incompatible conclusions.
- Record the revision or workspace state when findings may outlive the current checkout.

## Trace one real path
- Start at a route, UI action, CLI command, or job and follow registration to its handler.
- Find the data shape at each boundary and compare it with the consumer's actual assumptions.
- Locate the state owner, durable write, retry boundary, and response or event that reports success.
- If execution crosses a queue or callback, trace the producer and consumer separately.
- Follow error and cancellation paths until state settles or a concrete gap is found.
- Check authorization at the entry boundary and again wherever user-owned identifiers are resolved.
- Record path and line ranges as you go. Treat relevant configuration as part of the call path.

## Probe the risky variations
- If two entry points mutate the same state, compare validation, locking, and audit events.
- If retries surround an external write, check deduplication and observable partial success.
- If an API field is renamed, find old clients, persisted payloads, and default-value behavior.
- If a state change is inferred from text, look for a stable event or typed field to project.
- If a dependency appears unused, verify dispatch tables, plugins, and packaging before recommending removal.
- If a contract is versioned, trace read compatibility before proposing a write migration.
- For a UI-backed change, verify the real action reaches the expected route and renders the response.

## Decide what to change
- Rank findings by user impact and the evidence that supports each one.
- State the triggering conditions and affected callers beside each finding.
- Separate confirmed behavior, inference, and missing evidence.
- Prefer the smallest change at the state-owning boundary.
- Preserve existing behavior for unrelated callers and older stored records.
- If the user requested an audit, deliver findings. Apply changes only within authorized scope.

## Verify the proposed path
- Pick a check that traverses the entry point where the problem is observed.
- Exercise one known working caller and a failed or repeated request where relevant.
- Measure or inspect resulting state, including durable events and response shape.
- Record which checks ran and which environments remain unverified.
- Close with concrete migration or verification steps in dependency order.

Load `references/audit-record.md` for the call-trace and findings format when the audit spans several boundaries.
