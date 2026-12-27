#!/usr/bin/env python3
"""Sync CloudFront KVS file-service origin mappings from default EC2 nodes.

Run from this checkout after the CloudFormation stack adds a tenant's VPC origin
and distribution origin: uv run python scripts/file_origin_routes.py [--dry-run]
[--prune]

Each user's default ``vm_config`` row with an EC2 instance is matched to the
distribution origin whose VPC origin points at that instance ARN. The resulting
``u:<internal user id> -> <distribution origin id>`` entries feed the
``file-origin-router`` CloudFront Function (todo 5115). ``--prune`` removes
stale ``u:*`` keys for users that no longer have a matched default origin.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import boto3
from botocore.exceptions import ClientError
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "storage" / "src"))

from storage.global_config import load_global_config  # noqa: E402
from storage.service import vm_config  # noqa: E402

DEFAULT_DISTRIBUTION_ID = "E29HM525VJXM9T"
DEFAULT_STORE_NAME = "y-agent-file-origins"
KEY_PREFIX = "u:"


def _client(service: str, region: str):
    return boto3.client(service, region_name=region)


def _aws_cli_json(args: list[str], region: str) -> dict:
    """Run a CloudFront KVS data-plane AWS CLI call (SigV4A via bundled CRT)."""
    command = ["aws", *args, "--region", region, "--output", "json"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or "aws command failed"
        raise SystemExit(message)
    output = result.stdout.strip()
    return json.loads(output) if output else {}


def _distribution_origins(cloudfront, distribution_id: str) -> list[dict]:
    response = cloudfront.get_distribution_config(Id=distribution_id)
    return list(response["DistributionConfig"]["Origins"]["Items"])


def _vpc_origin_arns(cloudfront) -> dict[str, str]:
    arns: dict[str, str] = {}
    marker = None
    while True:
        kwargs = {"MaxItems": "100"}
        if marker:
            kwargs["Marker"] = marker
        response = cloudfront.list_vpc_origins(**kwargs)
        listing = response["VpcOriginList"]
        for item in listing.get("Items", []):
            arn = item.get("OriginEndpointArn") or item.get("VpcOriginEndpointConfig", {}).get("Arn")
            if item.get("Id") and arn:
                arns[item["Id"]] = arn
        marker = listing.get("NextMarker")
        if not marker:
            return arns


def _matches_instance(arn: str, instance_id: str, region: str) -> bool:
    parts = arn.split(":")
    if len(parts) != 6 or parts[2] != "ec2" or parts[3] != region:
        return False
    return parts[5] == f"instance/{instance_id}"


def desired_mappings(cloudfront, distribution_id: str) -> tuple[dict[str, str], list[str]]:
    origins = _distribution_origins(cloudfront, distribution_id)
    vpc_arns = _vpc_origin_arns(cloudfront)
    origin_entries: list[tuple[str, str]] = []
    for origin in origins:
        vpc_origin_id = (origin.get("VpcOriginConfig") or {}).get("VpcOriginId")
        arn = vpc_arns.get(vpc_origin_id or "")
        if origin.get("Id") and arn:
            origin_entries.append((origin["Id"], arn))

    desired: dict[str, str] = {}
    skipped: list[str] = []
    for user_id in sorted(vm_config.list_user_ids_with_config(vm_config.DEFAULT_NODE)):
        config = vm_config.get_config(user_id, vm_config.DEFAULT_NODE)
        instance_id = (getattr(config, "ec2_instance_id", "") or "").strip()
        region = (getattr(config, "ec2_region", "") or "").strip()
        if not instance_id or not region:
            continue
        matches = [
            origin_id
            for origin_id, arn in origin_entries
            if _matches_instance(arn, instance_id, region)
        ]
        if not matches:
            skipped.append(f"user {user_id}: default instance {instance_id} ({region}) has no distribution origin")
            continue
        desired[f"{KEY_PREFIX}{user_id}"] = matches[0]
    return desired, skipped


def _find_store_arn(cloudfront, store_name: str) -> str:
    marker = None
    while True:
        kwargs = {"MaxItems": "100"}
        if marker:
            kwargs["Marker"] = marker
        response = cloudfront.list_key_value_stores(**kwargs)
        listing = response["KeyValueStoreList"]
        for item in listing.get("Items", []):
            if item.get("Name") == store_name:
                return item["ARN"]
        marker = listing.get("NextMarker")
        if not marker:
            raise SystemExit(
                f"KVS store {store_name!r} not found; deploy the CloudFormation template first"
            )


def _list_kvs_items(kvs_arn: str, region: str) -> dict[str, str]:
    """List every KVS key; the AWS CLI auto-paginates and merges Items."""
    response = _aws_cli_json(
        ["cloudfront-keyvaluestore", "list-keys", "--kvs-arn", kvs_arn],
        region,
    )
    return {item["Key"]: item["Value"] for item in response.get("Items", [])}


def sync(
    desired: dict[str, str],
    *,
    store_name: str,
    region: str,
    dry_run: bool,
    prune: bool,
) -> list[str]:
    cloudfront = _client("cloudfront", region)
    if not dry_run:
        store_arn = _find_store_arn(cloudfront, store_name)
        store = _aws_cli_json(
            ["cloudfront-keyvaluestore", "describe-key-value-store", "--kvs-arn", store_arn],
            region,
        )
        if store.get("Status") != "READY":
            raise SystemExit(f"KVS store {store_name!r} is {store.get('Status')}, not READY")
        current = _list_kvs_items(store_arn, region)
        etag = store["ETag"]
        actions: list[str] = []
        for key, value in sorted(desired.items()):
            if current.get(key) == value:
                continue
            result = _aws_cli_json(
                [
                    "cloudfront-keyvaluestore",
                    "put-key",
                    "--kvs-arn",
                    store_arn,
                    "--key",
                    key,
                    "--value",
                    value,
                    "--if-match",
                    etag,
                ],
                region,
            )
            etag = result["ETag"]
            actions.append(f"set {key} -> {value}")
        if prune:
            for key in sorted(current):
                if key.startswith(KEY_PREFIX) and key not in desired:
                    result = _aws_cli_json(
                        [
                            "cloudfront-keyvaluestore",
                            "delete-key",
                            "--kvs-arn",
                            store_arn,
                            "--key",
                            key,
                            "--if-match",
                            etag,
                        ],
                        region,
                    )
                    etag = result["ETag"]
                    actions.append(f"delete {key}")
        return actions

    # Dry-run only needs the distribution and DB mapping; the store may not exist yet.
    try:
        store = cloudfront.describe_key_value_store(Name=store_name)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "EntityNotFound":
            raise
        current = {}
    else:
        store_arn = store["KeyValueStore"]["ARN"]
        current = _list_kvs_items(store_arn, region)
    planned: list[str] = []
    for key, value in sorted(desired.items()):
        if current.get(key) != value:
            planned.append(f"set {key} -> {value}")
    if prune:
        for key in sorted(current):
            if key.startswith(KEY_PREFIX) and key not in desired:
                planned.append(f"delete {key}")
    return planned


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print planned KVS edits without writing")
    parser.add_argument("--prune", action="store_true", help="delete stale u:* keys")
    parser.add_argument(
        "--distribution-id",
        default=os.environ.get("FILE_ORIGIN_DISTRIBUTION_ID") or DEFAULT_DISTRIBUTION_ID,
    )
    parser.add_argument(
        "--store-name",
        default=os.environ.get("FILE_ORIGIN_STORE_NAME") or DEFAULT_STORE_NAME,
    )
    parser.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1",
    )
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    load_global_config()
    cloudfront = _client("cloudfront", args.region)
    desired, skipped = desired_mappings(cloudfront, args.distribution_id)
    for line in skipped:
        print(f"WARN: {line}", file=sys.stderr)
    for key, value in sorted(desired.items()):
        print(f"desired {key} -> {value}")
    actions = sync(
        desired,
        store_name=args.store_name,
        region=args.region,
        dry_run=args.dry_run,
        prune=args.prune,
    )
    if args.dry_run:
        for action in actions:
            print(f"plan {action}")
        print(f"dry-run: {len(actions)} planned change(s)")
        return
    for action in actions:
        print(action)
    print(f"synced {len(desired)} mapping(s), {len(actions)} change(s)")


if __name__ == "__main__":
    main()
