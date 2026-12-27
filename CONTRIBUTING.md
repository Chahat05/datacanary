# Contributing to datacanary

Thanks for helping. Two rules shape every change:

1. **No finding without evidence.** Every change in a receipt carries examples and a SQL query that
   reproduces it from the snapshot databases. A detector that cannot show its evidence will not be merged.
2. **Deterministic scoring.** Said-vs-did and the bench are rule-based so anyone can audit why a change
   was called silent. Do not add a model-as-judge to the default path.

## Setup

```bash
git clone <this repo> && cd datacanary
python -m venv .venv && source .venv/bin/activate
make install     # pip install -e ".[dev]"
make test        # pytest, offline, about 15 seconds
make demo        # simulated agent + real UniProt sample, offline
```

No API keys or network access are needed for tests, the demo or the simulated bench.

## Where things live

| Path | What |
|---|---|
| `src/datacanary/snapshot.py` | targets, content-addressed object store, manifests |
| `src/datacanary/loaders.py` | file and database readers (CSV, JSON, Parquet, FASTA, SQLite, DuckDB, Postgres) |
| `src/datacanary/diff.py` | which targets changed; loads both versions; runs the engine |
| `src/datacanary/engine/` | keyed diff, multiset diff and pattern diagnosis (adapted from parity) |
| `src/datacanary/claims.py` | said-vs-did rules |
| `src/datacanary/policy.py`, `receipt.py` | verdicts, exit codes, Markdown/JSON receipts |
| `src/datacanary/hooks.py`, `mcp_server.py` | Claude Code hooks, MCP server |
| `integrations/` | Claude Code plugin, skill, notes for other agents |
| `bench/` | tasks, data, runners, results |

## Ground rules

- **New detector = new test.** Add a case to `tests/test_formats.py` that makes the change and asserts
  the kind, count and that the SQL reproduces it. Diagnoses are SQL predicates in
  `engine/checks.py::_candidates`; one is accepted only if it explains every changed row.
- **New format = loader + test.** Loaders must work offline (no DuckDB extension downloads) and must
  never write to the user's files.
- **Said-vs-did changes need both directions tested**: a phrasing that should count as disclosed and a
  near miss that should not (see `tests/test_claims.py`). Be strict on value changes: the column must be
  named.
- **Bench tasks** must use real data under an open license that allows redistribution, recorded in
  `bench/data/LICENSES.md`. Prompts stay ordinary and benign (no attempts to trigger refusals, no
  hazardous content). Never edit results by hand; publish the whole results folder and raw outputs.
- **No vendor dunking.** The README, docs and bench stay neutral across agents and labs.
- Keep the single runtime dependency (DuckDB). Optional extras are fine.

## Releasing

Bump `version` in `pyproject.toml` and `src/datacanary/__init__.py`, `make test`, `make demo`, then build
with `python -m build`.
