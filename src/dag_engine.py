"""Dependency graph validation, topological order and deterministic critical-path analysis.

Uses ``networkx.DiGraph`` with an edge ``dependency -> dependent``. Everything is deterministic:
ties in the topological sort are broken lexicographically by task id.

Deterministic PERT expected duration per task: ``mu = (O + 4M + P) / 6``. The critical path
method (CPM) then gives, per task, earliest/latest start and finish and *total float*
(``LS - ES``); tasks with zero float form the critical path.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import networkx as nx
import numpy as np
import pandas as pd

from src.models import RiskEvent, WbsTask

FLOAT_TOL = 1e-9


# ----------------------------------------------------------------------------- errors
class GraphValidationError(ValueError):
    """Base class for every structural problem with the task graph."""


class DuplicateTaskError(GraphValidationError):
    def __init__(self, duplicates: Sequence[str]):
        self.duplicates = tuple(duplicates)
        super().__init__(f"Duplicate task id(s): {', '.join(self.duplicates)}")


class MissingTaskError(GraphValidationError):
    """A dependency or risk target refers to a task id that does not exist."""

    def __init__(self, problems: Mapping[str, Sequence[str]], what: str = "depends on"):
        self.problems = {k: tuple(v) for k, v in problems.items()}
        lines = [
            f"'{owner}' {what} unknown task id(s): {', '.join(map(repr, missing))}"
            for owner, missing in self.problems.items()
        ]
        super().__init__("Missing task id(s) in the graph: " + "; ".join(lines))


class CircularDependencyError(GraphValidationError):
    def __init__(self, cycle: Sequence[str]):
        self.cycle = tuple(cycle)
        path = " -> ".join([*self.cycle, self.cycle[0]])
        super().__init__(f"Circular dependency detected: {path}")


# ----------------------------------------------------------------------- construction
def build_graph(tasks: Sequence[WbsTask]) -> nx.DiGraph:
    """Validate ``tasks`` and return the dependency DAG.

    Raises :class:`DuplicateTaskError`, :class:`MissingTaskError` or
    :class:`CircularDependencyError` with a message naming the offending ids.
    """
    if not tasks:
        raise GraphValidationError("A program needs at least one task")

    ids = [t.id for t in tasks]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise DuplicateTaskError(dupes)

    known = set(ids)
    missing = {
        t.id: sorted(d for d in t.depends_on if d not in known)
        for t in tasks
        if any(d not in known for d in t.depends_on)
    }
    if missing:
        raise MissingTaskError(missing)

    graph = nx.DiGraph()
    for task in tasks:
        graph.add_node(
            task.id,
            name=task.name,
            expected=task.estimate.expected,
            variance=task.estimate.variance,
            workstream=task.workstream,
        )
    for task in tasks:
        for dep in task.depends_on:
            graph.add_edge(dep, task.id)

    try:
        cycle_edges = nx.find_cycle(graph)
    except nx.NetworkXNoCycle:
        return graph
    raise CircularDependencyError([edge[0] for edge in cycle_edges])


def validate_risk_references(tasks: Sequence[WbsTask], risks: Sequence[RiskEvent]) -> None:
    """Every ``affected_tasks`` entry of every risk must be a real task id."""
    known = {t.id for t in tasks}
    missing = {
        r.id: sorted(t for t in r.affected_tasks if t not in known)
        for r in risks
        if any(t not in known for t in r.affected_tasks)
    }
    if missing:
        raise MissingTaskError(missing, what="affects")


def topological_order(graph: nx.DiGraph) -> list[str]:
    """Deterministic topological order (lexicographic tie-break)."""
    return list(nx.lexicographical_topological_sort(graph))


def expected_durations(tasks: Sequence[WbsTask]) -> dict[str, float]:
    """Deterministic PERT expected durations ``(O + 4M + P) / 6`` in weeks."""
    return {t.id: t.estimate.expected for t in tasks}


# --------------------------------------------------------------------------------- CPM
@dataclass(frozen=True)
class TaskSchedule:
    id: str
    name: str
    duration: float
    es: float
    ef: float
    ls: float
    lf: float
    total_float: float
    is_critical: bool


@dataclass(frozen=True)
class ScheduleResult:
    tasks: dict[str, TaskSchedule]
    order: list[str]
    project_duration: float
    critical_path: list[str]  # one longest chain, in execution order
    critical_tasks: frozenset[str]  # every task with zero float (>= the path above)

    def to_frame(self) -> pd.DataFrame:
        rows = [
            {
                "task": s.id,
                "name": s.name,
                "duration_weeks": round(s.duration, 3),
                "ES": round(s.es, 3),
                "EF": round(s.ef, 3),
                "LS": round(s.ls, 3),
                "LF": round(s.lf, 3),
                "total_float_weeks": round(max(s.total_float, 0.0), 3),
                "critical": s.is_critical,
            }
            for s in (self.tasks[i] for i in self.order)
        ]
        return pd.DataFrame(rows)


def compute_schedule(
    tasks: Sequence[WbsTask],
    durations: Mapping[str, float] | None = None,
) -> ScheduleResult:
    """Forward/backward pass over the validated DAG.

    ``durations`` overrides the PERT expected duration per task id (used to cross-check the
    vectorized Monte Carlo engine and for what-if analysis).
    """
    graph = build_graph(tasks)
    by_id = {t.id: t for t in tasks}
    dur = dict(expected_durations(tasks))
    if durations is not None:
        unknown = sorted(set(durations) - set(by_id))
        if unknown:
            raise MissingTaskError({"durations": unknown}, what="overrides")
        dur.update({k: float(v) for k, v in durations.items()})

    order = topological_order(graph)
    es: dict[str, float] = {}
    ef: dict[str, float] = {}
    for node in order:
        es[node] = max((ef[p] for p in graph.predecessors(node)), default=0.0)
        ef[node] = es[node] + dur[node]
    project = max(ef.values())

    lf: dict[str, float] = {}
    ls: dict[str, float] = {}
    for node in reversed(order):
        lf[node] = min((ls[s] for s in graph.successors(node)), default=project)
        ls[node] = lf[node] - dur[node]

    tol = FLOAT_TOL * max(1.0, project)
    schedule = {
        n: TaskSchedule(
            id=n,
            name=by_id[n].name,
            duration=dur[n],
            es=es[n],
            ef=ef[n],
            ls=ls[n],
            lf=lf[n],
            total_float=ls[n] - es[n],
            is_critical=abs(ls[n] - es[n]) <= tol,
        )
        for n in order
    }
    critical = frozenset(n for n, s in schedule.items() if s.is_critical)
    return ScheduleResult(
        tasks=schedule,
        order=order,
        project_duration=project,
        critical_path=_trace_critical_path(graph, schedule, critical, tol),
        critical_tasks=critical,
    )


def _trace_critical_path(
    graph: nx.DiGraph,
    schedule: Mapping[str, TaskSchedule],
    critical: frozenset[str],
    tol: float,
) -> list[str]:
    """One start-to-finish chain of zero-float tasks (lexicographically first on ties)."""
    starts = sorted(n for n in critical if schedule[n].es <= tol)
    if not starts:
        return []
    path = [starts[0]]
    while True:
        current = path[-1]
        nxt = sorted(
            s
            for s in graph.successors(current)
            if s in critical and abs(schedule[s].es - schedule[current].ef) <= tol
        )
        if not nxt:
            return path
        path.append(nxt[0])


# ------------------------------------------------------------------ vectorised support
@dataclass(frozen=True)
class CompiledDag:
    """Integer-indexed view of the DAG for the vectorised Monte Carlo passes."""

    ids: tuple[str, ...]  # position i == row i of every simulation matrix
    order: tuple[int, ...]  # topological order as indices into ``ids``
    preds: tuple[np.ndarray, ...]
    succs: tuple[np.ndarray, ...]
    sinks: np.ndarray

    @property
    def index(self) -> dict[str, int]:
        return {task_id: i for i, task_id in enumerate(self.ids)}


def compile_dag(tasks: Sequence[WbsTask]) -> CompiledDag:
    graph = build_graph(tasks)
    ids = tuple(t.id for t in tasks)
    index = {task_id: i for i, task_id in enumerate(ids)}
    preds = tuple(
        np.array(sorted(index[p] for p in graph.predecessors(i)), dtype=np.intp) for i in ids
    )
    succs = tuple(
        np.array(sorted(index[s] for s in graph.successors(i)), dtype=np.intp) for i in ids
    )
    sinks = np.array([index[n] for n in ids if graph.out_degree(n) == 0], dtype=np.intp)
    order = tuple(index[n] for n in topological_order(graph))
    return CompiledDag(ids=ids, order=order, preds=preds, succs=succs, sinks=sinks)
