---
name: scientific-plotting
description: Publication-grade offline Python plotting guidelines (Agg backend, colorblind-safe palette, and .artifacts/ export).
mode: auto
triggers:
  - plot
  - chart
  - figure
  - matplotlib
  - 画图
  - 制图
  - 柱状图
  - 折线图
---

# Scientific Plotting Guidelines

When generating charts via `run_python` inside Reverie's network-isolated sandbox:

1. **Headless backend**: Always rely on `MPLBACKEND=Agg` (never call `plt.show()`).
2. **Artifact destination**: Save all figures into `.artifacts/` (e.g., `.artifacts/ablation_chart.png` at `dpi=180` and/or `.artifacts/ablation_chart.svg`) so Reverie automatically attaches them as previewable UI artifacts.
3. **Typography & legibility**: Include clear axis labels with units, concise title, gridlines (`alpha=0.25`), and `bbox_inches="tight"`.
4. **Reusable template**: If needed, call `load_skill("scientific-plotting")` to sync `scripts/plot_template.py` into `.skills/scientific-plotting/scripts/`.
