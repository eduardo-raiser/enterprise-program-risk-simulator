from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.cli import EXIT_INPUT_ERROR, EXIT_OK, main
from src.models import SimulationSummary

REPO = Path(__file__).resolve().parent.parent
GOOD = """
name: Tiny
region: US-EAST
target_deadline_weeks: 12
approved_budget_usd: 1000000
weekly_burn_rate_usd: 50000
architecture_constraints: {handles_pii: false, storage_region: US-EAST}
tasks:
  - {id: A, name: First, estimate: {optimistic: 1, most_likely: 2, pessimistic: 4}}
  - id: B
    name: Second
    depends_on: [A]
    estimate: {optimistic: 2, most_likely: 3, pessimistic: 6}
risk_register:
  - id: R1
    name: Slip
    probability: 0.4
    affected_tasks: [B]
    schedule_impact_weeks: {optimistic: 1, most_likely: 2, pessimistic: 4}
    mitigation: {name: Fix early, cost_usd: 1000, probability_reduction: 0.5}
"""


@pytest.fixture
def tiny(tmp_path: Path) -> Path:
    path = tmp_path / "tiny.yaml"
    path.write_text(GOOD)
    return path


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "bad.yaml"
    path.write_text(text)
    return path


class TestSimulateCommand:
    def test_writes_every_deliverable(self, tiny: Path, tmp_path: Path, capsys) -> None:
        out = tmp_path / "out"
        assert main(["simulate", str(tiny), "--n", "500", "--out-dir", str(out)]) == EXIT_OK
        for name in (
            "executive_risk_brief.md",
            "s_curve.png",
            "tornado.png",
            "simulation_summary.json",
        ):
            assert (out / name).is_file(), name
        assert "executive_risk_brief.md" in capsys.readouterr().out

    def test_pngs_are_real_images(self, tiny: Path, tmp_path: Path) -> None:
        main(["simulate", str(tiny), "--n", "300", "--out-dir", str(tmp_path)])
        assert (tmp_path / "s_curve.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    def test_brief_has_the_executive_sections(self, tiny: Path, tmp_path: Path) -> None:
        main(["simulate", str(tiny), "--n", "500", "--out-dir", str(tmp_path)])
        brief = (tmp_path / "executive_risk_brief.md").read_text()
        for heading in (
            "# Executive risk brief: Tiny",
            "## Bottom line",
            "## Critical path",
            "## What drives schedule risk",
            "## Cross-border architecture",
        ):
            assert heading in brief
        assert "![Schedule S-curve](s_curve.png)" in brief

    def test_summary_json_is_valid_and_complete(self, tiny: Path, tmp_path: Path) -> None:
        main(["simulate", str(tiny), "--n", "500", "--out-dir", str(tmp_path)])
        summary = SimulationSummary.model_validate_json(
            (tmp_path / "simulation_summary.json").read_text()
        )
        assert summary.n_simulations == 500 and summary.seed == 42
        assert set(summary.criticality_index) == {"A", "B"}

    def test_same_seed_gives_byte_identical_output(self, tiny: Path, tmp_path: Path) -> None:
        a, b = tmp_path / "a", tmp_path / "b"
        main(["simulate", str(tiny), "--n", "400", "--out-dir", str(a), "--no-plots"])
        main(["simulate", str(tiny), "--n", "400", "--out-dir", str(b), "--no-plots"])
        assert (a / "simulation_summary.json").read_text() == (
            b / "simulation_summary.json"
        ).read_text()
        assert (a / "executive_risk_brief.md").read_text() == (
            b / "executive_risk_brief.md"
        ).read_text()

    def test_seed_changes_the_numbers(self, tiny: Path, tmp_path: Path) -> None:
        main(
            [
                "simulate",
                str(tiny),
                "--n",
                "400",
                "--seed",
                "1",
                "--out-dir",
                str(tmp_path / "a"),
                "--no-plots",
            ]
        )
        main(
            [
                "simulate",
                str(tiny),
                "--n",
                "400",
                "--seed",
                "2",
                "--out-dir",
                str(tmp_path / "b"),
                "--no-plots",
            ]
        )
        a = json.loads((tmp_path / "a" / "simulation_summary.json").read_text())
        b = json.loads((tmp_path / "b" / "simulation_summary.json").read_text())
        assert a["completion_weeks"]["p50"] != b["completion_weeks"]["p50"]

    def test_no_plots_flag(self, tiny: Path, tmp_path: Path) -> None:
        main(["simulate", str(tiny), "--n", "300", "--out-dir", str(tmp_path), "--no-plots"])
        assert not list(tmp_path.glob("*.png"))
        assert "![" not in (tmp_path / "executive_risk_brief.md").read_text()

    def test_mitigate_all_records_active_mitigations(self, tiny: Path, tmp_path: Path) -> None:
        main(
            [
                "simulate",
                str(tiny),
                "--n",
                "300",
                "--out-dir",
                str(tmp_path),
                "--mitigate",
                "all",
                "--no-plots",
            ]
        )
        data = json.loads((tmp_path / "simulation_summary.json").read_text())
        assert data["active_mitigations"] == ["R1"] and data["mitigation_cost_usd"] == 1000

    def test_unknown_mitigation_is_a_clean_error(self, tiny: Path, tmp_path: Path, capsys) -> None:
        code = main(
            ["simulate", str(tiny), "--n", "100", "--out-dir", str(tmp_path), "--mitigate", "R9"]
        )
        assert code == EXIT_INPUT_ERROR and "R9" in capsys.readouterr().err

    def test_velocity_and_burn_overrides(self, tiny: Path, tmp_path: Path) -> None:
        main(
            [
                "simulate",
                str(tiny),
                "--n",
                "300",
                "--out-dir",
                str(tmp_path),
                "--velocity",
                "2",
                "--burn-rate",
                "1",
                "--no-plots",
            ]
        )
        data = json.loads((tmp_path / "simulation_summary.json").read_text())
        assert data["velocity"] == 2 and data["weekly_burn_rate_usd"] == 1

    def test_flagship_end_to_end(self, flagship_path: Path, tmp_path: Path) -> None:
        assert (
            main(["simulate", str(flagship_path), "--n", "1000", "--out-dir", str(tmp_path)])
            == EXIT_OK
        )
        brief = (tmp_path / "executive_risk_brief.md").read_text()
        assert "violation(s)" in brief and "CMP-REM" in brief and "Brooks" in brief
        assert (tmp_path / "s_curve_mitigation_comparison.png").is_file()


class TestInvalidInput:
    def test_circular_dependency_message(self, tmp_path: Path, capsys) -> None:
        bad = GOOD.replace("- {id: A, name: First,", "- {id: A, depends_on: [B], name: First,")
        assert main(["validate", str(write(tmp_path, bad))]) == EXIT_INPUT_ERROR
        err = capsys.readouterr().err
        assert "Circular dependency detected" in err and "A" in err and "B" in err

    def test_missing_task_id_message(self, tmp_path: Path, capsys) -> None:
        bad = GOOD.replace("depends_on: [A]", "depends_on: [A, GHOST]")
        assert main(["validate", str(write(tmp_path, bad))]) == EXIT_INPUT_ERROR
        assert "GHOST" in capsys.readouterr().err

    def test_risk_pointing_at_unknown_task(self, tmp_path: Path, capsys) -> None:
        bad = GOOD.replace("affected_tasks: [B]", "affected_tasks: [NOPE]")
        assert main(["validate", str(write(tmp_path, bad))]) == EXIT_INPUT_ERROR
        assert "NOPE" in capsys.readouterr().err

    def test_pert_ordering_violation(self, tmp_path: Path, capsys) -> None:
        bad = GOOD.replace("optimistic: 1, most_likely: 2", "optimistic: 5, most_likely: 2", 1)
        assert bad != GOOD
        assert main(["validate", str(write(tmp_path, bad))]) == EXIT_INPUT_ERROR
        assert "optimistic <= most_likely <= pessimistic" in capsys.readouterr().err

    def test_probability_out_of_range(self, tmp_path: Path, capsys) -> None:
        bad = GOOD.replace("probability: 0.4", "probability: 1.4")
        assert (
            main(["simulate", str(write(tmp_path, bad)), "--out-dir", str(tmp_path / "o")])
            == EXIT_INPUT_ERROR
        )
        assert "probability" in capsys.readouterr().err

    def test_missing_file(self, tmp_path: Path, capsys) -> None:
        assert main(["simulate", str(tmp_path / "nope.yaml")]) == EXIT_INPUT_ERROR
        assert "not found" in capsys.readouterr().err

    def test_failed_run_writes_nothing(self, tmp_path: Path) -> None:
        bad = GOOD.replace("depends_on: [A]", "depends_on: [A, GHOST]")
        out = tmp_path / "o"
        main(["simulate", str(write(tmp_path, bad)), "--out-dir", str(out)])
        assert not out.exists() or not any(out.iterdir())


class TestOtherCommands:
    def test_validate_prints_critical_path(self, tiny: Path, capsys) -> None:
        assert main(["validate", str(tiny)]) == EXIT_OK
        out = capsys.readouterr().out
        assert "OK: 2 tasks, 1 risks" in out and "A -> B" in out

    def test_list_shows_bundled_programs(self, capsys) -> None:
        assert main(["list"]) == EXIT_OK
        out = capsys.readouterr().out
        assert "Cross-Border Payments Platform" in out and "Mexico Core Banking Migration" in out

    def test_audit_reports_violations(self, flagship_path: Path, capsys) -> None:
        assert main(["audit", str(flagship_path)]) == EXIT_OK
        out = capsys.readouterr().out
        assert "PII_STORAGE_OUTSIDE_HOME_REGION" in out and "Remediation" in out

    def test_audit_clean_program(self, tiny: Path, capsys) -> None:
        main(["audit", str(tiny)])
        assert "No violations" in capsys.readouterr().out


def test_module_entry_point_runs_as_a_subprocess() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "src.cli", "list"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0 and "Cross-Border" in proc.stdout


def test_missing_subcommand_exits_nonzero() -> None:
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code != 0
