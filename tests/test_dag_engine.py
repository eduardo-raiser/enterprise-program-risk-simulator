from __future__ import annotations

import random

import pytest

from src.dag_engine import (
    CircularDependencyError,
    DuplicateTaskError,
    GraphValidationError,
    MissingTaskError,
    build_graph,
    compile_dag,
    compute_schedule,
    expected_durations,
    topological_order,
    validate_risk_references,
)
from tests.factories import diamond, risk, task


class TestValidation:
    def test_missing_dependency_names_both_ids(self) -> None:
        with pytest.raises(MissingTaskError) as exc:
            build_graph([task("A", 1), task("B", 1, deps=["A", "GHOST"])])
        message = str(exc.value)
        assert "'B'" in message and "'GHOST'" in message
        assert exc.value.problems == {"B": ("GHOST",)}

    def test_circular_dependency_reports_the_cycle(self) -> None:
        tasks = [task("A", 1, deps=["C"]), task("B", 1, deps=["A"]), task("C", 1, deps=["B"])]
        with pytest.raises(CircularDependencyError) as exc:
            build_graph(tasks)
        assert set(exc.value.cycle) == {"A", "B", "C"}
        assert "Circular dependency detected" in str(exc.value)
        assert "->" in str(exc.value)

    def test_self_dependency_is_a_cycle(self) -> None:
        with pytest.raises(CircularDependencyError):
            build_graph([task("A", 1, deps=["A"])])

    def test_cycle_hidden_behind_valid_prefix_is_found(self) -> None:
        tasks = [
            task("ROOT", 1),
            task("X", 1, deps=["ROOT", "Y"]),
            task("Y", 1, deps=["X"]),
        ]
        with pytest.raises(CircularDependencyError):
            build_graph(tasks)

    def test_duplicate_ids(self) -> None:
        with pytest.raises(DuplicateTaskError, match="A"):
            build_graph([task("A", 1), task("A", 2)])

    def test_empty_program(self) -> None:
        with pytest.raises(GraphValidationError):
            build_graph([])

    def test_all_errors_share_a_base_class(self) -> None:
        for exc in (CircularDependencyError, MissingTaskError, DuplicateTaskError):
            assert issubclass(exc, GraphValidationError)

    def test_risk_referencing_unknown_task(self) -> None:
        tasks = [task("A", 1)]
        with pytest.raises(MissingTaskError, match="NOPE"):
            validate_risk_references(tasks, [risk("R1", 0.5, ["A", "NOPE"])])
        validate_risk_references(tasks, [risk("R1", 0.5, ["A"])])


class TestTopologicalOrder:
    def test_respects_dependencies(self) -> None:
        graph = build_graph(diamond())
        order = topological_order(graph)
        pos = {n: i for i, n in enumerate(order)}
        for u, v in graph.edges:
            assert pos[u] < pos[v]

    def test_is_deterministic_with_lexicographic_ties(self) -> None:
        tasks = [task("Z", 1), task("M", 1), task("A", 1), task("END", 1, deps=["Z", "M", "A"])]
        assert topological_order(build_graph(tasks)) == ["A", "M", "Z", "END"]


class TestPertDurations:
    def test_formula(self) -> None:
        tasks = [task("A", 2, 5, 14), task("B", 3, 3, 3)]
        assert expected_durations(tasks) == {"A": pytest.approx(6.0), "B": 3.0}


class TestCriticalPath:
    def test_diamond(self) -> None:
        res = compute_schedule(diamond())
        assert res.project_duration == 8
        assert res.critical_path == ["A", "B", "D"]
        assert res.critical_tasks == {"A", "B", "D"}
        assert res.tasks["C"].total_float == pytest.approx(2.0)
        assert res.tasks["C"].es == 3 and res.tasks["C"].ef == 5
        assert res.tasks["C"].ls == 5 and res.tasks["C"].lf == 7

    def test_critical_tasks_have_zero_float(self) -> None:
        res = compute_schedule(diamond())
        for tid in res.critical_tasks:
            assert res.tasks[tid].total_float == pytest.approx(0.0)

    def test_equal_parallel_paths_are_both_critical(self) -> None:
        tasks = [
            task("A", 2),
            task("B", 3, deps=["A"]),
            task("C", 3, deps=["A"]),
            task("D", 1, deps=["B", "C"]),
        ]
        res = compute_schedule(tasks)
        assert res.critical_tasks == {"A", "B", "C", "D"}
        assert res.critical_path == ["A", "B", "D"]  # lexicographic tie-break, still a real path

    def test_uses_pert_expected_values(self) -> None:
        res = compute_schedule([task("A", 1, 2, 9)])
        assert res.project_duration == pytest.approx((1 + 8 + 9) / 6)

    def test_duration_override(self) -> None:
        res = compute_schedule(diamond(), durations={"C": 10})
        assert res.critical_path == ["A", "C", "D"]
        assert res.project_duration == 14

    def test_override_of_unknown_task_rejected(self) -> None:
        with pytest.raises(MissingTaskError):
            compute_schedule(diamond(), durations={"NOPE": 1})

    def test_multiple_roots_and_sinks(self) -> None:
        tasks = [task("A", 5), task("B", 2), task("C", 1, deps=["B"])]
        res = compute_schedule(tasks)
        assert res.project_duration == 5
        assert res.critical_path == ["A"]
        assert res.tasks["C"].total_float == pytest.approx(2.0)

    def test_frame_shape(self) -> None:
        frame = compute_schedule(diamond()).to_frame()
        assert list(frame["task"]) == ["A", "B", "C", "D"]
        assert {"ES", "EF", "LS", "LF", "total_float_weeks", "critical"} <= set(frame.columns)

    @pytest.mark.parametrize("seed", range(5))
    def test_float_never_negative_and_a_critical_path_always_exists(self, seed: int) -> None:
        rng = random.Random(seed)
        tasks = []
        for i in range(30):
            deps = rng.sample([f"T{j}" for j in range(i)], k=min(i, rng.randint(0, 3)))
            tasks.append(task(f"T{i}", rng.uniform(0.5, 6), deps=deps))
        res = compute_schedule(tasks)
        assert all(s.total_float >= -1e-9 for s in res.tasks.values())
        assert res.critical_path
        chain = sum(res.tasks[t].duration for t in res.critical_path)
        assert chain == pytest.approx(res.project_duration)


class TestCompiledDag:
    def test_indices_match_task_order(self) -> None:
        tasks = diamond()
        dag = compile_dag(tasks)
        assert dag.ids == ("A", "B", "C", "D")
        assert list(dag.sinks) == [3]
        assert list(dag.preds[3]) == [1, 2]
        assert list(dag.succs[0]) == [1, 2]

    def test_validates_like_build_graph(self) -> None:
        with pytest.raises(CircularDependencyError):
            compile_dag([task("A", 1, deps=["B"]), task("B", 1, deps=["A"])])
