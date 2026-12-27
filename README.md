# y-agent

## One Entry Point, Everything Connected

Hand over a task from your phone, tablet, or desktop. Let the agent work in the same cloud workspace, and come back when there's a decision to make or work to check.

I keep the default workspace on EC2 and use y-agent as one entry point. Telegram and WeChat are other ways into the same system, not separate mobile agents. Code, notes, task records, and results stay in my own workspace rather than belonging to a particular chat window. Switching devices doesn't mean introducing the project all over again.

Read the full story: [My Personal Agent Setup: One Entry Point, Everything Connected](https://luohy15.com/my-personal-agent-setup).

## How it fits together

These are the layers of my deployment, not services in a linear pipeline:

| Layer | Role | My setup |
| --- | --- | --- |
| Client | Hand over tasks and read results | y-agent web UI, with Telegram and WeChat as chat input interfaces |
| Memory | Keep project context and task state | Files on the execution node; structured records in PostgreSQL on RDS |
| Runtime | Read code, edit files, run commands | Claude Code, Codex, Pi, Antigravity, or dsh, one backend per chat |
| Choosing the machine | Run the process and workspace | An execution node: the default EC2 box, or another machine I register |
| Gateway | Carry chat input and proactive notices | The channel gateway over my per-user Telegram and WeChat bindings |
| Models | Supply model capabilities | DeepSeek as the default, plus Claude, GPT, Grok, and other models from configured endpoints |

Files and database records are read and written as work needs them. They aren't a stop every model request passes through. The three choices stay separate: which agent CLI runs the task, which machine it runs on, and which model answers. Other model sources depend on the configured endpoint, interface compatibility, and provider subscription terms; a subscription isn't a general-purpose API entitlement. Model context still leaves the workspace for inference.

## Gateway

Telegram and WeChat are channels into the same agent, not separate bots: inbound messages and media become a normal turn in the same workspace, and proactive text (routine alerts, reminders, todo awaiting and SLA notices) goes out through the same path. Each user binds their own Telegram account or WeChat bot. Delivery prefers the configured channel and falls back to the other when the preferred one is unavailable; proactive replies can be routed back to a specific chat. `y telegram send` remains the explicit Telegram escape hatch for images and diagnostics. Images and files arrive as attachments on a turn; a voice note is transcribed into the message body and kept in the user's Voice archive. WeChat notifications are text-only. See the [channel gateway](docs/prd/channel-gateway.md) and [notification gateway](docs/prd/notify-gateway.md) PRDs.

## Backends and models

"Claude Code" is the name of an agent CLI, not a model. y-agent separates the backend (the CLI that owns the tool loop and its session), the bot (which carries the model connection), and the node (the machine the process runs on). Agent CLI backends include Claude Code, Codex, Pi, Antigravity (`agy`), and dsh; a chat keeps its backend and node, and moving it to another bot requires a connection on the same backend, so changing harnesses means starting a new chat.

My current default bot runs a DeepSeek model on the Claude Code harness. Anthropic models are not enabled in my current configuration; the harness itself is model-agnostic. See the [bot routing](docs/prd/bot-routing.md) and [chat core](docs/prd/chat-core.md) PRDs.

## What it does

- **One workspace beyond code.** Work with todos, notes, links, calendars, email, and domain modules through the web and `y` CLI. The agent uses the same files and records, rather than a separate copy of your context.
- **Chat sessions on another machine.** Run a new chat on the MacBook and use the same chat interface to follow and steer it. EC2 remains the orchestration hop; the session runs on the MacBook. See [multi-machine execution](docs/prd/multi-machine-execution.md).
- **One-way skills delivery.** Validate and preview the kernel tree without writing, then upload one kernel archive to selected nodes while preserving each node's user zone.
- **Task-linked context.** A todo connects discussions, plans, progress, and reviews. A new session reads that material instead of needing the entire previous conversation in its prompt.
- **Orchestration outside the runtime.** One session can finish a small task; larger tasks can split into planning, implementation, and review sessions, each loading the skill it needs. A shared todo ID connects the tree, and sub-task chats remain visible and steerable.
- **An inbox for your turn.** `awaiting` marks work needing a decision, authorization, or acceptance check. Publication approval is a separate boundary from implementation and review.
- **Extensible surfaces.** Hot-loadable modules can add UI, API, CLI, and data. Chat renders assistant markdown, and visualizations are HTML. See the [module contract](docs/prd/module-system.md).
- **MCP connectors.** Connect remote HTTPS MCP servers (OAuth, static header, or no auth; Alpha Vantage first), approve tools explicitly, and get them from the next launch. Credentials stay central and are never returned by any read. See the [MCP connectors PRD](docs/prd/mcp-connectors.md) and [runbook](docs/mcp-connectors.md).

## Get started

This is my personal system, not a hosted service or a supported product. It is not supported for public use or third-party deployment.

If you're an advanced user who wants to deploy your own, use this project as a reference, not a turnkey installation guide. It assumes:

- An execution node (the default EC2 box or another registered machine) with one agent CLI installed and logged in.
- A model endpoint the bot's connection entries can reach: any compatible endpoint.
- PostgreSQL for structured state.
- AWS CloudFormation (`template.yaml`) for the shared infrastructure and a persistent EC2 control plane; local development uses Celery with a filesystem broker.

Expect to adapt the code and infrastructure to your environment and maintain them yourself.

Domain modules live in a separate y-module repository; their source and published bundles are not included in this checkout. Backups, permissions, provider access, and infrastructure maintenance remain yours to manage.

## More

- [CHANGELOG](CHANGELOG.md): release history.
- [Earlier y-agent introduction](https://luohy15.com/y-agent-introduction): background and design rationale.
- Formerly [y-cli](https://luohy15.com/y-cli-introduction): y-cli wrapped model APIs; y-agent wraps coding agents.
