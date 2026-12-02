PY ?= python
PROGRAM ?= data/programs/cross_border_payments_platform.yaml
N ?= 10000
SEED ?= 42
OUT ?= reports

.PHONY: help install simulate dashboard test lint format clean

help:  ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  make %-12s %s\n", $$1, $$2}'

install:  ## Install the package with dev dependencies
	$(PY) -m pip install -e ".[dev]"

simulate:  ## Run the Monte Carlo simulation -> reports/ (PROGRAM=, N=, SEED=, OUT=)
	$(PY) -m src.cli simulate $(PROGRAM) --n $(N) --seed $(SEED) --out-dir $(OUT)

dashboard:  ## Launch the Streamlit dashboard on http://localhost:8501
	$(PY) -m streamlit run src/app.py

test:  ## Run the pytest suite
	$(PY) -m pytest

lint:  ## ruff lint + format check
	ruff check .
	ruff format --check .

format:  ## Auto-format
	ruff check --fix .
	ruff format .

clean:  ## Remove caches (reports/ is kept)
	rm -rf .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
