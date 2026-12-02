"""Load and validate program definitions from YAML."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from src.models import ProgramConfig

REPO_ROOT = Path(__file__).resolve().parent.parent
PROGRAMS_DIR = REPO_ROOT / "data" / "programs"


def parse_program(raw: str | bytes, source: str = "<string>") -> ProgramConfig:
    """Parse YAML text into a validated :class:`ProgramConfig`."""
    try:
        data: Any = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ValueError(f"{source}: invalid YAML ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{source}: expected a YAML mapping at the top level")
    return ProgramConfig.model_validate(data)


def load_program(path: str | Path) -> ProgramConfig:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"program file not found: {path}")
    return parse_program(path.read_text(encoding="utf-8"), source=str(path))


def list_programs(directory: str | Path = PROGRAMS_DIR) -> list[Path]:
    """All ``*.yaml`` program files in ``directory``, sorted by name."""
    return sorted(Path(directory).glob("*.yaml"))


def with_overrides(config: ProgramConfig, **overrides: Any) -> ProgramConfig:
    """Return a re-validated copy of ``config`` with top-level fields replaced."""
    return ProgramConfig.model_validate({**config.model_dump(), **overrides})
