"""DynamoDB-based process state management for detached claude-code processes."""

import json
import os
import time

import boto3
from loguru import logger

TABLE_NAME = os.environ.get("DYNAMODB_TABLE", "y-agent-jobs")


def _get_dynamodb():
    return boto3.client("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))


def _carried_updates_offset(chat_id: str, session_id: str) -> int:
    """Prior `updates_offset` when this registration resumes the same session.

    Unlike `/tmp/cc-<chat>.stdout`, which is truncated per turn, grok's
    `updates.jsonl` was cumulative for the life of the session. `register_process`
    rewrites the whole record, so without this a new turn on a resumed session
    restarted the poller at byte 0 and re-read the entire file: O(n^2) in turns,
    and past paramiko's channel window it used to hang the tail outright
    (see plan-2885).

    Vestigial since todo 2930 removed the grok_build backend: `claude_code` has
    no cumulative side-channel file and never reports an `updates_offset`, so
    this always returns 0 in practice. Kept as generic per-session offset
    carry-forward plumbing for a future side channel.

    Keyed on `session_id`: a new session writes to its own directory, so its
    poll must start at 0.
    """
    resp = _get_dynamodb().get_item(
        TableName=TABLE_NAME,
        Key={"id": {"S": f"proc-{chat_id}"}},
    )
    item = resp.get("Item") or {}
    if item.get("session_id", {}).get("S") != session_id:
        return 0
    return int(item.get("updates_offset", {}).get("N", 0))


def register_process(chat_id: str, user_id: int, vm_name: str,
                     bot_name: str = None, trace_id: str = None,
                     role: str = None, post_hooks: list = None,
                     work_dir: str = None, session_id: str = None,
                     backend_type: str = None,
                     initial_msg_count: int = None,
                     resume_5xx_retries: int = 0,
                     input_groups: dict = None,
                     delivery_states: dict = None,
                     scope_first_id: str = None,
                     initial_message_ids: list = None,
                     run_seq: int = None,
                     mcp_launch_id: str = None,
                     target_id: str = None,
                     codex_refusal_retries: int = 0,
                     resume_thread_id: str = None,
                     codex_harness: str = None,
                     model: str = None,
                     provider_route: str = None,
                     provider_route_pinned: bool = False,
                     provider_failover_tried: list = None) -> None:
    """Register a running tmux process in DynamoDB. status=running, offset=0."""
    now = int(time.time())
    item = {
        "id": {"S": f"proc-{chat_id}"},
        "chat_id": {"S": chat_id},
        "user_id": {"N": str(user_id)},
        "vm_name": {"S": vm_name},
        "status": {"S": "running"},
        "stdout_offset": {"N": "0"},
        "started_at": {"N": str(time.time())},
        "ttl": {"N": str(now + 86400)},
    }
    if bot_name:
        item["bot_name"] = {"S": bot_name}
    if trace_id:
        item["trace_id"] = {"S": trace_id}
    if role:
        item["role"] = {"S": role}
        item["topic"] = {"S": role}
    if work_dir:
        item["work_dir"] = {"S": work_dir}
    if session_id:
        item["session_id"] = {"S": session_id}
        carried = _carried_updates_offset(chat_id, session_id)
        if carried:
            item["updates_offset"] = {"N": str(carried)}
    if post_hooks is not None:
        item["post_hooks"] = {"S": json.dumps(post_hooks)}
    if backend_type:
        item["backend_type"] = {"S": backend_type}
    if model:
        item["model"] = {"S": model}
    if provider_route:
        item["provider_route"] = {"S": provider_route}
        if provider_route_pinned:
            item["provider_route_pinned"] = {"BOOL": True}
    if provider_failover_tried:
        item["provider_failover_tried"] = {"S": json.dumps(list(provider_failover_tried))}
    if initial_msg_count is not None:
        item["initial_msg_count"] = {"N": str(initial_msg_count)}
    if resume_5xx_retries:
        item["resume_5xx_retries"] = {"N": str(resume_5xx_retries)}
    # Native input identity for this run: which message ids were folded into
    # which stdin write, what their delivery state is, and where the run's own
    # inputs start in the chat. Carried per-record so a Lambda handoff resumes
    # the same bookkeeping instead of re-deriving it from a message count.
    if input_groups:
        item["input_groups"] = {"S": json.dumps(input_groups)}
    if delivery_states:
        item["delivery_states"] = {"S": json.dumps(delivery_states)}
    if scope_first_id:
        item["scope_first_id"] = {"S": scope_first_id}
    if initial_message_ids is not None:
        item["initial_message_ids"] = {"S": json.dumps(initial_message_ids)}
    if run_seq:
        item["run_seq"] = {"N": str(run_seq)}
    if mcp_launch_id:
        item["mcp_launch_id"] = {"S": mcp_launch_id}
    if target_id and target_id != "default":
        item["target_id"] = {"S": target_id}
    for key, value in codex_retry_fields(codex_refusal_retries, resume_thread_id).items():
        item[key] = {"N": str(value)} if key == "codex_refusal_retries" else {"S": value}
    if codex_harness:
        item["codex_harness"] = {"S": codex_harness}

    _get_dynamodb().put_item(TableName=TABLE_NAME, Item=item)


def get_running_processes() -> list:
    """Query all status=running process records via DynamoDB scan."""
    client = _get_dynamodb()
    kwargs = dict(
        TableName=TABLE_NAME,
        FilterExpression="begins_with(id, :prefix) AND #s = :running",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":prefix": {"S": "proc-"},
            ":running": {"S": "running"},
        },
    )
    records = []
    while True:
        resp = client.scan(**kwargs)
        records.extend(_unpack_item(item) for item in resp.get("Items", []))
        if not resp.get("LastEvaluatedKey"):
            return records
        kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def get_process(chat_id: str) -> dict:
    resp = _get_dynamodb().get_item(
        TableName=TABLE_NAME, Key={"id": {"S": f"proc-{chat_id}"}},
        ConsistentRead=True,
    )
    return _unpack_item(resp.get("Item") or {})


def set_resume_pending(chat_id: str, proc: dict, result: dict, retry_at: float) -> None:
    _get_dynamodb().update_item(
        TableName=TABLE_NAME, Key={"id": {"S": f"proc-{chat_id}"}},
        UpdateExpression="SET resume_pending = :result, resume_retry_at = :at",
        ConditionExpression="user_id = :uid AND started_at = :started AND #s = :running",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":uid": {"N": str(proc["user_id"])},
            ":started": {"N": str(proc["started_at"])},
            ":running": {"S": "running"},
            ":result": {"S": json.dumps(result)}, ":at": {"N": str(retry_at)},
        },
    )


def claim_resume(chat_id: str, proc: dict, owner_id: str) -> bool:
    try:
        _get_dynamodb().update_item(
            TableName=TABLE_NAME, Key={"id": {"S": f"proc-{chat_id}"}},
            UpdateExpression="SET resume_5xx_retries = :one",
            ConditionExpression=("user_id = :uid AND started_at = :started AND monitor_owner = :owner "
                                 "AND #s = :running AND attribute_exists(resume_pending) "
                                 "AND (attribute_not_exists(resume_5xx_retries) OR resume_5xx_retries < :one)"),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":uid": {"N": str(proc["user_id"])}, ":started": {"N": str(proc["started_at"])},
                ":owner": {"S": owner_id}, ":running": {"S": "running"}, ":one": {"N": "1"},
            },
        )
        return True
    except Exception as e:
        if "ConditionalCheckFailedException" in type(e).__name__:
            return False
        raise


def claim_provider_failover(chat_id: str, proc: dict, owner_id: str) -> bool:
    """One winner may fail over a provider route for this process record.

    Decoupled from `resume_5xx_retries`; a replayed claim loses while the same
    process generation holds a failover claim.
    """
    try:
        _get_dynamodb().update_item(
            TableName=TABLE_NAME, Key={"id": {"S": f"proc-{chat_id}"}},
            UpdateExpression="SET provider_failover_claimed = :true",
            ConditionExpression=("user_id = :uid AND started_at = :started AND monitor_owner = :owner "
                                 "AND #s = :running AND attribute_exists(resume_pending) "
                                 "AND attribute_not_exists(provider_failover_claimed)"),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":uid": {"N": str(proc["user_id"])}, ":started": {"N": str(proc["started_at"])},
                ":owner": {"S": owner_id}, ":running": {"S": "running"},
                ":true": {"BOOL": True},
            },
        )
        return True
    except Exception as e:
        if "ConditionalCheckFailedException" in type(e).__name__:
            return False
        raise


def codex_retry_fields(retries: int = 0, resume_thread_id: str = None) -> dict:
    """Plain fields carried on the process record across a handoff read."""
    fields = {}
    if retries:
        fields["codex_refusal_retries"] = int(retries)
    if resume_thread_id:
        fields["resume_thread_id"] = resume_thread_id
    return fields


def claim_allowed(retries: int, owner_matches: bool, running: bool) -> bool:
    """The conditional claim: one winner, and only while the run is still live."""
    return bool(running and owner_matches and int(retries or 0) < 1)


def claim_codex_refusal_retry(chat_id: str, proc: dict, owner_id: str) -> bool:
    """One winner may retry a refused Codex thread. A replayed claim loses."""
    try:
        _get_dynamodb().update_item(
            TableName=TABLE_NAME, Key={"id": {"S": f"proc-{chat_id}"}},
            UpdateExpression="SET codex_refusal_retries = :one",
            ConditionExpression=(
                "user_id = :uid AND started_at = :started AND monitor_owner = :owner "
                "AND #s = :running AND (attribute_not_exists(codex_refusal_retries) "
                "OR codex_refusal_retries < :one)"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":uid": {"N": str(proc["user_id"])}, ":started": {"N": str(proc["started_at"])},
                ":owner": {"S": owner_id}, ":running": {"S": "running"}, ":one": {"N": "1"},
            },
        )
        return True
    except Exception as e:
        if "ConditionalCheckFailedException" in type(e).__name__:
            return False
        raise


def try_acquire_lease(chat_id: str, owner_id: str, lease_duration: int = 900,
                     started_at=None) -> bool:
    """Try to acquire monitoring lease. Returns True on success.

    Succeeds if: no owner / same owner (renew) / old lease expired, AND the
    record is still a live run (`status = running`). When `started_at` is given
    the same generation is required, so a finished run whose owner was cleared
    by `complete_process` can never be re-tailed (todo 3496).
    """
    now = int(time.time())
    conditions = [
        "(attribute_not_exists(monitor_owner) OR monitor_owner = :owner OR monitor_lease < :now)",
        "#s = :running",
    ]
    values = {
        ":owner": {"S": owner_id},
        ":lease": {"N": str(now + lease_duration)},
        ":now": {"N": str(now)},
        ":running": {"S": "running"},
    }
    if started_at is not None:
        conditions.append("started_at = :started")
        values[":started"] = {"N": str(started_at)}
    try:
        _get_dynamodb().update_item(
            TableName=TABLE_NAME,
            Key={"id": {"S": f"proc-{chat_id}"}},
            UpdateExpression="SET monitor_owner = :owner, monitor_lease = :lease",
            ConditionExpression=" AND ".join(conditions),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues=values,
        )
        return True
    except Exception as e:
        if "ConditionalCheckFailedException" in type(e).__name__:
            return False
        raise


def renew_lease(chat_id: str, owner_id: str, lease_duration: int = 900) -> None:
    """Renew lease (only if we are the current owner)."""
    now = int(time.time())
    _get_dynamodb().update_item(
        TableName=TABLE_NAME,
        Key={"id": {"S": f"proc-{chat_id}"}},
        UpdateExpression="SET monitor_lease = :lease",
        ConditionExpression="monitor_owner = :owner",
        ExpressionAttributeValues={
            ":owner": {"S": owner_id},
            ":lease": {"N": str(now + lease_duration)},
        },
    )


def update_process_offset(chat_id: str, offset: int, last_message_id: str = None,
                          session_id: str = None, delivery_states: dict = None,
                          input_groups: dict = None,
                          lifecycle_observed: bool = False,
                          pending_result: dict = None,
                          pending_context_usage: dict = None,
                          proc: dict = None,
                          updates_offset: int = None,
                          has_usable_output: bool = None) -> None:
    """Update the read offset and input ledger for a process."""
    expr_parts = ["stdout_offset = :offset", "lifecycle_observed = :lifecycle",
                  "pending_result = :result",
                  "pending_context_usage = :context_usage"]
    values = {":offset": {"N": str(offset)},
              ":lifecycle": {"BOOL": lifecycle_observed},
              ":result": {"S": json.dumps(pending_result)},
              ":context_usage": {"S": json.dumps(pending_context_usage)}}
    if last_message_id:
        expr_parts.append("last_message_id = :lmid")
        values[":lmid"] = {"S": last_message_id}
    if session_id:
        expr_parts.append("session_id = :sid")
        values[":sid"] = {"S": session_id}
    if delivery_states:
        expr_parts.append("delivery_states = :dstates")
        values[":dstates"] = {"S": json.dumps(delivery_states)}
    if input_groups:
        expr_parts.append("input_groups = :igroups")
        values[":igroups"] = {"S": json.dumps(input_groups)}
    if updates_offset is not None:
        expr_parts.append("updates_offset = :uoffset")
        values[":uoffset"] = {"N": str(updates_offset)}
    if has_usable_output:
        expr_parts.append("has_usable_output = :usable")
        values[":usable"] = {"BOOL": True}

    condition = {}
    if proc is not None:
        condition = {
            "ConditionExpression": "user_id = :uid AND started_at = :started AND #s = :running",
            "ExpressionAttributeNames": {"#s": "status"},
        }
        values.update({":uid": {"N": str(proc["user_id"])},
                       ":started": {"N": str(proc["started_at"])},
                       ":running": {"S": "running"}})
    _get_dynamodb().update_item(
        TableName=TABLE_NAME,
        Key={"id": {"S": f"proc-{chat_id}"}},
        UpdateExpression="SET " + ", ".join(expr_parts),
        ExpressionAttributeValues=values,
        **condition,
    )


def release_lease(chat_id: str) -> None:
    """Release monitoring lease so another Lambda can pick it up."""
    _get_dynamodb().update_item(
        TableName=TABLE_NAME,
        Key={"id": {"S": f"proc-{chat_id}"}},
        UpdateExpression="REMOVE monitor_owner, monitor_lease",
    )


def begin_closeout(chat_id: str, proc: dict, result: dict) -> bool:
    """Fence native tailing while retaining a discoverable recovery record."""
    try:
        _get_dynamodb().update_item(
            TableName=TABLE_NAME, Key={"id": {"S": f"proc-{chat_id}"}},
            UpdateExpression="SET closeout_pending = :result",
            ConditionExpression="user_id = :uid AND started_at = :started AND #s = :running",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":uid": {"N": str(proc["user_id"])}, ":started": {"N": str(proc["started_at"])},
                ":running": {"S": "running"}, ":result": {"S": json.dumps(result)},
            },
        )
        return True
    except Exception as e:
        if "ConditionalCheckFailedException" in type(e).__name__:
            return False
        raise


def _end_mcp_launch(proc: dict) -> None:
    """Revoke the process's launch grant. Best effort: a failure must not block
    completion; idle expiry is the backstop."""
    launch_id = (proc or {}).get("mcp_launch_id")
    if not launch_id:
        return
    try:
        from storage.service.mcp import end_launch
        end_launch(launch_id)
    except Exception as exc:
        logger.warning("MCP launch revocation failed launch_id={}: {}", launch_id, type(exc).__name__)


def complete_current_process(chat_id: str, proc: dict, status: str) -> bool:
    _end_mcp_launch(proc)
    try:
        _get_dynamodb().update_item(
            TableName=TABLE_NAME, Key={"id": {"S": f"proc-{chat_id}"}},
            UpdateExpression="SET #s = :status REMOVE monitor_owner, monitor_lease",
            ConditionExpression="user_id = :uid AND started_at = :started AND #s = :running",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":uid": {"N": str(proc["user_id"])}, ":started": {"N": str(proc["started_at"])},
                ":status": {"S": status}, ":running": {"S": "running"},
            },
        )
        return True
    except Exception as e:
        if "ConditionalCheckFailedException" in type(e).__name__:
            return False
        raise


def complete_process(chat_id: str, status: str = "completed") -> None:
    """Mark process as completed/error/interrupted. Clear monitor owner."""
    try:
        _end_mcp_launch(get_process(chat_id))
    except Exception as exc:
        logger.warning("MCP launch lookup failed chat_id={}: {}", chat_id, type(exc).__name__)
    _get_dynamodb().update_item(
        TableName=TABLE_NAME,
        Key={"id": {"S": f"proc-{chat_id}"}},
        UpdateExpression="SET #s = :status REMOVE monitor_owner, monitor_lease",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":status": {"S": status}},
    )


def _unpack_item(item: dict) -> dict:
    """DynamoDB item -> plain dict."""
    result = {}
    for k, v in item.items():
        if "S" in v:
            result[k] = v["S"]
        elif "N" in v:
            result[k] = int(v["N"]) if "." not in v["N"] else float(v["N"])
        elif "BOOL" in v:
            result[k] = v["BOOL"]
        elif "NULL" in v:
            result[k] = None
    return result
