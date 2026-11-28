---
name: codebase-architecture-audit
description: Systematic codebase exploration, root-cause diagnosis, and minimal-diff refactoring workflow for engineering tasks.
mode: pull
triggers:
  - code review
  - refactor
  - architecture audit
  - 架构审计
  - 代码重构
---

# Codebase Architecture Audit

Follow this structured workflow when inspecting or refactoring an unfamiliar repository:

1. **Map boundaries first**: Use `glob` to locate entrypoints, config schemas, core domain modules, and tests before editing any file.
2. **Trace real call sites**: Use `grep` to find every caller and contract consumer of symbols you plan to change; never guess side effects.
3. **Read whole interfaces**: Read relevant files in full slices with `read` to verify invariants, error handling, and async/concurrency boundaries.
4. **Minimal, cohesive edits**: Prefer targeted `edit` changes over full rewrites; preserve backwards compatibility unless a breaking contract cleanup is explicitly requested.
5. **Verify concretely**: Run existing checks or focused unit tests in the sandbox (`run_python` / `run_command`) and report exact file paths and line numbers for every finding.
