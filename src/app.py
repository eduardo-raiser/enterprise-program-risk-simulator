"""Streamlit dashboard. Launch with ``make dashboard`` (``streamlit run src/app.py``).

Sidebar controls re-run the Monte Carlo live (10,000 iterations take about a second); results
are cached per input combination, so flipping a toggle back is instant.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if (
    str(ROOT) not in sys.path
):  # `streamlit run src/app.py` puts src/, not the repo root, on the path
    sys.path.insert(0, str(ROOT))

import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from src import cocomo  # noqa: E402
from src.dag_engine import GraphValidationError  # noqa: E402
from src.loader import PROGRAMS_DIR, list_programs, load_program  # noqa: E402
from src.pipeline import ScenarioResult, brooks_table, run_scenario  # noqa: E402
from src.visualizer import (  # noqa: E402
    criticality_figure,
    histogram_figure,
    s_curve_figure,
    tornado_figure,
)

st.set_page_config(page_title="Enterprise Program Risk Simulator", layout="wide")


# ----------------------------------------------------------------------------- helpers
def money(v: float) -> str:
    return f"${v / 1e6:,.2f}M" if abs(v) >= 1e6 else f"${v / 1e3:,.0f}K"


@st.cache_data(show_spinner="Running Monte Carlo…")
def simulate_cached(
    path: str,
    mtime: float,  # part of the cache key so editing the YAML invalidates the entry
    n: int,
    seed: int,
    velocity: float,
    burn: float,
    mitigations: tuple[str, ...],
    add_engineers: int,
    add_progress: float,
    remediation: bool,
) -> ScenarioResult:
    config = load_program(path)
    return run_scenario(
        config,
        n=n,
        seed=seed,
        velocity=velocity,
        burn_rate_usd=burn,
        active_mitigations=mitigations,
        add_engineers=add_engineers,
        add_progress=add_progress,
        apply_remediation=remediation,
    )


def show_figure(fig: plt.Figure) -> None:
    st.pyplot(fig)
    plt.close(fig)


# ---------------------------------------------------------------------------- sidebar
programs = list_programs(PROGRAMS_DIR)
if not programs:
    st.error(f"No program files found in {PROGRAMS_DIR}")
    st.stop()

st.sidebar.title("Scenario")
labels = {p.name: p for p in programs}
chosen = st.sidebar.selectbox("Program", list(labels), key="program")
path = labels[chosen]

try:
    config = load_program(path)
except (ValueError, FileNotFoundError) as exc:
    st.error(f"Could not load {path.name}: {exc}")
    st.stop()

st.sidebar.subheader("Risk mitigations")
active: list[str] = []
for risk in config.risk_register:
    if risk.mitigation is None:
        continue
    label = f"{risk.id}: {risk.mitigation.name} ({money(risk.mitigation.cost_usd)})"
    if st.sidebar.checkbox(label, value=False, key=f"mit-{config.name}-{risk.id}"):
        active.append(risk.id)

st.sidebar.subheader("Team")
velocity = st.sidebar.slider(
    "Team velocity (1.0 = plan)", 0.5, 1.5, float(config.team_velocity), 0.05, key="velocity"
)
burn = st.sidebar.slider(
    "Weekly burn rate (USD)",
    int(config.weekly_burn_rate_usd * 0.5),
    int(config.weekly_burn_rate_usd * 1.5),
    int(config.weekly_burn_rate_usd),
    5_000,
    key=f"burn-{config.name}",
)
add_engineers = st.sidebar.slider(
    "Engineers added to critical-path tasks", 0, 10, 0, key="add_engineers"
)
add_progress = st.sidebar.slider(
    "…when those tasks are this complete", 0.0, 0.9, 0.5, 0.05, key="add_progress"
)

st.sidebar.subheader("Simulation")
n = st.sidebar.select_slider("Iterations", [1_000, 2_000, 5_000, 10_000, 20_000], 10_000)
seed = st.sidebar.number_input("Random seed", 0, 2**31 - 1, 42, key="seed")
remediation = st.sidebar.checkbox("Inject compliance remediation if the audit fails", True)
theme = st.sidebar.radio("Chart theme", ["light", "dark"], horizontal=True)

# --------------------------------------------------------------------------- simulate
try:
    mtime = path.stat().st_mtime
    result = simulate_cached(
        str(path),
        mtime,
        n,
        int(seed),
        velocity,
        float(burn),
        tuple(sorted(active)),
        add_engineers,
        add_progress,
        remediation,
    )
    baseline = (
        simulate_cached(
            str(path),
            mtime,
            n,
            int(seed),
            velocity,
            float(burn),
            (),
            add_engineers,
            add_progress,
            remediation,
        )
        if active
        else None
    )
except GraphValidationError as exc:
    st.error(f"Invalid task graph: {exc}")
    st.stop()

s = result.summary
audit = result.audit

st.title(config.name)
st.caption(" ".join(config.description.split()))

cols = st.columns(6)
cols[0].metric("P50 completion", f"{s.completion_weeks.p50:.1f} wks")
cols[1].metric("P85 completion", f"{s.completion_weeks.p85:.1f} wks")
cols[2].metric(
    f"On time ({s.target_deadline_weeks:g} wks)",
    f"{s.probability_meet_deadline:.0%}",
    delta=(
        f"{(s.probability_meet_deadline - baseline.summary.probability_meet_deadline) * 100:+.1f}"
        " pts"
        if baseline
        else None
    ),
)
cols[3].metric(f"On budget ({money(s.approved_budget_usd)})", f"{s.probability_within_budget:.0%}")
cols[4].metric("P50 cost", money(s.total_cost_usd.p50))
cols[5].metric("Residency violations", len(audit.violations))

tab_over, tab_path, tab_mc, tab_staff = st.tabs(
    ["Overview", "Critical path & residency", "Monte Carlo", "Staffing"]
)

# ---------------------------------------------------------------------------- overview
with tab_over:
    left, right = st.columns([3, 2])
    with left:
        series = {"Current scenario": result.run.project_weeks}
        if baseline is not None:
            series = {
                "No mitigations": baseline.run.project_weeks,
                "With selected mitigations": result.run.project_weeks,
            }
        show_figure(
            s_curve_figure(
                series, target_weeks=s.target_deadline_weeks, program=config.name, theme=theme
            )
        )
    with right:
        show_figure(
            histogram_figure(
                result.run.total_cost_usd,
                title="Total program cost",
                unit="$",
                threshold=s.approved_budget_usd,
                threshold_label="Budget",
                theme=theme,
            )
        )
        st.markdown(
            f"**Deterministic PERT plan:** {s.deterministic_duration_weeks:.1f} weeks. "
            f"**P(deadline and budget):** {s.probability_meet_both:.0%}."
        )
        if s.mitigation_cost_usd:
            st.markdown(f"**Mitigation spend:** {money(s.mitigation_cost_usd)}")

# ----------------------------------------------------------------------- critical path
with tab_path:
    st.subheader("Critical path")
    st.markdown(" → ".join(f"`{t}`" for t in result.schedule.critical_path))
    frame = result.schedule.to_frame()
    frame["criticality_pct"] = (frame["task"].map(s.criticality_index).fillna(0.0) * 100).round(0)
    st.dataframe(
        frame,
        hide_index=True,
        column_config={
            "criticality_pct": st.column_config.ProgressColumn(
                "Criticality index (%)", min_value=0, max_value=100, format="%d"
            ),
        },
    )
    names = {t.id: t.name for t in result.all_tasks}
    show_figure(criticality_figure(s.criticality_index, names, theme=theme))

    st.subheader("Cross-border residency audit")
    st.markdown(
        f"Home region **{audit.home_region}** · policy `{audit.policy}` · estimated cross-border "
        f"latency overhead **{audit.latency_overhead_ms:.0f} ms**"
    )
    if audit.compliant:
        st.success("No violations found. No remediation was injected.")
    else:
        st.error(f"{len(audit.violations)} violation(s); worst severity {audit.worst_severity}.")
        st.dataframe(audit.to_frame(), hide_index=True)
        rem = audit.remediation
        if rem is not None and remediation:
            st.warning(
                f"Remediation phase `{rem.task.id}` injected: expected "
                f"{rem.estimate.expected:.1f} weeks and {money(rem.cost_usd)}."
            )
        elif rem is not None:
            st.info(
                "Remediation injection is switched off, so the schedule ignores these findings."
            )

# ------------------------------------------------------------------------- monte carlo
with tab_mc:
    c1, c2 = st.columns(2)
    with c1:
        show_figure(
            histogram_figure(
                result.run.project_weeks,
                title="Completion time (weeks)",
                unit=" wks",
                threshold=s.target_deadline_weeks,
                threshold_label="Deadline",
                theme=theme,
            )
        )
    with c2:
        show_figure(tornado_figure(s.tornado, top_n=8, program="", theme=theme))
    summary_table = pd.DataFrame(
        {
            "Completion (weeks)": s.completion_weeks.model_dump(),
            "Total cost (USD)": s.total_cost_usd.model_dump(),
        }
    ).round(1)
    st.dataframe(summary_table)

# --------------------------------------------------------------------------- staffing
with tab_staff:
    if result.cocomo is not None:
        est = result.cocomo
        comp = cocomo.assess_compression(
            est,
            result.schedule.project_duration
            - (
                audit.remediation.estimate.expected / velocity
                if audit.remediation and remediation
                else 0.0
            ),
        )
        a, b, c = st.columns(3)
        a.metric("Nominal effort", f"{est.effort_pm:,.0f} person-months")
        b.metric("Nominal schedule", f"{est.schedule_weeks:.0f} weeks")
        c.metric("Optimal average team", est.optimal_team_size)
        if comp.feasible:
            st.markdown(
                f"Plan runs at **{comp.ratio:.0%}** of the COCOMO II nominal schedule "
                f"(effort penalty ×{comp.sced_multiplier:.2f})."
            )
        else:
            st.warning(
                f"Plan runs at {comp.ratio:.0%} of nominal schedule; COCOMO II treats under 75% "
                "as infeasible."
            )
    st.subheader("Brooks's Law: adding engineers late")
    st.caption(
        "Positive net effect = the critical-path task finishes later. "
        "Compare adding at 60% complete versus 20%."
    )
    brooks = brooks_table(config, result.schedule, velocity=velocity)
    if brooks.empty:
        st.info("No critical-path tasks to analyse.")
    else:
        st.dataframe(brooks, hide_index=True)
