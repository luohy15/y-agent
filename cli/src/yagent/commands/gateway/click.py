import json
import os
import re

import click

from yagent.api_client import api_request, load_auth

_TODO_ID_RE = re.compile(r"[0-9]+")
_CHAT_ID_RE = re.compile(r"[0-9a-f]{6}")


def _valid_todo_id(value):
    return isinstance(value, str) and bool(_TODO_ID_RE.fullmatch(value))


def _valid_chat_id(value):
    return isinstance(value, str) and bool(_CHAT_ID_RE.fullmatch(value))


def resolve_source_ids(todo_id, chat_id, reply_chat, env=None):
    """Resolve outbound route prefix ids from explicit flags over process environment."""
    env = os.environ if env is None else env
    if todo_id is not None:
        if not _valid_todo_id(todo_id):
            raise click.UsageError("--todo-id must be all digits")
        resolved_todo = todo_id
    else:
        env_todo = env.get("Y_TRACE_ID")
        resolved_todo = env_todo if _valid_todo_id(env_todo) else None
    if reply_chat is not None and not _valid_chat_id(reply_chat):
        raise click.UsageError("--reply-chat must be 6 lowercase hex characters")
    if chat_id is not None:
        if not _valid_chat_id(chat_id):
            raise click.UsageError("--chat-id must be 6 lowercase hex characters")
        resolved_chat = chat_id
    elif reply_chat:
        resolved_chat = reply_chat
    else:
        env_chat = env.get("Y_CHAT_ID")
        resolved_chat = env_chat if _valid_chat_id(env_chat) else None
    return resolved_todo, resolved_chat


@click.group("gateway")
def gateway_group():
    """Send notifications, inspect delivery stats, and manage IM channel bindings."""


@gateway_group.command("send")
@click.option("-m", "--message", "text", required=True, help="Notification text")
@click.option("--reply-chat", default=None, help="Chat id whose reply this prompt asks for")
@click.option("--type", "message_type", default=None, help="Message type tag for delivery stats")
@click.option(
    "--todo-id",
    "todo_id",
    default=None,
    help="Source todo id for the outbound /<todo_id> prefix (default: $Y_TRACE_ID)",
)
@click.option(
    "--chat-id",
    "chat_id",
    default=None,
    help=(
        "Source chat id for the outbound route prefix (default: --reply-chat or $Y_CHAT_ID); "
        "a tag Manager chat also shows /<tag> alongside /<chat_id> (the default Manager emits no tag token)"
    ),
)
def gateway_send(text, reply_chat, message_type, todo_id, chat_id):
    """Send text through the preferred channel (cross-channel fallback is opt-in)."""
    if not text.strip():
        raise click.UsageError("Provide a non-empty --message")
    source_todo, source_chat = resolve_source_ids(todo_id, chat_id, reply_chat)
    body = {"text": text}
    if reply_chat:
        body["reply_chat"] = reply_chat
    if message_type:
        body["message_type"] = message_type
    if source_todo:
        body["todo_id"] = source_todo
    if source_chat:
        body["chat_id"] = source_chat
    payload = api_request("POST", "/api/gateway/send", json=body).json()
    if payload.get("fallback_from"):
        click.echo(
            f"fallback from {payload['fallback_from']} to {payload.get('channel')}",
            err=True,
        )
    if payload.get("status") == "deferred":
        reason = payload.get("deferred") or "window"
        click.echo(f"deferred via {payload.get('channel')} ({reason})")
    else:
        click.echo(f"sent via {payload.get('channel')}")


@gateway_group.command("config")
@click.option(
    "--channel",
    default=None,
    type=click.Choice(["wechat", "telegram", "default"]),
    help="wechat, telegram, or default (unset; prefers bound WeChat)",
)
@click.option(
    "--fallback",
    default=None,
    type=click.Choice(["on", "off", "default"]),
    help="Cross-channel fallback (default: off)",
)
def gateway_config(channel, fallback):
    """Set or clear the notification channel preference and fallback switch."""
    if channel is None and fallback is None:
        raise click.UsageError("Provide --channel and/or --fallback")
    body = {}
    if channel is not None:
        body["channel"] = channel
    if fallback is not None:
        body["fallback"] = fallback
    payload = api_request("PUT", "/api/gateway/config", json=body).json()
    click.echo(f"preference: {payload.get('preference', channel)}")
    if "fallback" in payload:
        click.echo(f"fallback: {'on' if payload['fallback'] else 'off'}")


@gateway_group.command("status")
def gateway_status():
    """Show the preference, fallback setting, and which channels can deliver."""
    payload = api_request("GET", "/api/gateway/status").json()
    availability = payload.get("availability") or {}
    order = payload.get("order") or []
    click.echo(f"preference: {payload.get('preference')}")
    click.echo(f"stored: {payload.get('stored')}")
    click.echo(f"fallback: {'on' if payload.get('fallback') else 'off'}")
    click.echo(f"wechat: {'available' if availability.get('wechat') else 'unavailable'}")
    click.echo(f"telegram: {'available' if availability.get('telegram') else 'unavailable'}")
    click.echo(f"order: {', '.join(order) if order else 'none'}")


@gateway_group.command("stats")
@click.option("--days", default=7, show_default=True, type=int, help="Number of trailing days")
@click.option("--on", default=None, help="Single day YYYY-MM-DD")
@click.option("--from", "from_", default=None, help="Start date YYYY-MM-DD or YYYY-MM-DDTHH:MM")
@click.option("--to", default=None, help="End date YYYY-MM-DD or YYYY-MM-DDTHH:MM")
@click.option("--tz", default=None, help="IANA timezone override (e.g. Asia/Shanghai)")
@click.option("--json", "as_json", is_flag=True, help="Print raw JSON stats")
def gateway_stats(days, on, from_, to, tz, as_json):
    """Show WeChat coverage rate and per-day / per-channel delivery stats."""
    params = {"days": days}
    if on:
        params["on"] = on
    if from_:
        params["from"] = from_
    if to:
        params["to"] = to
    if tz:
        params["tz"] = tz
    payload = api_request("GET", "/api/gateway/stats", params=params).json()
    if as_json:
        click.echo(json.dumps(payload, ensure_ascii=False))
        return
    summary = payload.get("summary") or {}
    rate = float(summary.get("wechat_coverage_rate") or 0.0) * 100.0
    click.echo(
        f"total={summary.get('total', 0)}  "
        f"wechat_sent={summary.get('wechat_sent', 0)} ({rate:.1f}%)  "
        f"wechat_queued={summary.get('wechat_queued', 0)}  "
        f"wechat_deferred={summary.get('wechat_deferred', 0)}  "
        f"wechat_failed={summary.get('wechat_failed', 0)}  "
        f"wechat_expired={summary.get('wechat_expired', 0)}  "
        f"telegram_leak={summary.get('telegram_leak_count', 0)}"
    )
    by_day = payload.get("by_day") or []
    if by_day:
        click.echo("by_day:")
        for row in by_day:
            day_rate = float(row.get("wechat_coverage_rate") or 0.0) * 100.0
            click.echo(
                f"  {row['date']}  total={row['total']}  "
                f"wx_sent={row['wechat_sent']} ({day_rate:.1f}%)  "
                f"wx_queued={row['wechat_queued']}  wx_deferred={row['wechat_deferred']}  "
                f"tg_leak={row['telegram_leak_count']}"
            )
    by_type = payload.get("by_message_type") or []
    if by_type:
        click.echo("by_message_type:")
        for row in by_type:
            type_rate = float(row.get("wechat_coverage_rate") or 0.0) * 100.0
            click.echo(
                f"  {row['message_type']}  total={row['total']}  "
                f"wx_sent={row['wechat_sent']} ({type_rate:.1f}%)  "
                f"wx_deferred={row['wechat_deferred']}  tg_leak={row['telegram_leak_count']}"
            )
    reasons = payload.get("by_failure_reason") or []
    if reasons:
        click.echo("by_failure_reason:")
        for row in reasons:
            click.echo(f"  {row['failure_reason']}: {row['count']}")


@gateway_group.command("log")
@click.option("--limit", default=20, show_default=True, type=int, help="Max rows to return")
@click.option("--offset", default=0, show_default=True, type=int, help="Pagination offset")
@click.option("--days", default=None, type=int, help="Filter to trailing N days")
@click.option("--channel", default=None, type=click.Choice(["wechat", "telegram", "none"]), help="Filter by channel")
@click.option(
    "--status",
    default=None,
    type=click.Choice(["queued", "deferred", "sent", "failed", "expired"]),
    help="Filter by status",
)
@click.option("--type", "message_type", default=None, help="Filter by message_type")
@click.option("--on", default=None, help="Single day YYYY-MM-DD")
@click.option("--from", "from_", default=None, help="Start date YYYY-MM-DD or YYYY-MM-DDTHH:MM")
@click.option("--to", default=None, help="End date YYYY-MM-DD or YYYY-MM-DDTHH:MM")
@click.option("--tz", default=None, help="IANA timezone override")
@click.option("--json", "as_json", is_flag=True, help="Print raw JSON log")
def gateway_log(limit, offset, days, channel, status, message_type, on, from_, to, tz, as_json):
    """List recorded gateway deliveries and their terminal outcomes."""
    params = {"limit": limit, "offset": offset}
    if days is not None:
        params["days"] = days
    if channel:
        params["channel"] = channel
    if status:
        params["status"] = status
    if message_type:
        params["message_type"] = message_type
    if on:
        params["on"] = on
    if from_:
        params["from"] = from_
    if to:
        params["to"] = to
    if tz:
        params["tz"] = tz
    payload = api_request("GET", "/api/gateway/deliveries", params=params).json()
    if as_json:
        click.echo(json.dumps(payload, ensure_ascii=False))
        return
    items = payload.get("items") or []
    if not items:
        click.echo("No gateway deliveries found.")
        return
    for item in items:
        ts = item.get("created_at") or str(item.get("sent_at_unix") or "")
        did = (item.get("delivery_id") or "")[:8]
        ch = item.get("channel") or "none"
        st = item.get("status") or "-"
        mtype = item.get("message_type") or "-"
        preview = (item.get("content_preview") or "").replace("\n", " ")[:60]
        detail = ""
        if item.get("provider_code"):
            detail += f" code={item['provider_code']}"
        if item.get("failure_reason"):
            detail += f" reason={item['failure_reason']}"
        click.echo(f"{ts}  {did}  {ch:<8}  {st:<8}  {mtype:<16}{detail}  {preview}")


@gateway_group.group("channels")
def channels_group():
    """Inspect, bind, or unbind your IM channels."""


_CHANNEL = click.Choice(("telegram", "wechat"))


@channels_group.command("status")
@click.option("--json", "as_json", is_flag=True, help="Print the complete channel inventory as JSON.")
def channels_status(as_json):
    """Show bindings, channel health, and notification preference."""
    payload = api_request("GET", "/api/gateway/channels").json()
    if as_json:
        click.echo(json.dumps(payload, ensure_ascii=False))
        return
    for row in payload["channels"]:
        click.echo(f"{row['channel']}: {row['health']}  peer={row['peer'] or '-'}")
        if row["channel"] == "wechat" and row["supported"]:
            for key in ("account", "heartbeat_age_seconds", "last_poll_age_seconds", "last_error", "outbox"):
                if row.get(key) is not None:
                    click.echo(f"  {key}: {row[key]}")
    notify = payload["notify"]
    click.echo(f"preference: {notify['preference']}  order: {', '.join(notify['order']) or 'none'}")


@channels_group.command("bind")
@click.argument("channel", type=_CHANNEL)
def channels_bind(channel):
    """Print the existing bind step. Use the Telegram command only in the bot's private DM."""
    if channel == "wechat":
        click.echo("y wechat login")
        return
    try:
        auth = load_auth()
    except (OSError, ValueError):
        raise click.ClickException("No usable saved login. Run 'y login' first.") from None
    token = auth.get("token") if isinstance(auth, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise click.ClickException("Not logged in. Run 'y login' first.")
    click.echo(f"/bind {token}")


@channels_group.command("unbind")
@click.argument("channel", type=_CHANNEL)
@click.option("--yes", is_flag=True, help="Skip confirmation.")
def channels_unbind(channel, yes):
    """Remove a binding. WeChat unbind revokes the bridge and clears its outbox."""
    prompt = ("Unbind WeChat, revoke the bridge and peer, and clear the outbox?"
              if channel == "wechat" else "Unbind Telegram from this account?")
    if not yes:
        click.confirm(prompt, abort=True)
    api_request("POST", f"/api/gateway/channels/{channel}/unbind")
    click.echo(f"Unbound {channel}.")
