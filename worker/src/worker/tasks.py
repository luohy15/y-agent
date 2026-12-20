"""Celery tasks for y-agent worker."""

import asyncio
import uuid

from loguru import logger

from worker.celery_app import app
from worker.monitor import _monitor_loop
from worker.runner import run_chat
from storage.role import legacy_topic_to_role, validate_role


async def _run_chat_with_monitor(chat_id, bot_name, bot_tier, user_id, vm_name, work_dir,
                                  post_hooks, trace_id, role, skill, run_seq):
    result = await run_chat(
        user_id, chat_id, bot_name=bot_name, bot_tier=bot_tier, vm_name=vm_name, work_dir=work_dir,
        post_hooks=post_hooks, trace_id=trace_id, role=role, skill=skill,
        run_seq=run_seq,
    )
    if result in ("detached", "continuation"):
        req_id = f"celery-{uuid.uuid4().hex[:8]}"
        await _monitor_loop(deadline_at=None, lambda_req_id=req_id)


@app.task(name="worker.tasks.process_chat")
def process_chat(chat_id: str, bot_name: str = None, bot_tier: str = None, user_id: int = None, vm_name: str = None, work_dir: str = None, post_hooks: list = None, trace_id: str = None, role: str = None, skill: str = None, run_seq: int = None, topic: str = None, **legacy):
    """Run the agent loop for a chat."""
    try:
        stale_backend = legacy.pop("backend", None)
        if stale_backend:
            logger.info("Ignoring stale queued backend={} for chat {}", stale_backend, chat_id)
        if legacy:
            logger.info("Ignoring stale process_chat kwargs {} for chat {}", sorted(legacy), chat_id)
        role = validate_role(role or legacy_topic_to_role(topic))
        asyncio.run(_run_chat_with_monitor(
            chat_id, bot_name, bot_tier, user_id, vm_name, work_dir,
            post_hooks, trace_id, role, skill, run_seq,
        ))
        logger.info("Finished chat {}", chat_id)
    except Exception as e:
        logger.exception("Chat {} failed: {}", chat_id, e)
        # Defense-in-depth: if run_chat raised before setting running=False,
        # the chat would be stuck as running=True. Try to clear it.
        try:
            from storage.service import chat as chat_service
            from storage.repository.chat import _save_chat_by_id_sync
            from storage.util import generate_message_id, get_utc_iso8601_timestamp, get_unix_timestamp
            from storage.entity.dto import Message
            chat = chat_service.get_chat_by_id_sync(chat_id)
            if chat and chat.running:
                chat.running = False
                error_msg = Message(
                    id=generate_message_id(),
                    role="assistant",
                    content=f"Worker process crashed: {type(e).__name__}. The chat service will attempt to recover on the next message.",
                    timestamp=get_utc_iso8601_timestamp(),
                    unix_timestamp=get_unix_timestamp(),
                )
                chat.messages.append(error_msg)
                _save_chat_by_id_sync(chat)
                logger.info("Defense-in-depth: cleared running=True for stuck chat {}", chat_id)
        except Exception as inner_e:
            logger.exception("Failed to clear stuck running state for chat {}: {}", chat_id, inner_e)


@app.task(name="worker.tasks.recover_release_grants")
def recover_release_grants():
    """Local scheduling twin of the `recover_release_grants` Lambda action."""
    try:
        from worker.steps.recover_release_grants import handle_recover_release_grants
        asyncio.run(handle_recover_release_grants())
    except Exception as e:
        logger.exception("recover_release_grants failed: {}", e)


@app.task(name="worker.tasks.trigger_batch_download")
def trigger_batch_download():
    """Run batch_download_links once; pipeline lock dedupes concurrent runs."""
    try:
        from worker.steps.batch_download_links import handle_batch_download_links
        asyncio.run(handle_batch_download_links())
    except Exception as e:
        logger.exception("trigger_batch_download failed: {}", e)


@app.task(name="worker.tasks.generate_link_digest")
def generate_link_digest(user_id=None, date=None, notify=False):
    """Local scheduling twin of the `generate_link_digest` Lambda action."""
    try:
        from worker.steps.generate_link_digest import handle_generate_link_digest
        asyncio.run(handle_generate_link_digest(
            user_id=user_id, date_str=date, notify=notify,
        ))
    except Exception as e:
        logger.exception("generate_link_digest failed: {}", e)
