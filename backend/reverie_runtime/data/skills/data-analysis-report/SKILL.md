---
name: data-analysis-report
description: Reproducible tabular data profiling, statistical checks, and clean chart generation inside the isolated Python sandbox.
mode: auto
triggers:
  - analyze csv
  - data analysis
  - 数据分析
  - 统计图表
---

# Data Analysis & Reporting

Follow these steps when analyzing CSV, JSON, or log datasets in the project workspace:

1. **Inspect schema first**: Never assume column names, encodings, or missing-value conventions. Profile row counts, types, nulls, and summary quantiles first using `run_python`.
2. **Verify calculations programmatically**: Compute aggregates, medians, percentiles, and correlations in Python rather than mentally estimating from raw rows.
3. **Export clean artifacts**: Save generated charts (`.png` / `.svg`) and cleaned summary tables (`.csv`) under `.artifacts/` with readable axis labels, units, and legends.
4. **Report actionable takeaways**: Present key metrics in a concise Markdown table alongside anomalies, sample size caveats, and saved artifact paths.
