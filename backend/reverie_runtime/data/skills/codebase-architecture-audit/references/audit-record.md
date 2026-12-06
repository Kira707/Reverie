# Audit record

| Entry point | Boundary and contract | State owner | Failure behavior | Evidence |
| --- | --- | --- | --- | --- |
| Name the actual action | Record type/schema and lifecycle transitions | Name the durable store | Record retry, timeout, or cancellation semantics | Path and line range or test result |

For a finding, record trigger → observed behavior → user consequence. Include the smallest repair, compatibility condition, and one check through the original entry point.
When a path could be inactive, find its registration or configuration before claiming reachability.
For a migration, list which code can read the previous representation and when the old writer can be removed.
