"""Scheduled read-only health pass for user default nodes (todo 5124 S5)."""

from loguru import logger

from agent.node_health import run_health_check


def handle_node_health_check(*, dry_run: bool = False, notify: bool = True) -> dict:
    result = run_health_check(notify=notify, dry_run=dry_run)
    logger.info(
        "node_health_check: nodes={} anomalies={} alerted={} dry_run={}",
        len(result.get("nodes", [])),
        len(result.get("anomalies", [])),
        result.get("alerted"),
        dry_run,
    )
    return result
