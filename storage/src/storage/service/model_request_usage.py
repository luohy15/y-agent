"""Request-detail ledger writes (todo 4570).

Every measured request lands here once, write-through from the point that
already measures it: transcript uploads, worker result turns (codex / agy /
dsh / pi) and inline local HTTP backends. Rows are append-only; a repeated `(user_id,
request_id)` is dropped, never merged. Cost is `estimated` from the public
OpenRouter catalog when the model resolves, else `unknown`; agy is always
`unknown` because a subscription has no per-token price.
"""

import uuid
from datetime import datetime, timezone

from loguru import logger

from storage.repository import model_request_usage as repo
from storage.service import model_pricing, subscription_usage


BASIS_TRANSCRIPT = "transcript_request"
BASIS_RESULT_TURN = "result_turn"
BASIS_LOCAL_HTTP = "local_http"

SOURCE_AGY = "agy"
SOURCE_INLINE = "inline"
SOURCE_UNKNOWN = "unknown"

# An observed endpoint tag or provider name; anything longer is not one.
MAX_PROVIDER_LENGTH = 64


def _upstream_provider(value):
    """The upstream provider label to record, or None when `value` is not one.

    The write path stores what the source observed (the endpoint tag when it
    carried one, else the provider name). A malformed label is dropped to NULL
    rather than truncated, so an aggregation never groups on a mangled name.
    """
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > MAX_PROVIDER_LENGTH:
        return None
    return value


def _parse_occurred(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _counter(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def used_aliases(catalog: dict | None = None) -> dict[str, str]:
    """The dated -> plain map used by every ledger write (one fetch per batch)."""
    return model_pricing.alias_map(
        catalog if catalog is not None else model_pricing.fetch_catalog())


def build_row(*, user_id: str, occurred_at, provider: str, basis: str, backend: str | None,
              model: str, request_id: str, chat_id: str | None = None,
              session_id: str | None = None, effort: str | None = None,
              input_tokens=None, output_tokens=None, cache_read_tokens=None,
              cache_write_tokens=None, duration_ms=None, estimate: bool = True,
              reported_cost_usd=None, upstream_provider=None, catalog: dict | None = None,
              aliases: dict | None = None, provider_aliases: dict | None = None,
              provider_prices: dict | None = None,
              flat_subscriptions: dict | None = None) -> dict | None:
    """One normalized ledger row, or None when required identity is unusable.

    A NULL counter stays NULL. `reported_cost_usd` is a provider-reported cost
    (todo 4597): it is recorded verbatim with `cost_basis='real'`, replacing
    the catalog estimate. `estimate=False` records cost `unknown` without
    pricing (agy / subscription turns). `aliases` canonicalizes the model id to
    the bare catalog id before pricing; `provider_aliases` and
    `provider_prices` are the owner's `model_pricing` overrides (todo 4785).
    `flat_subscriptions` lists the owner's configured flat-fee sources; together
    with the known subscription sources (`subscription_usage.SUBSCRIPTION_SOURCES`)
    their catalog estimate is suppressed (todos 4891, 4918): a subscription
    request keeps `reported_cost_usd` as `real`, otherwise cost stays `unknown`.
    `duration_ms` is a locally derived per-request
    duration when the source can derive one (todo 4577). `provider` is the routing provider; `upstream_provider` is the upstream
    provider observed on the request itself (todo 4758); None when the source
    cannot see one. `session_id` is the backend session/thread id and `effort`
    is the transcript applied effort (claude_code only).
    """
    when = _parse_occurred(occurred_at)
    if when is None or not model or not request_id or not provider:
        return None
    model = model_pricing.canonical_usage_model(
        model, aliases, provider_aliases, at=when)
    counters = {
        "input_tokens": _counter(input_tokens),
        "output_tokens": _counter(output_tokens),
        "cache_read_tokens": _counter(cache_read_tokens),
        "cache_write_tokens": _counter(cache_write_tokens),
    }
    cost_usd = None
    cost_basis = "unknown"
    if reported_cost_usd is not None:
        cost_usd = reported_cost_usd
        cost_basis = "real"
    elif estimate and not subscription_usage.is_subscription_source(provider, flat_subscriptions):
        cost_usd = model_pricing.estimate_cost_usd(
            model,
            counters["input_tokens"],
            counters["output_tokens"],
            counters["cache_read_tokens"],
            counters["cache_write_tokens"],
            catalog=catalog,
            provider=provider,
            provider_aliases=provider_aliases,
            provider_prices=provider_prices,
            at=when,
        )
        if cost_usd is not None:
            cost_basis = "estimated"
    return {
        "user_id": user_id,
        "occurred_at": when,
        "recorded_at": datetime.now(timezone.utc),
        "provider": provider,
        "basis": basis,
        "backend": backend,
        "model": model,
        "request_id": request_id,
        "chat_id": chat_id,
        "session_id": session_id,
        "input_tokens": counters["input_tokens"],
        "output_tokens": counters["output_tokens"],
        "cache_read_tokens": counters["cache_read_tokens"],
        "cache_write_tokens": counters["cache_write_tokens"],
        "duration_ms": _counter(duration_ms),
        "cost_usd": cost_usd,
        "cost_basis": cost_basis,
        "effort": effort,
        "upstream_provider": _upstream_provider(upstream_provider),
    }


def _provider_for_chat(user_id: int, chat_id: str) -> str:
    """Routing provider pipe (openrouter | deepseek | baseten | fireworks | relay) of this chat.

    A bot with provider routes (todo 4727) attributes each row to the route the
    chat resolves to, so a split bot records one source per upstream.
    """
    from storage.database.base import get_db
    from storage.dto.bot import provider_pipe_of
    from storage.entity.chat import ChatEntity
    from storage.service import bot_config as bot_config_service

    try:
        with get_db() as session:
            row = session.query(
                ChatEntity.bot_name, ChatEntity.provider_route, ChatEntity.backend,
            ).filter(
                ChatEntity.user_id == user_id,
                ChatEntity.chat_id == chat_id,
            ).first()
        if not row or not row.bot_name:
            return SOURCE_UNKNOWN
        config = bot_config_service.get_config(user_id, row.bot_name)
        if config is None:
            return SOURCE_UNKNOWN
        from storage.service.llm_routing import resolve_chat_provider
        provider = resolve_chat_provider(config, chat_id, row.provider_route, row.backend)
        if provider.route is not None:
            return provider.route.provider
        return provider_pipe_of(config.base_url, config.api_key) or SOURCE_UNKNOWN
    except Exception as exc:  # noqa: BLE001 - attribution must not fail the write path
        logger.warning("ledger provider lookup failed: chat_id={} error={}", chat_id, type(exc).__name__)
        return SOURCE_UNKNOWN


def _public_user_id(user_id: int) -> str | None:
    from storage.service.user import get_live_public_user_id

    return get_live_public_user_id(user_id)


def record_rows(rows: list[dict]) -> int:
    """Append rows, deduped by `(source, request_id)`. Never raises to the caller."""
    clean = [row for row in rows if row]
    if not clean:
        return 0
    try:
        return repo.insert_rows(clean)
    except Exception as exc:  # noqa: BLE001 - usage must not break the turn
        logger.warning("ledger write failed: rows={} error={}", len(clean), type(exc).__name__)
        return 0


def record_transcript_rows(user_id: int, kept: list[dict],
                           aliases: dict | None = None,
                           provider_aliases: dict | None = None,
                           provider_prices: dict | None = None,
                           flat_subscriptions: dict | None = None) -> int:
    """Ledger rows for transcript-upload rows that passed attribution.

    The caller may pass the alias map and `model_pricing` overrides it already
    loaded for the same upload so each reads once; omitted, they are loaded
    here.
    """
    public = _public_user_id(user_id)
    if not public:
        return 0
    catalog = model_pricing.fetch_catalog()
    if aliases is None:
        aliases = used_aliases(catalog)
    if provider_aliases is None or provider_prices is None or flat_subscriptions is None:
        overrides = model_pricing.load_overrides(user_id)
        if provider_aliases is None:
            provider_aliases = overrides["aliases"]
        if provider_prices is None:
            provider_prices = overrides["provider_prices"]
        if flat_subscriptions is None:
            flat_subscriptions = overrides["flat_subscriptions"]
    rows = []
    for row in kept:
        rows.append(build_row(
            user_id=public,
            occurred_at=row.get("requested_at"),
            provider=_provider_for_chat(user_id, row["chat_id"]),
            basis=BASIS_TRANSCRIPT,
            backend="claude_code",
            model=row.get("model") or "",
            request_id=row.get("request_id") or "",
            chat_id=row.get("chat_id"),
            session_id=row.get("session_id"),
            effort=row.get("effort"),
            input_tokens=row.get("input_tokens"),
            output_tokens=row.get("output_tokens"),
            cache_read_tokens=row.get("cache_read_tokens"),
            cache_write_tokens=row.get("cache_creation_tokens"),
            duration_ms=row.get("duration_ms"),
            catalog=catalog,
            aliases=aliases,
            provider_aliases=provider_aliases,
            provider_prices=provider_prices,
            flat_subscriptions=flat_subscriptions,
        ))
    return record_rows(rows)


def record_turn(user_id: int, chat_id: str, backend: str, model: str,
                requested_at, request_id: str, counters: dict,
                duration_ms: int | None = None, session_id: str | None = None) -> int:
    """Ledger row for a worker result turn (codex / agy / pi).

    `duration_ms` is the turn-level wall-clock span when the worker can derive
    one; a missing or negative value records NULL.
    """
    public = _public_user_id(user_id)
    if not public:
        return 0
    if backend == SOURCE_AGY:
        provider = SOURCE_AGY
        estimate = False
    else:
        provider = _provider_for_chat(user_id, chat_id)
        estimate = True
    catalog = model_pricing.fetch_catalog()
    overrides = model_pricing.load_overrides(user_id)
    row = build_row(
        user_id=public,
        occurred_at=requested_at,
        provider=provider,
        basis=BASIS_RESULT_TURN,
        backend=backend,
        model=model or "",
        request_id=request_id,
        chat_id=chat_id,
        session_id=session_id,
        input_tokens=counters.get("input_tokens"),
        output_tokens=counters.get("output_tokens"),
        cache_read_tokens=counters.get("cache_read_tokens"),
        cache_write_tokens=counters.get("cache_creation_tokens"),
        duration_ms=duration_ms,
        estimate=estimate,
        catalog=catalog,
        aliases=used_aliases(catalog),
        provider_aliases=overrides["aliases"],
        provider_prices=overrides["provider_prices"],
        flat_subscriptions=overrides["flat_subscriptions"],
    )
    return record_rows([row])


def _apportion_cost(total: float, steps: list[dict]) -> list[float]:
    """Split a reported turn cost across step rows by billable tokens.

    A step's weight is input + output + cache read + cache write. The last row
    takes the remainder so the rows sum to `total` exactly. With no counter
    anywhere (nothing to weigh by), the first row carries the whole total
    rather than dropping a real billed cost.
    """
    if not steps:
        return []
    weights = []
    for step in steps:
        usage = step.get("usage") if isinstance(step.get("usage"), dict) else {}
        weight = 0
        for name in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens"):
            value = usage.get(name)
            if type(value) is int and value > 0:
                weight += value
        weights.append(weight)
    total_weight = sum(weights)
    if total_weight <= 0:
        return [total] + [0.0] * (len(steps) - 1)
    shares = []
    assigned = 0.0
    for index, weight in enumerate(weights):
        if index == len(weights) - 1:
            shares.append(total - assigned)
        else:
            share = total * weight / total_weight
            shares.append(share)
            assigned += share
    return shares


def step_request_id(backend: str, chat_id: str, started_at, step: dict) -> str:
    """Deterministic request id for one dsh step row."""
    return f"{backend}-{chat_id}-{started_at}-{step.get('turn')}-{step.get('step')}"


def record_steps(user_id: int, chat_id: str, backend: str, model: str,
                 requested_at, started_at, steps: list[dict],
                 reported_cost_usd: float | None = None,
                 step_providers: list | None = None,
                 session_id: str | None = None) -> int:
    """One ledger row per dsh step (todo 4579).

    dsh reports usage per step, so the step is the request: each row carries
    that step's counters and wall-clock duration. Public user, source and the
    catalog/alias map are resolved once per turn.

    `reported_cost_usd` is the provider-reported turn total (todo 4597): each
    row's cost becomes real, apportioned by billable tokens, instead of a
    catalog estimate. Without it, costs stay estimates.

    `step_providers` is the upstream provider observed for each step,
    positionally aligned with `steps` (todo 4758); a step without one records
    NULL. `session_id` is the dsh session handle.
    """
    public = _public_user_id(user_id)
    if not public:
        return 0
    provider = _provider_for_chat(user_id, chat_id)
    catalog = model_pricing.fetch_catalog()
    aliases = used_aliases(catalog)
    overrides = model_pricing.load_overrides(user_id)
    provider_aliases = overrides["aliases"]
    provider_prices = overrides["provider_prices"]
    raw_steps = steps if isinstance(steps, list) else []
    observed = step_providers if isinstance(step_providers, list) else []
    pairs = [
        (step, observed[index] if index < len(observed) else None)
        for index, step in enumerate(raw_steps)
        if isinstance(step, dict)
    ]
    valid = [step for step, _ in pairs]
    shares = (_apportion_cost(reported_cost_usd, valid)
              if reported_cost_usd is not None else [None] * len(valid))
    rows = []
    for (step, upstream_provider), share in zip(pairs, shares, strict=True):
        usage = step.get("usage") if isinstance(step.get("usage"), dict) else {}
        rows.append(build_row(
            user_id=public,
            occurred_at=step.get("occurred_at") or requested_at,
            provider=provider,
            basis=BASIS_RESULT_TURN,
            backend=backend,
            model=model or "",
            request_id=step_request_id(backend, chat_id, started_at, step),
            chat_id=chat_id,
            session_id=session_id,
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            cache_read_tokens=usage.get("cache_read_tokens"),
            cache_write_tokens=usage.get("cache_creation_tokens"),
            duration_ms=step.get("duration_ms"),
            reported_cost_usd=share,
            upstream_provider=upstream_provider,
            catalog=catalog,
            aliases=aliases,
            provider_aliases=provider_aliases,
            provider_prices=provider_prices,
            flat_subscriptions=overrides["flat_subscriptions"],
        ))
    return record_rows(rows)


def record_pi_responses(user_id: int, chat_id: str, model: str,
                        requested_at, started_at,
                        responses: list[dict], session_id: str | None = None) -> int:
    """One ledger row per pi assistant response (todo 5102, 5146).

    pi emits one `message_end` per model response carrying its start
    (`timestamp`), `durationMs` and usage. Each response becomes its own
    Request row (missing counters stay NULL): `occurred_at` is the response
    start (falling back to the turn's `requested_at`) and `duration_ms` is that
    response's `durationMs`, never the turn wall clock.
    """
    public = _public_user_id(user_id)
    if not public:
        return 0
    raw_responses = responses if isinstance(responses, list) else []
    provider = _provider_for_chat(user_id, chat_id)
    catalog = model_pricing.fetch_catalog()
    aliases = used_aliases(catalog)
    overrides = model_pricing.load_overrides(user_id)
    rows = []
    for index, response in enumerate(raw_responses):
        if not isinstance(response, dict):
            continue
        rows.append(build_row(
            user_id=public,
            occurred_at=response.get("occurred_at") or requested_at,
            provider=provider,
            basis=BASIS_RESULT_TURN,
            backend="pi",
            model=model or "",
            request_id=f"pi-{chat_id}-{started_at}-{index}",
            chat_id=chat_id,
            session_id=session_id,
            input_tokens=response.get("input_tokens"),
            output_tokens=response.get("output_tokens"),
            cache_read_tokens=response.get("cache_read_tokens"),
            cache_write_tokens=response.get("cache_creation_tokens"),
            duration_ms=response.get("duration_ms"),
            catalog=catalog,
            aliases=aliases,
            provider_aliases=overrides["aliases"],
            provider_prices=overrides["provider_prices"],
            flat_subscriptions=overrides["flat_subscriptions"],
        ))
    return record_rows(rows)


def inline_counters(usage: dict) -> dict:
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("prompt_tokens_details")
    if not isinstance(details, dict):
        details = usage.get("input_tokens_details")
    if not isinstance(details, dict):
        details = {}
    cache_read = details.get("cached_tokens")
    input_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
    # OpenAI-compatible `prompt_tokens` already includes the cached prompt
    # tokens; the shared schema keeps cache-exclusive input plus cache_read
    # (todo 5102). A missing or malformed cached count keeps the original
    # counter rather than inventing a subtraction.
    if (
        isinstance(cache_read, int) and not isinstance(cache_read, bool)
        and cache_read >= 0
        and isinstance(input_tokens, int) and not isinstance(input_tokens, bool)
        and input_tokens >= cache_read
    ):
        input_tokens = input_tokens - cache_read
    return {
        "input_tokens": input_tokens,
        "output_tokens": usage.get("completion_tokens", usage.get("output_tokens")),
        "cache_read_tokens": cache_read,
        "cache_write_tokens": None,
    }


def inline_occurred_at(value) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return datetime.now(timezone.utc)
    return _parse_occurred(value) or datetime.now(timezone.utc)


def record_inline(user_id: int, chat_id: str | None, backend: str, model: str,
                  usage: dict, duration_ms, *, request_id: str | None = None,
                  started_at=None) -> int:
    """Ledger row for one inline local HTTP call (perplexity / openai / xai / assistant).

    `started_at` is when the call started (datetime, ISO string or epoch
    seconds) and becomes `occurred_at`; omitted falls back to write time.
    Since todo 5102 callers pass their call start so every ledger source uses
    the request start as its occurrence time.
    """
    public = _public_user_id(user_id)
    if not public:
        return 0
    counters = inline_counters(usage)
    occurred = inline_occurred_at(started_at)
    catalog = model_pricing.fetch_catalog()
    overrides = model_pricing.load_overrides(user_id)
    row = build_row(
        user_id=public,
        occurred_at=occurred,
        provider=SOURCE_INLINE,
        basis=BASIS_LOCAL_HTTP,
        backend=backend,
        model=model or "",
        request_id=request_id or f"inline-{chat_id}-{uuid.uuid4().hex}",
        chat_id=chat_id,
        session_id=None,
        input_tokens=counters["input_tokens"],
        output_tokens=counters["output_tokens"],
        cache_read_tokens=counters["cache_read_tokens"],
        cache_write_tokens=counters["cache_write_tokens"],
        duration_ms=duration_ms,
        catalog=catalog,
        aliases=used_aliases(catalog),
        provider_aliases=overrides["aliases"],
        provider_prices=overrides["provider_prices"],
        flat_subscriptions=overrides["flat_subscriptions"],
    )
    return record_rows([row])
