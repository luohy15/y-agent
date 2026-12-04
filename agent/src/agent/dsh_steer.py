"""Live steer delivery for a running headless dsh turn (todo 4584).

dsh's headless runner reads its task from stdin to EOF, so the process has no
interactive channel of its own. The staged `dsh_steer_plugin.mjs` bridges that
gap: it is inserted into the launch patch, captures the live Agent on
`agent/created`, and calls `agent.steer()` for each frame this module writes
into a per-chat spool directory. dsh consumes steering at its next step
boundary, so an in-flight tool call still finishes.

All files live beside the launch patch under `/tmp`. `install` resets them on
every launch, which keeps a previous turn's frames from being replayed.
"""

import json
import time
from pathlib import Path

PLUGIN_FILENAME = "dsh_steer_plugin.mjs"
ACK_TIMEOUT_SECONDS = 2.0
ACK_POLL_SECONDS = 0.1


def plugin_name(chat_id: str) -> str:
    """The insert name written into the launch patch.

    A `./` name is anchored beside the patch file by the dsh loader, so both
    the patch and the plugin live in the node's `/tmp`.
    """
    return f"./cc-{chat_id}-steer.mjs"


def plugin_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}-steer.mjs"


def spool_dir(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}-steer"


def ready_path(chat_id: str) -> str:
    return f"{spool_dir(chat_id)}/ready"


def frame_path(chat_id: str, msg_id: str) -> str:
    return f"{spool_dir(chat_id)}/{msg_id}.json"


def ack_path(chat_id: str, msg_id: str) -> str:
    return f"{spool_dir(chat_id)}/{msg_id}.ack"


def consumed_path(chat_id: str, msg_id: str) -> str:
    return f"{spool_dir(chat_id)}/{msg_id}.consumed"


def discarded_path(chat_id: str, msg_id: str) -> str:
    return f"{spool_dir(chat_id)}/{msg_id}.discarded"


def plugin_source() -> bytes:
    """The plugin bytes, read beside this module in the deployed agent tree."""
    return Path(__file__).with_name(PLUGIN_FILENAME).read_bytes()


def install(client, chat_id: str) -> None:
    """Reset this chat's spool, then stage the plugin beside the launch patch."""
    from agent.claude_code import _shell_quote, _ssh_exec

    directory = spool_dir(chat_id)
    _ssh_exec(client, f"rm -rf {_shell_quote(directory)} && mkdir -p {_shell_quote(directory)}")
    sftp = client.open_sftp()
    try:
        with sftp.open(plugin_path(chat_id), "wb") as f:
            f.write(plugin_source())
    finally:
        sftp.close()


def _exists(sftp, path: str) -> bool:
    try:
        sftp.stat(path)
        return True
    except Exception:
        return False


def _marker(client, path: str) -> bool:
    sftp = client.open_sftp()
    try:
        return _exists(sftp, path)
    finally:
        sftp.close()


def ready(client, chat_id: str) -> bool:
    """Whether the staged plugin has captured a live agent for this turn.

    Absence means the pre-plugin contract still applies: y-agent ends the turn
    and closeout relaunches the session.
    """
    return _marker(client, ready_path(chat_id))


def terminal_states(client, chat_id: str, msg_ids) -> dict:
    """Settle markers for a set of steered messages over one SFTP channel.

    Maps each id to ``"consumed"`` (a step claimed it), ``"discarded"`` (dsh
    removed it before claiming) or ``None`` (neither marker exists yet, so the
    input stays pending). One channel per settle pass, not per message.
    """
    sftp = client.open_sftp()
    try:
        states = {}
        for msg_id in msg_ids:
            if _exists(sftp, consumed_path(chat_id, msg_id)):
                states[msg_id] = "consumed"
            elif _exists(sftp, discarded_path(chat_id, msg_id)):
                states[msg_id] = "discarded"
            else:
                states[msg_id] = None
        return states
    finally:
        sftp.close()


def deliver(client, chat_id: str, msg_id: str, text: str) -> bool:
    """Write one steer frame and wait briefly for the plugin's ack.

    The ack proves only that dsh accepted the message into its inbox; the
    `.consumed`/`.discarded` markers decide whether the turn or closeout owns
    it. A frame the plugin already acked is skipped there, so retrying the same
    message id is idempotent. `False` leaves the message pending; callers must
    not kill the turn after a write, because the plugin may have consumed it.
    """
    target = frame_path(chat_id, msg_id)
    sftp = client.open_sftp()
    try:
        with sftp.open(target, "w") as f:
            f.write(json.dumps({"text": text}))
        deadline = time.monotonic() + ACK_TIMEOUT_SECONDS
        while True:
            if _exists(sftp, ack_path(chat_id, msg_id)):
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(ACK_POLL_SECONDS, remaining))
    finally:
        sftp.close()
