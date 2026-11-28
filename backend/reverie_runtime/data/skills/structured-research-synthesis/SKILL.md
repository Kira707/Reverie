---
name: structured-research-synthesis
description: Multi-source workspace document verification, cross-checking, and decision-ready structured brief authoring.
mode: pull
triggers:
  - research brief
  - synthesize documents
  - 调研报告
  - 文档综合分析
---

# Structured Research Synthesis

Use this workflow when synthesizing conclusions across multiple files, PDFs, notes, or web sources:

1. **Inventory sources**: Inspect `.parsed/catalog.json` and workspace folders via `glob` before querying details.
2. **Cross-verify claims**: Gather primary evidence from at least two independent passages when comparing metrics, dates, or definitions; explicitly flag contradictions instead of smoothing them over.
3. **Separate facts from inference**: Anchor every factual claim with exact relative paths and line ranges (or `[ref:chunk_id]` when retrieved via knowledge search).
4. **Deliver decision-ready output**: Lead with an executive summary, follow with a compact comparison table, and end with concrete open risks or next actions.
