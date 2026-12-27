#!/usr/bin/env python3
"""Maintainer entry point for destroying a user's default EC2 node (todo 5124 S6).

Runs locally with the maintainer AWS profile and production database env:

    uv run python scripts/node_destroy.py --user <id> --dry-run
    uv run python scripts/node_destroy.py --user <id> --confirm

The flow is re-entrant and audited. ``--dry-run`` is read-only (no AWS or
database writes); ``--confirm`` is required to terminate and clean resources.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def _parse(args: list[str]):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", required=True, help="Target user public id or internal id")
    parser.add_argument("--dry-run", action="store_true", help="Read-only plan; mutate nothing")
    parser.add_argument("--confirm", action="store_true", help="Confirm irreversible destroy")
    parser.add_argument("--keep-snapshot", action="store_true",
                        help="Snapshot attached EBS volumes before termination")
    parser.add_argument("--actor", default=None, help="Audit actor identity")
    return parser.parse_args(args)


def main(argv: list[str] | None = None) -> int:
    from storage.global_config import load_global_config

    load_global_config()
    args = _parse(sys.argv[1:] if argv is None else argv)
    from agent.node_destroy import (
        DestroyFailed,
        DestroyRefused,
        destroy_default_node,
        resolve_actor,
        resolve_target_user,
    )
    try:
        actor = resolve_actor(args.actor)
        user_id, public_id = resolve_target_user(args.user)
        result = destroy_default_node(
            actor,
            user_id,
            user_public_id=public_id,
            dry_run=args.dry_run,
            confirm=args.confirm,
            keep_snapshot=args.keep_snapshot,
        )
    except DestroyRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    except DestroyFailed as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
