# Enterprise Program Risk Simulator

[![CI](https://github.com/eduardo-raiser/enterprise-program-risk-simulator/actions/workflows/ci.yml/badge.svg)](https://github.com/eduardo-raiser/enterprise-program-risk-simulator/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

A Monte Carlo schedule-and-cost risk simulator for large, multi-region programs. Give it a
work-breakdown structure with three-point estimates, a risk register and an architecture
description; it tells you **how likely you are to hit the date and the budget**, **which tasks
and risks drive the answer**, and **what a data-residency violation will cost you**, and it
writes an executive brief you can hand to a steering committee.

![Schedule S-curve](reports/s_curve_mitigation_comparison.png)

## Why this exists

A single "expected" date from PERT is met 29% to 48% of the time on the bundled programs
before any risk is considered, and 5% to 11% after (see
[ADR 001](docs/adr/001-monte-carlo-over-static-pert.md)). Program leaders need a distribution:
"commit at P85", "this mitigation buys 4 points of on-time probability for $90K", "the storage
region in this design costs us nine weeks".

## What it does

| Module | Job |
| --- | --- |
| `src/models.py` | Strict Pydantic v2 schemas (`ProgramConfig`, `PertEstimate`, `WbsTask`, `RiskEvent`, `ArchitectureConstraints`, `SimulationSummary`). Enforces `optimistic <= most_likely <= pessimistic` and `0 <= probability <= 1`; unknown keys are errors. |
| `src/dag_engine.py` | `networkx.DiGraph` validation (clear errors for cycles and missing task ids), deterministic topological order, PERT expected durations, critical path and total float. |
| `src/monte_carlo.py` | 10,000 vectorized iterations, `seed = 42`, PERT-Beta (lambda = 4) durations, Bernoulli risk shocks, P10/P50/P85/P95 for schedule and cost, deadline and budget probabilities, Schedule Criticality Index, Spearman tornado sensitivity. |
| `src/residency_auditor.py` | Audits the architecture against its residency policy, estimates cross-border latency between `US-EAST`, `CA-CENTRAL` and `MX-CENTRAL`, and injects a remediation task and cost when it finds violations. |
| `src/cocomo.py` | COCOMO II effort, schedule and optimal team size, the schedule-compression (SCED) penalty, and a Brooks's Law model of adding engineers late. |
| `src/visualizer.py`, `src/report.py`, `src/cli.py` | High-resolution PNG charts and the executive Markdown brief. |
| `src/app.py` | Streamlit dashboard with live what-if controls. |

## Architecture

```mermaid
flowchart LR
    Y[("data/programs/*.yaml")] --> L["loader + Pydantic models<br/>(strict validation)"]
    L --> G["dag_engine<br/>validate - topo order - CPM"]
    L --> A["residency_auditor<br/>violations - latency"]
    L --> C["cocomo<br/>effort - team - Brooks"]
    A -- "violations?" --> R["remediation task + cost<br/>(CMP-REM, serial)"]
    G --> P["pipeline.run_scenario"]
    R --> P
    C --> P
    P --> M["monte_carlo<br/>10,000 vectorized iterations"]
    M --> S["SimulationSummary<br/>P10 / P50 / P85 / P95<br/>criticality - tornado"]
    S --> V["visualizer<br/>S-curve, tornado PNGs"]
    S --> B["report<br/>executive_risk_brief.md"]
    S --> U["Streamlit dashboard"]
    V --> O[("reports/")]
    B --> O
```

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate     # Python 3.12+
make install                                          # pip install -e ".[dev]"

make simulate        # flagship program -> reports/
make dashboard       # Streamlit on http://localhost:8501
make test            # pytest
make lint            # ruff check + ruff format --check
```

`make simulate` accepts `PROGRAM=`, `N=`, `SEED=` and `OUT=`. The CLI has more options:

```bash
python -m src.cli list
python -m src.cli validate data/programs/mexico_core_banking_migration.yaml
python -m src.cli audit    data/programs/cross_border_payments_platform.yaml
python -m src.cli simulate data/programs/cross_border_payments_platform.yaml \
    --mitigate RSK-03,RSK-04 --velocity 1.1 --burn-rate 165000 --out-dir reports/what-if
python -m src.cli simulate <program.yaml> --add-engineers 4 --add-progress 0.7   # Brooks's Law what-if
```

Invalid input fails with a specific message and exit code 2, for example:

```text
error: invalid task graph: Circular dependency detected: A -> B -> A
error: invalid task graph: Missing task id(s) in the graph: 'B' depends on unknown task id(s): 'GHOST'
```

## Describing a program

```yaml
name: Cross-Border Payments Platform
region: CA-CENTRAL                 # home region the data must stay in
target_deadline_weeks: 74
approved_budget_usd: 12200000
weekly_burn_rate_usd: 150000
team_size: 18
team_velocity: 1.0
estimated_ksloc: 34
cocomo_ratings: { CPLX: H, RELY: H, ACAP: H }

architecture_constraints:
  handles_pii: true
  residency_policy: STRICT_REGIONAL_ISOLATION   # | CONTROLLED_TRANSFER | UNRESTRICTED
  storage_region: US-EAST                       # <- the audit will flag this
  processing_regions: [CA-CENTRAL, US-EAST]
  replication_regions: [US-EAST]
  max_cross_region_latency_ms: 150
  cross_region_calls_per_request: 3

tasks:
  - { id: DAT-02, name: "Ledger and settlement engine", crew: 7,
      estimate: { optimistic: 8, most_likely: 12, pessimistic: 20 }, depends_on: [DAT-01, PLT-01] }

risk_register:
  - id: RSK-03
    name: Loss of a key ledger engineer
    probability: 0.25
    affected_tasks: [DAT-02, SEC-03]
    schedule_impact_weeks: { optimistic: 3, most_likely: 6, pessimistic: 12 }
    cost_impact_usd: 200000
    mitigation: { name: Retention bonuses and pair-ownership, cost_usd: 90000,
                  probability_reduction: 0.40, impact_reduction: 0.20 }
```

Three fictional programs ship in `data/programs/`. All numbers below are from real runs
(`seed = 42`, 10,000 iterations, remediation included):

| Program | Home | Tasks / risks | Deadline | P50 / P85 | P(on time) | Budget | P50 cost | P(on budget) | Residency findings |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AI Assistant Global Rollout | US-EAST | 14 / 5 | 42 wks | 39.2 / 43.2 wks | 77% | $3.8M | $3.53M | 75% | 0 |
| Cross-Border Payments Platform | CA-CENTRAL | 24 / 9 | 74 wks | 75.9 / 82.1 wks | 36% | $12.2M | $12.27M | 47% | 3 |
| Mexico Core Banking Migration | MX-CENTRAL | 15 / 6 | 54 wks | 54.1 / 58.6 wks | 49% | $6.3M | $5.96M | 74% | 1 |

## Sample output: Cross-Border Payments Platform

The full brief is [`reports/executive_risk_brief.md`](reports/executive_risk_brief.md); the machine
readable summary is [`reports/simulation_summary.json`](reports/simulation_summary.json).

**Headline.** 36% chance of finishing within 74 weeks, 47% of staying within $12.2M, 36% of both.
Delivery confidence: LOW.

| Measure | Target | P10 | P50 | P85 | P95 | P(meet target) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Completion (weeks) | 74 | 69.0 | 75.9 | 82.1 | 85.7 | 36% |
| Total cost | $12.20M | $11.14M | $12.27M | $13.31M | $13.92M | 47% |

**Residency audit.** Home `CA-CENTRAL`, strict isolation, 54 ms estimated cross-border overhead.
PII stored in `US-EAST` (CRITICAL), processed there (HIGH) and replicated there (HIGH). The
injected remediation phase adds about 9.1 expected weeks and $604K: without it, P(on time) is 90%.

**What drives the schedule** (Spearman rho against total duration):

| Rank | Driver | Type | rho |
| ---: | --- | --- | ---: |
| 1 | `RSK-03` Loss of a key ledger engineer | risk | +0.43 |
| 2 | `DAT-02` Ledger and settlement engine | task | +0.34 |
| 3 | `CMP-REM` Compliance remediation and re-certification | task | +0.31 |
| 4 | `RSK-04` Ledger misses throughput target | risk | +0.28 |
| 5 | `RLO-03` Mexico corridor rollout and hypercare | task | +0.24 |

![Tornado](reports/tornado.png)

**Mitigations, each switched on alone** (identical random draws, so the differences are real):

| Risk | Mitigation | Cost | P50 weeks saved | P(on time) gain |
| --- | --- | ---: | ---: | ---: |
| `RSK-07` | Change control board with frozen corridor scope | $20K | 0.21 | +1.7 pts |
| `RSK-04` | Early performance spike and load model | $70K | 0.52 | +3.6 pts |
| `RSK-03` | Retention bonuses and pair-ownership of the ledger | $90K | 0.62 | +4.3 pts |
| `RSK-02` | Dedicated integration squad with partner sandbox | $120K | 0.02 | +0.2 pts |

All nine together cost $630K and lift P(on time) from 36% to 60%. `RSK-02` buys almost nothing
because the partner-bank tasks are rarely on the critical path, which is the kind of finding a
risk register on its own never shows.

## Dashboard

`make dashboard` opens a tabbed app: pick a program, toggle individual mitigations, move the
team-velocity and burn-rate sliders, add engineers late to the critical path, and watch the S-curve,
cost and duration histograms, tornado, critical-path table and residency audit update. Results
are cached per input combination, so toggling back is instant.

## Project layout

```text
.
├── src/                  models, dag_engine, monte_carlo, residency_auditor, cocomo,
│                         pipeline, visualizer, report, cli, app
├── data/programs/        three example programs (YAML)
├── docs/
│   ├── methodology.md    the math, assumptions and limits
│   └── adr/              001 Monte Carlo over static PERT; 002 cross-border data residency
├── tests/                unit and integration tests (pytest)
├── reports/              sample output of `make simulate`
├── .github/workflows/    CI: ruff + pytest + CLI smoke test
├── Makefile              simulate, dashboard, test, lint
└── pyproject.toml
```

## Testing

`make test` runs the pytest suite: model validation, DAG errors and critical-path math (including
randomized graphs), the vectorized engine against the scalar one iteration by iteration,
determinism, risk and mitigation behaviour, residency rules and latency, COCOMO and Brooks's Law,
every CLI command and error path, chart output, and Streamlit smoke tests (skipped automatically
when Streamlit is not installed). CI runs `ruff` and `pytest` on every push and pull request.

## Limitations

The model samples tasks and risks independently (real slippage is correlated, so tails are probably
understated), ignores resource constraints, and treats the residency rules and latency matrix as
planning-grade simplifications, not legal advice or measurements. The sample programs are fictional.
See [`docs/methodology.md`](docs/methodology.md#7-assumptions-and-limitations).

## License

MIT. See [LICENSE](LICENSE).
