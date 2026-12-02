"""Matplotlib charts: schedule S-curve (CDF), tornado, distribution and criticality bars.

Colours follow a validated two-slot categorical palette (blue, orange; both modes pass the
adjacent-pair CVD / normal-vision gates). Orange is below 3:1 on white, so every orange mark
here is also directly labelled. Text always uses text tokens, never the series colour.
Figures use the headless ``Agg`` backend and are saved at 200 dpi.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

from src.models import SensitivityDriver  # noqa: E402

DPI = 200

THEMES: dict[str, dict[str, str]] = {
    "light": {
        "surface": "#ffffff",
        "text": "#191919",
        "text2": "#666666",
        "grid": "#e6e6e6",
        "series1": "#257de0",  # blue
        "series2": "#f47230",  # orange
        "critical": "#dc3c3d",
    },
    "dark": {
        "surface": "#191919",
        "text": "#efefef",
        "text2": "#9c9c9c",
        "grid": "#2e2e2e",
        "series1": "#338ced",
        "series2": "#e76624",
        "critical": "#dc3c3d",
    },
}


def _style(theme: str) -> dict[str, str]:
    try:
        return THEMES[theme]
    except KeyError:
        raise ValueError(f"theme must be one of {sorted(THEMES)}") from None


def _new_figure(
    theme: str, size: tuple[float, float] = (12.0, 6.75)
) -> tuple[Figure, plt.Axes, dict[str, str]]:
    c = _style(theme)
    fig, ax = plt.subplots(figsize=size, dpi=DPI, facecolor=c["surface"])
    ax.set_facecolor(c["surface"])
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(c["grid"])
    ax.spines["bottom"].set_linewidth(1.0)
    ax.tick_params(colors=c["text2"], labelsize=10, length=0, pad=6)
    ax.grid(axis="y", color=c["grid"], linewidth=1.0, linestyle="-")
    ax.set_axisbelow(True)
    return fig, ax, c


def _headline(fig: Figure, c: dict[str, str], title: str, subtitle: str = "") -> None:
    fig.text(0.055, 0.955, title, color=c["text"], fontsize=16, fontweight="bold", va="top")
    if subtitle:
        fig.text(0.055, 0.905, subtitle, color=c["text2"], fontsize=11, va="top")


def _fmt_weeks(v: float) -> str:
    return f"{v:.1f} wks"


# ------------------------------------------------------------------------ S-curve (CDF)
def s_curve_figure(
    series: Mapping[str, np.ndarray],
    *,
    target_weeks: float,
    program: str = "",
    theme: str = "light",
) -> Figure:
    """Cumulative probability of finishing by week ``x`` with P50 / P85 and the deadline.

    ``series`` maps a label to simulated completion weeks. One series: no legend. Two or more
    (e.g. baseline vs mitigated): blue then orange, with a legend and end labels.
    """
    if not series:
        raise ValueError("series must not be empty")
    fig, ax, c = _new_figure(theme)
    colours = [c["series1"], c["series2"]]
    if len(series) > len(colours):
        raise ValueError("the S-curve supports at most two scenarios")

    all_values = np.concatenate([np.asarray(v) for v in series.values()])
    lo, hi = float(np.percentile(all_values, 0.1)), float(np.percentile(all_values, 99.9))
    pad = 0.04 * (hi - lo + 1e-9)
    ax.set_xlim(min(lo, target_weeks) - 3 * pad, max(hi, target_weeks) + 3 * pad)
    ax.set_ylim(0, 1.0)
    ax.set_yticks(np.linspace(0, 1, 6), [f"{int(p * 100)}%" for p in np.linspace(0, 1, 6)])

    names = list(series)
    for i, (name, values) in enumerate(series.items()):
        x = np.sort(np.asarray(values, dtype=float))
        y = np.arange(1, x.size + 1) / x.size
        ax.plot(x, y, color=colours[i], linewidth=2.0, solid_capstyle="round", label=name)

    # Deadline threshold: a thin full-height rule with its own label and probability.
    if len(series) == 1:
        on_time = f"{(np.asarray(next(iter(series.values()))) <= target_weeks).mean():.0%}"
    else:
        on_time = ", ".join(
            f"{n}: {(np.asarray(v) <= target_weeks).mean():.0%}" for n, v in series.items()
        )
    ax.axvline(target_weeks, color=c["critical"], linewidth=1.5)
    ax.text(
        target_weeks,
        1.015,
        f"Deadline {target_weeks:g} wks  ·  P(on time) {on_time}",
        color=c["text"],
        fontsize=10,
        ha="center",
        va="bottom",
    )

    # P50 / P85 markers on the first (primary) series, ringed in the surface colour.
    primary = np.sort(np.asarray(series[names[0]], dtype=float))
    halo = {"boxstyle": "square,pad=0.15", "fc": c["surface"], "ec": "none", "alpha": 0.9}
    for pct in (50, 85):
        xv = float(np.percentile(primary, pct))
        ax.plot(
            [xv],
            [pct / 100],
            marker="o",
            markersize=9,
            color=colours[0],
            markeredgecolor=c["surface"],
            markeredgewidth=2.0,
            zorder=5,
        )
        ax.annotate(
            f"P{pct}  {_fmt_weeks(xv)}",
            (xv, pct / 100),
            xytext=(12, -18),
            textcoords="offset points",
            color=c["text"],
            fontsize=10,
            ha="left",
            bbox=halo,
        )
    if len(series) > 1:
        second = np.sort(np.asarray(series[names[1]], dtype=float))
        xv = float(np.percentile(second, 50))
        ax.plot(
            [xv],
            [0.5],
            marker="o",
            markersize=9,
            color=colours[1],
            markeredgecolor=c["surface"],
            markeredgewidth=2.0,
            zorder=5,
        )
        ax.annotate(
            f"{names[1]} P50  {_fmt_weeks(xv)}",
            (xv, 0.5),
            xytext=(-12, 10),
            textcoords="offset points",
            color=c["text"],
            fontsize=10,
            ha="right",
            bbox=halo,
        )
        leg = ax.legend(loc="lower right", frameon=False, fontsize=10, labelcolor=c["text"])
        leg.set_title("")

    ax.set_xlabel(
        "Program completion (weeks from start)", color=c["text2"], fontsize=10, labelpad=8
    )
    _headline(
        fig,
        c,
        "Schedule S-curve: chance of finishing by each week",
        f"{program}  ·  {all_values.size // len(series):,} Monte Carlo iterations per scenario",
    )
    fig.subplots_adjust(left=0.07, right=0.97, top=0.80, bottom=0.12)
    return fig


# ----------------------------------------------------------------------------- tornado
def tornado_figure(
    drivers: Sequence[SensitivityDriver],
    *,
    top_n: int = 10,
    program: str = "",
    theme: str = "light",
) -> Figure:
    """Top schedule-risk drivers by Spearman rank correlation with total duration."""
    if not drivers:
        raise ValueError("no drivers to plot")
    top = sorted(drivers, key=lambda d: -abs(d.spearman_rho))[:top_n]
    top = top[::-1]  # largest at the top of a horizontal bar chart
    fig, ax, c = _new_figure(theme, size=(12.0, 0.62 * len(top) + 2.6))
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", color=c["grid"], linewidth=1.0)
    kind_colour = {"task": c["series1"], "risk": c["series2"]}

    ypos = np.arange(len(top))
    for y, d in zip(ypos, top, strict=True):
        ax.barh(
            y,
            d.spearman_rho,
            height=0.46,
            color=kind_colour[d.kind],
            edgecolor=c["surface"],
            linewidth=2.0,
        )
        ha, off = ("left", 6) if d.spearman_rho >= 0 else ("right", -6)
        ax.annotate(
            f"{d.spearman_rho:+.2f}",
            (d.spearman_rho, y),
            xytext=(off, 0),
            textcoords="offset points",
            ha=ha,
            va="center",
            color=c["text"],
            fontsize=10,
        )
    ax.set_yticks(ypos, [f"{d.driver_id}  {_shorten(d.name, 44)}" for d in top])
    for tick in ax.get_yticklabels():
        tick.set_color(c["text"])
    ax.axvline(0, color=c["text2"], linewidth=1.0)
    limit = max(0.1, max(abs(d.spearman_rho) for d in top)) * 1.18
    ax.set_xlim(-limit if any(d.spearman_rho < 0 for d in top) else -0.02, limit)
    ax.set_xlabel(
        "Spearman rank correlation with total program duration",
        color=c["text2"],
        fontsize=10,
        labelpad=8,
    )
    handles = [
        plt.Rectangle((0, 0), 1, 1, color=kind_colour["task"], label="Task duration uncertainty"),
        plt.Rectangle((0, 0), 1, 1, color=kind_colour["risk"], label="Risk event delay"),
    ]
    ax.legend(
        handles=handles,
        loc="lower right",
        frameon=False,
        fontsize=10,
        labelcolor=c["text"],
    )
    _headline(fig, c, "Tornado: what drives schedule risk", program)
    fig.subplots_adjust(left=0.36, right=0.96, top=1 - 1.05 / fig.get_figheight(), bottom=0.13)
    return fig


def _shorten(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


# --------------------------------------------------------------------- dashboard extras
def histogram_figure(
    values: np.ndarray,
    *,
    title: str,
    unit: str,
    threshold: float | None = None,
    threshold_label: str = "",
    theme: str = "light",
    bins: int = 50,
    size: tuple[float, float] = (8.0, 4.2),
) -> Figure:
    """Distribution of a simulated quantity with P50 / P85 rules and an optional threshold."""
    fig, ax, c = _new_figure(theme, size=size)
    counts, edges = np.histogram(values, bins=bins)
    widths = np.diff(edges)
    ax.bar(
        edges[:-1],
        counts / values.size,
        width=widths,
        align="edge",
        color=c["series1"],
        edgecolor=c["surface"],
        linewidth=1.0,
    )
    ymax = float((counts / values.size).max())
    ax.set_ylim(0, ymax * 1.28)
    ax.set_yticks([])
    ax.grid(visible=False)
    for pct, ha in ((50, "right"), (85, "left")):
        xv = float(np.percentile(values, pct))
        ax.axvline(xv, color=c["text2"], linewidth=1.0)
        ax.annotate(
            f"P{pct} {xv:,.1f}{unit}" if unit.strip() == "wks" else f"P{pct} {_money(xv)}",
            (xv, ymax * 1.2),
            xytext=(-5 if ha == "right" else 5, 0),
            textcoords="offset points",
            ha=ha,
            color=c["text"],
            fontsize=9,
        )
    if threshold is not None:
        ax.axvline(threshold, color=c["critical"], linewidth=1.5)
        share = float((values <= threshold).mean())
        ax.annotate(
            f"{threshold_label}  ·  {share:.0%} within",
            (threshold, ymax * 1.02),
            xytext=(5, 0),
            textcoords="offset points",
            color=c["text"],
            fontsize=9,
        )
    ax.set_title(title, color=c["text"], fontsize=12, fontweight="bold", loc="left", pad=10)
    fig.tight_layout()
    return fig


def criticality_figure(
    criticality: Mapping[str, float],
    names: Mapping[str, str],
    *,
    top_n: int = 10,
    theme: str = "light",
    size: tuple[float, float] = (8.0, 4.2),
) -> Figure:
    """Schedule Criticality Index: share of simulations in which each task is critical."""
    items = sorted(criticality.items(), key=lambda kv: -kv[1])[:top_n][::-1]
    fig, ax, c = _new_figure(theme, size=size)
    ax.grid(axis="y", visible=False)
    ypos = np.arange(len(items))
    ax.barh(ypos, [v for _, v in items], height=0.46, color=c["series1"], edgecolor=c["surface"])
    for y, (_, v) in zip(ypos, items, strict=True):
        ax.annotate(
            f"{v:.0%}",
            (v, y),
            xytext=(6, 0),
            textcoords="offset points",
            va="center",
            color=c["text"],
            fontsize=9,
        )
    ax.set_yticks(ypos, [f"{k}  {_shorten(names.get(k, ''), 28)}" for k, _ in items])
    for tick in ax.get_yticklabels():
        tick.set_color(c["text"])
    ax.set_xlim(0, 1.12)
    ax.set_xticks([0, 0.25, 0.5, 0.75, 1.0], ["0%", "25%", "50%", "75%", "100%"])
    ax.set_title(
        "Schedule criticality index",
        color=c["text"],
        fontsize=12,
        fontweight="bold",
        loc="left",
        pad=10,
    )
    fig.tight_layout()
    return fig


def _money(v: float) -> str:
    return f"${v / 1e6:,.2f}M"


# --------------------------------------------------------------------------- file output
def save_figure(fig: Figure, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    return path


def save_s_curve(
    series: Mapping[str, np.ndarray], path: str | Path, *, target_weeks: float, program: str = ""
) -> Path:
    return save_figure(s_curve_figure(series, target_weeks=target_weeks, program=program), path)


def save_tornado(
    drivers: Sequence[SensitivityDriver], path: str | Path, *, program: str = "", top_n: int = 10
) -> Path:
    return save_figure(tornado_figure(drivers, top_n=top_n, program=program), path)
