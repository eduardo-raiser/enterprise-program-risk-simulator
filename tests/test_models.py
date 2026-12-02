from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from src.cocomo import resolve_ratings
from src.loader import load_program, parse_program
from src.models import ArchitectureConstraints, PertEstimate, RiskEvent, WbsTask
from tests.factories import pert, program, task


class TestPertEstimate:
    def test_accepts_ordered_values_and_equal_bounds(self) -> None:
        PertEstimate(optimistic=1, most_likely=2, pessimistic=3)
        PertEstimate(optimistic=2, most_likely=2, pessimistic=2)

    @pytest.mark.parametrize(("o", "m", "p"), [(3, 2, 9), (1, 10, 9), (5, 4, 3), (2, 1, 1)])
    def test_rejects_misordered(self, o: float, m: float, p: float) -> None:
        with pytest.raises(ValidationError, match="optimistic <= most_likely <= pessimistic"):
            PertEstimate(optimistic=o, most_likely=m, pessimistic=p)

    @pytest.mark.parametrize("bad", [math.nan, math.inf, -1.0])
    def test_rejects_nan_inf_negative(self, bad: float) -> None:
        with pytest.raises(ValidationError):
            PertEstimate(optimistic=1, most_likely=2, pessimistic=bad)

    def test_expected_value_and_std(self) -> None:
        e = pert(2, 5, 14)
        assert e.expected == pytest.approx((2 + 4 * 5 + 14) / 6)
        assert e.std == pytest.approx((14 - 2) / 6)
        assert e.variance == pytest.approx(4.0)

    def test_is_immutable(self) -> None:
        with pytest.raises(ValidationError):
            pert(1, 2, 3).optimistic = 9  # type: ignore[misc]


class TestRiskEvent:
    @pytest.mark.parametrize("p", [0.0, 0.25, 1.0])
    def test_probability_inside_unit_interval(self, p: float) -> None:
        RiskEvent(
            id="R", name="r", probability=p, affected_tasks=["A"], schedule_impact_weeks=pert(1)
        )

    @pytest.mark.parametrize("p", [-0.01, 1.0001, 2, math.nan])
    def test_probability_outside_unit_interval(self, p: float) -> None:
        with pytest.raises(ValidationError):
            RiskEvent(
                id="R", name="r", probability=p, affected_tasks=["A"], schedule_impact_weeks=pert(1)
            )

    def test_needs_at_least_one_affected_task(self) -> None:
        with pytest.raises(ValidationError):
            RiskEvent(
                id="R", name="r", probability=0.5, affected_tasks=[], schedule_impact_weeks=pert(1)
            )

    def test_duplicate_targets_rejected(self) -> None:
        with pytest.raises(ValidationError, match="more than once"):
            RiskEvent(
                id="R",
                name="r",
                probability=0.5,
                affected_tasks=["A", "A"],
                schedule_impact_weeks=pert(1),
            )


class TestStrictness:
    def test_unknown_field_is_an_error_not_ignored(self) -> None:
        with pytest.raises(ValidationError, match="Extra inputs"):
            WbsTask(id="A", name="a", estimate=pert(1), duraton=3)  # type: ignore[call-arg]

    def test_duplicate_dependency_rejected(self) -> None:
        with pytest.raises(ValidationError, match="more than once"):
            task("B", 1, deps=["A", "A"])

    def test_bad_task_id_rejected(self) -> None:
        with pytest.raises(ValidationError):
            WbsTask(id="has space", name="a", estimate=pert(1))

    def test_unknown_region_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ArchitectureConstraints(handles_pii=True, storage_region="EU-WEST")  # type: ignore[arg-type]

    def test_unknown_policy_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ArchitectureConstraints(
                handles_pii=True,
                storage_region="US-EAST",
                residency_policy="ANYTHING_GOES",  # type: ignore[arg-type]
            )


class TestProgramConfig:
    def test_duplicate_task_ids_rejected(self) -> None:
        with pytest.raises(ValidationError, match="duplicate task id"):
            program([task("A", 1), task("A", 2)])

    def test_requires_a_task(self) -> None:
        with pytest.raises(ValidationError):
            program([])

    def test_velocity_bounds(self) -> None:
        with pytest.raises(ValidationError):
            program([task("A", 1)], team_velocity=0)


class TestBundledPrograms:
    def test_every_program_file_loads(self, program_paths) -> None:
        assert len(program_paths) >= 3
        for path in program_paths:
            cfg = load_program(path)
            assert cfg.tasks and cfg.risk_register

    def test_cocomo_ratings_resolve(self, program_paths) -> None:
        for path in program_paths:
            resolve_ratings(load_program(path).cocomo_ratings)

    def test_every_risk_target_exists(self, program_paths) -> None:
        for path in program_paths:
            cfg = load_program(path)
            ids = {t.id for t in cfg.tasks}
            for r in cfg.risk_register:
                assert set(r.affected_tasks) <= ids, (path.name, r.id)


class TestLoader:
    def test_rejects_non_mapping_yaml(self) -> None:
        with pytest.raises(ValueError, match="mapping"):
            parse_program("- just\n- a list\n")

    def test_rejects_broken_yaml(self) -> None:
        with pytest.raises(ValueError, match="invalid YAML"):
            parse_program("a: [unclosed")

    def test_missing_file(self, tmp_path) -> None:
        with pytest.raises(FileNotFoundError):
            load_program(tmp_path / "nope.yaml")
