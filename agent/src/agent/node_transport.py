"""SSH transport helpers for maintainer-driven node maintenance (todo 5124 S5).

Every command here runs on an already-running node. Nothing in this module
wakes a hibernating instance or renews activity; the health path checks EC2
state first and never constructs a transport for a stopped node.
"""

from __future__ import annotations

import io
import shlex
from dataclasses import dataclass
from typing import Optional

import paramiko

SOURCE_PATHS = (
    "api",
    "worker",
    "admin",
    "storage",
    "agent",
    "cli",
    "scripts",
    "pyproject.toml",
    "uv.lock",
)


class NodeTransportError(RuntimeError):
    """A bounded SSH/command failure against one execution node."""


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str


def parse_ssh_target(vm_name: str) -> tuple[str, str, int]:
    """Parse ``[ssh:]user@host:port`` into ``(user, host, port)``."""
    if not vm_name:
        raise NodeTransportError("node has no SSH address")
    value = vm_name[len("ssh:"):] if vm_name.startswith("ssh:") else vm_name
    user, sep, hostport = value.partition("@")
    if not sep or not user or not hostport or "@" in hostport:
        raise NodeTransportError(f"invalid node SSH address: {vm_name!r}")
    host, port_sep, port_text = hostport.rpartition(":")
    if not port_sep:
        return user, hostport, 22
    if not host:
        raise NodeTransportError(f"invalid node SSH address: {vm_name!r}")
    try:
        port = int(port_text)
    except ValueError as exc:
        raise NodeTransportError(f"invalid node SSH port: {port_text!r}") from exc
    if not 0 < port <= 65535:
        raise NodeTransportError(f"invalid node SSH port: {port}")
    return user, host, port


def _quote(value: str) -> str:
    return shlex.quote(value)


class SSHNodeTransport:
    """Direct SSH/SFTP-free command transport for a running node."""

    def __init__(self, node, *, timeout: float = 10):
        self.node = node
        self.timeout = timeout
        token = node.api_token or ""
        if not token.strip():
            raise NodeTransportError(f"node {node.name} has no SSH private key")
        try:
            key = paramiko.Ed25519Key.from_private_key(io.StringIO(token))
        except Exception as exc:
            raise NodeTransportError(f"node {node.name} has an invalid Ed25519 SSH key") from exc
        user, host, port = parse_ssh_target(node.vm_name)
        self._client = paramiko.SSHClient()
        self._client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            self._client.connect(
                host,
                port=port,
                username=user,
                pkey=key,
                timeout=timeout,
                banner_timeout=timeout,
                auth_timeout=timeout,
            )
        except Exception as exc:
            self._client.close()
            raise NodeTransportError(
                f"node {node.name} SSH connect failed: {type(exc).__name__}"
            ) from exc
        transport = self._client.get_transport()
        if transport is not None:
            transport.set_keepalive(15)

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def run(self, command: str, *, timeout: int = 60, stdin: Optional[bytes] = None) -> CommandResult:
        try:
            channel = self._client.get_transport().open_session(timeout=timeout)
            channel.settimeout(timeout)
            channel.exec_command(command)
            if stdin is not None:
                writer = channel.makefile("wb")
                try:
                    writer.write(stdin)
                    writer.flush()
                finally:
                    writer.close()
                channel.shutdown_write()
            stdout_reader = channel.makefile("rb")
            stderr_reader = channel.makefile_stderr("rb")
            try:
                stdout = stdout_reader.read().decode("utf-8", "replace")
                stderr = stderr_reader.read().decode("utf-8", "replace")
            finally:
                stdout_reader.close()
                stderr_reader.close()
            exit_code = channel.recv_exit_status()
            channel.close()
            return CommandResult(exit_code=exit_code, stdout=stdout, stderr=stderr)
        except NodeTransportError:
            raise
        except Exception as exc:
            raise NodeTransportError(
                f"node {self.node.name} command failed: {type(exc).__name__}: {exc}"
            ) from exc

    def read_file(self, path: str) -> Optional[str]:
        quoted = _quote(path)
        result = self.run(f"if [ -f {quoted} ]; then cat -- {quoted}; else exit 3; fi", timeout=15)
        if result.exit_code != 0:
            return None
        return result.stdout

    def file_exists(self, path: str) -> bool:
        result = self.run(f"test -e {_quote(path)}", timeout=15)
        return result.exit_code == 0

    def write_file_atomic(self, path: str, content: str, *, mode: int = 0o644) -> None:
        quoted = _quote(path)
        directory = _quote(path.rsplit("/", 1)[0] or "/")
        base = path.rsplit("/", 1)[-1]
        command = (
            f"mkdir -p {directory} && "
            f"tmp=$(mktemp {directory}/.{_quote(base)}.XXXXXX) && "
            f"cat > \"$tmp\" && chmod {mode:o} \"$tmp\" && mv -f \"$tmp\" {quoted}"
        )
        result = self.run(command, timeout=15, stdin=content.encode("utf-8"))
        if result.exit_code != 0:
            raise NodeTransportError(f"write {path} failed: {result.stderr.strip()[:200]}")

    def remove_file(self, path: str) -> None:
        result = self.run(f"rm -f -- {_quote(path)}", timeout=15)
        if result.exit_code != 0:
            raise NodeTransportError(f"remove {path} failed: {result.stderr.strip()[:200]}")

    def git_head(self, repo: str) -> Optional[str]:
        result = self.run(f"git -C {_quote(repo)} rev-parse HEAD 2>/dev/null || true", timeout=15)
        value = result.stdout.strip()
        return value if len(value) == 40 and all(c in "0123456789abcdef" for c in value) else None

    def sync_git_checkout(self, repo: str, revision: str) -> str:
        """Best-effort git metadata sync after the archive push.

        New nodes are git checkouts (S4 provision verifies a clean checkout);
        the archive push is authoritative for files, then this updates HEAD so
        a later provision reconcile does not see the synced paths as dirty.
        """
        sha = _quote(revision)
        quoted_repo = _quote(repo)
        script = "\n".join(
            [
                "set -e",
                f"cd {quoted_repo}",
                "git rev-parse --git-dir >/dev/null 2>&1 || { echo no_git; exit 0; }",
                f"if ! git cat-file -e {sha}^{{commit}} 2>/dev/null; then "
                f"git fetch --quiet origin {sha} >/dev/null 2>&1 || {{ echo fetch_failed; exit 0; }}; fi",
                f"git cat-file -e {sha}^{{commit}} 2>/dev/null || {{ echo missing_commit; exit 0; }}",
                f"git checkout --force --detach {sha} >/dev/null 2>&1 || {{ echo checkout_failed; exit 0; }}",
                "echo ok",
            ]
        )
        result = self.run(script, timeout=180)
        if result.exit_code != 0:
            return "failed"
        value = result.stdout.strip().splitlines()[-1:] or [""]
        return value[0] or "failed"

    def has_venv(self, repo: str) -> bool:
        result = self.run(f"test -x {_quote(repo)}/.venv/bin/python", timeout=15)
        return result.exit_code == 0

    def backup_tree(self, repo: str, source_paths, backup_path: str) -> None:
        directory = _quote(backup_path.rsplit("/", 1)[0])
        commands = ["set -euo pipefail", f"mkdir -p {directory}", f"cd {_quote(repo)}"]
        commands.append("paths=\"\"")
        for path in source_paths:
            quote_path = _quote(path)
            commands.append(f"if [ -e {quote_path} ]; then paths=\"$paths {path}\"; fi")
        commands += [
            "[ -n \"$paths\" ] || { echo 'no source paths to back up' >&2; exit 4; }",
            f"tmp=$(mktemp {directory}/.backup.XXXXXX)",
            "tar -czf \"$tmp\" $paths",
            f"mv -f \"$tmp\" {_quote(backup_path)}",
        ]
        result = self.run("\n".join(commands), timeout=120)
        if result.exit_code != 0:
            raise NodeTransportError(f"backup failed: {result.stderr.strip()[:200]}")

    def _replace_from_stage(self, stage: str, source_paths, repo: str) -> None:
        commands = [f"cd {_quote(repo)}"]
        for path in source_paths:
            quote_path = _quote(path)
            commands.append(
                f"rm -rf -- {quote_path}; "
                f"if [ -e \"{stage}/{path}\" ]; then mv -- \"{stage}/{path}\" {quote_path}; fi"
            )
        commands.append(f"rm -rf -- {stage}")
        return "\n".join(commands)

    def sync_tree(self, archive: bytes, repo: str, source_paths) -> None:
        quoted_repo = _quote(repo)
        script = "\n".join(
            [
                "set -euo pipefail",
                f"cd {quoted_repo}",
                "stage=$(mktemp -d .node-stage.XXXXXX)",
                "trap 'rm -rf \"$stage\"' EXIT",
                "tar -xzf - -C \"$stage\"",
                self._replace_from_stage("$stage", source_paths, repo),
            ]
        )
        result = self.run(script, timeout=180, stdin=archive)
        if result.exit_code != 0:
            raise NodeTransportError(f"source sync failed: {result.stderr.strip()[:200]}")

    def restore_tree(self, backup_path: str, repo: str, source_paths) -> None:
        if not self.file_exists(backup_path):
            raise NodeTransportError(f"backup not found: {backup_path}")
        quoted_repo = _quote(repo)
        script = "\n".join(
            [
                "set -euo pipefail",
                f"cd {quoted_repo}",
                "stage=$(mktemp -d .node-stage.XXXXXX)",
                "trap 'rm -rf \"$stage\"' EXIT",
                f"tar -xzf {_quote(backup_path)} -C \"$stage\"",
                self._replace_from_stage("$stage", source_paths, repo),
            ]
        )
        result = self.run(script, timeout=180)
        if result.exit_code != 0:
            raise NodeTransportError(f"restore failed: {result.stderr.strip()[:200]}")

    def service_status(self) -> str:
        result = self.run(
            "systemctl is-active y-agent-file-service 2>/dev/null || true", timeout=15
        )
        return result.stdout.strip() or "unknown"

    def health_http_code(self) -> str:
        result = self.run(
            "curl -sS -o /dev/null -w '%{http_code}' --max-time 3 "
            "http://127.0.0.1:8080/health 2>/dev/null || true",
            timeout=15,
        )
        return result.stdout.strip() or "000"

    def restart_file_service(self) -> None:
        result = self.run("sudo -n systemctl restart y-agent-file-service", timeout=45)
        if result.exit_code != 0:
            raise NodeTransportError(
                f"restart y-agent-file-service failed: {result.stderr.strip()[:200]}"
            )

    def uv_sync(self, repo: str) -> None:
        command = (
            f"cd {_quote(repo)} && "
            "if command -v uv >/dev/null 2>&1; then UV=uv; "
            "elif [ -x \"$HOME/.local/bin/uv\" ]; then UV=\"$HOME/.local/bin/uv\"; "
            "else echo 'uv not found' >&2; exit 127; fi && "
            "\"$UV\" sync --locked"
        )
        result = self.run(command, timeout=300)
        if result.exit_code != 0:
            raise NodeTransportError(
                f"uv sync --locked failed: {result.stderr.strip()[:200]}"
            )
