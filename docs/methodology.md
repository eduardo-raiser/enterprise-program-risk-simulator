# Methodology

This document states the model exactly as implemented, with its assumptions and limits. Section
numbers match the order in which the pipeline runs: validate, schedule, simulate, audit, size.

## 1. Inputs

A program (`data/programs/*.yaml`, validated by `src/models.py`) contains a task network, a
risk register, an architecture description, and a few scalars (deadline, budget, weekly burn rate,
team size, team velocity, size in KSLOC). Every three-point estimate must satisfy

$$O \le M \le P, \qquad 0 \le p \le 1 \text{ for every probability.}$$

Unknown YAML keys, NaN, infinities and negative durations are rejected at load time.

## 2. Graph validation and deterministic schedule (`src/dag_engine.py`)

Tasks form a `networkx.DiGraph` with an edge from each dependency to its dependent. Validation
raises a precise error for a duplicate id, a dependency or risk target that does not exist
(naming both ids), or a cycle (naming the cycle). Topological order uses a lexicographic
tie-break, so it is deterministic.

**PERT expected duration.**

$$\mu = \frac{O + 4M + P}{6}, \qquad \sigma = \frac{P - O}{6}$$

**Critical path method.** With durations $d_i$ and predecessor set $\mathrm{pred}(i)$:

$$ES_i = \max_{j \in \mathrm{pred}(i)} EF_j \;(0 \text{ if none}), \qquad EF_i = ES_i + d_i$$

$$LF_i = \min_{k \in \mathrm{succ}(i)} LS_k \;(\text{project end if none}), \qquad LS_i = LF_i - d_i$$

$$\text{total float}_i = LS_i - ES_i$$

A task is critical when its total float is zero (within $10^{-9}$ relative tolerance). The reported
critical path is one start-to-finish chain of zero-float tasks, chosen lexicographically on
ties; `critical_tasks` is the full zero-float set.

## 3. Monte Carlo engine (`src/monte_carlo.py`)

Defaults: $N = 10{,}000$ iterations, `seed = 42`, $\lambda = 4$.

### 3.1 Task durations: modified PERT-Beta

For a task with $O < P$, draw $X \sim \mathrm{Beta}(\alpha, \beta)$ with

$$\alpha = 1 + \lambda \frac{M - O}{P - O}, \qquad \beta = 1 + \lambda \frac{P - M}{P - O}$$

and set $d = O + X (P - O)$. The mean and variance are

$$E[d] = \frac{O + \lambda M + P}{\lambda + 2}, \qquad \operatorname{Var}[d] = \frac{(E[d] - O)(P - E[d])}{\lambda + 3}$$

For $\lambda = 4$ the mean is the classical PERT $\mu$. If $O = P$ the task is a constant. Durations
are then divided by the team velocity $v$ (velocity 1.25 shortens every task by 20%).

### 3.2 Risk shocks

For each risk $r$ with probability $p_r$, an independent $U_r \sim \mathrm{Uniform}(0, 1)$ decides
occurrence ($U_r < p_r$) and an independent PERT-Beta draw gives the delay $D_r$ in weeks.
The delay is **split across the affected tasks in proportion to their expected duration**:

$$d_i \leftarrow d_i + \sum_{r} w_{r,i}\, \mathbb{1}[U_r < p_r]\, D_r, \qquad w_{r,i} = \frac{\mu_i}{\sum_{k \in A_r} \mu_k}\ \text{for } i \in A_r$$

where $A_r$ is the affected-task set. A risk on several tasks therefore lengthens the work in
proportion to where it lands, and a risk that lands on a non-critical task may cost nothing.
Risk delays are calendar events and are **not** divided by velocity.

**Mitigations.** An active mitigation changes the risk to
$p_r' = p_r (1 - \text{probability\_reduction})$ and $D_r' = D_r (1 - \text{impact\_reduction})$,
and adds its cost once (a certain cost, whether or not the risk would have occurred).

### 3.3 Schedule and cost per iteration

A forward pass gives the project duration $T = \max_{\text{sinks}} EF$ for every iteration at once
(vectorized over iterations, a loop over tasks in topological order). A backward pass gives total
float per task per iteration. Then:

$$\text{cost} = \underbrace{\sum_r c_r \mathbb{1}[U_r < p_r]}_{\text{fixed risk costs}} + \text{mitigation spend} + \text{remediation cost} + T \cdot b$$

where $c_r$ is the risk's cost impact and $b$ the weekly burn rate.

### 3.4 Outputs

- **Percentiles** P10, P50, P85, P95 of $T$ and of cost (linear interpolation, `numpy.percentile`).
- **Probabilities** $P(T \le \text{deadline})$, $P(\text{cost} \le \text{budget})$ and their joint
  probability, as simple frequencies over the $N$ iterations.
- **Schedule Criticality Index** of task $i$: the fraction of iterations in which total float
  is zero.
- **Tornado sensitivity.** For each task, the Spearman rank correlation between that task's sampled
  duration (before risk shocks) and $T$; for each risk, between its realized delay (zero when it
  did not occur) and $T$:

  $$\rho_S = \operatorname{corr}\big(\operatorname{rank}(x), \operatorname{rank}(T)\big)$$

  Average ranks resolve ties (a risk's delay is exactly zero in most iterations). A driver with no
  variance gets $\rho = 0$. Correlating with $T$ or with delay $T - T_{\text{plan}}$ is the same
  thing, because subtracting a constant does not change ranks.

### 3.5 Random streams and common random numbers

`SeedSequence(seed)` is split into three independent child streams: base task durations,
risk draws, and durations of injected tasks. Consequences:

- identical seed, identical output, on any machine with the same NumPy version;
- switching a mitigation on keeps every uniform draw identical and only moves the thresholds,
  so per iteration the mitigated project is never later than the baseline (tested);
- injecting a remediation task leaves every other task's draws unchanged.

## 4. Cross-border residency audit (`src/residency_auditor.py`)

**Latency.** Let $h$ be the home region, $S$ the storage region, $c$ the cross-region calls per
request and $R(a,b)$ the round-trip time (0 within a region). The overhead is

$$\max_{p \in \text{processing regions}} \Big[ R(h, p) + c \cdot R(p, S) \Big] \text{ ms}$$

with the home region used when no processing region is listed. The round-trip matrix is a
planning assumption: `US-EAST` to `CA-CENTRAL` 18 ms, `US-EAST` to `MX-CENTRAL` 62 ms,
`CA-CENTRAL` to `MX-CENTRAL` 78 ms.

**Violations** (severity depends on the declared policy; see ADR 002 for the table).

**Remediation task.** With findings sorted by expected duration, the injected task `CMP-REM` has,
for each of $O$, $M$ and $P$:

$$\text{lead} + 0.35 \sum_{\text{other findings}} \text{finding}$$

and a fixed cost computed the same way. It depends on every sink of the task graph, so it extends
the critical path by its own sampled duration. The simulator treats it like any other task.

## 5. COCOMO II and Brooks's Law (`src/cocomo.py`)

**Effort and schedule** (Post-Architecture, COCOMO II.2000 constants
$A = 2.94,\ B = 0.91,\ C = 3.67,\ D = 0.28$):

$$E = B + 0.01 \sum_{j=1}^{5} SF_j, \qquad PM = A \cdot \mathrm{KSLOC}^{E} \prod_{i=1}^{16} EM_i$$

$$F = D + 0.2 (E - B), \qquad TDEV = C \cdot PM^{F}, \qquad \text{average team} = PM / TDEV$$

Unspecified drivers are Nominal. The optimal team size is the rounded average team, never below 1.
The required-schedule multiplier SCED is applied only when comparing against a plan: with
$r = \text{plan duration} / TDEV$, the multiplier is interpolated through $(0.75, 1.43)$,
$(0.85, 1.14)$, $(1.0, 1.00)$; below $r = 0.75$ COCOMO II calls the plan infeasible. COCOMO II
sizes the software build only; governance, compliance and rollout work is outside its scope.

**Brooks's Law.** For a team of $m$ the effective capacity is

$$P(n) = n - \varepsilon \frac{n (n - 1)}{2}, \qquad \varepsilon = 0.02$$

Adding $a$ engineers when $R$ weeks of work remain (outstanding work $W = R \cdot P(m)$) gives
$n = m + a$. During a ramp-up of $\tau = 4$ weeks the new hires produce nothing and each consumes
$\mu = 0.4$ of an existing engineer's time, so ramp-up capacity is

$$P_{\text{ramp}} = \max\big(P(n) - a(1 + \mu),\ 0.1\big)$$

and the remaining time is $\tau + (W - P_{\text{ramp}}\,\tau) / P(n)$ (or $W / P_{\text{ramp}}$ if the
work finishes during ramp-up). The "naive" expectation is $R \cdot m / n$. The **Brooks penalty** is
adjusted minus naive; the **net effect** is adjusted minus the plan ($R$). The pipeline can apply
this to every critical-path task (scaling its estimate by the resulting duration factor) to
show what late staffing does to the whole distribution.

Parameters $\varepsilon$, $\tau$ and $\mu$ are defaults, not measurements.

## 6. Confidence rating

The brief rates delivery confidence from the joint probability of meeting the deadline and the
budget: **HIGH** at 70% or more, **MODERATE** from 40% to 70%, **LOW** below 40%. The thresholds are
a convention, not a statistical property; change them in `src/report.py`.

## 7. Assumptions and limitations

1. **Independence.** Task durations and risk occurrences are sampled independently. Real slippage
   is correlated (shared teams, shared vendors, shared leadership), so the true spread is
   probably wider than reported, especially in the tails.
2. **No resource constraints.** The network assumes people are available when a task becomes
   ready. Resource-levelling would lengthen parallel-heavy plans.
3. **Delays are additive and allocated by expected duration.** This is a modelling choice; real
   risks may stall a single task entirely.
4. **Burn rate is deterministic.** Cost uncertainty comes from duration and from risk events,
   not from price variation.
5. **Velocity scales work, not risks**, and costs nothing by itself; use the burn-rate slider to
   price a larger team.
6. **Estimates are inputs.** The simulation propagates the uncertainty it is given; biased
   three-point estimates (a common failure) give a biased answer.
7. **Residency rules and latency figures are simplified** (ADR 002), and remediation is modelled
   as a late serial phase.
8. **Sample outputs** in `reports/` come from fictional programs and illustrative numbers.
