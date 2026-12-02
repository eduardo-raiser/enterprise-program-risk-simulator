# ADR 002: Cross-border data-residency routing

- **Status:** Accepted
- **Context area:** architecture audit (`src/residency_auditor.py`)

## Context

Programs in this domain serve customers in the United States (`US-EAST`), Canada
(`CA-CENTRAL`) and Mexico (`MX-CENTRAL`). Regulators and internal policy often require
personal data to stay in the customer's home jurisdiction, while the business wants shared
platforms, global analytics and disaster-recovery copies in other regions.

Two things go wrong repeatedly:

1. The conflict is found **late**, at security review or audit, when the architecture is built.
   The fix is then a re-architecture, which nobody put in the schedule or the budget.
2. Teams treat latency and residency as separate topics, although moving data to the "wrong"
   region and routing calls back to it are the same decision seen from two sides.

## Decision

Make residency a **declarative, checkable part of the program definition** and feed its
consequences straight into the risk simulation.

Each program declares `architecture_constraints`: `handles_pii`, `residency_policy`,
`storage_region`, `processing_regions`, `replication_regions`, an optional latency budget and
the number of cross-region calls a request makes. The program's `region` is its home region.

**Routing rule.** Personal data is stored, processed and replicated in the home region. Only
data that is non-personal, or has been tokenized in the home region, may cross a border. The
auditor evaluates a program against its policy:

| Policy | PII stored / processed / replicated outside home |
| --- | --- |
| `STRICT_REGIONAL_ISOLATION` | storage: **CRITICAL**; processing: **HIGH**; replication: **HIGH** |
| `CONTROLLED_TRANSFER` | **MEDIUM** each (allowed only with a documented transfer mechanism) |
| `UNRESTRICTED` | no residency finding |

Programs that do not handle PII get no residency finding. A separate **MEDIUM** finding is raised
when the estimated latency overhead exceeds `max_cross_region_latency_ms`.

**Latency model.** For each processing region `p`, a request pays one user-to-`p` hop plus
`cross_region_calls_per_request` round trips from `p` to the storage region, using a
planning-grade round-trip matrix (`US-EAST <-> CA-CENTRAL` 18 ms, `US-EAST <-> MX-CENTRAL` 62 ms,
`CA-CENTRAL <-> MX-CENTRAL` 78 ms). The overhead reported is the worst `p`.

**Remediation penalty.** If any violation exists, the pipeline injects a synthetic serial task,
`CMP-REM`, after the last delivery task, plus a fixed cost. It is sized from the findings
(CRITICAL 4/6/11 weeks and $450K; HIGH 2/3.5/6 weeks and $220K; MEDIUM 1/1.5/3 weeks and $90K;
LOW 0.5/1/2 weeks and $30K, as optimistic/most likely/pessimistic). The largest finding counts in
full and the rest at 35%, because findings share re-architecture work. The injected task is
simulated like any other, so it carries uncertainty and shows up in criticality and the tornado.

## Evidence

The flagship program (home `CA-CENTRAL`, strict isolation) is designed with PII stored and
replicated in `US-EAST`. Same program, same seed, 10,000 iterations:

| Design | Findings | Latency overhead | P50 | P85 | P(deadline, 74 wks) | P(budget, $12.2M) | P50 cost |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| As designed (US-EAST storage and replica) | 3 (1 critical, 2 high) | 54 ms | 75.9 wks | 82.1 wks | 36% | 47% | $12.27M |
| Home-region design (all PII in CA-CENTRAL) | 0 | 0 ms | 66.8 wks | 72.7 wks | 90% | 97% | $10.31M |

Leaving the finding in place costs about **9 weeks and $0.6M of direct remediation** in the
model, and turns a program that would very likely meet its date into one that probably misses it.

## Consequences

**Positive**

- Residency problems become schedule and cost numbers an executive can weigh at the design
  stage, when fixing them is cheapest.
- One YAML file drives the audit, the simulation and the dashboard, so the what-if (change
  `storage_region`, re-run) is a one-line edit.
- The injected task is visible and attributable: the tornado and criticality tables show it.

**Negative / limits**

- The rules are a simplification of real law. They encode "PII stays home unless the policy says
  otherwise" and do not model specific statutes, adequacy decisions, or data-subject categories.
  A compliance team owns the real interpretation.
- Latency figures are planning estimates, not measurements, and the model ignores payload size,
  protocol round trips and caching. Replace `RTT_MS` with telemetry for a live program.
- Remediation is modelled as a serial phase at the end, which is deliberately pessimistic about
  *when* the problem is found; it does not model the (real) cost of designing the compliant
  architecture up front, so the home-region row above is a lower bound.
- Severity-to-effort sizes are assumptions to calibrate against past programs.

## Alternatives considered

| Option | Why not |
| --- | --- |
| A single global region for everything | Violates strict-isolation programs by construction and puts every user behind the farthest hop |
| Active-active multi-region with full replication | Best availability and latency, but replicates PII abroad, which is the thing being prohibited; reserved for non-PII workloads |
| Treat residency as a checklist outside the model | Repeats the status quo: the finding arrives late and never touches the schedule |
| Add a fixed number of weeks for "compliance" to every program | Cannot distinguish a clean design from a violating one, so it gives no reason to fix the design |
