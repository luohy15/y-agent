"""Bearer auth beside `x-api-key` for a headless dsh turn (todo 4727).

dsh 0.2.2-rc.5's `deepseek-official` route authenticates with a single
`x-api-key` header (`dsh-llm-deepseek-api-key`'s `resolveAuth`). Baseten's
Anthropic-compatible endpoint only reads `Authorization: Bearer`, so the same
launch against `https://inference.baseten.co` fails with 401 before any text
arrives, while a request carrying both headers is accepted.

The staged plugin (`dsh-bearer-auth`, staged as `cc-<chat_id>-bearer.mjs`) wraps
the turn's fetch and adds the Bearer header, derived from the process's own
`DEEPSEEK_API_KEY`, to a request that already carries `x-api-key`. It changes
the request only: the route row, the base URL and the existing headers stay as
they are, and an endpoint that prefers `x-api-key` (the relay, OpenRouter's
Anthropic surface) keeps its current behavior. A request without `x-api-key`
passes through untouched.

The plugin bytes come from the launch's overrides bundle (todo 4598,
`agent.dsh_overrides`); this module only names and places them.
"""


def plugin_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}-bearer.mjs"


def install(client, chat_id: str, source: bytes) -> None:
    """Stage the plugin bytes beside the launch patch for this turn."""
    sftp = client.open_sftp()
    try:
        with sftp.open(plugin_path(chat_id), "wb") as f:
            f.write(source)
    finally:
        sftp.close()
