"""Worker Lambda handler — dual-route for SQS records and scheduled events.

- SQS records: two-phase (detached processes + monitor loop) for chats, inline
  for `trigger_batch_download` nudges.
- Scheduled events (no `Records`, has `action`): route by action to the
  corresponding step handler (`fetch_rss_links` / `batch_download_links` /
  `refresh_usage_limits` / ...).
"""

import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))

from loguru import logger

from storage.config_check import WORKER_REQUIRED_KEYS, check_required_keys
from worker.runner import run_chat
from worker.process_manager import get_running_processes
from worker.monitor import _monitor_loop

CONTINUATION_THRESHOLD_MS = 120_000  # 2 min before timeout

# Cold start: log one line per missing key, never raise (todo 4639).
check_required_keys(WORKER_REQUIRED_KEYS, "worker")


def _handle_scheduled_action(action: str, event: dict) -> dict:
    if action == "idle_stop_nodes":
        from worker.steps.idle_stop_nodes import handle_idle_stop_nodes
        return handle_idle_stop_nodes(dry_run=event.get("dry_run", False) is not False)
    if action == "recover_upload_jobs":
        from worker.steps.recover_upload_jobs import handle_recover_upload_jobs
        return handle_recover_upload_jobs()
    if action == "file_mirror_backfill":
        from worker.steps.file_mirror_backfill import handle_file_mirror_backfill
        return handle_file_mirror_backfill(event)
    if action == "recover_release_grants":
        from worker.steps.recover_release_grants import handle_recover_release_grants
        return asyncio.run(handle_recover_release_grants())
    if action == "deliver_chat_wakeups":
        from worker.steps.deliver_chat_wakeups import handle_deliver_chat_wakeups
        return asyncio.run(handle_deliver_chat_wakeups())
    if action == "fetch_rss_links":
        from worker.steps.fetch_rss_links import handle_fetch_rss_links
        return asyncio.run(handle_fetch_rss_links())
    if action == "fetch_rss_xml":
        from worker.steps.fetch_rss_xml import handle_fetch_rss_xml
        return asyncio.run(handle_fetch_rss_xml())
    if action == "batch_download_links":
        from worker.steps.batch_download_links import handle_batch_download_links
        return asyncio.run(handle_batch_download_links())
    if action == "generate_link_digest":
        from worker.steps.generate_link_digest import handle_generate_link_digest
        return asyncio.run(handle_generate_link_digest())
    if action == "sync_model_usage":
        from worker.steps.sync_model_usage import handle_sync_model_usage
        return asyncio.run(handle_sync_model_usage())
    if action == "rollup_api_latency":
        from worker.steps.rollup_api_latency import handle_rollup_api_latency
        return asyncio.run(handle_rollup_api_latency())
    if action == "refresh_usage_limits":
        from worker.steps.refresh_usage_limits import handle_refresh_usage_limits
        return asyncio.run(handle_refresh_usage_limits())
    if action == "retention_maintenance":
        from worker.steps.retention_maintenance import handle_retention_maintenance
        return asyncio.run(
            handle_retention_maintenance(dry_run=bool(event.get("dry_run", False)))
        )
    if action == "check_trace_liveness":
        # Orphan maintenance is a separate step ahead of the read-only
        # classifier (todo 3458 S7b): the classifier never modifies chats.
        from worker.monitor import _sweep_orphan_running_chats
        from worker.steps.check_trace_liveness import handle_check_trace_liveness

        async def _maintenance_then_watchdog():
            maintenance = await _sweep_orphan_running_chats()
            return {**(await handle_check_trace_liveness()), "maintenance": maintenance}
        return asyncio.run(_maintenance_then_watchdog())
    return {"status": "error", "message": f"Unknown action: {action}"}


async def _process_record(body: dict) -> str:
    """Process a single SQS record body.

    Returns 'done', 'detached', or 'continuation'.
    """
    from storage.role import legacy_topic_to_role, validate_role

    task_type = body.get("task_type", "chat")

    if task_type == "trigger_batch_download":
        logger.info("[worker] SQS trigger for batch_download_links")
        from worker.steps.batch_download_links import handle_batch_download_links
        await handle_batch_download_links()
        return "done"

    if task_type == "generate_link_digest":
        logger.info(
            "[worker] SQS trigger for generate_link_digest user={} date={}",
            body.get("user_id"), body.get("date"),
        )
        from worker.steps.generate_link_digest import handle_generate_link_digest
        await handle_generate_link_digest(
            user_id=body.get("user_id"),
            date_str=body.get("date"),
            notify=bool(body.get("notify", False)),
        )
        return "done"

    if task_type == "remote_job":
        # Drain stale queue deliveries for one release after retirement (todo 4204).
        logger.info("[worker] dropping retired remote_job task")
        return "done"

    if task_type == "continuation":
        return "continuation"

    # All chat tasks go through run_chat (detached vs inline decided internally)
    chat_id = body["chat_id"]
    stale_backend = body.get("backend")
    if stale_backend:
        logger.info("[worker] ignoring stale queued backend={} chat={}", stale_backend, chat_id)
    logger.info("[worker] SQS trigger for chat {}", chat_id)
    result = await run_chat(
        user_id=body.get("user_id"),
        chat_id=chat_id,
        bot_name=body.get("bot_name"),
        bot_tier=body.get("bot_tier"),
        vm_name=body.get("vm_name"),
        work_dir=body.get("work_dir"),
        post_hooks=body.get("post_hooks"),
        trace_id=body.get("trace_id"),
        role=validate_role(body.get("role") or legacy_topic_to_role(body.get("topic"))),
        skill=body.get("skill"),
        run_seq=body.get("run_seq"),
    )
    return result


def lambda_handler(event, context):
    """Handle SQS trigger with two-phase processing, or route scheduled actions."""
    # Scheduled event: no SQS records, carries an action field
    if "Records" not in event and "action" in event:
        action = event["action"]
        logger.info("[worker] scheduled action={} event={}", action, json.dumps(event))
        return _handle_scheduled_action(action, event)

    records = event.get("Records", [])
    upload_arn = os.environ.get("Y_AGENT_UPLOAD_QUEUE_ARN")
    if records and upload_arn and records[0].get("eventSourceARN") == upload_arn:
        from worker.steps.transfer_upload import handle_upload_message
        failures = []
        for record in records:
            try:
                asyncio.run(handle_upload_message(json.loads(record["body"])))
            except Exception:
                logger.warning("[upload] queue record deferred")
                failures.append({"itemIdentifier": record["messageId"]})
        return {"batchItemFailures": failures}

    async def main():
        # Compute deadline
        deadline_at = None
        if context and hasattr(context, "get_remaining_time_in_millis"):
            remaining_ms = context.get_remaining_time_in_millis()
            deadline_at = time.monotonic() + (remaining_ms - CONTINUATION_THRESHOLD_MS) / 1000
        lambda_req_id = context.aws_request_id if context and hasattr(context, "aws_request_id") else "local"

        # === Phase 1: Process the single SQS record (BatchSize=1) ===
        body = json.loads(records[0]["body"])
        result = await _process_record(body)

        # === Phase 2: Event loop (only when there are detached processes) ===
        if result not in ("continuation", "detached") and not get_running_processes():
            return {"status": "ok"}

        await _monitor_loop(deadline_at, lambda_req_id)
        return {"status": "ok"}

    result = asyncio.run(main())
    return result
