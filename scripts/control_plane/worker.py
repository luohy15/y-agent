"""Persistent control-plane EC2 SQS worker (todo 5093, 5105).

Long-polls the job SQS queue, reusing the Lambda worker handlers.
Successful messages are deleted; failures stay on the queue for redelivery and
DLQ handling. Long-running handlers renew the message visibility timeout.

The detached-process monitor is a separate process (scripts.control_plane.monitor)
so worker deploys can overlap and drain without interrupting chat monitoring.
"""

import asyncio
import contextlib
import json
import os
import signal

from loguru import logger

from scripts.control_plane import load_worker_handler, write_runtime_marker

SQS_WAIT_TIME_SECONDS = 20
VISIBILITY_TIMEOUT_SECONDS = 120
VISIBILITY_RENEW_SECONDS = 30
SHUTDOWN_GRACE_SECONDS = 30


class MessageDeferred(Exception):
    """Handler asked for the SQS message to be redelivered without a failure."""


def _sqs_client():
    import boto3

    return boto3.client("sqs", region_name=os.environ.get("AWS_REGION", "us-east-1"))


def _set_visibility(client, queue_url: str, receipt_handle: str, timeout: int) -> bool:
    try:
        client.change_message_visibility(
            QueueUrl=queue_url,
            ReceiptHandle=receipt_handle,
            VisibilityTimeout=timeout,
        )
        return True
    except Exception as exc:
        logger.warning(
            "[control-plane-worker] visibility update failed queue={} timeout={} error={}",
            queue_url,
            timeout,
            type(exc).__name__,
        )
        return False


async def _release_message(client, queue_url: str, receipt_handle: str) -> None:
    await asyncio.to_thread(_set_visibility, client, queue_url, receipt_handle, 0)


async def _renew_visibility_loop(client, queue_url: str, receipt_handle: str):
    while True:
        await asyncio.sleep(VISIBILITY_RENEW_SECONDS)
        await asyncio.to_thread(
            _set_visibility,
            client,
            queue_url,
            receipt_handle,
            VISIBILITY_TIMEOUT_SECONDS,
        )


async def _process_message(client, queue_url: str, message: dict, handler):
    receipt_handle = message["ReceiptHandle"]
    heartbeat = asyncio.create_task(
        _renew_visibility_loop(client, queue_url, receipt_handle)
    )
    succeeded = False
    cancelled = False
    try:
        await handler(message)
        succeeded = True
    except asyncio.CancelledError:
        cancelled = True
        raise
    except MessageDeferred as exc:
        logger.info(
            "[control-plane-worker] message deferred queue={} reason={}",
            queue_url,
            exc,
        )
    except Exception as exc:
        logger.exception(
            "[control-plane-worker] message failed queue={} error={}",
            queue_url,
            type(exc).__name__,
        )
    finally:
        heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat
        if cancelled:
            # An interrupted handler is incomplete; make the message visible
            # immediately instead of waiting for the 120-second timeout.
            await _release_message(client, queue_url, receipt_handle)
    if not succeeded:
        return
    try:
        await asyncio.to_thread(
            client.delete_message,
            QueueUrl=queue_url,
            ReceiptHandle=receipt_handle,
        )
    except Exception as exc:
        logger.exception(
            "[control-plane-worker] delete failed queue={} error={}",
            queue_url,
            type(exc).__name__,
        )


async def _handle_job_message(message: dict):
    body = json.loads(message["Body"])
    if body.get("task_type") == "continuation":
        logger.info("[control-plane-worker] acknowledging continuation message")
        return
    result = await load_worker_handler()._process_record(body)
    if result == "retry":
        raise MessageDeferred(
            f"chat_id={body.get('chat_id', '?')} run_seq={body.get('run_seq')}"
        )
    logger.info(
        "[control-plane-worker] job processed task_type={} result={}",
        body.get("task_type", "chat"),
        result,
    )


async def _sleep_or_stop(stop_event: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


async def _queue_loop(label: str, queue_url: str, handler, stop_event: asyncio.Event):
    client = _sqs_client()
    logger.info("[control-plane-worker] polling queue={} url={}", label, queue_url)
    while not stop_event.is_set():
        try:
            response = await asyncio.to_thread(
                client.receive_message,
                QueueUrl=queue_url,
                MaxNumberOfMessages=1,
                WaitTimeSeconds=SQS_WAIT_TIME_SECONDS,
                VisibilityTimeout=VISIBILITY_TIMEOUT_SECONDS,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception(
                "[control-plane-worker] receive failed queue={} error={}",
                label,
                type(exc).__name__,
            )
            await _sleep_or_stop(stop_event, 5)
            continue
        messages = response.get("Messages") or []
        if stop_event.is_set():
            # The receive raced shutdown; hand any received message back at once.
            for message in messages:
                await _release_message(client, queue_url, message["ReceiptHandle"])
            break
        if not messages:
            continue
        await _process_message(client, queue_url, messages[0], handler)


def _install_signal_handlers(loop, stop_event: asyncio.Event) -> None:
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            pass


async def _main_async():
    job_queue_url = (os.environ.get("SQS_QUEUE_URL") or "").strip()
    if not job_queue_url:
        raise RuntimeError("SQS_QUEUE_URL is unset")
    stop_event = asyncio.Event()
    _install_signal_handlers(asyncio.get_running_loop(), stop_event)
    logger.info(
        "[control-plane-worker] starting job_queue=true visibility_timeout={} renew={}",
        VISIBILITY_TIMEOUT_SECONDS,
        VISIBILITY_RENEW_SECONDS,
    )
    tasks = [
        asyncio.create_task(
            _queue_loop("jobs", job_queue_url, _handle_job_message, stop_event)
        )
    ]

    write_runtime_marker("worker", "ready")
    stop_wait = asyncio.create_task(stop_event.wait())
    await asyncio.wait([*tasks, stop_wait], return_when=asyncio.FIRST_COMPLETED)
    if not stop_event.is_set():
        # A queue loop returned on its own; stop draining and let systemd restart.
        logger.error("[control-plane-worker] queue loop exited unexpectedly; stopping")
        stop_event.set()
    if not stop_wait.done():
        stop_wait.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stop_wait

    logger.info(
        "[control-plane-worker] stopping; draining in-flight handlers grace={}s",
        SHUTDOWN_GRACE_SECONDS,
    )
    _done, pending = await asyncio.wait(tasks, timeout=SHUTDOWN_GRACE_SECONDS)
    for task in pending:
        task.cancel()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for result in results:
        if isinstance(result, Exception) and not isinstance(result, asyncio.CancelledError):
            logger.error(
                "[control-plane-worker] queue loop stopped with error={}",
                type(result).__name__,
            )
    logger.info("[control-plane-worker] stopped")


def main():
    asyncio.run(_main_async())


if __name__ == "__main__":
    main()
