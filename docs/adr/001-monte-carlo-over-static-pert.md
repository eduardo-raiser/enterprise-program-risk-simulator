# ADR 001: Monte Carlo simulation over static PERT

- **Status:** Accepted
- **Context area:** schedule and cost forecasting (`src/dag_engine.py`, `src/monte_carlo.py`)

## Context

Program plans are usually a dependency network of tasks with three-point (optimistic, most
likely, pessimistic) estimates. The traditional method, static PERT with the critical path
method (CPM), converts each task to a single expected duration `mu = (O + 4M + P) / 6`, sums
the durations along the critical path and reports one date. A variance estimate is sometimes
added by summing `((P - O) / 6)^2` along that one path.

That method has three well-known blind spots:

1. **Path merging (the "merge-event bias").** When parallel paths join, the project finishes at
   the *maximum* of their completion times. The expected value of a maximum is larger than the
   maximum of the expected values, so a plan built from means is optimistic even when every
   single estimate is unbiased.
2. **Discrete risks are invisible.** A 30% chance of a regulator-driven redesign has no place in
   `(O + 4M + P) / 6`. Risk registers end up as a side spreadsheet that never touches the date.
3. **The critical path is not fixed.** Near-critical paths become critical in some outcomes.
   Static CPM reports one path with certainty, so it cannot say which tasks *actually*
   deserve management attention, nor how much each task or risk contributes to the spread.

Executives also ask probabilistic questions that a single date cannot answer: "What is the chance
we hit the deadline?", "What date should we commit to?", "Is the budget safe?"

## Decision

Keep the deterministic PERT/CPM calculation as a **baseline and cross-check**, and make a
**vectorized Monte Carlo simulation** (10,000 iterations, `seed = 42`) the basis for every
reported number:

- task durations drawn from the modified PERT-Beta distribution (lambda = 4),
- each risk in the register drawn as a Bernoulli event whose delay is itself a PERT-Beta draw,
- a full forward and backward CPM pass per iteration, so criticality is measured, not assumed,
- outputs: P10 / P50 / P85 / P95 for duration and cost, probability of meeting the deadline and
  budget, Schedule Criticality Index, and Spearman-rank tornado sensitivity.

Implementation choices that follow from this decision:

- **Vectorize over iterations, loop over tasks.** Matrices are `(tasks x iterations)`; the passes
  loop over the tens of tasks and operate on 10,000-wide vectors. A full 10,000-iteration run of
  the 24-task flagship program took about 25 ms in the development sandbox, which is what makes
  real-time dashboard toggles and per-mitigation ranking (a dozen runs) cheap.
- **Fixed seed and common random numbers.** The seed is split into independent streams for task
  durations, risks and injected tasks. Switching a mitigation on or adding a remediation task
  therefore changes only what it should; scenario deltas are not polluted by sampling noise.
- **Keep the deterministic engine** (`compute_schedule`) as the oracle: the tests recompute
  individual Monte Carlo iterations with it and require agreement.

## Evidence

Measured on the three bundled programs (10,000 iterations, seed 42, compliance remediation
excluded so the comparison is purely about the method):

| Program | Static PERT plan | P(finish <= plan), task uncertainty only | P(finish <= plan), with risk register | Simulated P50 | Simulated P85 | Simulated P95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| AI Assistant Global Rollout | 34.2 wks | 31% | 7% | 39.2 wks | 43.2 wks | 45.5 wks |
| Cross-Border Payments Platform | 59.0 wks | 29% | 5% | 66.8 wks | 72.7 wks | 76.4 wks |
| Mexico Core Banking Migration | 47.7 wks | 48% | 11% | 52.4 wks | 56.9 wks | 59.6 wks |

Reading the table: a date taken from static PERT is met only **29% to 48%** of the time even
when the risk register is ignored, and only **5% to 11%** once discrete risks are included. The
gap is largest where several parallel paths of similar length merge (the payments platform), and
smallest where one path dominates (the migration program), exactly as the merge-event argument
predicts.

The classical path variance is a reasonable estimate of spread (3.64 weeks against 3.67
simulated for the payments platform without risks) but says nothing about the *location* of the
distribution, which is where the schedule error sits.

## Consequences

**Positive**

- Commitments can be stated as a confidence level ("P85 is 72.7 weeks"), and the cost of
  moving from P50 to P85 is visible.
- Risk mitigations are valued by their measured effect on the date (some, such as RSK-02 in the
  flagship program, turn out to save almost nothing because they sit off the critical path).
- Criticality and tornado outputs point at the tasks and risks worth managing.

**Negative / costs**

- More machinery to explain than one date. The executive brief leads with the probabilities and
  keeps the method in `docs/methodology.md`.
- Results depend on the quality of the three-point estimates and the risk register; the
  simulation propagates their uncertainty, it does not create information.
- Tasks and risks are sampled **independently**. Real programs have correlated slippage (a bad
  quarter for one team often is a bad quarter for all), so tails are probably understated.

## Alternatives considered

| Option | Why not |
| --- | --- |
| Static PERT / CPM only | Biased early and silent on probability; see Evidence |
| Normal approximation of the critical path (sum of means, sum of variances) | Still ignores path merging and discrete risk; a single bell curve cannot represent the skew the simulation shows |
| Analytical methods (e.g. Clark's max approximation) | Handle merging approximately but not Bernoulli risks, criticality or arbitrary what-ifs, and are harder to audit |
| Pure-Python per-iteration loop | Same results, but about 18x slower in a quick benchmark of the flagship program (0.4 s vs 0.023 s, and that loop omitted the backward pass needed for criticality), which adds up across what-if sweeps |
| Plugging in a third-party schedule-risk package | Adds a heavy dependency and hides the model; here the model is the product |
