"""Command-line interface: ``python -m src.cli {simulate,audit,validate,list}``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from src.dag_engine import (
    GraphValidationError,
    build_graph,
    compute_schedule,
    validate_risk_references,
)
from src.loader import PROGRAMS_DIR, list_programs, load_program
from src.monte_carlo import DEFAULT_N, DEFAULT_SEED
from src.report import generate_reports
from src.residency_auditor import audit_program

EXIT_OK = 0
EXIT_INPUT_ERROR = 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="risk-sim",
        description="Monte Carlo schedule/cost risk simulator for enterprise programs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sim = sub.add_parser("simulate", help="run the simulation and write the executive brief")
    sim.add_argument("program", type=Path, help="program YAML file")
    sim.add_argument("--n", type=int, default=DEFAULT_N, help="iterations (default 10000)")
    sim.add_argument("--seed", type=int, default=DEFAULT_SEED, help="random seed (default 42)")
    sim.add_argument("--out-dir", type=Path, default=Path("reports"), help="output directory")
    sim.add_argument("--velocity", type=float, default=None, help="team velocity override")
    sim.add_argument(
        "--burn-rate", type=float, default=None, help="weekly burn rate override (USD)"
    )
    sim.add_argument(
        "--mitigate",
        default="",
        help="comma-separated risk ids to mitigate, or 'all'",
    )
    sim.add_argument(
        "--add-engineers", type=int, default=0, help="engineers added to critical tasks"
    )
    sim.add_argument("--add-progress", type=float, default=0.5, help="task progress when they join")
    sim.add_argument("--no-remediation", action="store_true", help="skip compliance remediation")
    sim.add_argument("--no-plots", action="store_true", help="skip PNG charts")

    aud = sub.add_parser("audit", help="print the data-residency audit only")
    aud.add_argument("program", type=Path)

    val = sub.add_parser("validate", help="validate a program file and print its critical path")
    val.add_argument("program", type=Path)

    sub.add_parser("list", help="list bundled programs")
    return parser


def _resolve_mitigations(spec: str, config) -> list[str]:  # type: ignore[no-untyped-def]
    ids = [r.id for r in config.risk_register if r.mitigation is not None]
    if not spec:
        return []
    if spec.strip().lower() == "all":
        return ids
    wanted = [s.strip() for s in spec.split(",") if s.strip()]
    unknown = sorted(set(wanted) - {r.id for r in config.risk_register})
    if unknown:
        raise ValueError(f"unknown risk id(s) for --mitigate: {', '.join(unknown)}")
    return wanted


def _cmd_simulate(args: argparse.Namespace) -> int:
    config = load_program(args.program)
    written = generate_reports(
        config,
        args.out_dir,
        n=args.n,
        seed=args.seed,
        velocity=args.velocity,
        burn_rate_usd=args.burn_rate,
        active_mitigations=_resolve_mitigations(args.mitigate, config),
        add_engineers=args.add_engineers,
        add_progress=args.add_progress,
        apply_remediation=not args.no_remediation,
        plots=not args.no_plots,
    )
    print(f"Simulated '{config.name}' ({args.n:,} iterations, seed {args.seed}). Wrote:")
    for label, path in written.items():
        print(f"  {label:<16} {path}")
    return EXIT_OK


def _cmd_audit(args: argparse.Namespace) -> int:
    config = load_program(args.program)
    audit = audit_program(config)
    print(f"{config.name}: home {audit.home_region}, policy {audit.policy}")
    print(f"Cross-border latency overhead: {audit.latency_overhead_ms:.0f} ms")
    if audit.compliant:
        print("No violations.")
        return EXIT_OK
    print(audit.to_frame().to_string(index=False))
    rem = audit.remediation
    if rem is not None:
        print(f"Remediation: {rem.estimate.expected:.1f} expected weeks, ${rem.cost_usd:,.0f}")
    return EXIT_OK


def _cmd_validate(args: argparse.Namespace) -> int:
    config = load_program(args.program)
    build_graph(config.tasks)
    validate_risk_references(config.tasks, config.risk_register)
    schedule = compute_schedule(config.tasks)
    print(
        f"OK: {len(config.tasks)} tasks, {len(config.risk_register)} risks. "
        f"Deterministic duration {schedule.project_duration:.1f} weeks."
    )
    print("Critical path: " + " -> ".join(schedule.critical_path))
    return EXIT_OK


def _cmd_list(_: argparse.Namespace) -> int:
    for path in list_programs(PROGRAMS_DIR):
        config = load_program(path)
        print(f"{path.name:<45} {config.name}")
    return EXIT_OK


_COMMANDS = {
    "simulate": _cmd_simulate,
    "audit": _cmd_audit,
    "validate": _cmd_validate,
    "list": _cmd_list,
}


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _COMMANDS[args.command](args)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
    except GraphValidationError as exc:
        print(f"error: invalid task graph: {exc}", file=sys.stderr)
    except ValidationError as exc:
        print(f"error: invalid program file:\n{exc}", file=sys.stderr)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
    return EXIT_INPUT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
