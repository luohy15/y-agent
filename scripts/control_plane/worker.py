"""Persistent control-plane EC2 worker (todo 5093).

Long-polls the job and upload SQS queues, reusing the Lambda worker handlers,
and keeps the detached-process monitor loop running with a stable lease owner.
Successful messages are deleted; failures stay on the queue for redelivery and
DLQ handling. Long-running handlers renew the message visibility timeout.
"""

import asyncio
import contextlib
import json
import os
import socket
import urllib.request

from loguru import logger

from scripts.control_plane import load_worker_handler

SQS_WAIT_TIME_SECONDS = 20
VISIBILITY_TIMEOUT_SECONDS = 960
VISIBILITY_RENEW_SECONDS = 60


def _sqs_client():
    import boto3

    return boto3.client("sqs", region_name=os.environ.get("AWS_REGION", "us-east-1"))


def _monitor_owner_id() -> str:
    """Stable monitor lease owner id for this control-plane instance."""
    override = (os.environ.get("Y_AGENT_CONTROL_PLANE_ID") or "").strip()
    if override:
        return override
    try:
        token_request = urllib.request.Request(
            "http://169.254.169.254/latest/api/token",
            method="PUT",
            headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"},
        )
        with urllib.request.urlopen(token_request, timeout=1) as response:
            token = response.read().decode("utf-8").strip()
        metadata_request = urllib.request.Request(
            "http://169.254.169.254/latest/meta-data/instance-id",
            headers={"X-aws-ec2-metadata-token": token},
        )
        with urllib.request.urlopen(metadata_request, timeout=1) as response:
            instance_id = response.read().decode("utf-8").strip()
        if instance_id:
            return instance_id
    except Exception:
        pass
    return socket.gethostname() or f"control-plane-{os.getpid()}"


async def _renew_visibility_loop(client, queue_url: str, receipt_handle: str):
    while True:
        await asyncio.sleep(VISIBILITY_RENEW_SECONDS)
        try:
            await asyncio.to_thread(
                client.change_message_visibility,
                QueueUrl=queue_url,
                ReceiptHandle=receipt_handle,
                VisibilityTimeout=VISIBILITY_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.warning(
                "[control-plane-worker] visibility renew failed queue={} error={}",
                queue_url,
                type(exc).__name__,
            )


async def _process_message(client, queue_url: str, message: dict, handler):
    receipt_handle = message["ReceiptHandle"]
    heartbeat = asyncio.create_task(
        _renew_visibility_loop(client, queue_url, receipt_handle)
    )
    succeeded = False
    try:
        await handler(message)
        succeeded = True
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
    logger.info(
        "[control-plane-worker] job processed task_type={} result={}",
        body.get("task_type", "chat"),
        result,
    )


async def _handle_upload_message(message: dict):
    body = json.loads(message["Body"])
    from worker.steps.transfer_upload import handle_upload_message

    await handle_upload_message(body)
    logger.info("[control-plane-worker] upload message processed")


async def _queue_loop(label: str, queue_url: str, handler):
    client = _sqs_client()
    logger.info("[control-plane-worker] polling queue={} url={}", label, queue_url)
    while True:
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
            await asyncio.sleep(5)
            continue
        messages = response.get("Messages") or []
        if not messages:
            continue
        await _process_message(client, queue_url, messages[0], handler)


async def _monitor_supervisor(owner_id: str):
    from worker.monitor import _monitor_loop

    while True:
        try:
            await _monitor_loop(deadline_at=None, owner_id=owner_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception(
                "[control-plane-worker] monitor loop failed; restarting error={}",
                type(exc).__name__,
            )
            await asyncio.sleep(5)


async def _main_async():
    job_queue_url = (os.environ.get("SQS_QUEUE_URL") or "").strip()
    upload_queue_url = (os.environ.get("Y_AGENT_UPLOAD_QUEUE_URL") or "").strip()
    if not job_queue_url and not upload_queue_url:
        raise RuntimeError("SQS_QUEUE_URL and Y_AGENT_UPLOAD_QUEUE_URL are both unset")
    owner_id = _monitor_owner_id()
    logger.info(
        "[control-plane-worker] starting owner_id={} job_queue={} upload_queue={}",
        owner_id,
        bool(job_queue_url),
        bool(upload_queue_url),
    )
    tasks = [asyncio.create_task(_monitor_supervisor(owner_id))]
    if job_queue_url:
        tasks.append(
            asyncio.create_task(_queue_loop("jobs", job_queue_url, _handle_job_message))
        )
    else:
        logger.warning("[control-plane-worker] SQS_QUEUE_URL is unset; job polling disabled")
    if upload_queue_url:
        tasks.append(
            asyncio.create_task(
                _queue_loop("uploads", upload_queue_url, _handle_upload_message)
            )
        )
    else:
        logger.warning(
            "[control-plane-worker] Y_AGENT_UPLOAD_QUEUE_URL is unset; upload polling disabled"
        )
    await asyncio.gather(*tasks)


def main():
    try:
        asyncio.run(_main_async())
    except KeyboardInterrupt:
        logger.info("[control-plane-worker] interrupted; stopping")


if __name__ == "__main__":
    main()
