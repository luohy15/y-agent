"""Default-node lookup and EC2 private-IP resolution for the file relay (todo 5115).

The relay only connects to the EC2 instance registered as the user's default
``vm_config`` node. Private addresses are read through EC2 ``DescribeInstances``
with a short TTL cache; a failed upstream connection invalidates the cached
entry so a stopped or restarted instance is re-checked before the next attempt.
"""

from __future__ import annotations

import ipaddress
import os
import threading
import time
from dataclasses import dataclass
from typing import Optional

import boto3
from loguru import logger

from storage.service import vm_config as vm_service

IP_CACHE_TTL_SECONDS = 60.0
FILE_SERVICE_PORT = 8080


class NodeLookupError(Exception):
    """A routing failure mapped to an HTTP status by the relay app."""

    status_code = 503
    detail = "Default node is unavailable"

    def __init__(self, detail: Optional[str] = None):
        if detail is not None:
            self.detail = detail
        super().__init__(self.detail)


class NoDefaultNode(NodeLookupError):
    status_code = 404
    detail = "No default node is configured"


class DefaultNodeHasNoInstance(NodeLookupError):
    status_code = 403
    detail = "Default node has no EC2 instance"


class NodeUnavailable(NodeLookupError):
    status_code = 503
    detail = "Default node is unavailable"


@dataclass(frozen=True)
class ResolvedNode:
    instance_id: str
    region: str
    private_ip: str


@dataclass(frozen=True)
class _CacheEntry:
    region: str
    private_ip: str
    expires_at: float


def lookup_default_ec2(user_id: int) -> tuple[str, str]:
    """Return ``(ec2_instance_id, ec2_region)`` for the user's default node."""
    try:
        config = vm_service.get_config(user_id, vm_service.DEFAULT_NODE)
    except Exception as exc:
        logger.warning("file_relay: default node lookup failed user={} error={}", user_id, type(exc).__name__)
        raise NodeUnavailable() from exc
    if config is None:
        raise NoDefaultNode()
    if not getattr(config, "enabled", True):
        raise NodeUnavailable("Default node is disabled")
    instance_id = (getattr(config, "ec2_instance_id", "") or "").strip()
    if not instance_id:
        raise DefaultNodeHasNoInstance()
    region = (getattr(config, "ec2_region", "") or "").strip()
    if not region:
        region = (os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1").strip()
    return instance_id, region


class NodeResolver:
    """Resolve registered EC2 instances to private IPv4 addresses with a TTL cache."""

    def __init__(self, ttl_seconds: float = IP_CACHE_TTL_SECONDS):
        self._ttl_seconds = ttl_seconds
        self._cache: dict[str, _CacheEntry] = {}
        self._clients: dict[str, object] = {}
        self._lock = threading.Lock()

    def _client(self, region: str):
        with self._lock:
            client = self._clients.get(region)
        if client is None:
            client = boto3.client("ec2", region_name=region)
            with self._lock:
                self._clients.setdefault(region, client)
        return client

    def invalidate(self, instance_id: str) -> None:
        with self._lock:
            self._cache.pop(instance_id, None)

    def _describe(self, instance_id: str, region: str) -> str:
        try:
            response = self._client(region).describe_instances(InstanceIds=[instance_id])
        except Exception as exc:
            logger.warning(
                "file_relay: describe failed instance={} region={} error={}",
                instance_id,
                region,
                type(exc).__name__,
            )
            raise NodeUnavailable() from exc
        instances = [
            instance
            for reservation in response.get("Reservations", [])
            for instance in reservation.get("Instances", [])
        ]
        if not instances:
            raise NodeUnavailable()
        instance = instances[0]
        state = ((instance.get("State") or {}).get("Name") or "").strip()
        private_ip = (instance.get("PrivateIpAddress") or "").strip()
        if state != "running" or not private_ip:
            raise NodeUnavailable()
        try:
            ipaddress.IPv4Address(private_ip)
        except ValueError as exc:
            raise NodeUnavailable() from exc
        return private_ip

    def resolve(self, instance_id: str, region: str, *, force: bool = False) -> ResolvedNode:
        now = time.monotonic()
        if not force:
            with self._lock:
                entry = self._cache.get(instance_id)
            if entry is not None and entry.region == region and entry.expires_at > now:
                return ResolvedNode(instance_id, region, entry.private_ip)
        private_ip = self._describe(instance_id, region)
        with self._lock:
            self._cache[instance_id] = _CacheEntry(
                region=region,
                private_ip=private_ip,
                expires_at=time.monotonic() + self._ttl_seconds,
            )
        return ResolvedNode(instance_id, region, private_ip)
