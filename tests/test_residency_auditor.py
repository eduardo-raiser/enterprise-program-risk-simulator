from __future__ import annotations

import pytest

from src.loader import load_program
from src.models import REGIONS
from src.residency_auditor import (
    OVERLAP_FACTOR,
    REMEDIATION_COST,
    REMEDIATION_TASK_ID,
    RTT_MS,
    audit_program,
    estimate_latency,
    rtt_ms,
)
from tests.factories import architecture, diamond, program


def codes(result) -> set[str]:
    return {v.code for v in result.violations}


class TestViolations:
    def test_pii_stored_outside_home_under_strict_isolation_is_critical(self) -> None:
        cfg = program(
            diamond(),
            region="CA-CENTRAL",
            arch=architecture(handles_pii=True, storage_region="US-EAST"),
        )
        res = audit_program(cfg)
        assert not res.compliant
        assert "PII_STORAGE_OUTSIDE_HOME_REGION" in codes(res)
        assert res.worst_severity == "CRITICAL"

    def test_pii_stored_at_home_is_compliant(self) -> None:
        cfg = program(
            diamond(),
            region="CA-CENTRAL",
            arch=architecture(
                handles_pii=True, storage_region="CA-CENTRAL", processing_regions=["CA-CENTRAL"]
            ),
        )
        res = audit_program(cfg)
        assert res.compliant and res.remediation is None and res.worst_severity is None

    def test_non_pii_data_may_live_anywhere(self) -> None:
        cfg = program(
            diamond(),
            region="CA-CENTRAL",
            arch=architecture(handles_pii=False, storage_region="MX-CENTRAL"),
        )
        assert audit_program(cfg).compliant

    def test_unrestricted_policy_allows_cross_border_pii(self) -> None:
        cfg = program(
            diamond(),
            region="CA-CENTRAL",
            arch=architecture(
                handles_pii=True, residency_policy="UNRESTRICTED", storage_region="US-EAST"
            ),
        )
        assert audit_program(cfg).compliant

    def test_controlled_transfer_is_flagged_but_only_medium(self) -> None:
        cfg = program(
            diamond(),
            region="MX-CENTRAL",
            arch=architecture(
                handles_pii=True, residency_policy="CONTROLLED_TRANSFER", storage_region="US-EAST"
            ),
        )
        res = audit_program(cfg)
        assert res.worst_severity == "MEDIUM"

    def test_processing_and_replication_outside_home_are_separate_findings(self) -> None:
        cfg = program(
            diamond(),
            region="CA-CENTRAL",
            arch=architecture(
                handles_pii=True,
                storage_region="CA-CENTRAL",
                processing_regions=["CA-CENTRAL", "US-EAST"],
                replication_regions=["MX-CENTRAL"],
            ),
        )
        assert codes(audit_program(cfg)) == {
            "PII_PROCESSING_OUTSIDE_HOME_REGION",
            "PII_REPLICATION_OUTSIDE_HOME_REGION",
        }

    def test_latency_budget_violation(self) -> None:
        cfg = program(
            diamond(),
            region="US-EAST",
            arch=architecture(
                storage_region="MX-CENTRAL",
                processing_regions=["US-EAST"],
                cross_region_calls_per_request=3,
                max_cross_region_latency_ms=100,
            ),
        )
        res = audit_program(cfg)
        assert res.latency_overhead_ms == pytest.approx(
            3 * RTT_MS[frozenset({"US-EAST", "MX-CENTRAL"})]
        )
        assert "LATENCY_BUDGET_EXCEEDED" in codes(res)

    def test_latency_within_budget_is_not_flagged(self) -> None:
        cfg = program(
            diamond(),
            arch=architecture(storage_region="CA-CENTRAL", max_cross_region_latency_ms=500),
        )
        assert "LATENCY_BUDGET_EXCEEDED" not in codes(audit_program(cfg))

    def test_frame_is_sorted_most_severe_first(self) -> None:
        cfg = program(
            diamond(),
            region="CA-CENTRAL",
            arch=architecture(
                handles_pii=True,
                storage_region="US-EAST",
                processing_regions=["US-EAST"],
            ),
        )
        severities = list(audit_program(cfg).to_frame()["severity"])
        assert severities[0] == "CRITICAL"

    def test_compliant_frame_is_empty_with_columns(self) -> None:
        frame = audit_program(program(diamond())).to_frame()
        assert frame.empty and "severity" in frame.columns


class TestLatency:
    def test_matrix_covers_every_pair_symmetrically(self) -> None:
        for a in REGIONS:
            assert rtt_ms(a, a) == 0
            for b in REGIONS:
                assert rtt_ms(a, b) == rtt_ms(b, a)
                if a != b:
                    assert rtt_ms(a, b) > 0

    def test_geography_is_plausible(self) -> None:
        assert rtt_ms("US-EAST", "CA-CENTRAL") < rtt_ms("US-EAST", "MX-CENTRAL")

    def test_unknown_region(self) -> None:
        with pytest.raises(ValueError, match="unknown region"):
            rtt_ms("US-EAST", "EU-WEST")

    def test_overhead_formula(self) -> None:
        arch = architecture(
            storage_region="US-EAST",
            processing_regions=["CA-CENTRAL"],
            cross_region_calls_per_request=4,
        )
        overhead, legs = estimate_latency("CA-CENTRAL", arch)
        assert overhead == pytest.approx(4 * 18)
        assert legs[-1][:2] == ("CA-CENTRAL", "US-EAST")

    def test_user_hop_is_added_when_processing_is_remote(self) -> None:
        arch = architecture(
            storage_region="MX-CENTRAL",
            processing_regions=["MX-CENTRAL"],
            cross_region_calls_per_request=2,
        )
        overhead, _ = estimate_latency("US-EAST", arch)
        assert overhead == pytest.approx(62)  # one user hop; data is co-located with processing

    def test_worst_processing_region_wins(self) -> None:
        arch = architecture(
            storage_region="US-EAST",
            processing_regions=["US-EAST", "MX-CENTRAL"],
            cross_region_calls_per_request=1,
        )
        overhead, _ = estimate_latency("US-EAST", arch)
        assert overhead == pytest.approx(62 + 62)

    def test_no_processing_regions_defaults_to_home(self) -> None:
        overhead, _ = estimate_latency("US-EAST", architecture(storage_region="US-EAST"))
        assert overhead == 0


class TestRemediationInjection:
    def _violating(self, **arch_kw: object):
        return program(
            diamond(),
            region="CA-CENTRAL",
            arch=architecture(handles_pii=True, storage_region="US-EAST", **arch_kw),
        )

    def test_remediation_task_runs_after_every_sink(self) -> None:
        cfg = program(
            [
                *diamond(),
            ],
            region="CA-CENTRAL",
            arch=architecture(handles_pii=True, storage_region="US-EAST"),
        )
        rem = audit_program(cfg).remediation
        assert rem is not None and rem.task.id == REMEDIATION_TASK_ID
        assert rem.task.depends_on == ["D"]
        assert rem.cost_usd > 0 and rem.estimate.expected > 0

    def test_single_critical_finding_uses_the_table_value(self) -> None:
        rem = audit_program(self._violating()).remediation
        base, cost = REMEDIATION_COST["CRITICAL"]
        assert rem is not None
        assert rem.estimate.most_likely == pytest.approx(base.most_likely)
        assert rem.cost_usd == pytest.approx(cost)

    def test_more_findings_cost_more_but_less_than_the_straight_sum(self) -> None:
        one = audit_program(self._violating()).remediation
        three = audit_program(
            self._violating(processing_regions=["US-EAST"], replication_regions=["US-EAST"])
        ).remediation
        assert one is not None and three is not None
        assert three.estimate.expected > one.estimate.expected
        lead_cost = REMEDIATION_COST["CRITICAL"][1]
        high_cost = REMEDIATION_COST["HIGH"][1]
        assert three.cost_usd == pytest.approx(lead_cost + OVERLAP_FACTOR * 2 * high_cost)

    def test_bundled_flagship_is_flagged_and_others_are_not_critical(
        self, flagship_path, program_paths
    ) -> None:
        flagship = audit_program(load_program(flagship_path))
        assert flagship.worst_severity == "CRITICAL" and flagship.remediation is not None
        for path in program_paths:
            if path != flagship_path:
                assert audit_program(load_program(path)).worst_severity in (None, "MEDIUM")
