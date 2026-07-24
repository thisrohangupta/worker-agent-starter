"""Harness integration helpers for a Worker Agent container.

A Worker Agent talks to the Harness platform through the **Harness MCP server**
(`harness-mcp-v2`). This module owns two small, self-contained concerns:

1. Reading the container contract (env vars) the way Harness CI delivers it.
2. Launching / connecting to `harness-mcp-v2` over stdio so your agent's LLM
   can call Harness tools (`harness_list`, `harness_get`, `harness_search`, ...).

Nothing here is Anthropic-specific — it is the reusable "how do I reach Harness"
layer. Swap the LLM in ``main.py`` and this file stays exactly the same.
"""

from __future__ import annotations

import os
import shutil


def env(*names: str, default: str = "") -> str:
    """Read an env var, checking the ``PLUGIN_`` prefix first.

    Harness CI maps a step's ``with:`` inputs to ``PLUGIN_<UPPERCASE>`` env
    vars, so ``with: { task: "..." }`` arrives as ``PLUGIN_TASK``. This helper
    lets the same code run both inside a Harness pipeline (``PLUGIN_TASK``) and
    locally (``TASK``) — the plugin form wins when both are present.

    >>> env("TASK")            # returns PLUGIN_TASK if set, else TASK, else ""
    >>> env("API_KEY", "TOKEN")  # first non-empty of PLUGIN_API_KEY, API_KEY,
    ...                          # PLUGIN_TOKEN, TOKEN
    """
    for name in names:
        for key in (f"PLUGIN_{name}", name):
            value = os.environ.get(key)
            if value:
                return value
    return default


def mcp_server_env() -> dict[str, str]:
    """Build the environment `harness-mcp-v2` reads to authenticate to Harness.

    The MCP server subprocess — NOT your LLM — is what holds the Harness API
    key and calls the Harness REST API. Your agent only ever sees tool *results*.

    Recognized variables (see the README "Container contract" table):
      HARNESS_API_KEY / HARNESS_TOKEN  — Harness PAT/SAT (required)
      HARNESS_BASE_URL                 — gateway URL (default app.harness.io)
      HARNESS_ACCOUNT_ID               — account identifier
      HARNESS_DEFAULT_ORG_ID           — default org for scoped tools
      HARNESS_DEFAULT_PROJECT_ID       — default project for scoped tools
    """
    api_key = env("HARNESS_API_KEY", "HARNESS_TOKEN")
    if not api_key:
        raise RuntimeError(
            "No Harness credential found. Set HARNESS_API_KEY (a Harness PAT/SAT) "
            "so the Harness MCP server can authenticate to the platform."
        )

    base_url = os.environ.get("HARNESS_BASE_URL", "https://app.harness.io").rstrip("/")

    server_env: dict[str, str] = {
        # Inherit PATH etc. so `npx` / `node` resolve inside the container.
        **os.environ,
        "HARNESS_API_KEY": api_key,
        "HARNESS_BASE_URL": base_url,
    }

    # harness-mcp-v2 rejects a non-https base URL unless HARNESS_ALLOW_HTTP=true.
    # A plaintext base URL only happens for local/dev gateways.
    if base_url.startswith("http://"):
        server_env["HARNESS_ALLOW_HTTP"] = "true"

    for src, dst in (
        ("HARNESS_ACCOUNT_ID", "HARNESS_ACCOUNT_ID"),
        ("HARNESS_ORG_ID", "HARNESS_DEFAULT_ORG_ID"),
        ("HARNESS_PROJECT_ID", "HARNESS_DEFAULT_PROJECT_ID"),
    ):
        value = os.environ.get(src)
        if value:
            server_env[dst] = value

    return server_env


def mcp_launch_command() -> tuple[str, list[str]]:
    """Resolve how to start `harness-mcp-v2` over stdio.

    Order of preference:
      1. ``HARNESS_MCP_COMMAND`` / ``HARNESS_MCP_ARGS`` explicit override
         (``HARNESS_MCP_ARGS`` is whitespace-split).
      2. A ``harness-mcp-v2`` binary already on PATH (baked into the image) →
         ``harness-mcp-v2 stdio``. Preferred in CI: no network fetch at runtime.
      3. ``npx -y harness-mcp-v2 stdio`` fallback (requires Node + network).
    """
    override = os.environ.get("HARNESS_MCP_COMMAND")
    if override:
        args = os.environ.get("HARNESS_MCP_ARGS", "").split()
        return override, args

    binary = shutil.which("harness-mcp-v2")
    if binary:
        return binary, ["stdio"]

    return "npx", ["-y", "harness-mcp-v2", "stdio"]
