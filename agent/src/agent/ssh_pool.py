"""SSH connection pool — reuse connections to the same host.

Keys are the anchor endpoint, plus one jump client per non-default node. The
anchor client stays in the pool for as long as any jump opened through it.
"""

import hashlib
import io
import select
import threading
import time
from typing import Dict, Tuple

import paramiko
from loguru import logger

from agent.claude_code import _enable_keepalive, _parse_ssh_target
from agent.ec2_wake import ensure_and_touch_vm


SSH_CONNECT_TIMEOUT_SECONDS = 30
IDLE_POOL_TTL_SECONDS = 120


def _connect_vm_client(
    vm_config,
    *,
    timeout: float,
    banner_timeout: float | None = None,
    auth_timeout: float | None = None,
    keepalive: bool = False,
) -> paramiko.SSHClient:
    """Open one direct SSH client for a VmConfig with the given timeouts."""
    user, host, port = _parse_ssh_target(vm_config.vm_name)
    key_obj = paramiko.Ed25519Key.from_private_key(io.StringIO(vm_config.api_token))
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    connect_kwargs = dict(
        port=port,
        username=user,
        pkey=key_obj,
        timeout=timeout,
    )
    if banner_timeout is not None:
        connect_kwargs["banner_timeout"] = banner_timeout
    if auth_timeout is not None:
        connect_kwargs["auth_timeout"] = auth_timeout
    client.connect(host, **connect_kwargs)
    if keepalive:
        _enable_keepalive(client)
    return client


def _close_quietly(client) -> None:
    try:
        client.close()
    except Exception:
        pass


def _idle_client_alive(client) -> bool:
    """Whether an idle pooled client's transport is still usable.

    `is_active()` alone can lag a server-side close by a scheduling tick: the
    peer's FIN sits readable on the socket before paramiko's transport thread
    marks the transport inactive. Treat readable data on an idle transport as
    stale (a healthy idle transport has no pending data) and give the transport
    thread a brief chance to consume EOF before discarding.
    """
    transport = client.get_transport()
    if not (transport and transport.is_active()):
        return False
    sock = getattr(transport, "sock", None)
    if sock is None:
        return False
    try:
        readable, _, _ = select.select([sock], [], [], 0)
    except (OSError, ValueError):
        return False
    if not readable:
        return True
    for _ in range(10):
        time.sleep(0.002)
        if not transport.is_active():
            return False
        try:
            readable, _, _ = select.select([sock], [], [], 0)
        except (OSError, ValueError):
            return False
        if not readable:
            return True
    return False


class SSHPool:
    """Pool SSH connections keyed by endpoint, or by jump identity.

    Usage:
        pool = SSHPool()
        client = pool.get_or_create(vm_config)      # default direct session
        client = pool.get_or_create(node_target)    # direct or jump descriptor
        pool.close_all()  # at shutdown
    """

    def __init__(self):
        self._clients: Dict[Tuple, paramiko.SSHClient] = {}
        self._deadlines: Dict[Tuple, float] = {}
        self._lock = threading.Lock()
        self._reaper_cond = threading.Condition(self._lock)
        self._reaper: threading.Thread | None = None

    def _make_key(self, vm_config) -> Tuple[str, int, str]:
        user, host, port = _parse_ssh_target(vm_config.vm_name)
        return (host, port, user or "")

    def _borrow_key(self, vm_config) -> Tuple[str, str, int, str]:
        user, host, port = _parse_ssh_target(vm_config.vm_name)
        fingerprint = hashlib.sha256(vm_config.api_token.encode("utf-8")).hexdigest()
        return (user or "", host, port, fingerprint)

    def _discard(self, key) -> None:
        self._deadlines.pop(key, None)
        client = self._clients.pop(key, None)
        if client is None:
            return
        _close_quietly(client)

    def _start_reaper_locked(self) -> None:
        if self._reaper is not None and self._reaper.is_alive():
            return
        self._reaper = threading.Thread(
            target=self._reap_idle_slots, name="ssh-pool-reaper", daemon=True,
        )
        self._reaper.start()

    def _reap_idle_slots(self) -> None:
        while True:
            expired = []
            with self._reaper_cond:
                deadlines = [d for key, d in self._deadlines.items() if key in self._clients]
                if not deadlines:
                    self._reaper = None
                    return
                now = time.monotonic()
                wait = min(deadlines) - now
                if wait > 0:
                    self._reaper_cond.wait(timeout=wait)
                    continue
                for key, deadline in list(self._deadlines.items()):
                    if deadline > now:
                        continue
                    self._deadlines.pop(key, None)
                    client = self._clients.pop(key, None)
                    if client is not None:
                        expired.append(client)
            for client in expired:
                _close_quietly(client)

    def _drop_jumps(self) -> None:
        for key in [item for item in self._clients if item and item[0] == "jump"]:
            self._discard(key)

    def _get_or_create_vm(self, vm_config) -> paramiko.SSHClient:
        key = self._make_key(vm_config)
        client = self._clients.get(key)
        if client:
            transport = client.get_transport()
            if transport and transport.is_active():
                return client
            logger.info("ssh_pool: stale connection to {}:{}, reconnecting", key[0], key[1])
            self._discard(key)
            self._drop_jumps()

        ensure_and_touch_vm(vm_config)
        client = _connect_vm_client(
            vm_config,
            timeout=SSH_CONNECT_TIMEOUT_SECONDS,
            keepalive=True,
        )

        self._clients[key] = client
        logger.info("ssh_pool: new connection to {}:{} (pool size={})", key[0], key[1], len(self._clients))
        return client

    def borrow_vm(self, vm_config, *, timeout: float) -> paramiko.SSHClient:
        """Lend one idle connection for an exclusive command, or open one.

        An idle connection whose transport is no longer active is discarded and
        replaced. A connection currently lent out is not in `_clients`, so a
        concurrent caller opens a temporary connection instead of sharing a
        transport.
        """
        key = self._borrow_key(vm_config)
        with self._lock:
            client = self._clients.pop(key, None)
            deadline = self._deadlines.pop(key, None)
        if client is not None:
            if deadline is not None and deadline > time.monotonic() and _idle_client_alive(client):
                return client
            logger.info("ssh_pool: stale connection to {}:{}, reconnecting", key[1], key[2])
            _close_quietly(client)

        client = _connect_vm_client(
            vm_config,
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout,
            keepalive=True,
        )
        logger.info("ssh_pool: new borrowed connection to {}:{}", key[1], key[2])
        return client

    def return_vm(self, vm_config, client) -> None:
        """Return a healthy connection to the idle slot, or close it."""
        key = self._borrow_key(vm_config)
        transport = client.get_transport()
        if not (transport and transport.is_active()):
            _close_quietly(client)
            return
        with self._lock:
            existing = self._clients.get(key)
            if existing is None:
                self._clients[key] = client
                self._deadlines[key] = time.monotonic() + IDLE_POOL_TTL_SECONDS
                self._start_reaper_locked()
                self._reaper_cond.notify_all()
                return
            existing_transport = existing.get_transport()
            if existing_transport and existing_transport.is_active():
                to_close = client
            else:
                self._clients[key] = client
                self._deadlines[key] = time.monotonic() + IDLE_POOL_TTL_SECONDS
                to_close = existing
            self._start_reaper_locked()
            self._reaper_cond.notify_all()
        _close_quietly(to_close)

    def get_or_create(self, target):
        """Get an existing connection for a NodeTarget, or a direct VmConfig.

        The VmConfig form is the generic default-node path used by image and
        Telegram transfers; chat execution passes a NodeTarget.
        """
        from agent.chat_target import NodeTarget, open_jump_client

        if not isinstance(target, NodeTarget):
            return self._get_or_create_vm(target)

        if target.transport == "vm":
            return self._get_or_create_vm(target.anchor)

        key = ("jump", target.host, target.port, target.user or "")
        client = self._clients.get(key)
        if client:
            transport = client.get_transport()
            if transport and transport.is_active():
                return client
            logger.info("ssh_pool: stale jump to {}:{}, reconnecting", target.host, target.port)
            self._discard(key)

        outer = self._get_or_create_vm(target.anchor)
        jump = open_jump_client(outer, target)
        self._clients[key] = jump
        logger.info("ssh_pool: new jump to {}:{} (pool size={})", target.host, target.port, len(self._clients))
        return jump

    def close_idle(self, vm_config) -> None:
        """Close idle connections for one VM so no pooled SSH session lingers.

        Idle-stop requires exactly one established sshd connection (its own
        probe); any cached pool connection would otherwise block hibernation as
        ssh_busy.
        """
        keys = []
        try:
            keys.append(self._borrow_key(vm_config))
        except Exception:
            pass
        try:
            keys.append(self._make_key(vm_config))
        except Exception:
            pass
        for key in keys:
            with self._lock:
                self._deadlines.pop(key, None)
                client = self._clients.pop(key, None)
            if client is not None:
                _close_quietly(client)
        with self._reaper_cond:
            self._reaper_cond.notify_all()

    def close_all(self):
        """Close jump clients first, then the anchor sessions they depend on."""
        self._drop_jumps()
        with self._reaper_cond:
            clients = list(self._clients.values())
            self._clients.clear()
            self._deadlines.clear()
            self._reaper_cond.notify_all()
        for client in clients:
            try:
                client.close()
            except Exception:
                pass
        logger.info("ssh_pool: closed all connections")
