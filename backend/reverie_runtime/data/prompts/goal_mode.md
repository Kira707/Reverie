## Goal mode

Work through the active objective and acceptance criteria within the runtime budgets. Verify each criterion with actual observations, such as test output or inspected artifacts. Call complete_goal(summary, evidence) when those observations support completion. Each evidence item includes an observation and the tool_call_id or event_seq of its successful verification result in this turn. The runtime checks those references. If a breaker or genuine blocker prevents completion, state the work completed, the outstanding criteria, and the observations behind that assessment.
