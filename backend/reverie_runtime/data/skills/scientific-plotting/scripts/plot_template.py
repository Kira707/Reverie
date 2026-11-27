"""Reusable headless matplotlib bar-chart helper synced into workspace .skills/."""

from __future__ import annotations

from pathlib import Path


def save_metric_bar_chart(
    labels: list[str],
    values: list[float],
    *,
    title: str,
    ylabel: str,
    output_path: str = ".artifacts/metrics_bar.png",
) -> str:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    fig, ax = plt.subplots(figsize=(6.4, 3.8), dpi=160)
    bars = ax.bar(labels, values, color="#3b82f6", width=0.55)
    ax.set_title(title)
    ax.set_ylabel(ylabel)
    ax.grid(axis="y", linestyle="--", alpha=0.25)
    for bar, val in zip(bars, values):
        ax.text(
            bar.get_x() + bar.get_width() / 2.0,
            bar.get_height(),
            f"{val:.1f}",
            ha="center",
            va="bottom",
            fontsize=9,
        )
    fig.tight_layout()
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out.as_posix()
