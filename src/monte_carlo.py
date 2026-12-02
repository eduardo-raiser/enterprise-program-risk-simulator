"""Vectorized Monte Carlo schedule and cost simulation.

Every simulation matrix is laid out task-major, shape ``(T, n)`` (tasks x iterations), so each
CPM pass is a loop over ``T`` tasks (tens) of vector operations over ``n`` iterations
(10,000), never a Python loop over iterations.

Model, per iteration:

1. **Task durations** ~ modified PERT-Beta: ``X ~ Beta(1 + L(M-O)/(P-O), 1 + L(P-M)/(P-O))``,
   ``duration = O + X (P-O)`` with ``L = 4``. Divided by team velocity.
2. **Risk shocks**: each risk occurs with a Bernoulli(p) draw; if it occurs its delay is a
   PERT-Beta draw, spread over the affected tasks in proportion to their expected duration.
3. **Schedule**: forward pass -> project duration; backward pass -> total float per task, so a
   task is critical in that iteration iff its float is zero.
4. **Cost** = fixed risk costs + mitigation spend + remediation + duration x weekly burn.

Randomness uses three independent child streams of ``SeedSequence(seed)`` (task durations,
risks, injected tasks) so toggling a mitigation or injecting a remediation task never shifts
the draws of anything else: scenarios are compared under common random numbers.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from src.dag_engine import compile_dag, compute_schedule, validate_risk_references
from src.models import (
    PERT_LAMBDA,
    PercentileSet,
    PertEstimate,
    ProgramConfig,
    RiskEvent,
    SensitivityDriver,
    SimulationSummary,
    WbsTask,
)

DEFAULT_N = 10_000
DEFAULT_SEED = 42
PERCENTILES = (10, 50, 85, 95)
CRITICAL_TOL = 1e-9


# ------------------------------------------------------------------------------ sampling
def pert_beta_params(
    optimistic: np.ndarray, most_likely: np.ndarray, pessimistic: np.ndarray, lam: float
) -> tuple[np.ndarray, np.ndarray]:
    """Beta ``(alpha, beta)`` for the modified PERT distribution; degenerate ranges -> (1, 1)."""
    span = pessimistic - optimistic
    safe = np.where(span > 0, span, 1.0)
    alpha = 1.0 + lam * np.where(span > 0, (most_likely - optimistic) / safe, 0.5)
    beta = 1.0 + lam * np.where(span > 0, (pessimistic - most_likely) / safe, 0.5)
    return alpha, beta


def sample_pert(
    rng: np.random.Generator,
    estimates: Sequence[PertEstimate],
    n: int,
    lam: float = PERT_LAMBDA,
) -> np.ndarray:
    """Draw ``(len(estimates), n)`` modified-PERT samples in weeks."""
    if not estimates:
        return np.empty((0, n))
    o = np.array([e.optimistic for e in estimates])
    m = np.array([e.most_likely for e in estimates])
    p = np.array([e.pessimistic for e in estimates])
    alpha, beta = pert_beta_params(o, m, p, lam)
    x = rng.beta(alpha[:, None], beta[:, None], size=(len(estimates), n))
    return o[:, None] + x * (p - o)[:, None]


def effective_risk(risk: RiskEvent, mitigated: bool) -> tuple[float, float]:
    """``(probability, impact_scale)`` after an (optional) mitigation."""
    if mitigated and risk.mitigation is not None:
        return (
            risk.probability * (1.0 - risk.mitigation.probability_reduction),
            1.0 - risk.mitigation.impact_reduction,
        )
    return risk.probability, 1.0


# ------------------------------------------------------------------------------- results
@dataclass(frozen=True)
class SimulationRun:
    """Raw simulation output. Arrays are task-major ``(T, n)`` / risk-major ``(R, n)``."""

    task_ids: tuple[str, ...]
    risk_ids: tuple[str, ...]
    project_weeks: np.ndarray  # (n,)
    total_cost_usd: np.ndarray  # (n,)
    base_durations: np.ndarray  # (T, n) sampled task durations, before risk shocks
    risk_delay_weeks: np.ndarray  # (R, n) realised delay (0 where the risk did not occur)
    criticality_index: np.ndarray  # (T,) share of iterations with zero total float
    n: int
    seed: int
    velocity: float
    burn_rate_usd: float
    pert_lambda: float
    mitigation_cost_usd: float
    active_mitigations: tuple[str, ...] = field(default_factory=tuple)


def run_monte_carlo(
    config: ProgramConfig,
    *,
    n: int = DEFAULT_N,
    seed: int = DEFAULT_SEED,
    velocity: float | None = None,
    burn_rate_usd: float | None = None,
    active_mitigations: Collection[str] = (),
    extra_tasks: Sequence[WbsTask] = (),
    extra_fixed_cost_usd: float = 0.0,
    pert_lambda: float = PERT_LAMBDA,
) -> SimulationRun:
    """Run ``n`` vectorized iterations. Deterministic for a given ``seed``.

    ``extra_tasks`` are appended to the WBS (used to inject compliance remediation) and draw
    from their own random stream. ``velocity`` divides task durations (risk delays are calendar
    events and are not scaled).
    """
    if n < 1:
        raise ValueError("n must be >= 1")
    velocity = config.team_velocity if velocity is None else velocity
    burn = config.weekly_burn_rate_usd if burn_rate_usd is None else burn_rate_usd
    if velocity <= 0:
        raise ValueError("velocity must be > 0")
    if burn < 0:
        raise ValueError("burn rate must be >= 0")

    base_tasks = list(config.tasks)
    tasks = [*base_tasks, *extra_tasks]
    risks = list(config.risk_register)
    validate_risk_references(tasks, risks)
    dag = compile_dag(tasks)  # raises on duplicate / missing / circular
    n_tasks, n_risks = len(tasks), len(risks)

    unknown = set(active_mitigations) - {r.id for r in risks}
    if unknown:
        raise ValueError(f"unknown risk id(s) in active_mitigations: {sorted(unknown)}")
    active = {r.id for r in risks if r.id in set(active_mitigations) and r.mitigation is not None}

    task_ss, risk_ss, extra_ss = np.random.SeedSequence(seed).spawn(3)
    task_rng, risk_rng, extra_rng = (np.random.default_rng(s) for s in (task_ss, risk_ss, extra_ss))

    # 1. task durations ---------------------------------------------------------------
    base = np.vstack(
        [
            sample_pert(task_rng, [t.estimate for t in base_tasks], n, pert_lambda),
            sample_pert(extra_rng, [t.estimate for t in extra_tasks], n, pert_lambda),
        ]
    )
    base = base / velocity

    # 2. risk shocks ------------------------------------------------------------------
    occurred = np.zeros((n_risks, n), dtype=bool)
    delay = np.zeros((n_risks, n))
    cost_each = np.array([r.cost_impact_usd for r in risks])
    if n_risks:
        uniform = risk_rng.random((n_risks, n))
        raw_delay = sample_pert(risk_rng, [r.schedule_impact_weeks for r in risks], n, pert_lambda)
        prob = np.empty(n_risks)
        scale = np.empty(n_risks)
        for k, risk in enumerate(risks):
            prob[k], scale[k] = effective_risk(risk, risk.id in active)
        occurred = uniform < prob[:, None]
        delay = np.where(occurred, raw_delay * scale[:, None], 0.0)

    index = dag.index
    expected = np.array([t.estimate.expected for t in tasks]) / velocity
    weights = np.zeros((n_risks, n_tasks))
    for k, risk in enumerate(risks):
        cols = [index[t] for t in risk.affected_tasks]
        w = expected[cols]
        weights[k, cols] = w / w.sum() if w.sum() > 0 else 1.0 / len(cols)
    durations = base + weights.T @ delay  # (T, n)

    # 3. forward / backward pass ------------------------------------------------------
    es = np.zeros((n_tasks, n))
    ef = np.zeros((n_tasks, n))
    for i in dag.order:
        preds = dag.preds[i]
        es[i] = ef[preds].max(axis=0) if preds.size else 0.0
        ef[i] = es[i] + durations[i]
    project = ef[dag.sinks].max(axis=0)

    ls = np.zeros((n_tasks, n))
    for i in reversed(dag.order):
        succs = dag.succs[i]
        lf_i = ls[succs].min(axis=0) if succs.size else project
        ls[i] = lf_i - durations[i]
    critical = (ls - es) <= (CRITICAL_TOL * np.maximum(project, 1.0))[None, :]

    # 4. cost -------------------------------------------------------------------------
    mitigation_cost = float(
        sum(r.mitigation.cost_usd for r in risks if r.id in active and r.mitigation is not None)
    )
    fixed = (cost_each[:, None] * occurred).sum(axis=0) + mitigation_cost + extra_fixed_cost_usd
    total_cost = fixed + project * burn

    return SimulationRun(
        task_ids=dag.ids,
        risk_ids=tuple(r.id for r in risks),
        project_weeks=project,
        total_cost_usd=total_cost,
        base_durations=base,
        risk_delay_weeks=delay,
        criticality_index=critical.mean(axis=1),
        n=n,
        seed=seed,
        velocity=velocity,
        burn_rate_usd=burn,
        pert_lambda=pert_lambda,
        mitigation_cost_usd=mitigation_cost,
        active_mitigations=tuple(sorted(active)),
    )


# ----------------------------------------------------------------------------- statistics
def describe(values: np.ndarray) -> PercentileSet:
    p10, p50, p85, p95 = np.percentile(values, PERCENTILES)
    return PercentileSet(
        mean=float(values.mean()),
        std=float(values.std(ddof=1)) if values.size > 1 else 0.0,
        p10=float(p10),
        p50=float(p50),
        p85=float(p85),
        p95=float(p95),
    )


def spearman_to_target(matrix: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Spearman rank correlation of each row of ``matrix`` (K, n) with ``target`` (n,).

    Average ranks handle ties (risk delays are exactly 0 whenever a risk did not occur).
    Rows with no variance get 0.
    """
    frame = pd.DataFrame(np.vstack([matrix, target[None, :]]).T)
    ranks = frame.rank(method="average").to_numpy()
    centred = ranks - ranks.mean(axis=0)
    norm = np.sqrt((centred**2).sum(axis=0))
    with np.errstate(divide="ignore", invalid="ignore"):
        rho = (centred[:, :-1].T @ centred[:, -1]) / (norm[:-1] * norm[-1])
    return np.clip(np.nan_to_num(rho, nan=0.0, posinf=0.0, neginf=0.0), -1.0, 1.0)


def tornado_drivers(
    run: SimulationRun,
    tasks: Sequence[WbsTask],
    risks: Sequence[RiskEvent],
    top_n: int = 15,
) -> list[SensitivityDriver]:
    """Rank schedule drivers by |Spearman rho| against total project duration.

    Task driver = the task's sampled duration (estimate uncertainty); risk driver = the delay
    that risk actually produced in each iteration.
    """
    names = {t.id: t.name for t in tasks} | {r.id: r.name for r in risks}
    kinds = {t.id: "task" for t in tasks} | {r.id: "risk" for r in risks}
    ids = [*run.task_ids, *run.risk_ids]
    matrix = np.vstack([run.base_durations, run.risk_delay_weeks])
    rho = spearman_to_target(matrix, run.project_weeks)
    drivers = [
        SensitivityDriver(
            driver_id=i, name=names[i], kind=kinds[i], spearman_rho=round(float(r), 6)
        )
        for i, r in zip(ids, rho, strict=True)
    ]
    drivers.sort(key=lambda d: (-abs(d.spearman_rho), d.driver_id))
    return drivers[:top_n]


def summarize(
    config: ProgramConfig,
    run: SimulationRun,
    *,
    extra_tasks: Sequence[WbsTask] = (),
    top_n: int = 15,
) -> SimulationSummary:
    """Collapse a run into the percentile / probability / criticality / tornado summary."""
    tasks = [*config.tasks, *extra_tasks]
    det = compute_schedule(
        tasks, durations={t.id: t.estimate.expected / run.velocity for t in tasks}
    )
    return SimulationSummary(
        program=config.name,
        n_simulations=run.n,
        seed=run.seed,
        pert_lambda=run.pert_lambda,
        velocity=run.velocity,
        weekly_burn_rate_usd=run.burn_rate_usd,
        target_deadline_weeks=config.target_deadline_weeks,
        approved_budget_usd=config.approved_budget_usd,
        deterministic_duration_weeks=det.project_duration,
        deterministic_critical_path=det.critical_path,
        completion_weeks=describe(run.project_weeks),
        total_cost_usd=describe(run.total_cost_usd),
        probability_meet_deadline=float((run.project_weeks <= config.target_deadline_weeks).mean()),
        probability_within_budget=float((run.total_cost_usd <= config.approved_budget_usd).mean()),
        probability_meet_both=float(
            (
                (run.project_weeks <= config.target_deadline_weeks)
                & (run.total_cost_usd <= config.approved_budget_usd)
            ).mean()
        ),
        criticality_index={
            tid: round(float(v), 6)
            for tid, v in zip(run.task_ids, run.criticality_index, strict=True)
        },
        tornado=tornado_drivers(run, tasks, config.risk_register, top_n=top_n),
        active_mitigations=list(run.active_mitigations),
        mitigation_cost_usd=run.mitigation_cost_usd,
    )


def simulate(
    config: ProgramConfig,
    *,
    top_n: int = 15,
    **kwargs: object,
) -> tuple[SimulationRun, SimulationSummary]:
    """Convenience: :func:`run_monte_carlo` then :func:`summarize`.

    ``kwargs`` are forwarded to :func:`run_monte_carlo`; ``top_n`` sizes the tornado list.
    """
    extra = tuple(kwargs.get("extra_tasks", ()))  # type: ignore[arg-type]
    run = run_monte_carlo(config, **kwargs)  # type: ignore[arg-type]
    return run, summarize(config, run, extra_tasks=extra, top_n=top_n)
