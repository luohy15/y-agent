#!/usr/bin/env python3
"""Copy the tenant master key from the private file to the production SSM parameter.

`sync-ssm` is the only action and refuses to run without `--confirm-ssm-copy`.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "storage/src"))

from storage.crypto import custody  # noqa: E402
from storage.crypto.tenant import TenantCryptoError  # noqa: E402


def sync_ssm(args: list[str]) -> int:
    """Copy the private file to the production parameter. Refuses every other target."""
    if "--confirm-ssm-copy" not in args or "--target" not in args:
        print("SSM copy is not authorized. Refusing.", file=sys.stderr)
        return 1
    try:
        target = args[args.index("--target") + 1]
        stack = os.environ.get("Y_AGENT_STACK", "")
        configured = os.environ.get(custody.PARAMETER_ENV, "").strip()
        parameter = configured or custody.PRODUCTION_PARAMETER
        # Refuse non-production and non-production paths before reading the file or AWS.
        custody.assert_production_copy(target=target, stack=stack, parameter=parameter)
        if os.environ.get("Y_AGENT_TENANT_MASTER_KEY_ID", "").strip() or os.environ.get("Y_AGENT_TENANT_MASTER_KEYS", ""):
            raise TenantCryptoError("tenant_master_key_config_invalid")
        loaded = custody.load_private_file()
        if loaded is None:
            raise TenantCryptoError("tenant_master_key_config_invalid")
        import boto3
        region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or custody._REGION
        client = boto3.client("ssm", region_name=region)
        custody.copy_to_ssm(client, loaded, target=target, stack=stack, parameter=parameter)
    except Exception:
        print("SSM copy refused.", file=sys.stderr)
        return 1
    print("ssm copy parity ok")
    return 0


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "sync-ssm":
        return sync_ssm(sys.argv[2:])
    print("Usage: scripts/tenant_deploy.py sync-ssm --confirm-ssm-copy --target <target>", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
