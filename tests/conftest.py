from __future__ import annotations

from pathlib import Path

import pytest

from src.loader import PROGRAMS_DIR, list_programs

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def program_paths() -> list[Path]:
    return list_programs(PROGRAMS_DIR)


@pytest.fixture(scope="session")
def flagship_path() -> Path:
    return PROGRAMS_DIR / "cross_border_payments_platform.yaml"
