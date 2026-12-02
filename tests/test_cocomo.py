from __future__ import annotations

import math

import pytest

from src import cocomo
from src.cocomo import (
    EFFORT_MULTIPLIERS,
    SCALE_FACTORS,
    A,
    B,
    C,
    D,
    assess_compression,
    brooks_adjustment,
    brooks_duration_factor,
    capacity,
    estimate_effort,
    resolve_ratings,
    sced_multiplier,
)


class TestEffort:
    def test_nominal_matches_the_published_equations(self) -> None:
        sf = sum(levels["N"] for levels in SCALE_FACTORS.values())
        e = B + 0.01 * sf
        pm = A * 10**e
        est = estimate_effort(10)
        assert est.exponent == pytest.approx(e)
        assert est.effort_pm == pytest.approx(pm)
        f = D + 0.2 * (e - B)
        assert est.schedule_months == pytest.approx(C * pm**f)
        assert est.average_team == pytest.approx(pm / est.schedule_months)
        assert est.effort_multiplier_product == pytest.approx(1.0)

    def test_effort_grows_superlinearly_with_size(self) -> None:
        assert estimate_effort(100).effort_pm > 10 * estimate_effort(10).effort_pm

    def test_complexity_and_reliability_raise_effort(self) -> None:
        base = estimate_effort(50).effort_pm
        harder = estimate_effort(50, {"CPLX": "VH", "RELY": "VH"}).effort_pm
        assert harder == pytest.approx(base * 1.34 * 1.26)

    def test_better_process_maturity_lowers_the_exponent(self) -> None:
        assert estimate_effort(50, {"PMAT": "VH"}).exponent < estimate_effort(50).exponent

    def test_optimal_team_is_at_least_one_and_a_whole_number(self) -> None:
        est = estimate_effort(1)
        assert est.optimal_team_size >= 1 and isinstance(est.optimal_team_size, int)

    @pytest.mark.parametrize("bad", [0, -5, math.nan, math.inf])
    def test_size_must_be_positive_and_finite(self, bad: float) -> None:
        with pytest.raises(ValueError):
            estimate_effort(bad)

    def test_unknown_driver(self) -> None:
        with pytest.raises(ValueError, match="unknown COCOMO II driver"):
            resolve_ratings({"NOPE": "H"})

    def test_rating_a_driver_does_not_define(self) -> None:
        with pytest.raises(ValueError, match="no rating"):
            resolve_ratings({"RELY": "XH"})

    def test_all_tables_have_a_nominal_level(self) -> None:
        for table in (SCALE_FACTORS, EFFORT_MULTIPLIERS):
            for name, levels in table.items():
                assert "N" in levels, name

    def test_schedule_weeks_conversion(self) -> None:
        est = estimate_effort(20)
        assert est.schedule_weeks == pytest.approx(est.schedule_months * 52 / 12)


class TestSchedulePressure:
    def test_no_penalty_at_or_above_nominal(self) -> None:
        assert sced_multiplier(1.0) == 1.0 and sced_multiplier(1.4) == 1.0

    def test_published_points(self) -> None:
        assert sced_multiplier(0.75) == pytest.approx(1.43)
        assert sced_multiplier(0.85) == pytest.approx(1.14)

    def test_monotone_between_points(self) -> None:
        values = [sced_multiplier(r) for r in (0.75, 0.8, 0.85, 0.9, 0.95, 1.0)]
        assert values == sorted(values, reverse=True)

    def test_below_75_percent_is_infeasible(self) -> None:
        with pytest.raises(ValueError, match="infeasible"):
            sced_multiplier(0.7)

    def test_assessment(self) -> None:
        est = estimate_effort(30)
        feasible = assess_compression(est, est.schedule_weeks * 0.8)
        assert feasible.feasible and feasible.effort_pm_adjusted > est.effort_pm
        infeasible = assess_compression(est, est.schedule_weeks * 0.6)
        assert not infeasible.feasible and infeasible.sced_multiplier is None

    def test_compressed_effort(self) -> None:
        est = estimate_effort(30)
        effort, mult = cocomo.compressed_effort(est, est.schedule_months * 0.85)
        assert mult == pytest.approx(1.14) and effort == pytest.approx(est.effort_pm * 1.14)


class TestBrooksLaw:
    def test_capacity_formula(self) -> None:
        assert capacity(1) == 1
        assert capacity(10, eps=0.02) == pytest.approx(10 - 0.02 * 45)

    def test_capacity_eventually_shrinks_as_people_are_added(self) -> None:
        assert capacity(80, eps=0.02) < capacity(50, eps=0.02)

    def test_adding_nobody_changes_nothing(self) -> None:
        r = brooks_adjustment(10, 5, 0)
        assert r.remaining_weeks_adjusted == 10 and r.schedule_change_weeks == 0

    def test_help_that_arrives_early_on_a_long_task_pays_off(self) -> None:
        r = brooks_adjustment(20, 6, 3)
        assert r.remaining_weeks_adjusted < r.remaining_weeks_baseline
        assert not r.makes_it_later

    def test_help_that_arrives_late_makes_it_later(self) -> None:
        r = brooks_adjustment(2, 6, 4)
        assert r.remaining_weeks_adjusted > r.remaining_weeks_baseline
        assert r.makes_it_later

    def test_reality_is_never_better_than_the_naive_linear_hope(self) -> None:
        for remaining in (1, 3, 8, 20, 40):
            for added in (1, 3, 6):
                r = brooks_adjustment(remaining, 5, added)
                assert r.remaining_weeks_adjusted >= r.remaining_weeks_naive - 1e-9
                assert r.brooks_penalty_weeks >= -1e-9

    def test_more_late_hires_are_worse_than_few(self) -> None:
        few = brooks_adjustment(3, 5, 1).remaining_weeks_adjusted
        many = brooks_adjustment(3, 5, 8).remaining_weeks_adjusted
        assert many > few

    def test_larger_ramp_up_hurts(self) -> None:
        fast = brooks_adjustment(6, 5, 3, ramp_weeks=1).remaining_weeks_adjusted
        slow = brooks_adjustment(6, 5, 3, ramp_weeks=8).remaining_weeks_adjusted
        assert slow > fast

    def test_input_validation(self) -> None:
        with pytest.raises(ValueError):
            brooks_adjustment(-1, 5, 1)
        with pytest.raises(ValueError):
            brooks_adjustment(5, 0, 1)
        with pytest.raises(ValueError):
            brooks_adjustment(5, 5, -1)

    def test_duration_factor(self) -> None:
        early = brooks_duration_factor(20, 6, 3, progress=0.1)
        late = brooks_duration_factor(20, 6, 3, progress=0.9)
        assert early < 1.0 < late
        assert brooks_duration_factor(20, 6, 0, progress=0.5) == pytest.approx(1.0)
        assert brooks_duration_factor(0, 6, 3, progress=0.5) == 1.0

    def test_progress_must_be_a_fraction(self) -> None:
        with pytest.raises(ValueError):
            brooks_duration_factor(10, 5, 2, progress=1.5)

    def test_default_crew(self) -> None:
        assert cocomo.default_crew(2) == 2 and cocomo.default_crew(20) == 5
