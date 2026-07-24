#!/usr/bin/env bash
# Run the Worker Agent locally against the real Harness MCP server.
#
# Usage:
#   export ANTHROPIC_API_KEY=sk-ant-...
#   export HARNESS_API_KEY=pat.xxxxx           # a Harness PAT/SAT
#   export HARNESS_ACCOUNT_ID=<your account id>
#   ./run-local.sh "List the pipelines in my project"
#
# This mirrors what Harness does in a pipeline: it sets PLUGIN_TASK and lets the
# agent launch harness-mcp-v2 over stdio. Requires Python 3.11+ and Node (for
# the `npx harness-mcp-v2` fallback) unless harness-mcp-v2 is already on PATH.
set -euo pipefail

TASK="${1:-Summarize what Harness tools you can call and list my projects.}"

if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
pip install --quiet --upgrade pip
pip install --quiet -r requirements.txt

export PLUGIN_TASK="$TASK"
export OUTPUT_FILE="${OUTPUT_FILE:-./output.txt}"
export LOG_FILE="${LOG_FILE:-./agent.log}"

echo "Running Worker Agent locally..."
echo "  task: $TASK"
echo "  output -> $OUTPUT_FILE, log -> $LOG_FILE"
echo
python agent/main.py
