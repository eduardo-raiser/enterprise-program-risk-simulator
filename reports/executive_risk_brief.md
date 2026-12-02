# Executive risk brief: Cross-Border Payments Platform

> Build a real-time payments and settlement platform serving Canada, the US and Mexico corridors. Canadian customer PII must stay in Canada, but the current target design stores and replicates it in US-EAST, which the residency audit flags.

*10,000 Monte Carlo iterations, seed 42, PERT-Beta λ = 4, team velocity 1, burn $150K/week.*

## Bottom line

**Delivery confidence: LOW.** There is a **36%** chance of finishing within 74 weeks and a **47%** chance of staying within the $12.20M budget; **36%** of simulations achieve both.

The median outcome is **75.9 weeks** and **$12.27M**. Committing at P85 would mean **82.1 weeks** and **$13.31M**.

| Measure | Target | P10 | P50 | P85 | P95 | P(meet target) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Completion (weeks) | 74 | 69.0 | 75.9 | 82.1 | 85.7 | 36% |
| Total cost | $12.20M | $11.14M | $12.27M | $13.31M | $13.92M | 47% |

Deterministic PERT plan (no uncertainty, no risks): **68.1 weeks**. The simulated P50 is +7.8 weeks away from that figure because risk events and merging parallel paths push real outcomes later than the sum of expected durations.

![Schedule S-curve](s_curve.png)

![S-curve with and without mitigations](s_curve_mitigation_comparison.png)

## Critical path

`GOV-01` → `GOV-02` → `PLT-01` → `DAT-02` → `QA-02` → `CMP-02` → `RLO-01` → `RLO-02` → `RLO-03` → `CMP-REM`

Schedule Criticality Index: share of simulations in which the task is on the critical path.

| Task | Name | Criticality | Float (wks, plan) |
| --- | --- | ---: | ---: |
| `CMP-REM` | Compliance remediation and re-certification (auto-injected by residency audit) | 100% | 0.0 |
| `GOV-01` | Program charter and governance | 100% | 0.0 |
| `RLO-01` | Pilot launch (Canada domestic) | 100% | 0.0 |
| `RLO-02` | Canada to US corridor rollout | 100% | 0.0 |
| `RLO-03` | Mexico corridor rollout and hypercare | 100% | 0.0 |
| `CMP-02` | Penetration test and compliance audit | 98% | 0.0 |
| `DAT-02` | Ledger and settlement engine | 89% | 0.0 |
| `PLT-01` | Cloud landing zone and networking | 80% | 0.0 |

## What drives schedule risk

| Rank | Driver | Type | Spearman ρ vs duration |
| ---: | --- | --- | ---: |
| 1 | `RSK-03` Loss of a key ledger engineer | risk | +0.43 |
| 2 | `DAT-02` Ledger and settlement engine | task | +0.34 |
| 3 | `CMP-REM` Compliance remediation and re-certification (auto-injected by residency audit) | task | +0.31 |
| 4 | `RSK-04` Ledger misses throughput target | risk | +0.28 |
| 5 | `RLO-03` Mexico corridor rollout and hypercare | task | +0.24 |
| 6 | `RSK-05` Sanctions-screening vendor integration defects | risk | +0.22 |
| 7 | `CMP-02` Penetration test and compliance audit | task | +0.21 |
| 8 | `RLO-02` Canada to US corridor rollout | task | +0.20 |

![Tornado chart](tornado.png)

## Cross-border architecture and data-residency audit

Home region **CA-CENTRAL**, policy `STRICT_REGIONAL_ISOLATION`, estimated cross-border latency overhead **54 ms** per request (worst path: CA-CENTRAL → US-EAST 54 ms; the data leg is 3 round trips).

**3 violation(s)** (worst: CRITICAL).

| Severity | Code | Finding |
| --- | --- | --- |
| CRITICAL | `PII_STORAGE_OUTSIDE_HOME_REGION` | PII is stored in US-EAST but the program's home region is CA-CENTRAL; STRICT_REGIONAL_ISOLATION forbids this. |
| HIGH | `PII_PROCESSING_OUTSIDE_HOME_REGION` | PII is processed in US-EAST, outside home region CA-CENTRAL. |
| HIGH | `PII_REPLICATION_OUTSIDE_HOME_REGION` | PII is replicated to US-EAST, outside home region CA-CENTRAL (disaster-recovery copies count as storage). |

A serial remediation phase (`CMP-REM`, expected **9.1 weeks**, $604K) is injected after the last delivery task. Its effect: P50 66.8 → 75.9 weeks and P(deadline) 90% → 36%. Fixing the architecture now is cheaper than remediating after the build.

## Mitigation options

Each mitigation switched on alone, compared under identical random draws.

| Risk | Mitigation | Cost | P50 weeks saved | Weeks / $100K | P(deadline) gain | Net P50 cost |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| `RSK-07` | Change control board with frozen corridor scope | $20K | 0.21 | 1.07 | +1.7 pts | -$24K |
| `RSK-04` | Early performance spike and load model | $70K | 0.52 | 0.75 | +3.6 pts | -$28K |
| `RSK-03` | Retention bonuses and pair-ownership of the ledger | $90K | 0.62 | 0.69 | +4.3 pts | -$29K |
| `RSK-09` | Dual-run reconciliation harness | $60K | 0.32 | 0.53 | +2.1 pts | -$3K |
| `RSK-06` | Continuous threat modelling and early pen test | $85K | 0.45 | 0.53 | +3.1 pts | -$2K |
| `RSK-05` | Second-vendor proof of concept | $80K | 0.39 | 0.49 | +2.8 pts | +$7K |
| `RSK-01` | Early regulator pre-consultation | $60K | 0.28 | 0.47 | +2.2 pts | -$8K |
| `RSK-08` | Reserved capacity commitment | $45K | 0.17 | 0.37 | +1.3 pts | +$13K |
| `RSK-02` | Dedicated integration squad with partner sandbox | $120K | 0.02 | 0.02 | +0.2 pts | +$103K |

**All mitigations together** ($630K spend): P50 75.9 → 72.8 weeks, P(deadline) 36% → 60%, P50 cost $12.27M → $12.33M.

A mitigation on tasks that are rarely critical buys little schedule, so rank by weeks saved per dollar rather than by risk size.

## COCOMO II staffing cross-check

| Metric | Value |
| --- | --- |
| Size | 34 KSLOC |
| Nominal effort | 135 person-months |
| Nominal schedule | 75 weeks (17.3 months) |
| Optimal average team | 8 engineers |
| Planned build duration | 59 weeks (79% of nominal) |
| Schedule-compression effort penalty | ×1.32 → 177 person-months |
| Configured core engineering team | 18 |

COCOMO II sizes the software build only; governance, compliance, rollout and operations effort sit outside its scope.

## Late-staffing check (Brooks's Law)

Adding engineers (half again the current crew) to each critical-path task when it is 60% complete, versus at 20%. Positive net effect = the task finishes *later*.

| Task | Crew | Added | Remaining (plan) | Remaining (naive) | Remaining (Brooks) | Net @60% (wks) | Net @20% (wks) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `GOV-01` | 3 | +2 | 1.3 | 0.8 | 1.9 | +0.6 | +1.2 |
| `GOV-02` | 2 | +2 | 2.2 | 1.1 | 4.0 | +1.8 | +0.7 |
| `PLT-01` | 5 | +3 | 2.5 | 1.6 | 3.8 | +1.2 | +0.5 |
| `DAT-02` | 7 | +4 | 5.1 | 3.2 | 5.6 | +0.6 | -1.1 |
| `QA-02` | 5 | +3 | 3.4 | 2.1 | 4.5 | +1.1 | -0.1 |
| `CMP-02` | 4 | +2 | 2.6 | 1.7 | 3.5 | +0.9 | +0.3 |
| `RLO-01` | 5 | +3 | 1.8 | 1.1 | 2.7 | +0.9 | +1.0 |
| `RLO-02` | 5 | +3 | 2.1 | 1.3 | 3.2 | +1.0 | +0.7 |
| `RLO-03` | 5 | +3 | 2.6 | 1.6 | 3.9 | +1.2 | +0.4 |

Late help slows 9 of 9 critical-path tasks. Only `DAT-02`, `QA-02` are long enough for early help to pay back its ramp-up. Add people at the start of long tasks, not near their end.

---

Confidence rating: HIGH when P(on time and on budget) ≥ 70%, MODERATE from 40% to 70%, LOW below 40%. See `docs/methodology.md` for the model and its assumptions.
