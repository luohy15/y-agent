import os
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request

from agent import usage_limits as limits_service
from api.responses import UnicodeJSONResponse
from storage.service import chat_context as context_service
from storage.service import chat_request_usage as request_usage_service
from storage.service import model_usage_window as usage_service
from storage.service import model_usage_limit_history as limit_history_service
from storage.service import user as user_service
from storage.service.time_range import describe_time_range, parse_time_range
from storage.util import local_today

router = APIRouter(prefix="/usage")


def _local_now():
    """Current local datetime in Y_AGENT_TIMEZONE (shared with local_today)."""
    from storage.util import _time_filter_tz
    return datetime.now(_time_filter_tz())


def _resolve_time_filter(
    time: str, tz: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """Parse a shared-grammar `time` input to inclusive ISO bounds.

    Unrecognized tokens, invalid calendar dates and inverted ranges are 422
    instead of a silent unbounded range or 500. Empty / `all` stay unbounded.
    """
    try:
        start, end = parse_time_range(time, tz=tz)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"invalid time range: {exc}") from exc
    from_date = start.isoformat() if start else None
    to_date = (end - timedelta(days=1)).isoformat() if end else None
    return from_date, to_date


def _resolve_usage_user(own_user_id: int, user: Optional[str], *,
                        public_of=None, is_admin=None,
                        internal_of=None) -> int:
    """Resolve a usage read's target user (todo 5126).

    `user` is a public string user_id. Absent or the caller's own id targets
    the caller; any other id requires an admin caller (403 otherwise) and must
    name a live user (404). Service calls take the internal integer id.
    """
    if not user:
        return own_user_id
    public_of = public_of or user_service.get_live_public_user_id
    if public_of(own_user_id) == user:
        return own_user_id
    is_admin = is_admin or user_service.is_admin
    if not is_admin(own_user_id):
        raise HTTPException(
            status_code=403,
            detail="admin access required to view another user's usage",
        )
    internal_of = internal_of or user_service.get_internal_user_id_by_public_id
    target = internal_of(user)
    if target is None:
        raise HTTPException(status_code=404, detail="unknown user")
    return target


def _resolve_model_range(
    time: Optional[str], from_date: Optional[str], to_date: Optional[str],
    tz: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """Resolve a model usage row read's inclusive date bounds, like model-daily."""
    if time is not None:
        return _resolve_time_filter(time, tz)
    today = local_today(tz).isoformat()
    return from_date or today, to_date or today


@router.get("/model-daily")
def list_model_daily(
    request: Request,
    provider: Optional[str] = Query(None),
    time: Optional[str] = Query(None),
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    limit: int = Query(100000),
    tz: Optional[str] = Query(None),
    user: Optional[str] = Query(None),
):
    """Per-model daily usage rows. Defaults to every provider (`openrouter`,
    `deepseek`, `agy`, `inline`, and imported legacy `relay` rows) and today's
    date when no range is given. Rows carry a boolean `subscription` flag
    (owner subscription sources are token-only and excluded from spend); when
    `time` is given it
    is parsed server-side with the shared finance time grammar (specific dates,
    quarters, ranges, ytd/mtd/etc.); the parser's exclusive end boundary is converted
    to the repo's inclusive `<=` semantics via −1 day. `tz` (a client's browser
    IANA timezone) resolves relative tokens / the no-range "today" default
    against that timezone's current date instead of the configured
    Y_AGENT_TIMEZONE, picking which pre-bucketed (Y_AGENT_TIMEZONE-stamped)
    usage_date rows to fetch -- it does not re-bucket stored rows. `user` (a
    public user_id) selects another user's rows for an admin caller (403 for a
    non-admin, 404 for an unknown id)."""
    user_id = _resolve_usage_user(request.state.user_id, user)
    # `time` is authoritative; its parsed (possibly None) bounds pass straight
    # through, so `all` / `''` stay unbounded instead of collapsing back to the
    # today-default below.
    from_date, to_date = _resolve_model_range(time, from_date, to_date, tz)
    rows = usage_service.list_payload_for(
        user_id,
        grain="day",
        provider=provider,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
    )
    return UnicodeJSONResponse(content=rows)


@router.get("/model-hourly")
def list_model_hourly(
    request: Request,
    provider: Optional[str] = Query(None),
    time: Optional[str] = Query(None),
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    limit: int = Query(100000),
    tz: Optional[str] = Query(None),
    user: Optional[str] = Query(None),
):
    """Per-model hourly usage rows. Defaults to every source and today's date
    when no range is given (same raw-grain convention as model-daily), with
    the same `tz`-overrides-default-today behavior and `subscription` flag.
    Marks `partial: true` on
    rows whose (usage_date, usage_hour) equals the server's current
    configured-timezone hour; the browser clock never decides this (todo
    3165) -- `tz` only affects which bucket dates are fetched, not the
    partial-hour marker. `user` follows the admin target rule."""
    user_id = _resolve_usage_user(request.state.user_id, user)
    if time is not None:
        from_date, to_date = _resolve_time_filter(time, tz)
    else:
        today = local_today(tz).isoformat()
        from_date = from_date or today
        to_date = to_date or today
    rows = usage_service.list_payload_for(
        user_id,
        grain="hour",
        provider=provider,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
    )
    now = _local_now()
    partial_date = now.date().isoformat()
    partial_hour = now.hour
    for row in rows:
        row["partial"] = (
            row.get("usage_date") == partial_date and int(row.get("usage_hour", -1)) == partial_hour
        )
    return UnicodeJSONResponse(content=rows)


@router.get("/model-weekly")
def list_model_weekly(
    request: Request,
    provider: Optional[str] = Query(None),
    time: Optional[str] = Query(None),
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    limit: int = Query(100000),
    tz: Optional[str] = Query(None),
    user: Optional[str] = Query(None),
):
    """Per-model weekly usage rows, folded server-side from the day windows
    (todo 5155). Same parameters, auth and `user` rule as `model-daily`. Each
    row's `usage_date` is the local Monday (deployment timezone) and
    `usage_hour` is null; counters, requests and cost sum, speed is the
    output-token-weighted mean over timed rows. `tz` only resolves the range
    default; weekly rows follow the deployment-timezone day bucketing."""
    user_id = _resolve_usage_user(request.state.user_id, user)
    from_date, to_date = _resolve_model_range(time, from_date, to_date, tz)
    rows = usage_service.list_period_payload_for(
        user_id,
        granularity="week",
        provider=provider,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
    )
    return UnicodeJSONResponse(content=rows)


@router.get("/model-monthly")
def list_model_monthly(
    request: Request,
    provider: Optional[str] = Query(None),
    time: Optional[str] = Query(None),
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    limit: int = Query(100000),
    tz: Optional[str] = Query(None),
    user: Optional[str] = Query(None),
):
    """Per-model monthly usage rows, folded server-side from the day windows
    (todo 5155). Same parameters, auth and `user` rule as `model-daily`. Each
    row's `usage_date` is the first day of the local deployment-timezone month
    and `usage_hour` is null; aggregation rules match `model-weekly`."""
    user_id = _resolve_usage_user(request.state.user_id, user)
    from_date, to_date = _resolve_model_range(time, from_date, to_date, tz)
    rows = usage_service.list_period_payload_for(
        user_id,
        granularity="month",
        provider=provider,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
    )
    return UnicodeJSONResponse(content=rows)


@router.get("/rate")
def rate(request: Request, user: Optional[str] = Query(None)):
    """Current local-hour run rate, derived inside y-agent from the stored
    `model_usage_window` hour rows: requests and tokens summed across every
    source in the current hour, divided by elapsed minutes since the hour
    start (floored at 1). No relay, credentials, or external call sits on this
    read path; an empty hour is an honest `0`. See
    docs/prd/bot-usage.md "Realtime run rate". `user` follows the admin target
    rule."""
    return usage_service.read_rate(_resolve_usage_user(request.state.user_id, user))


@router.get("/range")
def get_range(
    time: Optional[str] = Query(None),
    tz: Optional[str] = Query(None),
):
    """Resolve the shared time grammar to inclusive display bounds without
    fetching any rows. Additive superset of `{from_date, to_date}` (todo 3580):
    also `input` and `recognized`. Same exclusive-end -> inclusive
    conversion as `model-daily`/`model-hourly`. A malformed literal date that
    used to 500 is `recognized=false` with null bounds. Null/unbounded tokens
    like `all` stay recognized with null bounds."""
    return describe_time_range(time, tz=tz)


@router.get("/daily-totals")
def list_daily_totals(
    request: Request,
    provider: Optional[str] = Query(None),
    year: Optional[int] = Query(None),
    user: Optional[str] = Query(None),
):
    """Per-day usage totals (tokens / cost / requests) over the contribution
    heatmap's window, independent of the Live time-range filter. A specific
    4-digit `year` returns that calendar year's daily totals; otherwise the
    rolling month-aligned past 12 months. Tokens/requests include all sources;
    cost and cost_basis aggregate only non-subscription rows (a subscription-
    only day is cost 0 with `unknown` basis, todo 4918). Used so the heatmap
    always renders its full historical window regardless of the donut/table
    time selection. `user` follows the admin target rule."""
    user_id = _resolve_usage_user(request.state.user_id, user)
    return usage_service.daily_totals(user_id, year=year, provider=provider)


@router.get("/users")
def list_usage_users(
    request: Request,
    provider: Optional[str] = Query(None),
    time: Optional[str] = Query(None),
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    tz: Optional[str] = Query(None),
):
    """Admin-only per-user usage summary (todo 5126).

    Each row carries the public `user_id`, email, all-source tokens and
    requests, and paid-only cost with its `cost_basis`. `time`/from-to follow
    the shared time grammar; with no range it is local today. Non-admins get
    403; only public ids and email are returned, never internal integer ids.
    """
    user_id = request.state.user_id
    if not user_service.is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin access required")
    if time is not None:
        from_date, to_date = _resolve_time_filter(time, tz)
    else:
        today = local_today(tz).isoformat()
        from_date = from_date or today
        to_date = to_date or today
    rows = usage_service.users_summary(
        user_id, provider=provider, from_date=from_date, to_date=to_date)
    return UnicodeJSONResponse(content=rows)


@router.get("/limit-history")
def limit_history(
    request: Request,
    time: Optional[str] = None,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    tz: Optional[str] = None,
    backend: Optional[str] = None,
):
    """Bounded subscription limit-window history (todo 3717).

    Same date grammar as model-hourly: `time` wins, otherwise from/to, and
    with nothing given the window is local today. The body is every local
    hour in range up to the current hour, including hours with no evidence,
    plus the hourly spend rows for the same window. `backend` narrows the
    entries only; attempt counts and the spend sums stay for the whole hour.
    A range wider than 31
    days, a reversed range, or one that holds more rows than the cap is 422.
    No internal ids are returned.
    """
    if time is not None:
        from_date, to_date = _resolve_time_filter(time, tz)
    else:
        today = local_today(tz).isoformat()
        from_date = from_date or today
        to_date = to_date or today
    if not from_date or not to_date:
        raise HTTPException(status_code=422, detail="limit history requires a bounded date range")
    try:
        return limit_history_service.list_limit_history(
            request.state.user_id, from_date, to_date, backend=backend,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/limits")
async def limits(request: Request, refresh: bool = False):
    """Admin-only subscription limit-window status (Codex, Grok), derived from
    the newest successful attempt in `subscription_limit_attempt` /
    `subscription_limit_observation` (todo 3226 / 4570). Ordinary polls never
    touch the VM/SSH/CLI path — a 30-minute worker sweep keeps the attempts
    current, and this read derives the snapshot with read-time freshness.
    Independent of the spend sync. Pass `?refresh=true` for an explicit
    user-initiated retry: it runs one bounded live CLI read on the user's VM
    through the same refresh function the sweep uses and records/returns the
    result; a refresh already in flight for this user returns the stored
    snapshot immediately with `refresh_in_progress` set rather than starting
    a second overlapping CLI run."""
    user_id = request.state.user_id
    if not user_service.is_admin(user_id):
        raise HTTPException(status_code=403, detail="Subscription limits are restricted")
    status = await limits_service.get_limit_status(user_id, refresh=refresh)
    return {
        **status,
        "timezone": os.getenv("Y_AGENT_TIMEZONE") or "Asia/Shanghai",
    }


# Per-request transcript usage (todo 3729). The scanner on the VM resolves
# which chats it may attribute to, uploads only those requests, and records
# the run. All three are owner-scoped and return no integer ids.

_MAX_REQUEST_ROWS = 500
_MAX_REQUEST_BYTES = 512 * 1024


async def _body(request: Request, cap: int = _MAX_REQUEST_BYTES) -> tuple[bytes, dict]:
    """Read the JSON body, refusing anything over the byte cap before parsing."""
    raw = await request.body()
    if len(raw) > cap:
        raise HTTPException(status_code=413, detail=f"request body exceeds {cap // 1024}KB")
    if not raw:
        return raw, {}
    try:
        import json
        parsed = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="invalid JSON") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=422, detail="body must be an object")
    return raw, parsed


def _public_user_id(request: Request) -> str:
    from storage.service import user as user_service

    public = user_service.get_live_public_user_id(request.state.user_id)
    if not public:
        raise HTTPException(status_code=401, detail="unknown user")
    return public


@router.post("/requests/resolve")
async def resolve_requests(request: Request):
    """Validate attribution hints for the caller's own chats.

    Sends ids only and writes nothing. Also returns the caller's public
    user_id, which the scanner uses to place its state file. An empty session
    list is valid: the scanner calls this first on every run.
    """
    _raw, body = await _body(request)
    sessions = body.get("sessions")
    if sessions is None:
        sessions = []
    if not isinstance(sessions, list):
        raise HTTPException(status_code=422, detail="sessions must be a list")
    if len(sessions) > _MAX_REQUEST_ROWS:
        raise HTTPException(status_code=413, detail="too many sessions")
    try:
        resolved = request_usage_service.resolve_sessions(request.state.user_id, sessions)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"user_id": _public_user_id(request), **resolved}


@router.post("/requests")
async def upload_requests(request: Request):
    """Store attributed request rows. Invalid rows are rejected per row.

    A row whose chat the caller does not own, or that resolve would not
    attribute to that session, is rejected with the others still accepted.
    Over 500 rows or 512KB is 413.
    """
    _raw, body = await _body(request)
    rows = body.get("rows")
    if not isinstance(rows, list):
        raise HTTPException(status_code=422, detail="rows must be a list")
    if len(rows) > _MAX_REQUEST_ROWS:
        raise HTTPException(status_code=413, detail="too many rows")
    result = request_usage_service.store_rows(request.state.user_id, rows)
    return {
        "accepted": result["accepted"],
        "rejected": result["rejected"],
        "conflicts": result["conflicts"],
    }


@router.post("/requests/ingest-run")
async def record_ingest_run(request: Request):
    """Record one scanner run as this user's latest run for its host."""
    _raw, body = await _body(request)
    try:
        recorded = request_usage_service.record_run(request.state.user_id, body)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"outcome": recorded["outcome"]}


# Session context analysis (todo 3844). The VM uploads one analysed unit per
# (chat, transcript session); the read is owner-scoped and uses stored rows
# only. Neither route is public, and no share route returns context detail.

@router.post("/context")
async def upload_context(request: Request):
    """Replace one chat's analysed transcript unit.

    Off-schema fields are 422, lists over their bound or a body over 1MB are
    413, an older analyzer version than stored or a request id stored under
    another unit is 409. Nothing is written unless the whole unit is accepted.
    """
    _raw, body = await _body(request, cap=context_service.MAX_BODY_BYTES)
    try:
        return context_service.store_unit(request.state.user_id, body)
    except context_service.ContextTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except context_service.ContextConflict as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/context")
def read_context(
    request: Request,
    chat_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=context_service.MAX_PAGE),
):
    """One chat's context analysis, requests paged. 404 when not the caller's chat."""
    if not request_usage_service.CHAT_ID_RE.fullmatch(chat_id):
        raise HTTPException(status_code=422, detail="chat_id")
    body = context_service.read_chat(request.state.user_id, chat_id, offset=offset, limit=limit)
    if body is None:
        raise HTTPException(status_code=404, detail="chat not found")
    return body
