"""Maintainer node upgrade, rollback and read-only health checks (todo 5124 S5).

Run on the control plane (where node SSH keys are decryptable) or through
``y node upgrade|rollback|health``, which forwards this module over SSH.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent.node_health import run_health_check
from agent.node_upgrade import rollback_nodes, upgrade_nodes


def _default_source_dir() -> str:
    current = Path("/opt/y-agent/current")
    if current.exists():
        return str(current)
    return str(Path(__file__).resolve().parents[2])


def _add_target_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--user",
        action="append",
        default=[],
        help="Internal user id or email of the default node owner (repeatable).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="all_default",
        help="Select every default EC2 node.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report the plan without writing.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output.")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="node_ops")
    sub = parser.add_subparsers(dest="command", required=True)
    upgrade = sub.add_parser("upgrade", help="Push a fixed SHA to default nodes.")
    _add_target_args(upgrade)
    upgrade.add_argument("--sha", default=None, help="Fixed 40-char target SHA.")
    upgrade.add_argument(
        "--source-dir",
        default=_default_source_dir(),
        help="Control-plane checkout whose REVISION/source paths are pushed.",
    )
    rollback = sub.add_parser("rollback", help="Restore each node's previous revision.")
    _add_target_args(rollback)
    health = sub.add_parser("health", help="Read-only node health check (never wakes nodes).")
    _add_target_args(health)
    health.add_argument("--expected", default=None, help="Expected node revision for mismatch checks.")
    health.add_argument(
        "--notify",
        action="store_true",
        help="Send one gateway alert per new anomaly through the maintainer gateway.",
    )
    return parser


def _print_upgrade(summary: dict) -> None:
    if summary.get("dry_run"):
        print(f"dry-run: target={summary.get('target_sha')} source={summary.get('source_dir')}")
    for result in summary.get("results", []):
        user = result.get("user_id")
        node = result.get("node")
        if result.get("ok") and result.get("dry_run"):
            print(f"user={user} node={node} would-upgrade target={summary.get('target_sha')}")
        elif result.get("ok"):
            print(
                f"user={user} node={node} upgraded "
                f"{result.get('old_revision')} -> {result.get('revision')} "
                f"backup={result.get('backup')}"
            )
        else:
            print(
                f"user={user} node={node} FAILED stage={result.get('stage')} "
                f"error={result.get('error')} rolled_back={result.get('rolled_back')} "
                f"rollback_error={result.get('rollback_error')}"
            )
    for skipped in summary.get("skipped", []):
        print(f"user={skipped.get('user_id')} node={skipped.get('name')} skipped={skipped.get('reason')}")
    print(f"ok={summary.get('ok')}")


def _print_rollback(summary: dict) -> None:
    if summary.get("dry_run"):
        print("dry-run: would rollback selected nodes")
    for result in summary.get("results", []):
        user = result.get("user_id")
        node = result.get("node")
        if result.get("ok") and result.get("dry_run"):
            print(f"user={user} node={node} would-rollback")
        elif result.get("ok"):
            print(
                f"user={user} node={node} rolled back "
                f"{result.get('from_revision')} -> {result.get('revision')}"
            )
        else:
            print(
                f"user={user} node={node} FAILED error={result.get('error')} "
                f"restored_current={result.get('restored_current')} "
                f"restore_error={result.get('restore_error')}"
            )
    print(f"ok={summary.get('ok')}")


def _print_health(summary: dict) -> None:
    for node in summary.get("nodes", []):
        kinds = ",".join(anomaly["kind"] for anomaly in node.get("anomalies", []))
        print(
            f"user={node.get('user_id')} node={node.get('name')} "
            f"ec2={node.get('ec2_state')} skipped={node.get('skipped')} "
            f"ssh={node.get('ssh')} service={node.get('service_status')} "
            f"http={node.get('health_http')} revision={node.get('revision')} "
            f"expected={node.get('expected_revision')} "
            f"idle_stop={((node.get('idle_stop') or {}).get('decision'))} "
            f"anomalies={kinds or 'none'}"
        )
    print(
        f"ok={summary.get('ok')} anomalies={len(summary.get('anomalies', []))} "
        f"new={len(summary.get('new_anomalies', []))} alerted={summary.get('alerted')}"
    )


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "upgrade":
        summary = upgrade_nodes(
            source_dir=args.source_dir,
            target_sha=args.sha,
            user_specs=args.user,
            all_default=args.all_default,
            dry_run=args.dry_run,
        )
        if args.as_json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            _print_upgrade(summary)
        return 0 if summary.get("ok") else 1
    if args.command == "rollback":
        summary = rollback_nodes(
            user_specs=args.user,
            all_default=args.all_default,
            dry_run=args.dry_run,
        )
        if args.as_json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            _print_rollback(summary)
        return 0 if summary.get("ok") else 1
    if args.command == "health":
        summary = run_health_check(
            user_specs=args.user,
            all_default=args.all_default,
            expected_revision=args.expected,
            notify=args.notify,
            dry_run=args.dry_run,
        )
        if args.as_json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            _print_health(summary)
        return 0 if summary.get("ok") else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
