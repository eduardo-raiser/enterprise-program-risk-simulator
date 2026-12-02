"""Cross-border architecture and data-residency auditor.

Evaluates a program's ``architecture_constraints`` against its home ``region``:

* flags residency violations (e.g. PII stored outside the home region under
  ``STRICT_REGIONAL_ISOLATION``),
* estimates the cross-border latency overhead of the request path, and
* if anything is flagged, builds a *compliance remediation* task and cost that the pipeline
  injects into the schedule as a serial phase after the existing work.

The latency figures are planning-grade round-trip estimates between cloud regions, not
measurements. Replace :data:`RTT_MS` with your own telemetry for a real programme.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from src.dag_engine import build_graph
from src.models import (
    REGIONS,
    ArchitectureConstraints,
    PertEstimate,
    ProgramConfig,
    Severity,
    WbsTask,
)

# Planning-grade round-trip times (ms) between regions. Same region ~ 0 overhead.
RTT_MS: dict[frozenset[str], float] = {
    frozenset({"US-EAST", "CA-CENTRAL"}): 18.0,
    frozenset({"US-EAST", "MX-CENTRAL"}): 62.0,
    frozenset({"CA-CENTRAL", "MX-CENTRAL"}): 78.0,
}

REMEDIATION_TASK_ID = "CMP-REM"
SEVERITY_RANK: dict[str, int] = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1}

# (optimistic, most likely, pessimistic) weeks and cost to fix one finding of this severity.
REMEDIATION_COST: dict[str, tuple[PertEstimate, float]] = {
    "CRITICAL": (PertEstimate(optimistic=4, most_likely=6, pessimistic=11), 450_000.0),
    "HIGH": (PertEstimate(optimistic=2, most_likely=3.5, pessimistic=6), 220_000.0),
    "MEDIUM": (PertEstimate(optimistic=1, most_likely=1.5, pessimistic=3), 90_000.0),
    "LOW": (PertEstimate(optimistic=0.5, most_likely=1, pessimistic=2), 30_000.0),
}
# Findings share re-architecture work: the biggest costs in full, the rest at this fraction.
OVERLAP_FACTOR = 0.35


def rtt_ms(a: str, b: str) -> float:
    """Round-trip time between two regions (0 within a region)."""
    if a not in REGIONS or b not in REGIONS:
        raise ValueError(f"unknown region(s): {a!r}, {b!r}; expected one of {REGIONS}")
    return 0.0 if a == b else RTT_MS[frozenset({a, b})]


# --------------------------------------------------------------------------- findings
@dataclass(frozen=True)
class Violation:
    code: str
    severity: Severity
    message: str
    regions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Remediation:
    estimate: PertEstimate
    cost_usd: float
    task: WbsTask


@dataclass(frozen=True)
class AuditResult:
    program: str
    home_region: str
    policy: str
    violations: tuple[Violation, ...]
    latency_overhead_ms: float
    latency_path: tuple[tuple[str, str, float], ...]  # (from, to, ms) worst-case path legs
    remediation: Remediation | None

    @property
    def compliant(self) -> bool:
        return not self.violations

    @property
    def worst_severity(self) -> str | None:
        if not self.violations:
            return None
        return max((v.severity for v in self.violations), key=lambda s: SEVERITY_RANK[s])

    def to_frame(self) -> pd.DataFrame:
        if not self.violations:
            return pd.DataFrame(columns=["severity", "code", "regions", "finding"])
        return pd.DataFrame(
            [
                {
                    "severity": v.severity,
                    "code": v.code,
                    "regions": ", ".join(v.regions),
                    "finding": v.message,
                }
                for v in sorted(self.violations, key=lambda v: -SEVERITY_RANK[v.severity])
            ]
        )


# ----------------------------------------------------------------------------- latency
def estimate_latency(
    home: str, arch: ArchitectureConstraints
) -> tuple[float, tuple[tuple[str, str, float], ...]]:
    """Worst-case cross-border latency overhead (ms) added to one request.

    For every processing region ``p`` (the home region if none are listed) a request pays one
    user-to-processing hop plus ``cross_region_calls_per_request`` round trips from ``p`` to
    the storage region. The overhead is the worst ``p``; the legs of that path are returned.
    """
    processing = arch.processing_regions or [home]  # type: ignore[list-item]
    best_total, best_legs = 0.0, ((home, home, 0.0),)
    for p in processing:
        hop = rtt_ms(home, p)
        data = rtt_ms(p, arch.storage_region) * arch.cross_region_calls_per_request
        if hop + data >= best_total:
            best_total = hop + data
            best_legs = ((home, p, hop), (p, arch.storage_region, data))
    return round(best_total, 3), best_legs


# ----------------------------------------------------------------------------- policy
def _outside(home: str, regions: list[str] | list) -> list[str]:
    return sorted({r for r in regions if r != home})


def find_violations(home: str, arch: ArchitectureConstraints, latency_ms: float) -> list[Violation]:
    found: list[Violation] = []
    policy = arch.residency_policy

    if arch.handles_pii and policy != "UNRESTRICTED":
        strict = policy == "STRICT_REGIONAL_ISOLATION"
        if arch.storage_region != home:
            found.append(
                Violation(
                    "PII_STORAGE_OUTSIDE_HOME_REGION",
                    "CRITICAL" if strict else "MEDIUM",
                    f"PII is stored in {arch.storage_region} but the program's home region is "
                    f"{home}"
                    + (
                        "; STRICT_REGIONAL_ISOLATION forbids this."
                        if strict
                        else "; CONTROLLED_TRANSFER requires a documented transfer mechanism."
                    ),
                    (arch.storage_region,),
                )
            )
        proc_out = _outside(home, arch.processing_regions)
        if proc_out:
            found.append(
                Violation(
                    "PII_PROCESSING_OUTSIDE_HOME_REGION",
                    "HIGH" if strict else "MEDIUM",
                    f"PII is processed in {', '.join(proc_out)}, outside home region {home}.",
                    tuple(proc_out),
                )
            )
        repl_out = _outside(home, arch.replication_regions)
        if repl_out:
            found.append(
                Violation(
                    "PII_REPLICATION_OUTSIDE_HOME_REGION",
                    "HIGH" if strict else "MEDIUM",
                    f"PII is replicated to {', '.join(repl_out)}, outside home region {home} "
                    "(disaster-recovery copies count as storage).",
                    tuple(repl_out),
                )
            )

    limit = arch.max_cross_region_latency_ms
    if limit is not None and latency_ms > limit:
        found.append(
            Violation(
                "LATENCY_BUDGET_EXCEEDED",
                "MEDIUM",
                f"Estimated cross-border overhead {latency_ms:.0f} ms exceeds the "
                f"{limit:.0f} ms budget.",
                tuple(sorted({arch.storage_region, *arch.processing_regions} - {home})),
            )
        )
    return found


# ------------------------------------------------------------------------- remediation
def build_remediation(program: ProgramConfig, violations: list[Violation]) -> Remediation | None:
    """Serial compliance-remediation task sized from the findings (None if compliant)."""
    if not violations:
        return None
    parts = sorted(
        (REMEDIATION_COST[v.severity] for v in violations),
        key=lambda pc: -pc[0].expected,
    )
    lead, rest = parts[0], parts[1:]

    def combine(attr: str) -> float:
        return getattr(lead[0], attr) + OVERLAP_FACTOR * sum(getattr(p[0], attr) for p in rest)

    estimate = PertEstimate(
        optimistic=combine("optimistic"),
        most_likely=combine("most_likely"),
        pessimistic=combine("pessimistic"),
    )
    cost = lead[1] + OVERLAP_FACTOR * sum(p[1] for p in rest)
    sinks = sorted(n for n, deg in build_graph(program.tasks).out_degree() if deg == 0)
    task = WbsTask(
        id=REMEDIATION_TASK_ID,
        name="Compliance remediation and re-certification (auto-injected by residency audit)",
        estimate=estimate,
        depends_on=sinks,
        workstream="Compliance",
    )
    return Remediation(estimate=estimate, cost_usd=round(cost, 2), task=task)


def audit_program(program: ProgramConfig) -> AuditResult:
    """Run the full residency audit for ``program``."""
    arch = program.architecture_constraints
    latency, legs = estimate_latency(program.region, arch)
    violations = find_violations(program.region, arch, latency)
    return AuditResult(
        program=program.name,
        home_region=program.region,
        policy=arch.residency_policy,
        violations=tuple(violations),
        latency_overhead_ms=latency,
        latency_path=legs,
        remediation=build_remediation(program, violations),
    )
