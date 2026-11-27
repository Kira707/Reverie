---
name: academic-literature-review
description: Structured protocol for multi-paper verification, evidence tables, and grounded citation synthesis over .parsed/ documents.
mode: pull
triggers:
  - literature review
  - paper comparison
  - 文献综述
  - 论文对比
---

# Academic Literature Review Workflow

When conducting a literature review or cross-paper comparison in a Reverie workspace:

1. **Inventory first**: Run `glob` on `.parsed/*.md` and read `.parsed/catalog.json` to map every parsed document to its source filename.
2. **Claim-by-claim verification**: Never summarize from memory. Use `grep` or `kb_search` (when enabled) to locate exact metrics, baselines, datasets, and ablations, then verify surrounding context with paginated `read`.
3. **Structured synthesis table**: Present cross-paper comparisons in a Markdown table with columns for Method, Dataset, Key Metric, Limitations, and Exact Citation (`path:Lstart-Lend` or `[ref:chunk_id]`).
4. **Conflict disclosure**: Explicitly flag discrepancies across papers (e.g., differing evaluation splits or token budgets) instead of smoothing them over.
