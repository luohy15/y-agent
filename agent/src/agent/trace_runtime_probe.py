"""Owner-scoped tmux runtime probe shared by the worker and API reads (todo 5166)."""

from typing import Dict, Optional, Set

from loguru import logger

from agent.ec2_wake import is_vm_asleep
from agent.vm_command import execute_vm_command
from storage.service import vm_config as vm_service

PROBE_SCRIPT = (
    "tmux -L y-agent list-panes -a -F '#{session_name}:#{pane_dead}:#{pane_pid}:#{pane_current_command}' 2>/dev/null; "
    "tmux -L y-agent-work list-panes -a -F '#{session_name}:#{pane_dead}:#{pane_pid}:#{pane_current_command}' 2>/dev/null; "
    "tmux -L default list-panes -a -F '#{session_name}:#{pane_dead}:#{pane_pid}:#{pane_current_command}' 2>/dev/null; "
    "echo @@PS@@; ps -e -o pid=,ppid=,comm="
)


def parse_probe(text: str) -> Optional[Dict[str, list]]:
    """Any live pane named for a todo proves its tmux session is alive.

    Pane lines are merged from the harness `y-agent` socket, the data-plane
    `y-agent-work` socket and the legacy `default` socket; an absent socket
    contributes no lines. Harness `cc-*` sessions and dead panes are excluded.
    Returns `{todo_id: [session names]}` for live panes, or None when the
    snapshot itself is unknown (missing marker, no parseable ps rows, or a tmux
    section whose lines do not match the four colon-separated fields).
    """
    panes, marker, processes = text.partition("@@PS@@\n")
    if not marker:
        return None
    pids = set()
    for line in processes.splitlines():
        fields = line.split(None, 2)
        if len(fields) != 3 or not fields[0].isdigit() or not fields[1].isdigit():
            continue
        pids.add(fields[0])
    if not pids:
        return None
    live: Dict[str, Set[str]] = {}
    saw_pane_line = False
    parsed_pane = False
    for line in panes.splitlines():
        if not line.strip():
            continue
        saw_pane_line = True
        fields = line.split(":", 3)
        if len(fields) != 4:
            continue
        parsed_pane = True
        name, dead, _pane_pid, _command = fields
        purpose, separator, todo_id = name.rpartition("-")
        if dead != "0" or not separator or not purpose or not todo_id or name.startswith("cc-"):
            continue
        live.setdefault(todo_id, set()).add(name)
    if saw_pane_line and not parsed_pane:
        return None
    return {todo_id: sorted(names) for todo_id, names in live.items()}


async def probe_owner(user_id: int) -> Optional[Dict[str, list]]:
    """Read only this owner's default VM; None is unknown, `{}` is no live job."""
    try:
        vm = vm_service.get_config(user_id, "default")
        if vm is None or is_vm_asleep(vm):
            return {}
        output = await execute_vm_command(
            vm, ["sh", "-c", PROBE_SCRIPT],
            work_dir="", wake=False, timeout=10, check=False,
        )
        return parse_probe(output)
    except Exception:
        logger.exception("trace_runtime: probe unavailable: user_id={}", user_id)
        return None
