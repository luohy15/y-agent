"""OpenRouter response normalization for a headless dsh turn (todo 4583).

dsh's native Messages adapter rejects OpenRouter's null cache counters
(`cache_read_input_tokens` / `cache_creation_input_tokens`) with
`MALFORMED_RESPONSE` before any text arrives. The staged
OpenRouter usage plugin (`dsh-openrouter-usage`, staged as
`cc-<chat_id>-openrouter.mjs`) wraps the turn's fetch and rewrites those two usage
fields to 0 on OpenRouter Messages event streams only; the provider route,
request shape and model stay unchanged.

The plugin is staged beside the launch patch, so the launch patch names it with
a `./` name anchored by the dsh loader (the same scheme as the live-steer
plugin). Its bytes come from the launch's overrides bundle (todo 4598,
`agent.dsh_overrides`); this module only names and places them.
"""


def plugin_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}-openrouter.mjs"


def install(client, chat_id: str, source: bytes) -> None:
    """Stage the plugin bytes beside the launch patch for this turn."""
    sftp = client.open_sftp()
    try:
        with sftp.open(plugin_path(chat_id), "wb") as f:
            f.write(source)
    finally:
        sftp.close()
