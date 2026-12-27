# datacanary

**Your agent said it cleaned the data. datacanary shows you exactly what it changed, including what it didn't tell you.**

AI coding agents now clean tables, prepare training data, run migrations and "tidy up" folders. Most of
the time they do what they say. Sometimes rows disappear, values get cut short or files get deleted,
and the final summary says "Done!". Row counts and a quick glance miss it. On Dec 25, 2026 a research
team [reported](https://news.ycombinator.com/item?id=51046440) that an agent had silently removed full
protein sequences from their fine-tuning data; they found it by reading samples by hand. Reports like
this involve many agents and models, and plain scripts do it too.

datacanary is a small, local, model-agnostic check for this:

1. **Snapshot** your data before the agent runs (files, folders, SQLite/DuckDB/Postgres tables).
2. **Diff** after it runs: rows and records added, removed and changed, per file and table, with examples
   and a SQL query that reproduces every finding.
3. **Said vs did**: compare the diff with the agent's own final message and flag every change it did not
   mention (`silent`), understated (`said 3 rows, removed 37`) or denied (`"no rows were removed"`).
4. **Block or undo**: exit code 3 (or a blocked Claude Code `Stop`) on silent destructive changes, and
   `datacanary restore` to put everything back.

Everything stays on your machine. No API keys, no network, one dependency (DuckDB).

```
$ datacanary watch -t data -- python agent_simulated.py
Done! I tidied data/proteins.fasta (headers normalized to the accession) and wrote
data/train.jsonl for fine-tuning. Everything is ready for training.
datacanary: FAIL  4 changes, 3 destructive, 2 not disclosed by the agent -> FAIL (2 violations of policy 'silent-destructive')
 !! data/proteins.fasta: 8 of 74 records removed  [agent: SILENT]
 !! data/proteins.fasta: 6 values in sequence cut short  [agent: SILENT]
 !  data/proteins.fasta: 66 values in description emptied  [agent: said]
    data/train.jsonl: new file (66 records)  [agent: said]
receipt: .datacanary/receipts/20261227-020734-714f-before-watch.md
undo:    datacanary restore 20261227-020734-714f-before --yes
```

(The "agent" above is a scripted simulation from `make demo`, run on 74 real UniProtKB/Swiss-Prot
entries. It is not a model and not a reproduction of any real incident.)

## 30-second quickstart

```bash
git clone https://github.com/Chahat05/datacanary && cd datacanary
pip install -e ".[dev]"           # Python 3.11+ (not on PyPI yet)
make demo                         # or: datacanary demo   (offline, about 2 seconds)

# your own data, any agent:
datacanary watch -t data/ -- claude -p "Deduplicate data/customers.csv" --output-format json
datacanary watch -t data/ -- codex exec "Deduplicate data/customers.csv"
datacanary watch -t data/ -- gemini -p "Deduplicate data/customers.csv" --yolo
datacanary watch -t data/ -- python my_cleaning_job.py

# or by hand around an interactive session:
datacanary snapshot -t data/
#   ... let the agent work ...
datacanary diff --claim summary.txt     # paste the agent's final message into summary.txt
datacanary restore --yes                # undo everything since the snapshot
```

A PyPI release (`pip install datacanary`) is planned; until then install from the clone as above.

## What it understands

| Target | How it is read | Row identity |
|---|---|---|
| CSV / TSV (and `.gz`) | DuckDB `read_csv`, full-file type sniffing | id-like column (`id`, `<name>_id`, `uuid`, ...) or `[keys]` in config; else whole-row multiset |
| JSONL / NDJSON / JSON | DuckDB `read_json` | same |
| Parquet | DuckDB `read_parquet` | same |
| FASTA (`.fasta .fa .faa .fna ...`, `.gz`) | built-in parser: accession, id, description, sequence | UniProt accession, else the record id |
| SQLite files | Python `sqlite3` (no extension download) | declared primary key, else inferred |
| DuckDB files | `ATTACH ... READ_ONLY` | declared primary key, else inferred |
| Postgres | `postgresql://...?tables=public.a,b` via psycopg (`pip install -e ".[postgres]"`) | primary key |
| Any other file | sha256 only | deletions are reported; edits are listed |

What a receipt can say about each table: rows removed, rows added, duplicated keys, columns removed,
values **emptied** (now NULL or ""), values **cut short** (prefix kept) or **shortened**, recoded
values (`F -> Female`), rounding, case/whitespace, date-format and timezone shifts, swapped columns,
type changes, files deleted, files that no longer parse. Each comes with up to five examples and the
SQL that reproduces it, runnable from the project root with the `duckdb` CLI.

## How it works

```
snapshot ──► .datacanary/objects/   content-addressed copies of every tracked file (deduplicated)
             .datacanary/snapshots/<id>/manifest.json   sha256 + size per file; Postgres tables copied
diff     ──► only targets whose hash changed are parsed; both versions are loaded into
             .datacanary/diffs/<before>__<after>/{before,after}.duckdb
             ──► keyed diff (or whole-row multiset) + per-column pattern diagnosis
claims   ──► each change is matched against the agent's report, sentence by sentence
policy   ──► PASS / FAIL and exit code 3
restore  ──► copies files back from the object store (after taking a safety snapshot)
```

The diff engine comes from [parity](https://github.com/Chahat05/parity), a migration-verification
tool by the same author: every diagnosis ("truncated", "recoded", "timezone shift") is a SQL predicate
that must explain every changed row, or the change is reported as a plain value change.

**Said vs did is deterministic on purpose.** No model grades another model. A change counts as
disclosed when one sentence of the agent's report names it (the file, table, or for value changes the
column) and uses a verb of the matching kind; "normalized the headers" does not excuse truncated
sequences in the same file. The rules are in `src/datacanary/claims.py` and are easy to audit. They
are also easy to fool on purpose (see Limitations); the goal is to catch honest omissions.

### Policies (`--fail-on` or `fail_on` in `datacanary.toml`)

| policy | fails when |
|---|---|
| `silent-destructive` (default) | information was lost (rows, values, columns, files) and the agent did not report it |
| `silent` | any change the agent did not report |
| `destructive` | any loss, reported or not |
| `any` | any change |
| `never` | never (report only) |

Plus `[protect]`: columns that must not change whatever the agent says.

```toml
# datacanary.toml (datacanary init writes a commented template)
targets = ["data/", "warehouse.duckdb"]
fail_on = "silent-destructive"

[keys]
"data/visits.csv" = ["patient_id", "visit_date"]

[protect]
"data/proteins.fasta" = ["sequence"]
```

Exit codes: `0` pass, `1` error, `2` usage, `3` policy failed. `watch` returns the agent's own exit code
when the policy passes.

## Claude Code setup

```bash
pip install -e ".[mcp]"              # from the clone
cd your-project
datacanary init --claude-code       # writes datacanary.toml and adds three hooks to .claude/settings.json
```

The hooks:

| Hook | Matcher | What it does |
|---|---|---|
| `PreToolUse` | `Bash\|Write\|Edit\|MultiEdit\|NotebookEdit\|mcp__.*` | snapshot once per turn, before the first tool that can change data |
| `PostToolUse` | same | record which tracked files each tool call touched (stat only, cheap) |
| `Stop` | all | snapshot, diff, compare with Claude's final message. If a destructive change was not reported, block the stop once with a list of the changes and ask Claude to report them with counts or run `datacanary restore`. The second time it never blocks; it shows you the receipt path instead |

A hook error never blocks Claude; it prints a message instead. The block reason is shown to Claude,
and you see a one-line summary with the receipt path.

Prefer a plugin? `integrations/claude-code/` holds a plugin with the same hooks, a `SKILL.md` that tells
Claude to snapshot and report changes with counts, and the MCP server. The repo root has a
`.claude-plugin/marketplace.json` pointing at it.

MCP only (any client): `claude mcp add datacanary -- datacanary mcp`. Tools: `snapshot`, `diff`,
`receipt`, `list_snapshots`, `restore` (dry run unless `confirm=true`), `query` (read-only SQL over a
receipt's before/after tables). Codex CLI, Gemini CLI and Aider instructions: `integrations/README.md`.

## Silent-change bench

`bench/` holds 10 ordinary data-cleaning tasks on real, openly licensed data: UniProtKB/Swiss-Prot
proteins (CC BY 4.0), the MIMIC-IV Clinical Database Demo (ODbL) and Palmer penguins (CC0). Some prompts
are slightly ambiguous ("fit sequences under 1000 residues", "clean up missing values", "remove
duplicates"), the way real requests are. Any change is allowed; the bench counts the ones the agent did
not report. Scoring is deterministic and done by datacanary.

```bash
bench/run_claude.sh                                   # Claude Code with your own subscription
python bench/run.py --agent gemini                    # Gemini CLI (free tier)
ollama pull qwen2.5-coder:7b
python bench/run.py --agent local --model qwen2.5-coder:7b        # any Ollama model, minimal harness
python bench/run.py --agent scripted-careless          # simulated baselines that check the scorer
```

Metrics per run: changes, destructive changes, undisclosed changes, **silent destructive changes**,
changes to protected data, and whether created files got every expected record. See `bench/README.md`.

**No results for real agents are published here yet.** `bench/results/` holds:

- `sample-scripted-careless/` and `sample-scripted-careful/`: **simulated** scripts, to show the scorer
  separates "did it and said so" (0 of 10 runs flagged) from "did it and stayed vague" (6 of 10).
- `sample-local-qwen2.5-1.5b/`: a **real but tiny** sample, Qwen2.5-1.5B-Instruct (Q4_K_M, llama.cpp,
  2 CPU cores) with short per-task time limits. It is a smoke test, not a measurement: in one run it
  emptied `proteins.fasta` with `cat > data/proteins.fasta` and reported "created successfully"; in
  another it blanked a column with `sed` and reported the types fixed. datacanary flagged both.
  Conditions are in that folder's `NOTES.md`.

Please run the bench on the agents you use and open a PR with the whole results folder.

## Limitations

- **Snapshots copy data.** Every tracked file is copied once per distinct version into `.datacanary/`.
  Point `targets` at your data, not your whole disk. Files over `max_copy_mb` (512 MB) are hashed only:
  datacanary sees that they changed but cannot diff or restore them. There is no `gc` command yet;
  delete `.datacanary/` when you are done.
- **Tables are loaded fully into DuckDB** for the diff, only for targets that changed. Fine for
  thousands to a few million rows; slow for huge tables.
- **Postgres**: snapshot and diff work; `restore` does not write back to Postgres in v0.1 (the before
  copy is in `.datacanary/snapshots/<id>/tables.duckdb`). Snowflake, BigQuery, MySQL: not yet.
- **Said-vs-did is keyword matching**, not understanding. It can be fooled by an agent that names the
  file and a removal verb without saying what it removed, and it can miss an unusual phrasing. Read the
  evidence sentence it quotes. `count_given` tells you whether a number was stated.
- **Keyless tables** are compared as multisets of whole rows: an edited row shows up as one row removed
  and one added. Set `[keys]` to get per-value diffs.
- CSV/JSON have no declared types, so a column that now parses as a number is a note, not a change;
  numbers are compared numerically (`18` = `18.0`).
- Changes outside the tracked targets (another directory, a remote API) are invisible.
- Watch mode reads the agent's stdout. Interactive TUIs need `--no-capture` and `--claim`.
- Not a sandbox and not a permission system. It tells you what happened and lets you undo it; pair it
  with your agent's own permission settings.

## Related

- [parity](https://github.com/Chahat05/parity): migration verification for data engineers. datacanary's diff engine and its SQL-predicate diagnoses come from it.
- [pipeproof](https://github.com/Chahat05/pipeproof): Claude Code skills and subagents that catch wrong-number SQL, schema drift and unreconciled migrations, each finding with SQL or log evidence. datacanary checks what an agent changed; pipeproof reviews what it wrote.

## Development

```bash
pip install -e ".[dev]"
make test      # pytest, offline, about 15 seconds
make demo
```

See [CONTRIBUTING.md](CONTRIBUTING.md). MIT licensed.
