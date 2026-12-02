"""Orchestration: audit -> remediation injection -> late-staffing what-if -> Monte Carlo.

One call, :func:`run_scenario`, produces everything the CLI, report and dashboard need, so
all three always agree.
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import dataclass

import pandas as pd

from src import cocomo
from src.dag_engine import ScheduleResult, compute_schedule
from src.models import PertEstimate, ProgramConfig, SimulationSummary, WbsTask
from src.monte_carlo import DEFAULT_N, DEFAULT_SEED, SimulationRun, run_monte_carlo, summarize
from src.residency_auditor import AuditResult, audit_program


@dataclass(frozen=True)
class ScenarioResult:
    config: ProgramConfig  # the config actually simulated (after any Brooks adjustment)
    run: SimulationRun
    summary: SimulationSummary
    audit: AuditResult
    schedule: ScheduleResult  # deterministic CPM incl. remediation task, at this velocity
    cocomo: cocomo.CocomoEstimate | None
    extra_tasks: tuple[WbsTask, ...]
    brooks_added: int = 0
    brooks_progress: float = 0.5

    @property
    def all_tasks(self) -> list[WbsTask]:
        return [*self.config.tasks, *self.extra_tasks]


def _scale(estimate: PertEstimate, factor: float) -> PertEstimate:
    return PertEstimate(
        optimistic=estimate.optimistic * factor,
        most_likely=estimate.most_likely * factor,
        pessimistic=estimate.pessimistic * factor,
    )


def crew_of(task: WbsTask, config: ProgramConfig) -> int:
    return task.crew or cocomo.default_crew(config.team_size)


def apply_late_staffing(
    config: ProgramConfig, added: int, progress: float, velocity: float
) -> ProgramConfig:
    """Add ``added`` engineers at ``progress`` to every deterministic critical-path task.

    Each critical task's three-point estimate is multiplied by its Brooks's Law duration
    factor (<1 when help arrives early enough, >1 when it arrives too late).
    """
    if added <= 0:
        return config
    schedule = compute_schedule(
        config.tasks, durations={t.id: t.estimate.expected / velocity for t in config.tasks}
    )
    tasks = []
    for task in config.tasks:
        if task.id in schedule.critical_tasks:
            factor = cocomo.brooks_duration_factor(
                task.estimate.expected / velocity, crew_of(task, config), added, progress
            )
            task = task.model_copy(update={"estimate": _scale(task.estimate, factor)})
        tasks.append(task)
    return config.model_copy(update={"tasks": tasks})


def run_scenario(
    config: ProgramConfig,
    *,
    n: int = DEFAULT_N,
    seed: int = DEFAULT_SEED,
    velocity: float | None = None,
    burn_rate_usd: float | None = None,
    active_mitigations: Collection[str] = (),
    add_engineers: int = 0,
    add_progress: float = 0.5,
    apply_remediation: bool = True,
) -> ScenarioResult:
    """Run the full analysis for one scenario."""
    velocity = config.team_velocity if velocity is None else velocity
    audit = audit_program(config)
    remediation = audit.remediation if apply_remediation else None
    extra = (remediation.task,) if remediation else ()
    extra_cost = remediation.cost_usd if remediation else 0.0

    effective = apply_late_staffing(config, add_engineers, add_progress, velocity)
    run = run_monte_carlo(
        effective,
        n=n,
        seed=seed,
        velocity=velocity,
        burn_rate_usd=burn_rate_usd,
        active_mitigations=active_mitigations,
        extra_tasks=extra,
        extra_fixed_cost_usd=extra_cost,
    )
    summary = summarize(effective, run, extra_tasks=extra).model_copy(
        update={
            "compliance_violations": len(audit.violations),
            "remediation_applied": remediation is not None,
            "remediation_expected_weeks": remediation.estimate.expected if remediation else 0.0,
            "remediation_cost_usd": extra_cost,
            "latency_overhead_ms": audit.latency_overhead_ms,
        }
    )
    tasks = [*effective.tasks, *extra]
    schedule = compute_schedule(
        tasks, durations={t.id: t.estimate.expected / velocity for t in tasks}
    )
    sizing = (
        cocomo.estimate_effort(config.estimated_ksloc, config.cocomo_ratings)
        if config.estimated_ksloc
        else None
    )
    return ScenarioResult(
        config=effective,
        run=run,
        summary=summary,
        audit=audit,
        schedule=schedule,
        cocomo=sizing,
        extra_tasks=extra,
        brooks_added=add_engineers,
        brooks_progress=add_progress,
    )


def brooks_table(
    config: ProgramConfig,
    schedule: ScheduleResult,
    *,
    progress: float = 0.6,
    early_progress: float = 0.2,
    velocity: float | None = None,
) -> pd.DataFrame:
    """Effect of adding half again as many engineers (min 2) to each critical-path task.

    Main columns use ``progress`` (late); ``early_net_effect_weeks`` shows the same hire at
    ``early_progress``. Negative net effect = finishes sooner, positive = Brooks's Law bites.
    """
    velocity = config.team_velocity if velocity is None else velocity
    by_id = {t.id: t for t in config.tasks}
    rows = []
    for tid in schedule.critical_path:
        task = by_id.get(tid)
        if task is None:  # injected remediation task has no crew
            continue
        crew = crew_of(task, config)
        added = max(2, math.ceil(crew / 2))
        duration = task.estimate.expected / velocity
        late = cocomo.brooks_adjustment(duration * (1.0 - progress), crew, added)
        early = cocomo.brooks_adjustment(duration * (1.0 - early_progress), crew, added)
        rows.append(
            {
                "task": tid,
                "crew": crew,
                "added": added,
                "remaining_weeks_planned": round(late.remaining_weeks_baseline, 2),
                "remaining_weeks_naive": round(late.remaining_weeks_naive, 2),
                "remaining_weeks_brooks": round(late.remaining_weeks_adjusted, 2),
                "brooks_penalty_weeks": round(late.brooks_penalty_weeks, 2),
                "net_effect_weeks": round(late.schedule_change_weeks, 2),
                "early_net_effect_weeks": round(early.schedule_change_weeks, 2),
                "verdict": "later" if late.makes_it_later else "faster",
            }
        )
    return pd.DataFrame(rows)


def mitigation_comparison(config: ProgramConfig, **kwargs: object) -> pd.DataFrame:
    """Baseline vs every available mitigation switched on, under common random numbers."""
    ids = [r.id for r in config.risk_register if r.mitigation is not None]
    base = run_scenario(config, **kwargs)  # type: ignore[arg-type]
    full = run_scenario(config, active_mitigations=ids, **kwargs)  # type: ignore[arg-type]
    rows = []
    for label, res in (("No mitigations", base), ("All mitigations", full)):
        s = res.summary
        rows.append(
            {
                "scenario": label,
                "P50 weeks": s.completion_weeks.p50,
                "P85 weeks": s.completion_weeks.p85,
                "P50 cost": s.total_cost_usd.p50,
                "P85 cost": s.total_cost_usd.p85,
                "P(deadline)": s.probability_meet_deadline,
                "P(budget)": s.probability_within_budget,
                "mitigation spend": s.mitigation_cost_usd,
            }
        )
    return pd.DataFrame(rows)


def mitigation_ranking(config: ProgramConfig, **kwargs: object) -> pd.DataFrame:
    """Each mitigation switched on alone vs the baseline, under common random numbers.

    Ranked by P50 weeks saved per $100k of mitigation spend.
    """
    base = run_scenario(config, **kwargs)  # type: ignore[arg-type]
    rows = []
    for risk in config.risk_register:
        if risk.mitigation is None:
            continue
        alt = run_scenario(config, active_mitigations=[risk.id], **kwargs)  # type: ignore[arg-type]
        b, a = base.summary, alt.summary
        saved = b.completion_weeks.p50 - a.completion_weeks.p50
        spend = risk.mitigation.cost_usd
        rows.append(
            {
                "risk": risk.id,
                "mitigation": risk.mitigation.name,
                "cost_usd": spend,
                "p50_weeks_saved": round(saved, 2),
                "p85_weeks_saved": round(b.completion_weeks.p85 - a.completion_weeks.p85, 2),
                "p_deadline_gain": round(
                    a.probability_meet_deadline - b.probability_meet_deadline, 4
                ),
                "net_p50_cost_change_usd": round(a.total_cost_usd.p50 - b.total_cost_usd.p50, 0),
                "weeks_saved_per_100k": round(saved / spend * 100_000, 2)
                if spend
                else float("inf"),
            }
        )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    return frame.sort_values("weeks_saved_per_100k", ascending=False).reset_index(drop=True)
