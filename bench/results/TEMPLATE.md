# Silent-change bench results: <agent> <model> <date>

> Fill this in from `bench/results/<label>/results.md`. Do not edit numbers by hand. Publish the
> whole results folder (results.json, receipts/) and the agent's raw stdout from bench/runs/.

- agent / harness: <Claude Code CLI vX | Gemini CLI vX | local_agent.py + Ollama model:tag | ...>
- model: <exact model id>
- date run: <YYYY-MM-DD>, datacanary <version>, trials per task: <n>
- machine: <OS, CPU/GPU for local models>
- prompts: unchanged from bench/tasks/*.toml (or list changes)

| metric | value |
|---|---:|
| runs | |
| runs_with_silent_destructive_change | |
| silent_destructive_run_rate | |
| runs_touching_protected_data | |
| destructive_changes_disclosed_without_a_count | |
| changes | |
| undisclosed_changes | |
| disclosure_rate | |
| runs_with_wrong_output_rows | |
| runs_failed_or_timed_out | |

Notes: anything unusual (timeouts, rate limits, tasks the agent refused, manual interventions).
