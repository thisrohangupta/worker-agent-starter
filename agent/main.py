"""Worker Agent entrypoint — a reference Harness Worker Agent container.

This is a *starter*: a minimal, fully-runnable example of the Harness Worker
Agent container contract. It reads a task, runs an Anthropic (Claude) agent loop
that can call Harness tools via the Harness MCP server, and writes results back
in the format Harness expects. Fork it, swap the SDK, add your own tools.

----------------------------------------------------------------------------
CONTAINER CONTRACT  (this is the reusable, language-agnostic core)
----------------------------------------------------------------------------
INPUTS (env vars — Harness CI maps a step's `with:` inputs to PLUGIN_<NAME>):
  PLUGIN_TASK / TASK          The instruction for the agent. REQUIRED.
  ANTHROPIC_API_KEY           Claude credential (from your LLM connector).
  ANTHROPIC_MODEL             Optional model override. Default: claude-opus-4-8.
  ANTHROPIC_BASE_URL          Optional gateway/proxy base URL.
  HARNESS_API_KEY             Harness PAT/SAT — used by the MCP server only.
  HARNESS_BASE_URL            Harness gateway (default https://app.harness.io).
  HARNESS_ACCOUNT_ID          Account id for scoped Harness tools.
  HARNESS_ORG_ID              Default org for scoped Harness tools (optional).
  HARNESS_PROJECT_ID          Default project for scoped Harness tools (optional).
  PLUGIN_MAX_TURNS / MAX_TURNS  Max agent<->tool iterations. Default: 25.

OUTPUTS:
  OUTPUT_FILE / PLUGIN_OUTPUT_FILE  File to write the final result text to.
  HARNESS_OUTPUT                    Harness step-output file; token/cost usage is
                                    appended as `key=value` lines (read downstream
                                    as <+steps.<id>.output.outputVariables.KEY>).
  LOG_FILE / PLUGIN_LOG_FILE        Optional JSONL trace of each step (one JSON
                                    object per line).
  stdout                            Human-readable progress; exit code 0 = success.
----------------------------------------------------------------------------

The Harness API key never leaves the container: it is held by the
`harness-mcp-v2` subprocess, which calls the Harness REST API locally. Only tool
*results* are sent to the model.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

from harness import env, mcp_launch_command, mcp_server_env

# Default to the current most capable Claude model. Override with ANTHROPIC_MODEL.
DEFAULT_MODEL = "claude-opus-4-8"
DEFAULT_MAX_TURNS = 25
# Generous ceiling; streaming (below) keeps long outputs from timing out.
MAX_TOKENS = 16000

# Rough first-party Anthropic API prices ($ per 1M tokens) for a best-effort cost
# estimate written to HARNESS_OUTPUT. Update if you use a different tier/provider.
_PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-4": (5.0, 25.0),
    "claude-sonnet": (3.0, 15.0),
    "claude-haiku": (1.0, 5.0),
    "claude-fable-5": (10.0, 50.0),
}


class Logger:
    """Writes human progress to stdout and structured JSONL to LOG_FILE."""

    def __init__(self, log_path: str) -> None:
        self._fh = open(log_path, "a", encoding="utf-8") if log_path else None

    def event(self, kind: str, message: str = "", **fields: Any) -> None:
        print(f"[{kind}] {message}".rstrip(), flush=True)
        if self._fh:
            record = {"event": kind, "message": message, **fields}
            self._fh.write(json.dumps(record, default=str) + "\n")
            self._fh.flush()

    def close(self) -> None:
        if self._fh:
            self._fh.close()


def _estimate_cost(model: str, usage: dict[str, int]) -> float | None:
    """Best-effort USD cost from accumulated token usage. Returns None if unknown."""
    for prefix, (in_price, out_price) in _PRICES.items():
        if model.startswith(prefix):
            billed_input = usage["input_tokens"] + usage["cache_creation_tokens"] + usage["cache_read_tokens"]
            return round(
                (billed_input * in_price + usage["output_tokens"] * out_price) / 1_000_000,
                6,
            )
    return None


def _write_outputs(result_text: str, model: str, usage: dict[str, int], log: Logger) -> None:
    """Emit the three output channels of the container contract."""
    output_file = env("OUTPUT_FILE")
    if output_file:
        with open(output_file, "w", encoding="utf-8") as fh:
            fh.write(result_text)
        log.event("output", f"wrote result to {output_file}")

    harness_output = os.environ.get("HARNESS_OUTPUT")
    if harness_output:
        total = sum(usage.values())
        lines = [
            f"input_tokens={usage['input_tokens']}",
            f"output_tokens={usage['output_tokens']}",
            f"cache_read_tokens={usage['cache_read_tokens']}",
            f"cache_creation_tokens={usage['cache_creation_tokens']}",
            f"total_tokens={total}",
        ]
        cost = _estimate_cost(model, usage)
        if cost is not None:
            lines.append(f"estimated_cost_usd={cost}")
        with open(harness_output, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        log.event("usage", f"total_tokens={total}", **usage)


def _mcp_result_to_text(result: Any) -> str:
    """Flatten an MCP call_tool result into text for a Claude tool_result block."""
    parts: list[str] = []
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
        else:
            parts.append(json.dumps(getattr(block, "__dict__", str(block)), default=str))
    structured = getattr(result, "structuredContent", None)
    if not parts and structured is not None:
        parts.append(json.dumps(structured, default=str))
    return "\n".join(parts) if parts else "(no content)"


async def run_agent(task: str, log: Logger) -> str:
    """Run the Claude agent loop with Harness MCP tools until it stops calling tools."""
    # Deferred imports: keep module import cheap and dependency-tolerant.
    from anthropic import AsyncAnthropic
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    model = env("ANTHROPIC_MODEL", default=DEFAULT_MODEL)
    max_turns = int(env("MAX_TURNS", default=str(DEFAULT_MAX_TURNS)))

    client = AsyncAnthropic()  # reads ANTHROPIC_API_KEY / ANTHROPIC_BASE_URL

    command, args = mcp_launch_command()
    server = StdioServerParameters(command=command, args=args, env=mcp_server_env())
    log.event("mcp", f"starting Harness MCP server: {command} {' '.join(args)}")

    usage = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
    }

    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        mcp_tools = (await session.list_tools()).tools
        tools = [
            {
                "name": t.name,
                "description": t.description or "",
                "input_schema": t.inputSchema or {"type": "object", "properties": {}},
            }
            for t in mcp_tools
        ]
        log.event("mcp", f"connected — {len(tools)} Harness tools available",
                  tools=[t["name"] for t in tools])

        messages: list[dict[str, Any]] = [{"role": "user", "content": task}]
        final_text = ""

        for turn in range(1, max_turns + 1):
            # Stream so long outputs never hit a request timeout; adaptive thinking
            # lets Claude scale its own reasoning to the task.
            async with client.messages.stream(
                model=model,
                max_tokens=MAX_TOKENS,
                thinking={"type": "adaptive"},
                tools=tools,
                messages=messages,
            ) as stream:
                response = await stream.get_final_message()

            u = response.usage
            usage["input_tokens"] += u.input_tokens
            usage["output_tokens"] += u.output_tokens
            usage["cache_read_tokens"] += getattr(u, "cache_read_input_tokens", 0) or 0
            usage["cache_creation_tokens"] += getattr(u, "cache_creation_input_tokens", 0) or 0

            # Capture the model's text this turn (skip thinking blocks for output).
            turn_text = "".join(b.text for b in response.content if b.type == "text")
            if turn_text:
                final_text = turn_text

            if response.stop_reason != "tool_use":
                log.event("done", f"stop_reason={response.stop_reason} after {turn} turn(s)")
                break

            # Preserve the FULL assistant turn (incl. thinking blocks) before
            # replying with tool results — required when thinking is enabled.
            messages.append({"role": "assistant", "content": response.content})

            tool_results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                log.event("tool_use", block.name, tool_input=block.input)
                try:
                    result = await session.call_tool(block.name, block.input or {})
                    content = _mcp_result_to_text(result)
                    is_error = bool(getattr(result, "isError", False))
                except Exception as exc:  # surface tool failures back to the model
                    content = f"Tool error: {exc}"
                    is_error = True
                    log.event("tool_error", block.name, error=str(exc))
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": content,
                    "is_error": is_error,
                })

            messages.append({"role": "user", "content": tool_results})
        else:
            log.event("warn", f"hit max_turns={max_turns} without a final answer")

    _write_outputs(final_text, model, usage, log)
    return final_text


def main() -> int:
    task = env("TASK")
    if not task:
        print("ERROR: no task provided. Set PLUGIN_TASK (or TASK).", file=sys.stderr)
        return 2

    log = Logger(env("LOG_FILE"))
    log.event("start", task[:200])
    try:
        result = asyncio.run(run_agent(task, log))
    except Exception as exc:
        log.event("fatal", str(exc))
        log.close()
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print("\n===== RESULT =====\n" + (result or "(no text output)"))
    log.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
