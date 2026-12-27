#!/usr/bin/env python3
"""Provision or reconcile a user's default EC2 execution node (todo 5124).

Run on the maintainer default node from this checkout:

    uv run python scripts/provision_user_node.py <user> --dry-run
    uv run python scripts/provision_user_node.py <user>

The same operation is available as ``y node provision <user>``.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent" / "src"))
sys.path.insert(0, str(ROOT / "storage" / "src"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env", override=False)

from agent.node_provision import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
