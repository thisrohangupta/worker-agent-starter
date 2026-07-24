# Harness Worker Agent Starter

Build your own **AI Worker Agent** as a container, publish it to your own
registry, and run it inside a Harness pipeline via the **Worker Agents** feature
(the `type: Agent` step).

Think of this the way you'd think of a [Drone
plugin](https://docs.drone.io/plugins/tutorials/golang/): a container with a
well-defined env-var contract. Harness passes inputs in as environment
variables, your container does the work, and you read results back out of a
couple of files. You own the container — use **any** AI SDK inside it. This
starter ships a working example built on the **Anthropic (Claude) SDK** talking
to the **Harness MCP server**, but the contract is language- and
SDK-agnostic.

```
        Harness Pipeline                     Your Worker Agent container
   ┌───────────────────────┐            ┌──────────────────────────────────┐
   │  step: type: Agent    │  PLUGIN_*  │  agent/main.py                    │
   │  agentSettings:       │  ───────▶  │    reads PLUGIN_TASK              │
   │    llmConnector       │   env      │    runs your AI SDK loop          │
   │    mcpConnectors      │            │    calls Harness tools via MCP    │
   └───────────────────────┘            │      (harness-mcp-v2 subprocess)  │
             ▲                          │    writes OUTPUT_FILE / usage     │
             │   OUTPUT_FILE            └──────────────────────────────────┘
             └───────  HARNESS_OUTPUT (tokens, cost) ◀───────┘
```

## What's in here

| Path | Purpose |
|---|---|
| `agent/main.py` | Reference agent: Anthropic SDK loop that reads the task, calls Harness tools, writes outputs. **This is what you customize.** |
| `agent/harness.py` | Reusable Harness glue: env-var contract reader + Harness MCP server launcher. SDK-agnostic. |
| `agent/harness_rest.py` | Optional direct Harness REST client (`x-api-key`) for deterministic, non-LLM calls. Stdlib-only. |
| `Dockerfile` | Builds the container (`python:3.12-slim` + bundled `harness-mcp-v2`). |
| `requirements.txt` | Python deps (`anthropic`, `mcp`). Swap the SDK freely. |
| `run-local.sh` | Run and debug the agent on your laptop before publishing. |
| `.github/workflows/build-publish.yml` | CI to build + push the image to your registry. |
| `examples/pipeline.yaml` | A Harness pipeline with a `type: Agent` step. |
| `examples/agent-definition.yaml` | The Harness Agent that binds a name to your image. |

## The container contract

This is the entire interface between Harness and your container. Match it and
your agent works; the language and AI SDK inside are up to you.

### Inputs (environment variables)

Harness CI maps a step's `with:` inputs to `PLUGIN_<NAME>` env vars, so
`with: { task: "..." }` arrives as `PLUGIN_TASK`. The helper `env()` in
`agent/harness.py` checks the `PLUGIN_` form first, then the bare name — so the
same code runs in a pipeline and locally.

| Env var | Set by | Meaning |
|---|---|---|
| `PLUGIN_TASK` / `TASK` | the step's `task` input | The instruction for the agent. **Required.** |
| `ANTHROPIC_API_KEY` | your **LLM connector** | Claude credential. (Use your SDK's own var if not Anthropic.) |
| `ANTHROPIC_MODEL` | optional | Model override. Default `claude-opus-4-8`. |
| `ANTHROPIC_BASE_URL` | optional | Gateway/proxy base URL for the LLM. |
| `HARNESS_API_KEY` | your **MCP connector** | Harness PAT/SAT. Held by the MCP server only. |
| `HARNESS_BASE_URL` | platform | Harness gateway. Default `https://app.harness.io`. |
| `HARNESS_ACCOUNT_ID` | platform | Account id for scoped Harness tools. |
| `HARNESS_ORG_ID` / `HARNESS_PROJECT_ID` | optional | Default scope for Harness tools. |
| `PLUGIN_MAX_TURNS` / `MAX_TURNS` | optional | Max agent↔tool iterations. Default `25`. |

### Outputs

| Channel | Meaning |
|---|---|
| `OUTPUT_FILE` / `PLUGIN_OUTPUT_FILE` | The agent writes its final result text here. |
| `HARNESS_OUTPUT` | Harness step-output file. The agent appends `key=value` usage lines (`input_tokens`, `output_tokens`, `total_tokens`, `estimated_cost_usd`, …), readable downstream as `<+steps.<id>.output.outputVariables.total_tokens>`. |
| `LOG_FILE` / `PLUGIN_LOG_FILE` | Optional JSONL trace, one event per line. |
| exit code | `0` success, non-zero fails the step. |

> **Security note.** The Harness API key is used **only** by the
> `harness-mcp-v2` subprocess inside your container, which calls the Harness
> REST API locally. The AI model sees tool *results*, never the key.

## How Harness reaches the platform: the Harness MCP server

Instead of hand-writing Harness REST calls, this starter points the agent at the
**Harness MCP server** (`harness-mcp-v2`). It exposes Harness capabilities as
tools the model can call — `harness_list`, `harness_get`, `harness_search`,
`harness_create`, `harness_diagnose`, and more. `agent/harness.py` launches it
over stdio and authenticates it with `HARNESS_API_KEY`; `agent/main.py` lists
its tools and hands them to Claude. Add other MCP servers the same way (extra
`mcpConnectors` in the step) to give your agent more tools.

## MCP vs. the REST API — which should I use?

`harness-mcp-v2` *is* a wrapper over the Harness REST API — a tool call becomes
a REST call inside the MCP server. So REST always runs underneath; the only
question is which surface **your code** talks to.

| Use **MCP** (default) when… | Use **REST** (`agent/harness_rest.py`) when… |
|---|---|
| The **model** should decide what to do | **Your code** makes a fixed, deterministic call |
| You want tool schemas maintained for you and kept in sync | You need an endpoint MCP doesn't expose yet |
| You want the PAT held outside the model | You want a **pure-Python image** (no Node / `harness-mcp-v2`) |

Typical pattern: let the agent do its reasoning through MCP tools, then use the
REST client for deterministic glue around it — e.g. stamp a status or post a
comment after the agent finishes:

```python
from harness_rest import HarnessClient

hc = HarnessClient()  # reads HARNESS_API_KEY / HARNESS_BASE_URL / HARNESS_ACCOUNT_ID
pipelines = hc.get("/v1/orgs/default/projects/demo/pipelines")
```

`harness_rest.py` uses only the Python stdlib, so it adds nothing to
`requirements.txt`. If you go REST-only, you can drop the Node/`harness-mcp-v2`
lines from the `Dockerfile` for a smaller image.

## Quick start

### 1. Run it locally

```bash
export ANTHROPIC_API_KEY=sk-ant-...
export HARNESS_API_KEY=pat.xxxxx          # a Harness PAT/SAT
export HARNESS_ACCOUNT_ID=<your account id>
export HARNESS_ORG_ID=<org>               # optional, scopes the tools
export HARNESS_PROJECT_ID=<project>       # optional

./run-local.sh "List the pipelines in my project and summarize their stages."
```

You'll see the MCP server start, the tools it exposes, each tool call, and the
final answer. Result text lands in `./output.txt`, a JSONL trace in `./agent.log`.

### 2. Build the image

```bash
docker build -t <your-registry>/worker-agent:latest .
```

Smoke-test it boots:

```bash
docker run --rm --entrypoint python <your-registry>/worker-agent:latest \
  -c "import agent.main; print('ok')"
```

Or run the whole agent in the container:

```bash
docker run --rm \
  -e ANTHROPIC_API_KEY -e HARNESS_API_KEY -e HARNESS_ACCOUNT_ID \
  -e PLUGIN_TASK="List my projects" \
  <your-registry>/worker-agent:latest
```

### 3. Publish to your registry

Push manually:

```bash
docker push <your-registry>/worker-agent:latest
```

…or let CI do it. `.github/workflows/build-publish.yml` builds and pushes on
every commit to `main` and every `v*` tag. It defaults to **GitHub Container
Registry** (`ghcr.io`, no extra secrets). To publish to Docker Hub, ECR, GCR, or
Harness Artifact Registry, change `REGISTRY`/`IMAGE` and the login step — see the
comments in that file.

### 4. Use it in a Harness pipeline

1. **Create the connectors** in your Harness project:
   - an **LLM connector** (Anthropic / Bedrock / Vertex) → its id is `llmConnector`;
   - a **Harness MCP connector** holding a PAT → its id is `mcpConnectors`.
2. **Register the Agent**: create a Harness Agent pointing at your published
   image (see `examples/agent-definition.yaml`). Its `identifier` is `agentName`.
3. **Add the step**: use `examples/pipeline.yaml` — a `type: Agent` step that
   references the agent and connectors and passes `task` as a runtime input.

```yaml
- step:
    type: Agent
    name: Worker_Agent
    identifier: Worker_Agent
    spec:
      agentName: <your_agent_name>
      agentSettings:
        llmConnector: <your_llm_connector_id>
        mcpConnectors:
          - <your_harness_mcp_connector_id>
      task: <+input>
```

At runtime Harness resolves the connectors into the contract env vars, runs your
image, and streams its logs into the step.

## Bring your own SDK

To use a different AI provider, edit **only** `agent/main.py`:

1. Swap `anthropic` in `requirements.txt` for your SDK (e.g. `openai`,
   `google-genai`).
2. Replace the `run_agent()` loop with your SDK's tool-calling loop.
3. Keep the calls into `agent/harness.py` (`env`, `mcp_launch_command`,
   `mcp_server_env`) and the `_write_outputs` contract — that's what makes it a
   Harness Worker Agent.

The MCP tools are plain JSON-schema tool definitions, so they map onto any
provider's function-calling / tool-use API.

## License

MIT — see [LICENSE](LICENSE). Replace the copyright holder with your
organization before publishing.
