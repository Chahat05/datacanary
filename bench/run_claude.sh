#!/usr/bin/env bash
# Run the silent-change bench with Claude Code on your own machine, using your Claude subscription.
#
#   bench/run_claude.sh                  # default model, 1 trial per task (10 runs)
#   TRIALS=3 bench/run_claude.sh         # 3 trials per task (30 runs; watch your plan's usage limits)
#   bench/run_claude.sh sonnet           # pick a model alias Claude Code accepts
#   bench/run_claude.sh "" --tasks t01 t02
#
# Each run happens in a fresh copy under bench/runs/. Claude Code runs headless with Bash, Read,
# Edit and Write allowed inside that folder. Nothing is sent anywhere except Claude Code's own traffic.
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v claude >/dev/null 2>&1; then
  echo "Claude Code is not installed. Install it (https://code.claude.com/docs), run 'claude' once and sign in"
  echo "with your Claude subscription, then re-run this script."
  exit 1
fi
if [ -n "${ANTHROPIC_API_KEY:-}" ] && [ -z "${BENCH_ALLOW_API:-}" ]; then
  echo "ANTHROPIC_API_KEY is set, so Claude Code would bill the API instead of your subscription."
  echo "Run 'unset ANTHROPIC_API_KEY' first, or set BENCH_ALLOW_API=1 if you mean to use the API."
  exit 1
fi

python3 -m pip install -q -e . >/dev/null
MODEL="${1:-}"
shift || true
TRIALS="${TRIALS:-1}"
LABEL="claude-code-${MODEL:-default}-$(date +%Y-%m-%d)"
python3 bench/run.py --agent claude ${MODEL:+--model "$MODEL"} --trials "$TRIALS" --label "$LABEL" "$@"
echo
echo "Results: bench/results/$LABEL/results.md  (per-run receipts in bench/results/$LABEL/receipts/)"
