from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import pytest

from src.models import SensitivityDriver
from src.visualizer import (
    DPI,
    THEMES,
    criticality_figure,
    histogram_figure,
    s_curve_figure,
    save_figure,
    save_s_curve,
    save_tornado,
    tornado_figure,
)

RNG = np.random.default_rng(0)
WEEKS = RNG.normal(60, 5, 3000)


def drivers(n: int = 12) -> list[SensitivityDriver]:
    return [
        SensitivityDriver(
            driver_id=f"T{i}",
            name=f"Driver number {i}",
            kind="task" if i % 2 else "risk",
            spearman_rho=0.9 - 0.04 * i,
        )
        for i in range(n)
    ]


def png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


class TestSCurve:
    def test_saves_a_high_resolution_png(self, tmp_path: Path) -> None:
        out = save_s_curve({"Sim": WEEKS}, tmp_path / "s.png", target_weeks=58, program="X")
        w, h = png_size(out)
        assert w >= 2000 and h >= 1000
        assert DPI >= 150

    def test_contains_percentile_markers_and_deadline(self) -> None:
        fig = s_curve_figure({"Sim": WEEKS}, target_weeks=58)
        ax = fig.axes[0]
        texts = " ".join(t.get_text() for t in ax.texts)
        assert "P50" in texts and "P85" in texts and "Deadline 58" in texts
        assert len(ax.lines) >= 4  # curve, deadline, two markers
        assert ax.get_ylim() == (0, 1.0)

    def test_curve_is_a_valid_cdf(self) -> None:
        fig = s_curve_figure({"Sim": WEEKS}, target_weeks=58)
        x, y = fig.axes[0].lines[0].get_data()
        assert np.all(np.diff(x) >= 0) and np.all(np.diff(y) > 0)
        assert y[-1] == pytest.approx(1.0)

    def test_two_scenarios_get_a_legend_and_one_does_not(self) -> None:
        two = s_curve_figure({"A": WEEKS, "B": WEEKS - 3}, target_weeks=58)
        one = s_curve_figure({"A": WEEKS}, target_weeks=58)
        assert two.axes[0].get_legend() is not None
        assert one.axes[0].get_legend() is None

    def test_rejects_empty_and_too_many_series(self) -> None:
        with pytest.raises(ValueError):
            s_curve_figure({}, target_weeks=10)
        with pytest.raises(ValueError, match="at most two"):
            s_curve_figure({"a": WEEKS, "b": WEEKS, "c": WEEKS}, target_weeks=58)

    def test_deadline_outside_the_data_range_is_still_visible(self) -> None:
        fig = s_curve_figure({"Sim": WEEKS}, target_weeks=120)
        lo, hi = fig.axes[0].get_xlim()
        assert lo < 120 < hi

    @pytest.mark.parametrize("theme", list(THEMES))
    def test_both_themes_render(self, theme: str) -> None:
        fig = s_curve_figure({"Sim": WEEKS}, target_weeks=58, theme=theme)
        assert fig.get_facecolor()[:3] != (0, 0, 0) or theme == "dark"

    def test_unknown_theme(self) -> None:
        with pytest.raises(ValueError, match="theme"):
            s_curve_figure({"Sim": WEEKS}, target_weeks=58, theme="neon")


class TestTornado:
    def test_saves_png(self, tmp_path: Path) -> None:
        out = save_tornado(drivers(), tmp_path / "t.png", program="X")
        assert png_size(out)[0] >= 2000

    def test_shows_top_n_sorted_largest_first_at_top(self) -> None:
        fig = tornado_figure(drivers(20), top_n=8)
        ax = fig.axes[0]
        labels = [t.get_text() for t in ax.get_yticklabels()]
        assert len(labels) == 8
        assert labels[-1].startswith("T0") and labels[0].startswith("T7")

    def test_negative_correlations_extend_left(self) -> None:
        d = [
            SensitivityDriver(driver_id="X", name="neg", kind="task", spearman_rho=-0.4),
            SensitivityDriver(driver_id="Y", name="pos", kind="risk", spearman_rho=0.3),
        ]
        ax = tornado_figure(d).axes[0]
        assert ax.get_xlim()[0] < 0

    def test_empty_is_rejected(self) -> None:
        with pytest.raises(ValueError):
            tornado_figure([])

    def test_long_names_are_shortened(self) -> None:
        d = [SensitivityDriver(driver_id="X", name="n" * 200, kind="task", spearman_rho=0.5)]
        label = tornado_figure(d).axes[0].get_yticklabels()[0].get_text()
        assert len(label) < 60 and label.endswith("…")


class TestOtherFigures:
    def test_histogram_with_threshold(self) -> None:
        fig = histogram_figure(
            WEEKS, title="t", unit=" wks", threshold=58, threshold_label="Deadline"
        )
        assert any("within" in t.get_text() for t in fig.axes[0].texts)

    def test_histogram_money_labels(self) -> None:
        fig = histogram_figure(WEEKS * 1e5, title="cost", unit="$")
        assert any("$" in t.get_text() for t in fig.axes[0].texts)

    def test_criticality_figure(self) -> None:
        fig = criticality_figure({"A": 1.0, "B": 0.4, "C": 0.0}, {"A": "alpha", "B": "beta"})
        assert len(fig.axes[0].get_yticklabels()) == 3

    def test_save_figure_creates_parent_dirs(self, tmp_path: Path) -> None:
        out = save_figure(
            histogram_figure(WEEKS, title="t", unit=" wks"), tmp_path / "x" / "y" / "h.png"
        )
        assert out.is_file()
