from __future__ import annotations

import numpy as np
import pytest

from src.dag_engine import compute_schedule
from src.models import Mitigation
from src.monte_carlo import (
    DEFAULT_N,
    DEFAULT_SEED,
    describe,
    pert_beta_params,
    run_monte_carlo,
    sample_pert,
    simulate,
    spearman_to_target,
    summarize,
)
from tests.factories import diamond, pert, program, risk, task


def fixed_program(**kw: object):
    return program(diamond(), **kw)


def uncertain_program(**kw: object):
    tasks = [
        task("A", 2, 4, 9),
        task("B", 3, 5, 8, ["A"]),
        task("C", 1, 2, 3, ["A"]),
        task("D", 1, 3, 7, ["B", "C"]),
    ]
    return program(tasks, **kw)


class TestSampling:
    def test_defaults_match_the_spec(self) -> None:
        assert DEFAULT_N == 10_000 and DEFAULT_SEED == 42
        assert run_monte_carlo(fixed_program()).n == 10_000

    def test_symmetric_pert_beta_parameters(self) -> None:
        alpha, beta = pert_beta_params(np.array([0.0]), np.array([5.0]), np.array([10.0]), 4.0)
        assert alpha[0] == pytest.approx(3.0) and beta[0] == pytest.approx(3.0)

    def test_skewed_parameters_follow_lambda(self) -> None:
        alpha, beta = pert_beta_params(np.array([0.0]), np.array([2.0]), np.array([10.0]), 4.0)
        assert alpha[0] == pytest.approx(1 + 4 * 0.2) and beta[0] == pytest.approx(1 + 4 * 0.8)

    def test_samples_stay_inside_bounds_and_match_pert_mean(self) -> None:
        rng = np.random.default_rng(0)
        est = pert(2, 5, 14)
        x = sample_pert(rng, [est], 200_000)[0]
        assert x.min() >= 2 and x.max() <= 14
        assert x.mean() == pytest.approx(est.expected, abs=0.02)

    def test_modified_pert_std_is_narrower_than_classical_range_over_six_for_lambda_4(self) -> None:
        rng = np.random.default_rng(1)
        est = pert(0, 6, 12)  # symmetric: beta(3,3) scaled -> std = 12 * sqrt(1/28)
        x = sample_pert(rng, [est], 300_000)[0]
        assert x.std() == pytest.approx(12 * np.sqrt(9 / (36 * 7)), rel=0.01)

    def test_degenerate_estimate_is_constant(self) -> None:
        x = sample_pert(np.random.default_rng(0), [pert(3)], 50)[0]
        assert np.all(x == 3.0)

    def test_larger_lambda_concentrates_mass(self) -> None:
        est = pert(0, 5, 10)
        wide = sample_pert(np.random.default_rng(2), [est], 100_000, lam=1.0)[0].std()
        tight = sample_pert(np.random.default_rng(2), [est], 100_000, lam=10.0)[0].std()
        assert tight < wide


class TestDeterminism:
    def test_same_seed_same_result(self) -> None:
        cfg = uncertain_program(risk_register=[risk("R1", 0.4, ["B"])])
        a = run_monte_carlo(cfg, n=2000)
        b = run_monte_carlo(cfg, n=2000)
        assert np.array_equal(a.project_weeks, b.project_weeks)
        assert np.array_equal(a.total_cost_usd, b.total_cost_usd)

    def test_different_seed_differs(self) -> None:
        cfg = uncertain_program()
        a = run_monte_carlo(cfg, n=2000, seed=1)
        b = run_monte_carlo(cfg, n=2000, seed=2)
        assert not np.array_equal(a.project_weeks, b.project_weeks)

    def test_shapes(self) -> None:
        cfg = uncertain_program(risk_register=[risk("R1", 0.4, ["B"]), risk("R2", 0.1, ["A", "D"])])
        run = run_monte_carlo(cfg, n=500)
        assert run.project_weeks.shape == (500,)
        assert run.base_durations.shape == (4, 500)
        assert run.risk_delay_weeks.shape == (2, 500)
        assert run.criticality_index.shape == (4,)


class TestScheduleMath:
    def test_zero_uncertainty_equals_deterministic_cpm(self) -> None:
        run = run_monte_carlo(fixed_program(), n=300)
        assert np.allclose(run.project_weeks, 8.0)
        assert list(run.criticality_index) == [1.0, 1.0, 0.0, 1.0]

    def test_matches_scalar_cpm_per_iteration(self) -> None:
        cfg = uncertain_program(risk_register=[risk("R1", 0.6, ["B", "C"])])
        run = run_monte_carlo(cfg, n=50)
        tasks = cfg.tasks
        # recompute the same iteration with the scalar engine
        expected = np.array([t.estimate.expected for t in tasks])
        weights = np.array([0.0, expected[1], expected[2], 0.0])
        weights /= weights.sum()
        for it in range(10):
            dur = run.base_durations[:, it] + weights * run.risk_delay_weeks[0, it]
            scalar = compute_schedule(tasks, durations=dict(zip(run.task_ids, dur, strict=True)))
            assert run.project_weeks[it] == pytest.approx(scalar.project_duration)

    def test_velocity_scales_task_durations(self) -> None:
        slow = run_monte_carlo(fixed_program(), n=10, velocity=0.5)
        fast = run_monte_carlo(fixed_program(), n=10, velocity=2.0)
        assert np.allclose(slow.project_weeks, 16.0)
        assert np.allclose(fast.project_weeks, 4.0)

    def test_serial_chain_is_always_critical(self) -> None:
        tasks = [task("A", 1, 2, 4), task("B", 1, 2, 4, ["A"]), task("C", 1, 2, 4, ["B"])]
        run = run_monte_carlo(program(tasks), n=500)
        assert np.all(run.criticality_index == 1.0)

    def test_dominated_parallel_branch_is_rarely_critical(self) -> None:
        tasks = [
            task("A", 1),
            task("LONG", 10, 12, 14, ["A"]),
            task("SHORT", 1, 2, 3, ["A"]),
            task("Z", 1, deps=["LONG", "SHORT"]),
        ]
        run = run_monte_carlo(program(tasks), n=2000)
        idx = dict(zip(run.task_ids, run.criticality_index, strict=True))
        assert idx["LONG"] == 1.0 and idx["SHORT"] == 0.0

    def test_project_never_shorter_than_longest_chain_minimum(self) -> None:
        run = run_monte_carlo(uncertain_program(), n=5000)
        assert run.project_weeks.min() >= 2 + 3 + 1 - 1e-9  # A.o + B.o + D.o


class TestRisks:
    def _cfg(self, p: float, **kw: object):
        return program(
            [task("A", 4), task("B", 4, deps=["A"])],
            [risk("R1", p, ["B"], impact=pert(2, 3, 5), cost=1000, **kw)],
        )

    def test_probability_zero_never_fires(self) -> None:
        run = run_monte_carlo(self._cfg(0.0), n=2000)
        assert np.all(run.project_weeks == 8.0)
        assert np.all(run.risk_delay_weeks == 0)

    def test_probability_one_always_fires(self) -> None:
        run = run_monte_carlo(self._cfg(1.0), n=2000)
        assert np.all(run.risk_delay_weeks >= 2) and np.all(run.project_weeks > 10 - 1e-9)

    def test_empirical_frequency_matches_probability(self) -> None:
        run = run_monte_carlo(self._cfg(0.3), n=50_000)
        assert (run.risk_delay_weeks[0] > 0).mean() == pytest.approx(0.3, abs=0.01)

    def test_delay_is_split_across_affected_tasks_without_loss(self) -> None:
        cfg = program(
            [task("A", 2), task("B", 6)],
            [risk("R1", 1.0, ["A", "B"], impact=pert(4))],
        )
        run = run_monte_carlo(cfg, n=10)
        # B gets 6/8 of the 4-week delay and is the longest path: 6 + 3 = 9
        assert np.allclose(run.project_weeks, 9.0)

    def test_unknown_task_reference_is_rejected(self) -> None:
        cfg = program([task("A", 1)], [risk("R1", 0.5, ["GHOST"])])
        with pytest.raises(ValueError, match="GHOST"):
            run_monte_carlo(cfg, n=10)

    def test_cycle_is_rejected_by_the_simulator(self) -> None:
        from src.dag_engine import CircularDependencyError

        cfg = program([task("A", 1, deps=["B"]), task("B", 1, deps=["A"])])
        with pytest.raises(CircularDependencyError):
            run_monte_carlo(cfg, n=10)


class TestMitigations:
    MITIGATION = Mitigation(
        name="m", cost_usd=5000, probability_reduction=0.6, impact_reduction=0.3
    )

    def _cfg(self):
        return program(
            [task("A", 4), task("B", 4, deps=["A"])],
            [risk("R1", 0.5, ["B"], impact=pert(2, 4, 8), cost=10_000, mitigation=self.MITIGATION)],
        )

    def test_mitigation_never_makes_any_single_iteration_worse(self) -> None:
        base = run_monte_carlo(self._cfg(), n=5000)
        mit = run_monte_carlo(self._cfg(), n=5000, active_mitigations=["R1"])
        assert np.all(mit.project_weeks <= base.project_weeks + 1e-9)
        assert mit.project_weeks.mean() < base.project_weeks.mean()

    def test_mitigation_cost_is_certain_and_added(self) -> None:
        mit = run_monte_carlo(self._cfg(), n=100, active_mitigations=["R1"])
        assert mit.mitigation_cost_usd == 5000
        assert mit.active_mitigations == ("R1",)

    def test_effective_probability_is_reduced(self) -> None:
        mit = run_monte_carlo(self._cfg(), n=50_000, active_mitigations=["R1"])
        assert (mit.risk_delay_weeks[0] > 0).mean() == pytest.approx(0.5 * 0.4, abs=0.01)

    def test_unknown_mitigation_id(self) -> None:
        with pytest.raises(ValueError, match="NOPE"):
            run_monte_carlo(self._cfg(), n=10, active_mitigations=["NOPE"])

    def test_risk_without_mitigation_ignores_the_toggle(self) -> None:
        cfg = program([task("A", 4)], [risk("R1", 0.5, ["A"])])
        a = run_monte_carlo(cfg, n=500)
        b = run_monte_carlo(cfg, n=500, active_mitigations=["R1"])
        assert np.array_equal(a.project_weeks, b.project_weeks) and b.mitigation_cost_usd == 0

    def test_common_random_numbers_for_extra_tasks(self) -> None:
        cfg = uncertain_program()
        plain = run_monte_carlo(cfg, n=1000)
        with_extra = run_monte_carlo(cfg, n=1000, extra_tasks=[task("X", 1, 2, 3, ["D"])])
        assert np.array_equal(plain.base_durations, with_extra.base_durations[:4])
        assert np.all(with_extra.project_weeks > plain.project_weeks)


class TestCost:
    def test_cost_without_risks_is_duration_times_burn(self) -> None:
        run = run_monte_carlo(fixed_program(), n=10, burn_rate_usd=250_000)
        assert np.allclose(run.total_cost_usd, 8 * 250_000)

    def test_fixed_risk_costs_are_added_when_risks_fire(self) -> None:
        cfg = program([task("A", 5)], [risk("R1", 1.0, ["A"], impact=pert(0), cost=40_000)])
        run = run_monte_carlo(cfg, n=10, burn_rate_usd=1000)
        assert np.allclose(run.total_cost_usd, 40_000 + 5 * 1000)

    def test_extra_fixed_cost_is_included(self) -> None:
        run = run_monte_carlo(fixed_program(), n=10, burn_rate_usd=0, extra_fixed_cost_usd=777)
        assert np.allclose(run.total_cost_usd, 777)

    def test_negative_burn_rejected(self) -> None:
        with pytest.raises(ValueError):
            run_monte_carlo(fixed_program(), n=10, burn_rate_usd=-1)


class TestSummary:
    def test_percentiles_are_ordered_and_probabilities_consistent(self) -> None:
        cfg = uncertain_program(
            risk_register=[risk("R1", 0.4, ["B"], cost=20_000)], target_deadline_weeks=12.0
        )
        run, s = simulate(cfg, n=5000)
        w = s.completion_weeks
        assert w.p10 <= w.p50 <= w.p85 <= w.p95
        assert s.probability_meet_deadline == pytest.approx((run.project_weeks <= 12.0).mean())
        assert s.probability_within_budget == pytest.approx(
            (run.total_cost_usd <= cfg.approved_budget_usd).mean()
        )
        assert s.probability_meet_both <= min(
            s.probability_meet_deadline, s.probability_within_budget
        )
        assert s.deterministic_critical_path[0] == "A"

    def test_describe_matches_numpy(self) -> None:
        x = np.random.default_rng(3).normal(10, 2, 5000)
        d = describe(x)
        assert d.p50 == pytest.approx(np.percentile(x, 50))
        assert d.p85 == pytest.approx(np.percentile(x, 85))
        assert d.mean == pytest.approx(x.mean())

    def test_summary_round_trips_through_json(self) -> None:
        from src.models import SimulationSummary

        _, s = simulate(uncertain_program(), n=500)
        assert SimulationSummary.model_validate_json(s.model_dump_json()) == s

    def test_deterministic_duration_accounts_for_velocity(self) -> None:
        run = run_monte_carlo(fixed_program(), n=10, velocity=2.0)
        assert summarize(fixed_program(), run).deterministic_duration_weeks == pytest.approx(4.0)


class TestTornado:
    def test_dominant_uncertain_task_ranks_first(self) -> None:
        tasks = [
            task("WIDE", 1, 5, 30),
            task("TIGHT", 4, 4.1, 4.2, ["WIDE"]),
            task("OTHER", 3, 3.05, 3.1, ["WIDE"]),
        ]
        _, s = simulate(program(tasks), n=5000)
        assert s.tornado[0].driver_id == "WIDE"
        assert s.tornado[0].spearman_rho > 0.9

    def test_zero_variance_drivers_get_zero_not_nan(self) -> None:
        _, s = simulate(program(diamond(), [risk("R1", 0.0, ["A"])]), n=200, top_n=10)
        assert all(np.isfinite(d.spearman_rho) for d in s.tornado)
        assert all(d.spearman_rho == 0 for d in s.tornado)

    def test_risk_with_larger_expected_impact_ranks_above_a_small_one(self) -> None:
        cfg = program(
            [task("A", 5), task("B", 5)],
            [
                risk("BIG", 0.5, ["A"], impact=pert(6, 8, 10)),
                risk("SMALL", 0.5, ["B"], impact=pert(0.1, 0.2, 0.3)),
            ],
        )
        _, s = simulate(cfg, n=5000)
        order = [d.driver_id for d in s.tornado]
        assert order.index("BIG") < order.index("SMALL")

    def test_spearman_matches_scipy(self) -> None:
        stats = pytest.importorskip("scipy.stats")
        rng = np.random.default_rng(4)
        target = rng.normal(size=400)
        matrix = np.vstack(
            [
                target**3 + rng.normal(size=400) * 0.1,
                rng.normal(size=400),
                np.round(rng.normal(size=400)),
            ]
        )
        ours = spearman_to_target(matrix, target)
        for row, rho in zip(matrix, ours, strict=True):
            assert rho == pytest.approx(stats.spearmanr(row, target).statistic, abs=1e-9)

    def test_monotone_relation_gives_one(self) -> None:
        x = np.arange(100.0)
        assert spearman_to_target(np.vstack([np.exp(x / 20)]), x)[0] == pytest.approx(1.0)
        assert spearman_to_target(np.vstack([-x]), x)[0] == pytest.approx(-1.0)
