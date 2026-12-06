---
name: data-analysis-report
description: "Profile tabular files and produce reproducible analyses when the user needs counts, rates, comparisons, charts, or a report with traceable calculations."
mode: pull
---

# Data analysis and reporting

## Define the calculation
- Identify the target population, time window, and unit of analysis.
- Translate ambiguous metrics into an explicit numerator and denominator.
- If weights, exchange rates, or unit conversions matter, record their source and effective date.
- Decide how to treat duplicates, absent records, and invalid values before aggregating.
- Keep a record of assumptions that materially affect the result.

## Inspect inputs
- Discover schema, row count, and sample values before writing the analysis.
- For ordinary CSV files, load `scripts/profile_csv.py` to inspect the helper and run it in the workspace sandbox.
- Run the retrieved profile_csv function with `run_python` and pass the relative input path directly.
- Use the helper's row and null counts as a starting point and inspect domain-specific missing markers separately.
- If inputs are large, stream records or use bounded previews and aggregate without collecting all data.
- If delimiters, quoting, or encoding look wrong, validate a sample with the intended parser before estimating totals.
- Check the uniqueness and coverage of identifiers on both sides before joining datasets.
- If headers repeat, map columns by position before applying named calculations.

## Compute and reconcile
- Retain numerator, denominator, and exclusions beside each reported rate.
- Compare counts before and after filters and joins. Explain unexpected row inflation.
- Use distinct IDs when measuring entities, and rows when measuring observations.
- Preserve null as unknown unless the domain defines it as zero.
- If denominators vary across groups, choose and label weighted versus unweighted summaries.
- Check total versus subtotals and rerun one meaningful value from raw rows independently.
- When a result changes after excluding missing rows, show the coverage of the resulting denominator.
- Keep full precision during computation and round at presentation.

## Report and visualize
- Answer the decision question first and show the most relevant values.
- Use a table for exact lookup and a chart for patterns the table makes hard to see.
- Label series, axes, units, and time coverage. Check negative or zero values before taking logs.
- For grouped rates, show denominators where small groups could mislead.
- Provide relative paths to scripts and deliverables written in the workspace.
- State any limitations that could change the interpretation and where they enter the calculation.
- Save explicit steps to reproduce the report if the user requested an artifact.
- Before delivery, verify the artifact opens and visible labels match the calculation.

Load `references/reconciliation.md` for join and denominator checks when combining datasets.
