"""Wire-level replay repair for a headless dsh turn (todo 4599).

dsh 0.2.2-rc.5 serializes a replayed assistant turn with its `thinking` blocks,
but drops each block's `signature` when the stored message's model differs from
the request's model (`validateReplay` returns nothing on a mismatch). The
provider requires a string `signature` on every thinking block, so continuing a
dsh session after a bot model change fails with `Invalid Anthropic Messages API
request` before any text arrives.

The staged replay plugin (`dsh-replay-repair`, staged as
`cc-<chat_id>-replay.mjs`) wraps the turn's fetch and removes assistant
thinking blocks the replay cannot sign from the outbound `/messages` body, on
both the official and OpenRouter routes. It changes the request only: the
stored session, the route model and a same-model replay pass through unchanged.

The same plugin also repairs the inbound Messages stream (todo 4646): when the
provider drops the final `input_json_delta` that closes a tool call's arguments,
it injects that lost `"}` / `}` closure before `content_block_stop` (only for a
`tool_use` block and a `tool_use` stop reason, and only when the closure makes
the arguments a JSON object), so dsh runs the call instead of failing the turn
with `MALFORMED_RESPONSE`. Every other stream passes through unchanged. Nothing
in this module changes: the bytes are still host-owned
(`agent.dsh_overrides`), so this module only names and places them.
"""


def plugin_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}-replay.mjs"


def install(client, chat_id: str, source: bytes) -> None:
    """Stage the plugin bytes beside the launch patch for this turn."""
    sftp = client.open_sftp()
    try:
        with sftp.open(plugin_path(chat_id), "wb") as f:
            f.write(source)
    finally:
        sftp.close()
