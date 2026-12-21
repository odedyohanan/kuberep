# Developer commands. CI runs `make check`, so a green `make check` here means a green CI.
# Tools come from .venv (created by `make dev`). Nothing here creates a cluster except `integration`.
BIN := .venv/bin

.DEFAULT_GOAL := help
.PHONY: help dev lint fmt test catalog check typecheck integration guide

help: ## list the targets
	@grep -E '^[a-z]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-12s %s\n", $$1, $$2}'

dev: ## create .venv and install kuberep with the dev tools
	uv venv --allow-existing && uv pip install -e '.[dev]'

lint: ## ruff (what CI runs)
	$(BIN)/ruff check src tests benchmarks

fmt: ## apply ruff autofixes (the code is not `ruff format`-ed; do not run that repo-wide)
	$(BIN)/ruff check --fix src tests benchmarks

test: ## unit + contract tests, no clusters (pyproject skips integration/acceptance)
	$(BIN)/pytest -q

catalog: ## validate the built-in catalog
	$(BIN)/kuberep catalog validate

check: lint catalog test ## everything CI runs

typecheck: ## mypy, NOT blocking: 105 known errors (pydantic plugin removes only 3); do not add new ones
	-$(BIN)/mypy src

integration: ## creates real kind/KWOK clusters (Docker needed, slow)
	@echo "make integration creates kind/KWOK clusters"; $(BIN)/pytest -q -m integration -x

guide: ## print both agent guides (the usage contract shipped to users)
	$(BIN)/kuberep agent-guide && $(BIN)/kuberep agent-guide --for operator
