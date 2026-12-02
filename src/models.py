"""Strict Pydantic v2 schemas for programs, estimates, risks, constraints and results.

Every model forbids unknown fields (a typo in a YAML key is an error, not a silent default),
rejects NaN / infinity, and is immutable. Cross-object checks that need the whole task graph
(missing dependencies, cycles) live in :mod:`src.dag_engine`, so a structurally invalid
program can still be *loaded* and then reported on with a precise error.
"""

from __future__ import annotations

from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

# --------------------------------------------------------------------------- vocab
Region = Literal["US-EAST", "CA-CENTRAL", "MX-CENTRAL"]
REGIONS: tuple[str, ...] = get_args(Region)

ResidencyPolicy = Literal["STRICT_REGIONAL_ISOLATION", "CONTROLLED_TRANSFER", "UNRESTRICTED"]

Severity = Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]

TaskId = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$", min_length=1, max_length=64),
]

Weeks = Annotated[float, Field(ge=0.0, allow_inf_nan=False)]
Usd = Annotated[float, Field(ge=0.0, allow_inf_nan=False)]
Probability = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]

PERT_LAMBDA = 4.0


class _StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        validate_default=True,
    )


# ------------------------------------------------------------------------- estimates
class PertEstimate(_StrictModel):
    """Three-point estimate in weeks with ``optimistic <= most_likely <= pessimistic``."""

    optimistic: Weeks
    most_likely: Weeks
    pessimistic: Weeks

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not (self.optimistic <= self.most_likely <= self.pessimistic):
            raise ValueError(
                "PERT estimate must satisfy optimistic <= most_likely <= pessimistic "
                f"(got optimistic={self.optimistic}, most_likely={self.most_likely}, "
                f"pessimistic={self.pessimistic})"
            )
        return self

    @property
    def expected(self) -> float:
        """Classical PERT mean ``(O + 4M + P) / 6``."""
        return (self.optimistic + PERT_LAMBDA * self.most_likely + self.pessimistic) / (
            PERT_LAMBDA + 2.0
        )

    @property
    def std(self) -> float:
        """Classical PERT standard deviation ``(P - O) / 6``."""
        return (self.pessimistic - self.optimistic) / 6.0

    @property
    def variance(self) -> float:
        return self.std**2


class WbsTask(_StrictModel):
    """A work-breakdown-structure task: a node in the dependency DAG."""

    id: TaskId
    name: str = Field(min_length=1, max_length=200)
    estimate: PertEstimate
    depends_on: list[TaskId] = Field(default_factory=list)
    workstream: str = Field(default="General", min_length=1, max_length=80)
    crew: int | None = Field(default=None, ge=1, le=200)  # engineers assigned (Brooks's Law model)

    @model_validator(mode="after")
    def _unique_dependencies(self) -> Self:
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError(f"task {self.id!r} lists the same dependency more than once")
        return self


# ------------------------------------------------------------------------------ risk
class Mitigation(_StrictModel):
    """An optional response that costs money up front and shrinks a risk when activated."""

    name: str = Field(min_length=1, max_length=200)
    cost_usd: Usd = 0.0
    probability_reduction: Probability = 0.0  # relative: 0.4 -> probability x 0.6
    impact_reduction: Probability = 0.0  # relative: 0.3 -> schedule impact x 0.7


class RiskEvent(_StrictModel):
    """A discrete risk: occurs with ``probability`` and then delays the affected tasks."""

    id: TaskId
    name: str = Field(min_length=1, max_length=200)
    category: str = Field(default="General", min_length=1, max_length=80)
    probability: Probability
    affected_tasks: list[TaskId] = Field(min_length=1)
    schedule_impact_weeks: PertEstimate
    cost_impact_usd: Usd = 0.0
    mitigation: Mitigation | None = None

    @model_validator(mode="after")
    def _unique_targets(self) -> Self:
        if len(set(self.affected_tasks)) != len(self.affected_tasks):
            raise ValueError(f"risk {self.id!r} lists the same affected task more than once")
        return self


# ------------------------------------------------------------------------ architecture
class ArchitectureConstraints(_StrictModel):
    """Where regulated data lives and how it flows. Evaluated by the residency auditor."""

    handles_pii: bool
    residency_policy: ResidencyPolicy = "STRICT_REGIONAL_ISOLATION"
    storage_region: Region
    processing_regions: list[Region] = Field(default_factory=list)
    replication_regions: list[Region] = Field(default_factory=list)
    max_cross_region_latency_ms: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    cross_region_calls_per_request: int = Field(default=2, ge=1, le=50)


# --------------------------------------------------------------------------- program
class ProgramConfig(_StrictModel):
    """A complete program definition, as loaded from ``data/programs/*.yaml``."""

    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    region: Region  # the home / customer-facing region the data must stay in
    target_deadline_weeks: float = Field(gt=0, allow_inf_nan=False)
    approved_budget_usd: float = Field(gt=0, allow_inf_nan=False)
    weekly_burn_rate_usd: Usd
    team_size: int = Field(default=10, ge=1, le=500)
    team_velocity: float = Field(default=1.0, gt=0, le=3.0, allow_inf_nan=False)
    estimated_ksloc: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    cocomo_ratings: dict[str, str] = Field(default_factory=dict)  # e.g. {"CPLX": "H", "PMAT": "L"}
    tasks: list[WbsTask] = Field(min_length=1)
    risk_register: list[RiskEvent] = Field(default_factory=list)
    architecture_constraints: ArchitectureConstraints

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        for label, ids in (
            ("task", [t.id for t in self.tasks]),
            ("risk", [r.id for r in self.risk_register]),
        ):
            dupes = sorted({i for i in ids if ids.count(i) > 1})
            if dupes:
                raise ValueError(f"duplicate {label} id(s): {', '.join(dupes)}")
        return self


# -------------------------------------------------------------------------- results
class PercentileSet(_StrictModel):
    """Distribution summary of one simulated quantity."""

    mean: float
    std: float
    p10: float
    p50: float
    p85: float
    p95: float


class SensitivityDriver(_StrictModel):
    """One bar of the tornado chart."""

    driver_id: str
    name: str
    kind: Literal["task", "risk"]
    spearman_rho: float = Field(ge=-1.0, le=1.0)


class SimulationSummary(_StrictModel):
    """Everything an executive brief or dashboard needs from one simulation run."""

    program: str
    n_simulations: int = Field(gt=0)
    seed: int
    pert_lambda: float
    velocity: float
    weekly_burn_rate_usd: float
    target_deadline_weeks: float
    approved_budget_usd: float
    deterministic_duration_weeks: float
    deterministic_critical_path: list[str]
    completion_weeks: PercentileSet
    total_cost_usd: PercentileSet
    probability_meet_deadline: Probability
    probability_within_budget: Probability
    probability_meet_both: Probability
    criticality_index: dict[str, float]
    tornado: list[SensitivityDriver]
    active_mitigations: list[str] = Field(default_factory=list)
    mitigation_cost_usd: float = 0.0
    compliance_violations: int = 0
    remediation_applied: bool = False
    remediation_expected_weeks: float = 0.0
    remediation_cost_usd: float = 0.0
    latency_overhead_ms: float = 0.0
