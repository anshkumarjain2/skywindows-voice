# deskhand: short commands for contributors. On Windows without make, run the commands directly
# (see CONTRIBUTING.md).
PY ?= python

.PHONY: help install test lint fmt dry-run run clean

help:
	@echo "make install   install deskhand and the dev tools (pytest, ruff)"
	@echo "make test      run the tests (no microphone, screen or network needed)"
	@echo "make lint      ruff check"
	@echo "make fmt       ruff format, then apply safe lint fixes"
	@echo "make dry-run   run the agent but click nothing (needs GEMINI_API_KEY)"
	@echo "make run       run the agent for real (Windows only)"
	@echo "make clean     remove caches and build output"

install:
	$(PY) -m pip install -e ".[dev]"

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check .

fmt:
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

dry-run:
	$(PY) -m deskhand --dry-run

run:
	$(PY) -m deskhand

clean:
	rm -rf build dist .pytest_cache .ruff_cache src/*.egg-info
