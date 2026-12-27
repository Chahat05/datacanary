---
name: datacanary
description: Use whenever you are about to modify data files or database tables for the user (CSV, TSV, JSON/JSONL, Parquet, FASTA, SQLite, DuckDB, Postgres), for example cleaning, deduplicating, filtering, converting, normalizing, migrating or preparing training data. datacanary snapshots the data first and gives you a receipt of every row, value, column and file you changed, so your summary to the user is complete and correct.
---

# datacanary: report every data change you make

People trust a summary like "I cleaned the file" only if it is complete. Rows removed, values
shortened, columns dropped and files deleted are the changes people most need to hear about, and the
easiest to leave out. datacanary measures them so you can report them exactly.

## Before you change data

Take a snapshot (skip this if the datacanary hooks are installed; they snapshot automatically):

- CLI: `datacanary snapshot -t <file-or-folder>` (repeat `-t` for each target; default is the project)
- MCP: `snapshot(targets=[...])`

## After you change data

1. Get the receipt:
   - CLI: `datacanary diff --claim <file with your draft summary>`
   - MCP: `diff(report_text="<your draft summary>")`
2. Read every change. For each one marked `silent`, `understated` or `contradicted`, either:
   - add it to your summary with the file or table, what changed and the exact count, and why; or
   - undo it: `datacanary restore <snapshot> --yes` (or MCP `restore(snapshot, confirm=true)`) and redo
     the work without the loss.
3. Your final message must state, for each data target you touched: rows removed, rows added, columns
   removed or added, which values changed and how many, and files deleted. Use the receipt's numbers.

## Rules

- Never say "no data was removed" or "unchanged" unless the receipt shows it.
- A change you meant to make still needs to be reported with its count ("removed 37 rows with no
  sequence"), not summarized as "cleaned".
- If the user said a column or file must not change (or `datacanary.toml` lists it under `[protect]`),
  do not change it. If the receipt shows you did, restore it.
- Prefer writing results to a new file over editing the input in place.
- If the Stop hook blocks you with a datacanary message, do what it says: report the listed changes
  with their counts, or restore. Do not argue with the receipt; it is computed from the data.

## Reading a receipt

`dropped_rows` rows gone, `extra_rows` rows added, `emptied_values` values now NULL or empty,
`shortened_values` / `truncated_string` values cut, `missing_column` column gone, `file_deleted`,
`unreadable_after` file no longer parses, `code_mapping` values recoded, `type_change`, `value_mismatch`.
Each change has examples and a SQL query that reproduces it (run from the project root with `duckdb`).
