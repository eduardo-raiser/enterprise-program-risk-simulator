"""Smoke tests for the Streamlit dashboard (skipped when Streamlit is not installed)."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parent.parent / "src" / "app.py")
TIMEOUT = 120


@pytest.fixture
def app() -> AppTest:
    return AppTest.from_file(APP, default_timeout=TIMEOUT).run()


def test_app_starts_without_errors(app: AppTest) -> None:
    assert not app.exception
        # Six headline KPIs sit above the tabs; the Staffing tab adds COCOMO metrics after them.
    headline = [m.label for m in app.metric[:6]]
    assert headline[:2] == ["P50 completion", "P85 completion"]
    assert headline[5] == "Residency violations"
    assert len(app.metric) >= 6
    assert len(app.tabs) == 4


def test_program_can_be_switched(app: AppTest) -> None:
    app.sidebar.selectbox(key="program").select("cross_border_payments_platform.yaml").run()
    assert not app.exception
    assert "Cross-Border Payments Platform" in app.title[0].value


def test_toggling_a_mitigation_changes_the_probability(app: AppTest) -> None:
    app.sidebar.selectbox(key="program").select("cross_border_payments_platform.yaml").run()
    before = app.metric[2].value
    key = "mit-Cross-Border Payments Platform-RSK-03"
    app.sidebar.checkbox(key=key).check().run()
    assert not app.exception
    assert app.metric[2].value != before or app.metric[2].delta is not None


def test_sliders_rerun_the_simulation(app: AppTest) -> None:
    before = app.metric[0].value
    app.sidebar.slider(key="velocity").set_value(1.4).run()
    assert not app.exception
    assert app.metric[0].value != before
