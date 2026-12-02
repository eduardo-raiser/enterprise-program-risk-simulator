"""Small builders so each test states only what it cares about."""

from __future__ import annotations

from collections.abc import Sequence

from src.models import (
    ArchitectureConstraints,
    Mitigation,
    PertEstimate,
    ProgramConfig,
    RiskEvent,
    WbsTask,
)


def pert(o: float, m: float | None = None, p: float | None = None) -> PertEstimate:
    """``pert(3)`` is a fixed 3-week estimate; ``pert(1, 2, 9)`` a real three-point one."""
    m = o if m is None else m
    p = m if p is None else p
    return PertEstimate(optimistic=o, most_likely=m, pessimistic=p)


def task(
    task_id: str,
    o: float,
    m: float | None = None,
    p: float | None = None,
    deps: Sequence[str] = (),
    **kw: object,
) -> WbsTask:
    return WbsTask(id=task_id, name=task_id, estimate=pert(o, m, p), depends_on=list(deps), **kw)


def risk(
    risk_id: str,
    probability: float,
    affects: Sequence[str],
    impact: PertEstimate | None = None,
    cost: float = 0.0,
    mitigation: Mitigation | None = None,
) -> RiskEvent:
    return RiskEvent(
        id=risk_id,
        name=risk_id,
        probability=probability,
        affected_tasks=list(affects),
        schedule_impact_weeks=impact or pert(2, 4, 8),
        cost_impact_usd=cost,
        mitigation=mitigation,
    )


def architecture(**kw: object) -> ArchitectureConstraints:
    base: dict[str, object] = {
        "handles_pii": False,
        "residency_policy": "STRICT_REGIONAL_ISOLATION",
        "storage_region": "US-EAST",
    }
    return ArchitectureConstraints(**{**base, **kw})  # type: ignore[arg-type]


def program(
    tasks: Sequence[WbsTask],
    risks: Sequence[RiskEvent] = (),
    *,
    arch: ArchitectureConstraints | None = None,
    **kw: object,
) -> ProgramConfig:
    base: dict[str, object] = {
        "name": "Test program",
        "region": "US-EAST",
        "target_deadline_weeks": 20.0,
        "approved_budget_usd": 5_000_000.0,
        "weekly_burn_rate_usd": 100_000.0,
        "team_size": 10,
        "tasks": list(tasks),
        "risk_register": list(risks),
        "architecture_constraints": arch or architecture(),
    }
    return ProgramConfig(**{**base, **kw})  # type: ignore[arg-type]


def diamond() -> list[WbsTask]:
    """A(3) -> B(4), C(2) -> D(1). Critical path A,B,D = 8 weeks; C has 2 weeks of float."""
    return [
        task("A", 3),
        task("B", 4, deps=["A"]),
        task("C", 2, deps=["A"]),
        task("D", 1, deps=["B", "C"]),
    ]
