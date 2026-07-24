"""Direct Harness REST API client — the escape hatch.

The default way this agent reaches Harness is the **MCP server** (see
``harness.py`` + ``main.py``): the LLM calls tools, the MCP server turns them
into REST calls. That is the right surface for anything the *model* should
drive.

Use THIS module for the other case: **deterministic, non-LLM glue** where your
code — not the model — should call a specific endpoint. For example, after the
agent finishes, stamp a status, post a comment, or fetch one resource to shape
the task. It is also handy when an endpoint isn't exposed as an MCP tool yet, or
when you want a pure-Python image with no Node / ``harness-mcp-v2`` dependency.

Auth mirrors the platform convention: the Harness PAT/SAT is sent in the
``x-api-key`` header, and ``accountIdentifier`` / ``orgIdentifier`` /
``projectIdentifier`` are query params. Only depends on the stdlib, so it adds
nothing to ``requirements.txt``.

Example
-------
    from harness_rest import HarnessClient

    hc = HarnessClient()                      # reads HARNESS_* env
    pipelines = hc.get("/v1/orgs/default/projects/demo/pipelines")
    hc.post("/pipeline/api/pipelines/execution/url", json={...})
"""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlencode, urljoin
from urllib.request import Request, urlopen

from harness import env


class HarnessClient:
    """Minimal ``x-api-key`` REST client for the Harness gateway.

    Parameters default to the container-contract env vars, so inside a Worker
    Agent you can just do ``HarnessClient()``.
    """

    def __init__(
        self,
        *,
        api_key: str = "",
        base_url: str = "",
        account_id: str = "",
        org_id: str = "",
        project_id: str = "",
        timeout: float = 30.0,
    ) -> None:
        self.api_key = api_key or env("HARNESS_API_KEY", "HARNESS_TOKEN")
        if not self.api_key:
            raise RuntimeError("No Harness credential — set HARNESS_API_KEY (a PAT/SAT).")
        self.base_url = (base_url or os.environ.get("HARNESS_BASE_URL", "https://app.harness.io")).rstrip("/") + "/"
        self.account_id = account_id or os.environ.get("HARNESS_ACCOUNT_ID", "")
        self.org_id = org_id or os.environ.get("HARNESS_ORG_ID", "")
        self.project_id = project_id or os.environ.get("HARNESS_PROJECT_ID", "")
        self.timeout = timeout

    def _url(self, path: str, params: dict[str, Any] | None) -> str:
        # Harness scopes most endpoints by these query params; include whatever
        # we have unless the caller overrides them. Empty values are dropped.
        query: dict[str, Any] = {
            "accountIdentifier": self.account_id,
            "orgIdentifier": self.org_id,
            "projectIdentifier": self.project_id,
        }
        if params:
            query.update(params)
        query = {k: v for k, v in query.items() if v not in (None, "")}
        url = urljoin(self.base_url, path.lstrip("/"))
        return f"{url}?{urlencode(query)}" if query else url

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> Any:
        """Perform a request and return parsed JSON (or raw text if not JSON)."""
        data = None
        headers = {"x-api-key": self.api_key, "Accept": "application/json"}
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = Request(self._url(path, params), data=data, method=method.upper(), headers=headers)
        with urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 (trusted Harness base URL)
            body = resp.read().decode("utf-8")
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return body

    def get(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        return self.request("GET", path, params=params)

    def post(self, path: str, *, params: dict[str, Any] | None = None, json: Any = None) -> Any:
        return self.request("POST", path, params=params, json_body=json)

    def put(self, path: str, *, params: dict[str, Any] | None = None, json: Any = None) -> Any:
        return self.request("PUT", path, params=params, json_body=json)

    def delete(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        return self.request("DELETE", path, params=params)
