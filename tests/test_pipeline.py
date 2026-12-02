from __future__ import annotations

import numpy as np
import pytest

from src.loader import load_program
from src.models import Mitigation
from src.pipeline import (
    apply_late_staffing,
    brooks_table,
    mitigation_comparison,
    mitigation_ranking,
    run_scenario,
)
from src.residency_auditor import REMEDIATION_TASK_ID
from tests.factories import architecture, diamond, pert, program, risk, task


@pytest.fixture(scope="module")
def flagship(flagship_path):
    return load_program(flagship_path)


class TestRemediationInjection:
    def test_violations_add_a_serial_task_and_cost(self, flagship) -> None:
        with_rem = run_scenario(flagship, n=2000)
        without = run_scenario(flagship, n=2000, apply_remediation=False)
        assert with_rem.summary.remediation_applied and not without.summary.remediation_applied
        assert with_rem.summary.completion_weeks.p50 > without.summary.completion_weeks.p50 + 5
        assert (
            with_rem.summary.probability_meet_deadline < without.summary.probability_meet_deadline
        )
        assert with_rem.summary.remediation_cost_usd > 0
        assert with_rem.summary.compliance_violations == 3
        assert REMEDIATION_TASK_ID in with_rem.schedule.critical_path
        assert with_rem.summary.criticality_index[REMEDIATION_TASK_ID] == 1.0

    def test_cost_rises_by_at_least_the_fixed_remediation_cost(self, flagship) -> None:
        a = run_scenario(flagship, n=2000)
        b = run_scenario(flagship, n=2000, apply_remediation=False)
        assert (
            a.summary.total_cost_usd.p50 - b.summary.total_cost_usd.p50
            > a.summary.remediation_cost_usd
        )

    def test_compliant_program_gets_no_task(self) -> None:
        res = run_scenario(program(diamond()), n=300)
        assert not res.summary.remediation_applied and res.extra_tasks == ()
        assert np.allclose(res.run.project_weeks, 8.0)

    def test_latency_is_reported(self, flagship) -> None:
        assert run_scenario(flagship, n=200).summary.latency_overhead_ms == 54.0


class TestOverrides:
    def test_velocity_and_burn(self, flagship) -> None:
        base = run_scenario(flagship, n=1500)
        fast = run_scenario(flagship, n=1500, velocity=1.25)
        pricey = run_scenario(flagship, n=1500, burn_rate_usd=flagship.weekly_burn_rate_usd * 2)
        assert fast.summary.completion_weeks.p50 < base.summary.completion_weeks.p50
        assert pricey.summary.total_cost_usd.p50 > base.summary.total_cost_usd.p50
        assert pricey.summary.completion_weeks.p50 == pytest.approx(
            base.summary.completion_weeks.p50
        )

    def test_scenarios_are_deterministic(self, flagship) -> None:
        a = run_scenario(flagship, n=1000, active_mitigations=["RSK-03"])
        b = run_scenario(flagship, n=1000, active_mitigations=["RSK-03"])
        assert a.summary == b.summary


class TestMitigations:
    def test_all_mitigations_improve_the_odds(self, flagship) -> None:
        frame = mitigation_comparison(flagship, n=3000)
        base, full = frame.iloc[0], frame.iloc[1]
        assert full["P(deadline)"] > base["P(deadline)"]
        assert full["P50 weeks"] < base["P50 weeks"]
        assert full["mitigation spend"] > 0 == base["mitigation spend"]

    def test_ranking_is_sorted_and_flags_off_critical_path_waste(self, flagship) -> None:
        rank = mitigation_ranking(flagship, n=3000)
        assert list(rank["weeks_saved_per_100k"]) == sorted(
            rank["weeks_saved_per_100k"], reverse=True
        )
        worst = rank.iloc[-1]
        assert worst["risk"] == "RSK-02" and worst["p50_weeks_saved"] < 0.2

    def test_ranking_empty_without_mitigations(self) -> None:
        cfg = program([task("A", 3)], [risk("R1", 0.5, ["A"])])
        assert mitigation_ranking(cfg, n=100).empty

    def test_ranking_values(self) -> None:
        m = Mitigation(name="fix", cost_usd=100_000, probability_reduction=1.0)
        cfg = program([task("A", 5)], [risk("R1", 1.0, ["A"], impact=pert(4), mitigation=m)])
        row = mitigation_ranking(cfg, n=200).iloc[0]
        assert row["p50_weeks_saved"] == pytest.approx(4.0)
        assert row["weeks_saved_per_100k"] == pytest.approx(4.0)


class TestLateStaffing:
    def test_only_critical_tasks_are_touched(self) -> None:
        cfg = program(
            [task("A", 20, deps=[]), task("B", 4, deps=[]), task("Z", 5, deps=["A", "B"])]
        )
        out = apply_late_staffing(cfg, added=3, progress=0.1, velocity=1.0)
        by_id = {t.id: t for t in out.tasks}
        assert by_id["B"].estimate == cfg.tasks[1].estimate  # off the critical path
        assert by_id["A"].estimate.expected < 20  # early help on a long task shortens it

    def test_late_help_lengthens_the_schedule(self, flagship) -> None:
        base = run_scenario(flagship, n=1500, apply_remediation=False)
        late = run_scenario(
            flagship, n=1500, apply_remediation=False, add_engineers=6, add_progress=0.8
        )
        assert late.summary.completion_weeks.p50 > base.summary.completion_weeks.p50

    def test_zero_added_is_a_no_op(self, flagship) -> None:
        assert apply_late_staffing(flagship, 0, 0.5, 1.0) is flagship


class TestTables:
    def test_brooks_table_columns_and_content(self, flagship) -> None:
        res = run_scenario(flagship, n=200)
        table = brooks_table(flagship, res.schedule)
        assert {
            "task",
            "crew",
            "added",
            "remaining_weeks_naive",
            "remaining_weeks_brooks",
            "net_effect_weeks",
            "early_net_effect_weeks",
            "verdict",
        } <= set(table.columns)
        assert REMEDIATION_TASK_ID not in set(table["task"])
        assert (table["remaining_weeks_brooks"] >= table["remaining_weeks_naive"]).all()
        assert (table["early_net_effect_weeks"] <= table["net_effect_weeks"] + 1e-9).sum() >= len(
            table
        ) // 2


@pytest.mark.parametrize(
    "name",
    [
        "ai_assistant_global_rollout",
        "mexico_core_banking_migration",
        "cross_border_payments_platform",
    ],
)
def test_every_bundled_program_simulates(name: str, program_paths) -> None:
    path = next(p for p in program_paths if p.stem == name)
    res = run_scenario(load_program(path), n=1000)
    s = res.summary
    assert 0 < s.probability_meet_deadline < 1
    assert s.completion_weeks.p10 < s.completion_weeks.p95
    assert res.cocomo is not None and res.cocomo.effort_pm > 0
    assert architecture().storage_region  # factory sanity
