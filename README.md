# y-agent

## One Entry Point, Everything Connected

Hand over a task from your phone, tablet, or desktop. Let the agent work in the same cloud workspace, and come back when there's a decision to make or work to check.

```mermaid
flowchart LR
  Device["Desktop / tablet / phone"] -->|Web or Telegram| Y["y-agent"]
  Y --> DB[("PostgreSQL<br/>task records")]
  Y --> CLI["Agent CLI<br/>Claude Code / Codex / Pi / Antigravity"]
  CLI --> Node["Execution node<br/>files and workspace"]
  CLI --> Relay["Self-hosted relay"]
  Relay --> Models["DeepSeek (default)<br/>Claude, GPT, Grok, and others"]
```

I keep the default workspace on EC2 and use y-agent as one entry point. Telegram is another way into the same system, not a separate mobile agent. Code, notes, task records, and results stay in my own workspace rather than belonging to a particular chat window. Switching devices doesn't mean introducing the project all over again.

Read the full story: [My Personal Agent Setup: One Entry Point, Everything Connected](https://luohy15.com/my-personal-agent-setup).

## How it fits together

These are the layers of my deployment, not services in a linear pipeline:

| Layer | Role | My setup |
| --- | --- | --- |
| Client | Hand over tasks and read results | y-agent web UI, with Telegram as a chat input interface |
| Memory | Keep project context and task state | Files on the execution node; structured records in PostgreSQL on RDS |
| Runtime | Read code, edit files, run commands | Claude Code, Codex, Pi, or Antigravity, one backend per chat |
| Choosing the machine | Run the process and workspace | An execution node: the default EC2 box, or another machine I register |
| Gateway | Connect and forward model requests | A self-hosted relay: my fork of [claude-relay-service](https://github.com/luohy15/claude-relay-service) |
| Models | Supply model capabilities | DeepSeek as the default, plus Claude, GPT, Grok, and other models behind the relay |

Files and database records are read and written as work needs them. They aren't a stop every model request passes through. The three choices stay separate: which agent CLI runs the task, which machine it runs on, and which model answers. Other model sources depend on the configured gateway, interface compatibility, and provider subscription terms; a subscription isn't a general-purpose API entitlement. The relay is a separate service, not bundled with y-agent. Model context still leaves the workspace for inference.

Under the hood, a React web UI and Telegram feed a FastAPI API. The API queues work through SQS to a worker, which starts the chat's backend in a `tmux` session on the chat's execution node (the EC2 box by default, over SSH) and streams results back into chat records. API, worker, and admin jobs deploy with AWS SAM/Lambda; PostgreSQL holds structured state. Local development uses Celery with a filesystem broker instead of SQS.

## Backends and models

"Claude Code" is the name of an agent CLI, not a model. y-agent separates the backend (the CLI that owns the tool loop and its session), the bot (which carries the model connection), and the node (the machine the process runs on).

Four agent CLI backends are supported:

- **Claude Code, Codex, and Pi** run through a bot's connection entries: an ordered list of backend, endpoint, and model. The first entry is the preferred one, and a bot can list a second backend that points at the same model over a different protocol.
- **Antigravity** (`agy`) runs on the node's own Google login, with no relay key.

My current default bot runs a DeepSeek model on the Claude Code harness, and the tier 1 and tier 2 pools both point at it. Anthropic models are not enabled in my current configuration; the harness itself is model-agnostic.

Pick these when you start a chat: `y chat --new --backend <codex|pi|agy>` pins the backend, `y chat -b <bot>` chooses the bot, and `y chat --on <node>` chooses the execution node. A chat keeps its backend and node. Moving it to another bot only works when that bot has a connection on the same backend, so changing harnesses means starting a new chat.

## What it does

- **One workspace beyond code.** Work with todos, notes, links, calendars, email, and domain modules through the web and `y` CLI. The agent uses the same files and records, rather than a separate copy of your context.
- **Chat sessions on another machine.** Run a new chat on the MacBook with `y chat --on mac` and use the same chat interface to follow and steer it. EC2 remains the orchestration hop; the session runs on the MacBook. See [multi-machine execution](docs/prd/multi-machine-execution.md).
- **One-way skills delivery.** `y skills check` validates a scope against the source without writing. `y skills publish --dry-run` previews delivery (default: the `mac` node); `--run` uploads and installs to the selected nodes. The scope comes from the node registry: an unset node namespace publishes as `default`, the unrestricted selection, while a registered non-default namespace fails closed when it has no rules. This is a delivery filter, not a runtime sandbox.
- **Task-linked context.** A todo connects discussions, plans, progress, and reviews. A new session reads that material instead of needing the entire previous conversation in its prompt.
- **Orchestration outside the runtime.** One session can finish a small task; larger tasks can split into planning, implementation, and review sessions, each loading the skill it needs. A shared todo ID connects the tree, and sub-task chats remain visible and steerable.
- **An inbox for your turn.** `awaiting` marks work needing a decision, authorization, or acceptance check. Publication approval is a separate boundary from implementation and review.
- **Extensible surfaces.** Hot-loadable modules can add UI, API, CLI, and data. Chat can render Mermaid diagrams, Vega-Lite charts, and sanitized SVG artifacts. See the [module contract](docs/prd/module-system.md).
- **MCP connectors.** Connect remote HTTPS MCP servers (OAuth, static header, or no auth; Alpha Vantage first) once (OAuth via `y mcp connect` loopback login), approve tools explicitly, and every session on the Claude Code harness gets them from its next launch. Credentials stay central in the API and are never returned by any read; sessions only see approved tools through a launch-scoped gateway. See the [MCP connectors PRD](docs/prd/mcp-connectors.md) and [runbook](docs/mcp-connectors.md).

## Get started

This is my personal system, not a hosted service or a supported product. It is not supported for public use or third-party deployment.

If you're an advanced user who wants to deploy your own, use this project as a reference, not a turnkey installation guide. It assumes:

- An execution node (the default EC2 box or another registered machine) with one agent CLI installed and logged in: Claude Code, Codex, Pi, or Antigravity.
- A model endpoint the bot's connection entries can reach: the self-hosted relay, or another compatible endpoint.
- PostgreSQL for structured state.
- AWS SAM for the managed deployment; local development uses Celery with a filesystem broker.

Expect to adapt the code and infrastructure to your environment and maintain them yourself.

Domain modules live in a separate y-module repository; their source and published bundles are not included in this checkout. Backups, permissions, provider access, and infrastructure maintenance remain yours to manage.

## More

- [CHANGELOG](CHANGELOG.md): release history.
- [Earlier y-agent introduction](https://luohy15.com/y-agent-introduction): background and design rationale.
- Formerly [y-cli](https://luohy15.com/y-cli-introduction): y-cli wrapped model APIs; y-agent wraps coding agents.
