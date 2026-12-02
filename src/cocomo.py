"""COCOMO II staffing / effort estimator plus a Brooks's Law late-staffing model.

Post-Architecture COCOMO II.2000:

* effort  ``PM = A * Size^E * prod(EM_i)``, with ``E = B + 0.01 * sum(SF_j)``
* schedule ``TDEV = C * PM_ns^F``, with ``F = D + 0.2 * (E - B)``
  (``PM_ns`` is effort without the schedule-compression multiplier)
* average team = ``PM / TDEV``

Constants ``A = 2.94, B = 0.91, C = 3.67, D = 0.28``. ``Size`` is in KSLOC.

Brooks's Law ("adding manpower to a late software project makes it later") is modelled with
the capacity function ``P(n) = n - eps * n (n - 1) / 2`` (``n(n-1)/2`` communication channels
each costing ``eps`` of a person) and a ramp-up period during which new hires contribute
nothing and consume a fraction of an existing engineer's time each.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

A, B, C, D = 2.94, 0.91, 3.67, 0.28
WEEKS_PER_MONTH = 52.0 / 12.0

RATINGS = ("VL", "L", "N", "H", "VH", "XH")

SCALE_FACTORS: dict[str, dict[str, float]] = {
    "PREC": {"VL": 6.20, "L": 4.96, "N": 3.72, "H": 2.48, "VH": 1.24, "XH": 0.0},
    "FLEX": {"VL": 5.07, "L": 4.05, "N": 3.04, "H": 2.03, "VH": 1.01, "XH": 0.0},
    "RESL": {"VL": 7.07, "L": 5.65, "N": 4.24, "H": 2.83, "VH": 1.41, "XH": 0.0},
    "TEAM": {"VL": 5.48, "L": 4.38, "N": 3.29, "H": 2.19, "VH": 1.10, "XH": 0.0},
    "PMAT": {"VL": 7.80, "L": 6.24, "N": 4.68, "H": 3.12, "VH": 1.56, "XH": 0.0},
}

EFFORT_MULTIPLIERS: dict[str, dict[str, float]] = {
    "RELY": {"VL": 0.82, "L": 0.92, "N": 1.00, "H": 1.10, "VH": 1.26},
    "DATA": {"L": 0.90, "N": 1.00, "H": 1.14, "VH": 1.28},
    "CPLX": {"VL": 0.73, "L": 0.87, "N": 1.00, "H": 1.17, "VH": 1.34, "XH": 1.74},
    "RUSE": {"L": 0.95, "N": 1.00, "H": 1.07, "VH": 1.15, "XH": 1.24},
    "DOCU": {"VL": 0.81, "L": 0.91, "N": 1.00, "H": 1.11, "VH": 1.23},
    "TIME": {"N": 1.00, "H": 1.11, "VH": 1.29, "XH": 1.63},
    "STOR": {"N": 1.00, "H": 1.05, "VH": 1.17, "XH": 1.46},
    "PVOL": {"L": 0.87, "N": 1.00, "H": 1.15, "VH": 1.30},
    "ACAP": {"VL": 1.42, "L": 1.19, "N": 1.00, "H": 0.85, "VH": 0.71},
    "PCAP": {"VL": 1.34, "L": 1.15, "N": 1.00, "H": 0.88, "VH": 0.76},
    "PCON": {"VL": 1.29, "L": 1.12, "N": 1.00, "H": 0.90, "VH": 0.81},
    "APEX": {"VL": 1.22, "L": 1.10, "N": 1.00, "H": 0.88, "VH": 0.81},
    "PLEX": {"VL": 1.19, "L": 1.09, "N": 1.00, "H": 0.91, "VH": 0.85},
    "LTEX": {"VL": 1.20, "L": 1.09, "N": 1.00, "H": 0.91, "VH": 0.84},
    "TOOL": {"VL": 1.17, "L": 1.09, "N": 1.00, "H": 0.90, "VH": 0.78},
    "SITE": {"VL": 1.22, "L": 1.09, "N": 1.00, "H": 0.93, "VH": 0.86, "XH": 0.80},
}
# SCED (required schedule) is handled by ``sced_multiplier`` from the compression ratio.

SCED_POINTS = ((0.75, 1.43), (0.85, 1.14), (1.0, 1.00))  # (schedule / nominal, multiplier)


def resolve_ratings(ratings: Mapping[str, str] | None) -> tuple[dict[str, float], dict[str, float]]:
    """Map rating letters to (scale-factor values, effort multipliers); unspecified = Nominal.

    Raises ``ValueError`` for unknown driver names or ratings a driver does not define.
    """
    ratings = dict(ratings or {})
    unknown = sorted(set(ratings) - set(SCALE_FACTORS) - set(EFFORT_MULTIPLIERS))
    if unknown:
        known = sorted({*SCALE_FACTORS, *EFFORT_MULTIPLIERS})
        raise ValueError(f"unknown COCOMO II driver(s) {unknown}; known: {known}")
    sf: dict[str, float] = {}
    em: dict[str, float] = {}
    for table, out in ((SCALE_FACTORS, sf), (EFFORT_MULTIPLIERS, em)):
        for name, levels in table.items():
            rating = ratings.get(name, "N")
            if rating not in levels:
                raise ValueError(
                    f"driver {name} has no rating {rating!r}; "
                    f"valid: {sorted(levels, key=RATINGS.index)}"
                )
            out[name] = levels[rating]
    return sf, em


@dataclass(frozen=True)
class CocomoEstimate:
    ksloc: float
    exponent: float  # E
    effort_pm: float  # person-months, nominal schedule
    schedule_months: float  # TDEV
    average_team: float  # PM / TDEV
    optimal_team_size: int
    effort_multiplier_product: float
    scale_factor_sum: float

    @property
    def schedule_weeks(self) -> float:
        return self.schedule_months * WEEKS_PER_MONTH


def estimate_effort(ksloc: float, ratings: Mapping[str, str] | None = None) -> CocomoEstimate:
    """Nominal-schedule effort (person-months), schedule and optimal team size."""
    if ksloc <= 0 or not math.isfinite(ksloc):
        raise ValueError("ksloc must be a positive finite number")
    sf, em = resolve_ratings(ratings)
    sf_sum = sum(sf.values())
    exponent = B + 0.01 * sf_sum
    em_prod = math.prod(em.values())
    effort = A * ksloc**exponent * em_prod
    f = D + 0.2 * (exponent - B)
    tdev = C * effort**f
    avg = effort / tdev
    return CocomoEstimate(
        ksloc=ksloc,
        exponent=exponent,
        effort_pm=effort,
        schedule_months=tdev,
        average_team=avg,
        optimal_team_size=max(1, round(avg)),
        effort_multiplier_product=em_prod,
        scale_factor_sum=sf_sum,
    )


def sced_multiplier(compression_ratio: float) -> float:
    """COCOMO II SCED effort multiplier for ``required schedule / nominal schedule``.

    1.0 for ratios >= 1; linear between the published points down to 0.75 (x1.43); below 0.75
    COCOMO II considers the schedule infeasible and raises ``ValueError``.
    """
    if compression_ratio < SCED_POINTS[0][0]:
        raise ValueError(
            f"schedule compression below {SCED_POINTS[0][0]:.0%} of nominal is infeasible "
            f"(requested {compression_ratio:.0%})"
        )
    if compression_ratio >= 1.0:
        return 1.0
    for (x0, y0), (x1, y1) in zip(SCED_POINTS, SCED_POINTS[1:], strict=False):
        if x0 <= compression_ratio <= x1:
            return y0 + (y1 - y0) * (compression_ratio - x0) / (x1 - x0)
    return 1.0  # pragma: no cover


def compressed_effort(estimate: CocomoEstimate, target_months: float) -> tuple[float, float]:
    """``(effort_pm, sced_multiplier)`` if the schedule is squeezed to ``target_months``."""
    ratio = target_months / estimate.schedule_months
    mult = sced_multiplier(ratio)
    return estimate.effort_pm * mult, mult


@dataclass(frozen=True)
class CompressionAssessment:
    plan_weeks: float
    nominal_weeks: float
    ratio: float  # plan / nominal
    feasible: bool  # COCOMO II treats < 75% of nominal as infeasible
    sced_multiplier: float | None  # extra effort factor for the squeeze (None if infeasible)
    effort_pm_adjusted: float | None


def assess_compression(estimate: CocomoEstimate, plan_weeks: float) -> CompressionAssessment:
    """Compare a plan's duration with COCOMO II's nominal schedule."""
    ratio = plan_weeks / estimate.schedule_weeks
    if ratio < SCED_POINTS[0][0]:
        return CompressionAssessment(plan_weeks, estimate.schedule_weeks, ratio, False, None, None)
    mult = sced_multiplier(ratio)
    return CompressionAssessment(
        plan_weeks, estimate.schedule_weeks, ratio, True, mult, estimate.effort_pm * mult
    )


# --------------------------------------------------------------------------- Brooks's Law
DEFAULT_COMM_OVERHEAD = 0.02  # eps: fraction of a person lost per communication channel
DEFAULT_RAMP_WEEKS = 4.0  # new-hire time to productivity
DEFAULT_MENTORING = 0.4  # existing-engineer capacity each new hire consumes during ramp-up


def capacity(team: int, eps: float = DEFAULT_COMM_OVERHEAD) -> float:
    """Effective person-capacity ``P(n) = n - eps * n(n-1)/2`` (floored at 0.5)."""
    return max(team - eps * team * (team - 1) / 2.0, 0.5)


@dataclass(frozen=True)
class BrooksResult:
    remaining_weeks_baseline: float
    remaining_weeks_naive: float  # linear speed-up: baseline * P(m) / n_new (what managers hope)
    remaining_weeks_adjusted: float  # with ramp-up, mentoring and communication overhead
    team_before: int
    team_after: int
    ramp_weeks: float

    @property
    def schedule_change_weeks(self) -> float:
        """Adjusted minus baseline: negative = real speed-up, positive = made it later."""
        return self.remaining_weeks_adjusted - self.remaining_weeks_baseline

    @property
    def brooks_penalty_weeks(self) -> float:
        """How much later than the naive linear expectation the project actually finishes."""
        return self.remaining_weeks_adjusted - self.remaining_weeks_naive

    @property
    def makes_it_later(self) -> bool:
        return self.schedule_change_weeks > 1e-9


def brooks_adjustment(
    remaining_weeks: float,
    team_size: int,
    added: int,
    *,
    eps: float = DEFAULT_COMM_OVERHEAD,
    ramp_weeks: float = DEFAULT_RAMP_WEEKS,
    mentoring: float = DEFAULT_MENTORING,
) -> BrooksResult:
    """Remaining duration of a critical-path task after adding ``added`` engineers now."""
    if remaining_weeks < 0 or team_size < 1 or added < 0:
        raise ValueError("remaining_weeks >= 0, team_size >= 1 and added >= 0 are required")
    p_before = capacity(team_size, eps)
    work = remaining_weeks * p_before  # outstanding work in effective person-weeks
    if added == 0 or remaining_weeks == 0:
        return BrooksResult(
            remaining_weeks, remaining_weeks, remaining_weeks, team_size, team_size, 0.0
        )

    n = team_size + added
    p_after = capacity(n, eps)
    naive = remaining_weeks * team_size / n  # linear speed-up: what the plan hopes for
    # During ramp-up the new hires produce nothing and each pulls `mentoring` of an existing
    # engineer away; the larger team's communication overhead already applies.
    ramp_capacity = max(p_after - added * (1.0 + mentoring), 0.1)
    done_in_ramp = ramp_capacity * ramp_weeks
    if done_in_ramp >= work:
        adjusted = work / ramp_capacity
        ramp_used = adjusted
    else:
        adjusted = ramp_weeks + (work - done_in_ramp) / p_after
        ramp_used = ramp_weeks
    return BrooksResult(remaining_weeks, naive, adjusted, team_size, n, ramp_used)


def brooks_duration_factor(
    duration_weeks: float,
    crew: int,
    added: int,
    progress: float,
    **kwargs: float,
) -> float:
    """Multiplier on a task's *total* duration if ``added`` engineers join at ``progress``."""
    if not 0.0 <= progress <= 1.0:
        raise ValueError("progress must be within [0, 1]")
    if duration_weeks <= 0:
        return 1.0
    remaining = duration_weeks * (1.0 - progress)
    result = brooks_adjustment(remaining, crew, added, **kwargs)
    return (duration_weeks * progress + result.remaining_weeks_adjusted) / duration_weeks


def default_crew(team_size: int, tasks_in_flight: int = 4) -> int:
    """Engineers assumed on a task with no explicit ``crew``: team split across 4 parallel tasks."""
    return max(2, round(team_size / tasks_in_flight))
