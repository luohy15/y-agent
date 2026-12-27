"""Maintainer node maintenance commands forwarded to the control plane."""

import os
import shlex
import subprocess
import textwrap
from pathlib import Path

import click

CONTROL_PLANE_ENV_FILE = "/etc/y-agent/control-plane.env"
CONTROL_PLANE_WORKDIR = "/opt/y-agent/current"
CONTROL_PLANE_PYTHON = "/opt/y-agent/current/.venv/bin/python"
REQUIRED_ENV_KEYS = ("DATABASE_URL", "Y_AGENT_MODULE_MAINTAINER_USER_ID")


def _env_loader_source(
    *,
    env_file: str = CONTROL_PLANE_ENV_FILE,
    workdir: str = CONTROL_PLANE_WORKDIR,
    module: str = "scripts.control_plane.node_ops",
) -> str:
    """Return a Python loader that parses the systemd env file literally.

    The file is KEY=value (no shell syntax like export or expansion). Parsing it
    in Python keeps values with `$`, backticks, quotes or spaces literal and
    explicitly exports every key to the node_ops process instead of relying on
    bash `source`, which would leave them as unexported shell variables.
    """
    required = ", ".join(repr(key) for key in REQUIRED_ENV_KEYS)
    return textwrap.dedent(
        f"""\
        import os
        import runpy
        import sys

        env_file = {env_file!r}
        workdir = {workdir!r}
        required = ({required},)
        values = {{}}
        with open(env_file, encoding="utf-8") as handle:
            for raw in handle:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[len("export "):].strip()
                if "=" not in line:
                    raise SystemExit(f"invalid control-plane env line: {{line[:40]}}")
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if not key or key[0].isdigit() or not all(ch.isalnum() or ch == "_" for ch in key):
                    raise SystemExit(f"invalid control-plane env key: {{key[:40]}}")
                if len(value) >= 2 and value[0] == value[-1] and value[0] in (chr(34), chr(39)):
                    value = value[1:-1]
                values[key] = value
        os.environ.update(values)
        missing = [key for key in required if not os.environ.get(key)]
        if missing:
            raise SystemExit(
                "control-plane env is missing required variables: " + ", ".join(missing)
            )
        os.chdir(workdir)
        if workdir not in sys.path:
            sys.path.insert(0, workdir)
        sys.argv = [{module!r}, *sys.argv[1:]]
        runpy.run_module({module!r}, run_name="__main__", alter_sys=True)
        """
    ).strip()


def _build_remote_command(
    args: list[str],
    *,
    env_file: str = CONTROL_PLANE_ENV_FILE,
    workdir: str = CONTROL_PLANE_WORKDIR,
    python: str = CONTROL_PLANE_PYTHON,
    module: str = "scripts.control_plane.node_ops",
) -> str:
    loader = _env_loader_source(env_file=env_file, workdir=workdir, module=module)
    payload = " ".join(shlex.quote(part) for part in args)
    command = f"sudo -n {shlex.quote(python)} -c {shlex.quote(loader)}"
    if payload:
        command = f"{command} {payload}"
    return command


def _env_value(key: str) -> str:
    value = os.environ.get(key, "").strip()
    if value:
        return value
    workspace = os.environ.get("Y_AGENT_WORKSPACE", "/Users/roy/luohy15")
    candidates = [
        Path(workspace) / "code" / "y-agent" / ".env",
        Path.cwd() / ".env",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.startswith(f"{key}="):
                    value = line.split("=", 1)[1].strip()
                    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                        value = value[1:-1]
                    if value:
                        return value
        except OSError:
            continue
    return ""


def _run_remote_node_ops(args: list[str]) -> int:
    host = _env_value("CONTROL_PLANE_HOST") or _env_value("CONTROL_PLANE_ORIGIN_DOMAIN")
    if not host:
        raise click.ClickException(
            "control plane target is not configured (CONTROL_PLANE_HOST/CONTROL_PLANE_ORIGIN_DOMAIN)"
        )
    user = _env_value("CONTROL_PLANE_USER") or "roy"
    port = _env_value("CONTROL_PLANE_PORT") or "22"
    key = os.path.expanduser(_env_value("CONTROL_PLANE_SSH_KEY"))
    if key and not Path(key).is_file():
        raise click.ClickException(f"control plane SSH key not found: {key}")
    remote = _build_remote_command(args)
    command = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "IdentitiesOnly=yes",
    ]
    if key:
        command += ["-i", key]
    command += ["-p", str(port), f"{user}@{host}", remote]
    try:
        completed = subprocess.run(command, check=False)
    except OSError as exc:
        raise click.ClickException(f"failed to run ssh: {exc}") from exc
    return completed.returncode


def _forward(args, ctx) -> None:
    ctx.exit(_run_remote_node_ops(args))


def _target_args(users, all_default, extra: list[str]) -> list[str] | None:
    args = []
    for user in users:
        args += ["--user", user]
    if all_default:
        args.append("--all")
    if not users and not all_default:
        raise click.UsageError("pass --user at least once or --all")
    return args + extra


@click.command("upgrade")
@click.option("--user", "users", multiple=True, help="User id or email of the default node owner.")
@click.option("--all", "all_default", is_flag=True, help="Upgrade every default EC2 node.")
@click.option("--sha", default=None, help="Fixed 40-char SHA; defaults to the control-plane REVISION.")
@click.option("--dry-run", is_flag=True, help="Print the plan without writing.")
@click.option("--json-output", "as_json", is_flag=True, help="Print JSON output.")
@click.pass_context
def node_upgrade(ctx, users, all_default, sha, dry_run, as_json):
    """Push a fixed revision SHA to default nodes and restart file services."""
    args = ["upgrade"] + _target_args(users, all_default, [])
    if sha:
        args += ["--sha", sha]
    if dry_run:
        args.append("--dry-run")
    if as_json:
        args.append("--json")
    _forward(args, ctx)


@click.command("rollback")
@click.option("--user", "users", multiple=True, help="User id or email of the default node owner.")
@click.option("--all", "all_default", is_flag=True, help="Roll back every default EC2 node.")
@click.option("--dry-run", is_flag=True, help="Print the plan without writing.")
@click.option("--json-output", "as_json", is_flag=True, help="Print JSON output.")
@click.pass_context
def node_rollback(ctx, users, all_default, dry_run, as_json):
    """Restore the previous revision recorded on each node."""
    args = ["rollback"] + _target_args(users, all_default, [])
    if dry_run:
        args.append("--dry-run")
    if as_json:
        args.append("--json")
    _forward(args, ctx)


@click.command("health")
@click.option("--user", "users", multiple=True, help="User id or email of the default node owner.")
@click.option("--all", "all_default", is_flag=True, help="Check every default EC2 node.")
@click.option("--expected", default=None, help="Expected node revision for mismatch checks.")
@click.option("--notify", is_flag=True, help="Send one gateway alert per new anomaly.")
@click.option("--dry-run", is_flag=True, help="Read-only check that never sends or records alerts.")
@click.option("--json-output", "as_json", is_flag=True, help="Print JSON output.")
@click.pass_context
def node_health(ctx, users, all_default, expected, notify, dry_run, as_json):
    """Read-only health check (EC2/SSH/health/REVISION/idle-stop, never wakes)."""
    args = ["health"] + _target_args(users, all_default, [])
    if expected:
        args += ["--expected", expected]
    if notify:
        args.append("--notify")
    if dry_run:
        args.append("--dry-run")
    if as_json:
        args.append("--json")
    _forward(args, ctx)
