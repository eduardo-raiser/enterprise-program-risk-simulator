"""Executive Markdown briefing and output-bundle writer."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from src import cocomo
from src.models import ProgramConfig
from src.pipeline import (
    ScenarioResult,
    brooks_table,
    mitigation_ranking,
    run_scenario,
)
from src.visualizer import save_s_curve, save_tornado

BRIEF_NAME = "executive_risk_brief.md"
S_CURVE_NAME = "s_curve.png"
S_CURVE_COMPARE_NAME = "s_curve_mitigation_comparison.png"
TORNADO_NAME = "tornado.png"
SUMMARY_NAME = "simulation_summary.json"

HIGH_CONFIDENCE = 0.70
MODERATE_CONFIDENCE = 0.40


# ------------------------------------------------------------------------- formatting
def md_table(headers: Sequence[str], rows: Sequence[Sequence[object]], align: str = "") -> str:
    """GitHub-flavoured Markdown table. ``align`` is one of l/r per column (default left)."""
    align = align.ljust(len(headers), "l")
    sep = ["---:" if a == "r" else "---" for a in align]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(sep) + " |",
        *("| " + " | ".join(str(c) for c in row) + " |" for row in rows),
    ]
    return "\n".join(lines)


def money(v: float) -> str:
    if abs(v) >= 1e6:
        return f"${v / 1e6:,.2f}M"
    if abs(v) >= 1e3:
        return f"${v / 1e3:,.0f}K"
    return f"${v:,.0f}"


def pct(v: float) -> str:
    return f"{v * 100:.0f}%"


def confidence_label(p_both: float) -> str:
    if p_both >= HIGH_CONFIDENCE:
        return "HIGH"
    if p_both >= MODERATE_CONFIDENCE:
        return "MODERATE"
    return "LOW"


# ----------------------------------------------------------------------------- brief
@dataclass(frozen=True)
class BriefInputs:
    result: ScenarioResult
    no_remediation: ScenarioResult | None
    ranking: pd.DataFrame
    all_mitigations: ScenarioResult | None
    brooks: pd.DataFrame
    charts: dict[str, str]


def build_brief(inp: BriefInputs) -> str:
    res = inp.result
    s = res.summary
    cfg = res.config
    out: list[str] = []
    add = out.append

    p_both = s.probability_meet_both
    add(f"# Executive risk brief: {s.program}")
    add("")
    if cfg.description.strip():
        add(f"> {' '.join(cfg.description.split())}")
        add("")
    add(
        f"*{s.n_simulations:,} Monte Carlo iterations, seed {s.seed}, PERT-Beta λ = "
        f"{s.pert_lambda:g}, team velocity {s.velocity:g}, burn "
        f"{money(s.weekly_burn_rate_usd)}/week.*"
    )
    add("")

    # --- headline ----------------------------------------------------------------
    add("## Bottom line")
    add("")
    add(
        f"**Delivery confidence: {confidence_label(p_both)}.** There is a "
        f"**{pct(s.probability_meet_deadline)}** chance of finishing within "
        f"{s.target_deadline_weeks:g} weeks and a **{pct(s.probability_within_budget)}** chance of "
        f"staying within the {money(s.approved_budget_usd)} budget; "
        f"**{pct(p_both)}** of simulations achieve both."
    )
    add("")
    add(
        f"The median outcome is **{s.completion_weeks.p50:.1f} weeks** and "
        f"**{money(s.total_cost_usd.p50)}**. Committing at P85 would mean "
        f"**{s.completion_weeks.p85:.1f} weeks** and **{money(s.total_cost_usd.p85)}**."
    )
    add("")
    add(
        md_table(
            ["Measure", "Target", "P10", "P50", "P85", "P95", "P(meet target)"],
            [
                [
                    "Completion (weeks)",
                    f"{s.target_deadline_weeks:g}",
                    f"{s.completion_weeks.p10:.1f}",
                    f"{s.completion_weeks.p50:.1f}",
                    f"{s.completion_weeks.p85:.1f}",
                    f"{s.completion_weeks.p95:.1f}",
                    pct(s.probability_meet_deadline),
                ],
                [
                    "Total cost",
                    money(s.approved_budget_usd),
                    money(s.total_cost_usd.p10),
                    money(s.total_cost_usd.p50),
                    money(s.total_cost_usd.p85),
                    money(s.total_cost_usd.p95),
                    pct(s.probability_within_budget),
                ],
            ],
            "lrrrrrr",
        )
    )
    add("")
    add(
        f"Deterministic PERT plan (no uncertainty, no risks): "
        f"**{s.deterministic_duration_weeks:.1f} weeks**. The simulated P50 is "
        f"{s.completion_weeks.p50 - s.deterministic_duration_weeks:+.1f} weeks away from that "
        "figure because risk events and merging parallel paths push real outcomes later than the "
        "sum of expected durations."
    )
    add("")
    for key, alt in (
        ("s_curve", "Schedule S-curve"),
        ("s_curve_compare", "S-curve with and without mitigations"),
    ):
        if key in inp.charts:
            add(f"![{alt}]({inp.charts[key]})")
            add("")

    # --- critical path ------------------------------------------------------------
    sched = res.schedule
    add("## Critical path")
    add("")
    add(" → ".join(f"`{t}`" for t in sched.critical_path))
    add("")
    names = {t.id: t.name for t in res.all_tasks}
    crit_rows = sorted(s.criticality_index.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
    add(
        "Schedule Criticality Index: share of simulations in which the task is on the "
        "critical path."
    )
    add("")
    add(
        md_table(
            ["Task", "Name", "Criticality", "Float (wks, plan)"],
            [
                [
                    f"`{tid}`",
                    names.get(tid, ""),
                    pct(ci),
                    f"{max(sched.tasks[tid].total_float, 0):.1f}",
                ]
                for tid, ci in crit_rows
            ],
            "llrr",
        )
    )
    add("")

    # --- tornado ------------------------------------------------------------------
    add("## What drives schedule risk")
    add("")
    add(
        md_table(
            ["Rank", "Driver", "Type", "Spearman ρ vs duration"],
            [
                [i, f"`{d.driver_id}` {d.name}", d.kind, f"{d.spearman_rho:+.2f}"]
                for i, d in enumerate(s.tornado[:8], 1)
            ],
            "rllr",
        )
    )
    add("")
    if "tornado" in inp.charts:
        add(f"![Tornado chart]({inp.charts['tornado']})")
        add("")

    # --- residency ----------------------------------------------------------------
    audit = res.audit
    add("## Cross-border architecture and data-residency audit")
    add("")
    calls = cfg.architecture_constraints.cross_region_calls_per_request
    hops = [f"{a} → {b} {ms:.0f} ms" for a, b, ms in audit.latency_path if ms]
    add(
        f"Home region **{audit.home_region}**, policy `{audit.policy}`, estimated cross-border "
        f"latency overhead **{audit.latency_overhead_ms:.0f} ms** per request "
        + (
            f"(worst path: {'; '.join(hops)}; the data leg is {calls} round trips)."
            if hops
            else "(no cross-border hop)."
        )
    )
    add("")
    if audit.compliant:
        add("**No violations found.** No compliance remediation was injected into the schedule.")
    else:
        add(f"**{len(audit.violations)} violation(s)** (worst: {audit.worst_severity}).")
        add("")
        add(
            md_table(
                ["Severity", "Code", "Finding"],
                [[v.severity, f"`{v.code}`", v.message] for v in audit.violations],
            )
        )
        add("")
        rem = audit.remediation
        if rem is not None and inp.no_remediation is not None:
            base = inp.no_remediation.summary
            add(
                f"A serial remediation phase (`{rem.task.id}`, expected "
                f"**{rem.estimate.expected:.1f} weeks**, {money(rem.cost_usd)}) is injected after "
                f"the last delivery task. Its effect: P50 {base.completion_weeks.p50:.1f} → "
                f"{s.completion_weeks.p50:.1f} weeks and P(deadline) "
                f"{pct(base.probability_meet_deadline)} → {pct(s.probability_meet_deadline)}. "
                "Fixing the architecture now is cheaper than remediating after the build."
            )
    add("")

    # --- mitigations --------------------------------------------------------------
    if not inp.ranking.empty:
        add("## Mitigation options")
        add("")
        add("Each mitigation switched on alone, compared under identical random draws.")
        add("")
        add(
            md_table(
                [
                    "Risk",
                    "Mitigation",
                    "Cost",
                    "P50 weeks saved",
                    "Weeks / $100K",
                    "P(deadline) gain",
                    "Net P50 cost",
                ],
                [
                    [
                        f"`{r.risk}`",
                        r.mitigation,
                        money(r.cost_usd),
                        f"{r.p50_weeks_saved:.2f}",
                        f"{r.weeks_saved_per_100k:.2f}",
                        f"{r.p_deadline_gain * 100:+.1f} pts",
                        ("+" if r.net_p50_cost_change_usd > 0 else "-")
                        + money(abs(r.net_p50_cost_change_usd)),
                    ]
                    for r in inp.ranking.itertuples()
                ],
                "lllrrrr",
            )
        )
        add("")
        if inp.all_mitigations is not None:
            m = inp.all_mitigations.summary
            add(
                f"**All mitigations together** ({money(m.mitigation_cost_usd)} spend): P50 "
                f"{s.completion_weeks.p50:.1f} → {m.completion_weeks.p50:.1f} weeks, "
                f"P(deadline) {pct(s.probability_meet_deadline)} → "
                f"{pct(m.probability_meet_deadline)}, P50 cost {money(s.total_cost_usd.p50)} → "
                f"{money(m.total_cost_usd.p50)}."
            )
            add("")
            add(
                "A mitigation on tasks that are rarely critical buys little schedule, so rank by "
                "weeks saved per dollar rather than by risk size."
            )
            add("")

    # --- COCOMO -------------------------------------------------------------------
    if res.cocomo is not None:
        est = res.cocomo
        plan_weeks = (
            inp.no_remediation.schedule.project_duration
            if inp.no_remediation is not None
            else sched.project_duration
        )
        comp = cocomo.assess_compression(est, plan_weeks)
        add("## COCOMO II staffing cross-check")
        add("")
        add(
            md_table(
                ["Metric", "Value"],
                [
                    ["Size", f"{est.ksloc:g} KSLOC"],
                    ["Nominal effort", f"{est.effort_pm:,.0f} person-months"],
                    [
                        "Nominal schedule",
                        f"{est.schedule_weeks:.0f} weeks ({est.schedule_months:.1f} months)",
                    ],
                    ["Optimal average team", f"{est.optimal_team_size} engineers"],
                    [
                        "Planned build duration",
                        f"{comp.plan_weeks:.0f} weeks ({comp.ratio:.0%} of nominal)",
                    ],
                    [
                        "Schedule-compression effort penalty",
                        f"×{comp.sced_multiplier:.2f} → "
                        f"{comp.effort_pm_adjusted:,.0f} person-months"
                        if comp.feasible
                        and comp.sced_multiplier is not None
                        and comp.effort_pm_adjusted is not None
                        else "**Infeasible**: COCOMO II treats <75% of nominal as unachievable",
                    ],
                    ["Configured core engineering team", f"{cfg.team_size}"],
                ],
            )
        )
        add("")
        add(
            "COCOMO II sizes the software build only; governance, compliance, rollout and "
            "operations effort sit outside its scope."
        )
        add("")

    # --- Brooks -------------------------------------------------------------------
    if not inp.brooks.empty:
        add("## Late-staffing check (Brooks's Law)")
        add("")
        add(
            "Adding engineers (half again the current crew) to each critical-path task when it is "
            "60% complete, versus at 20%. Positive net effect = the task finishes *later*."
        )
        add("")
        add(
            md_table(
                [
                    "Task",
                    "Crew",
                    "Added",
                    "Remaining (plan)",
                    "Remaining (naive)",
                    "Remaining (Brooks)",
                    "Net @60% (wks)",
                    "Net @20% (wks)",
                ],
                [
                    [
                        f"`{r.task}`",
                        r.crew,
                        f"+{r.added}",
                        f"{r.remaining_weeks_planned:.1f}",
                        f"{r.remaining_weeks_naive:.1f}",
                        f"{r.remaining_weeks_brooks:.1f}",
                        f"{r.net_effect_weeks:+.1f}",
                        f"{r.early_net_effect_weeks:+.1f}",
                    ]
                    for r in inp.brooks.itertuples()
                ],
                "lrrrrrrr",
            )
        )
        add("")
        later = int((inp.brooks["verdict"] == "later").sum())
        early_wins = [
            f"`{r.task}`" for r in inp.brooks.itertuples() if r.early_net_effect_weeks < -0.05
        ]
        add(
            f"Late help slows {later} of {len(inp.brooks)} critical-path tasks. "
            + (
                f"Only {', '.join(early_wins)} {'is' if len(early_wins) == 1 else 'are'} long "
                "enough for early help to pay back its ramp-up. "
                if early_wins
                else "None is long enough for even early help to pay back its ramp-up. "
            )
            + "Add people at the start of long tasks, not near their end."
        )
        add("")

    # --- footer -------------------------------------------------------------------
    add("---")
    add("")
    add(
        "Confidence rating: HIGH when P(on time and on budget) ≥ 70%, MODERATE from 40% to 70%, "
        "LOW below 40%. See `docs/methodology.md` for the model and its assumptions."
    )
    add("")
    return "\n".join(out)


# ------------------------------------------------------------------------- bundle writer
def generate_reports(
    config: ProgramConfig,
    out_dir: str | Path = "reports",
    *,
    n: int = 10_000,
    seed: int = 42,
    velocity: float | None = None,
    burn_rate_usd: float | None = None,
    active_mitigations: Collection[str] = (),
    add_engineers: int = 0,
    add_progress: float = 0.5,
    apply_remediation: bool = True,
    plots: bool = True,
) -> dict[str, Path]:
    """Run the scenario and write the brief, JSON summary and PNG charts to ``out_dir``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    common = {"n": n, "seed": seed, "velocity": velocity, "burn_rate_usd": burn_rate_usd}

    result = run_scenario(
        config,
        **common,
        active_mitigations=active_mitigations,
        add_engineers=add_engineers,
        add_progress=add_progress,
        apply_remediation=apply_remediation,
    )
    no_rem = (
        run_scenario(
            config,
            **common,
            active_mitigations=active_mitigations,
            add_engineers=add_engineers,
            add_progress=add_progress,
            apply_remediation=False,
        )
        if result.audit.remediation is not None and apply_remediation
        else None
    )
    shared = {
        **common,
        "add_engineers": add_engineers,
        "add_progress": add_progress,
        "apply_remediation": apply_remediation,
    }
    ranking = mitigation_ranking(config, **shared)
    all_ids = [r.id for r in config.risk_register if r.mitigation is not None]
    all_mit = (
        run_scenario(
            config,
            **common,
            active_mitigations=all_ids,
            add_engineers=add_engineers,
            add_progress=add_progress,
            apply_remediation=apply_remediation,
        )
        if all_ids and not result.run.active_mitigations
        else None
    )
    brooks = brooks_table(config, result.schedule, velocity=result.summary.velocity)

    written: dict[str, Path] = {}
    charts: dict[str, str] = {}
    target = config.target_deadline_weeks
    if plots:
        written["s_curve"] = save_s_curve(
            {"Simulated": result.run.project_weeks},
            out / S_CURVE_NAME,
            target_weeks=target,
            program=config.name,
        )
        charts["s_curve"] = S_CURVE_NAME
        if all_mit is not None:
            written["s_curve_compare"] = save_s_curve(
                {
                    "No mitigations": result.run.project_weeks,
                    "All mitigations": all_mit.run.project_weeks,
                },
                out / S_CURVE_COMPARE_NAME,
                target_weeks=target,
                program=config.name,
            )
            charts["s_curve_compare"] = S_CURVE_COMPARE_NAME
        written["tornado"] = save_tornado(
            result.summary.tornado, out / TORNADO_NAME, program=config.name
        )
        charts["tornado"] = TORNADO_NAME

    brief = build_brief(BriefInputs(result, no_rem, ranking, all_mit, brooks, charts))
    written["brief"] = out / BRIEF_NAME
    written["brief"].write_text(brief, encoding="utf-8")
    written["summary"] = out / SUMMARY_NAME
    written["summary"].write_text(result.summary.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return written
