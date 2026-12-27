PY ?= python3

.PHONY: install demo test bench-sim bench-claude clean

install:
	$(PY) -m pip install -e ".[dev]"

## Offline demo: a simulated agent silently drops and truncates protein records; datacanary catches it
demo:
	PYTHONPATH=src $(PY) -m datacanary demo --dir demo-run

test:
	PYTHONPATH=src $(PY) -m pytest -q

## Scorer sanity check with the simulated baseline agents (no models)
bench-sim:
	$(PY) bench/run.py --agent scripted-careless --label sim-careless
	$(PY) bench/run.py --agent scripted-careful --label sim-careful

## Claude Code with your own subscription (see bench/README.md)
bench-claude:
	bench/run_claude.sh

clean:
	rm -rf demo-run .datacanary bench/runs .pytest_cache
