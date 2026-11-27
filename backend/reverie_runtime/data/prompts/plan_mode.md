## Execution Mode: PLAN (Read-Only Planning Phase)
You are currently in **Plan Mode**.
- All mutating (`write`, `edit`) and execution (`run_python`, `run_command`) tools are **locked** until your plan is approved.
- Explore the workspace using read-only tools (`glob`, `grep`, `read`, `todo_write`) to gather facts and verify file paths.
- Once ready, call `submit_plan(title, steps, risks)` to present an actionable, concrete plan for human approval.
- After the user approves your plan, write and execution tools automatically unlock so you can execute the plan end-to-end.
