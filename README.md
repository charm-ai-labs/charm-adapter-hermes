# charm-adapter-hermes

Official Charm adapter for [Nous Research Hermes Agent](https://github.com/NousResearch/hermes-agent) — the self-improving AI agent with persistent memory, cross-session recall, and multi-provider LLM support.

This repository serves as both:
1. **A production adapter** enabling Hermes agents to run on the Charm platform.
2. **A reference implementation** showing how to build a Charm adapter plugin from scratch.

## Quick Start

### 1. Create a new Hermes agent project

```bash
charm init my-hermes-agent --template hermes-agent
cd my-hermes-agent
python -m pip install -r requirements.txt
```

### 2. Set your API key

Configure `OPENROUTER_API_KEY` in the runtime secret store or your local environment.
Only declare its name in the manifest. Install a compatible Hermes runtime for
local inference. The adapter package alone does not provide `run_agent.AIAgent`.

The starter selects [GPT-6.1 Terra on OpenRouter](https://openrouter.ai/openai/gpt-6.1-terra).
Check account access, pricing and tool support before starting a daemon.
For an explicitly enabled managed staging job, use a fresh factory, a verified
Chat Completions model and a matching test SDK. Omit personal credentials and
provider overrides. One foreground job receives a short-lived Runner session.
Do not save its settings or reuse the client. A matching approval, conversation
and spending limit are required. No unattended calls or wallet billing are enabled.

For unmanaged projects, override the choice with `CHARM_HERMES_MODEL` or pass `model` to the factory.
A factory argument takes precedence. New templates do not change existing projects.

### 3. Run locally

```bash
charm validate .
charm run . --json '{"query": "Hello, who are you?"}'
```

### 4. Publish to Charm Store

On the [release preview](https://docs.charmos.io/guides/version-control), verify
`charm push --help` lists `--draft` and `--release-notes`. After login, check
the target environment and account. A plain push can publish immediately.

```bash
charm push . --dry-run
charm push . --draft
```

The starter declares a personal model key. Use a private draft until you have
a supported hosted configuration without personal keys. Selecting a model
does not authorize hosted access.

Keep the generated Agent `id` and increment `persona.version` for each build.
Update `release_notes` and review the draft in Studio. Plan `data_schema` before
the first release. Managed switches need the same nonempty identifier on
both versions. Test memory, Skills and SQLite sessions on a disposable
workspace in both directions. Reverting the code keeps the data.

## How It Works

### Architecture

```
┌──────────────────────────────────────────────────────┐
│                   Charm Cloud Runner                 │
│                                                      │
│  ┌────────────┐    ┌─────────────────┐               │
│  │ charm.yaml │───▶│ HermesAdapter   │               │
│  │ lifecycle:  │    │                 │               │
│  │   daemon    │    │  ┌───────────┐  │               │
│  └────────────┘    │  │ AIAgent   │  │               │
│                    │  │ (Hermes)  │  │               │
│                    │  └─────┬─────┘  │               │
│                    │        │        │               │
│                    └────────┼────────┘               │
│                             │                        │
│                    ┌────────▼────────┐               │
│                    │ CHARM_WORKSPACE │               │
│                    │   /daemon_shared│               │
│                    │  ├─ .hermes/    │               │
│                    │  │  ├─ state.db (FTS5)          │
│                    │  │  ├─ skills/                  │
│                    │  │  └─ memories/                │
│                    └─────────────────┘               │
└──────────────────────────────────────────────────────┘
```

### Key Integration Points

| Concern | How it's handled |
|---|---|
| **Persistent memory** | `HERMES_HOME` is redirected to `CHARM_WORKSPACE_DIR/.hermes` so SQLite/FTS5 data survives daemon restarts |
| **Streaming** | Hermes `stream_delta_callback` is bridged to Charm's SSE emitter for real-time token output |
| **Threaded Streaming** | Because Hermes executes synchronously, the adapter wraps `run_conversation` in a background thread and bridges `stream_delta_callback` to Charm Runner via a thread-safe Queue, ensuring real-time token output |
| **Tool usage** | Hermes `tool_start_callback` / `tool_complete_callback` trigger Charm's tool usage tracking |
| **Headless mode** | Agent runs with `quiet_mode=True` — no TUI spinners or terminal chrome |
| **Model flexibility** | Any Hermes-supported provider (OpenRouter, OpenAI, Anthropic, local endpoints) works via env vars |
| **Lazy Configuration** | If `entry_point` points to a factory function, the adapter automatically injects environment variables like `model` before instantiation |

## Configuration

### charm.yaml

```yaml
version: "0.4.2"
release_notes: ""  # Describe this build before publishing.
persona:
  version: "0.1.0"
  name: "My Hermes Agent"
  description: "My custom hermes agent"
interface:
  input:
    type: object
    properties:
      query:
        type: string
  output:
    type: string
runtime:
  adapter:
    type: "hermes"
    entry_point: "src.main:agent"
    environment_variables:
      models: [OPENROUTER_API_KEY]
  lifecycle: "daemon"
  capabilities:
    manages_own_history: true
    # data_schema: "memory-v1"  # Only after testing reads and writes in both directions.
```

### Environment Variables

| Variable | Description |
|---|---|
| `OPENROUTER_API_KEY` | Default LLM provider key |
| `CHARM_HERMES_MODEL` | Override the model (e.g., `openai/gpt-6.1-terra`) |
| `CHARM_HERMES_BASE_URL` | Override the LLM API endpoint |

## Docker Runtime Image

The hosted release preview requires an operator-approved Hermes image pinned
by digest. Leave `runtime.custom_image` unset to use that configured image.
A moving tag or an arbitrary private image cannot substitute for approval.

The image pins the Charm SDK and the Hermes engine to reviewed commits. Update
the SDK revision and the smoke test together. The offline check reads the installed
package’s direct URL metadata to verify the repository and Git commit, even
when two candidates have the same package version. Keep the tested image
digest for deployment and retain the prior image for pinned releases.

A successful turn needs a reply
and no failure or interruption flag. A provider may return an error in
`final_response` even when a turn fails. The adapter returns a generic error
for failed turns in both regular and streaming mode.

Pull requests build and test the runtime locally. Merging does not publish an
image. For a separately approved GHCR release, check package visibility and
the successful runtime check, then open **Actions → Publish verified Hermes
image manually**. Select `main`, enter the full reviewed commit SHA and confirm
publication. The job checks the exact image offline before login and pushes
only `sha-<full commit>`. It leaves `latest` unchanged. Record the registry
digest from the job summary for an independent deployment review. Rebuilds
can produce different digests, even for the same Git commit.

For local image testing:

```bash
docker build -t charm-runner-hermes .
docker run --rm --network none -v "$PWD/template:/starter:ro" \
  -v "$PWD/tests:/checks:ro" charm-runner-hermes python3 /checks/runtime.py
```

## For Plugin Developers

This repo demonstrates the standard Charm adapter plugin pattern:

1. **Inherit the contract** — implement `invoke()`, `stream()`, `get_state()`, `set_tools()`.
2. **Register via entry points** — declare `[project.entry-points."charm.adapters"]` in `pyproject.toml`.
3. **Redirect state** — use `CHARM_WORKSPACE_DIR` for any persistent data.
4. **Run headless** — suppress all interactive UI when inside the runner.

See the [Custom Adapters Guide](https://docs.charmos.io/guides/custom-adapters) for the full specification.

## License

MIT
