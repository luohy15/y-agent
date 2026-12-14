/**
 * OpenRouter support for dsh (y-agent, todos 4583 and 4597).
 *
 * dsh's native Messages adapter (the `deepseek-official` route) speaks the
 * Anthropic Messages protocol, and OpenRouter serves that protocol on two
 * mounts: `openrouter.ai` itself and the Cloudflare AI Gateway passthrough
 * (`.../v1/<id>/<gateway>/openrouter`). This plugin handles three things the
 * adapter does not, for both mounts:
 *
 * 1. Cache-counter normalization (todo 4583). dsh 0.2.2-rc.5 translates
 *    `cache_read_input_tokens` and `cache_creation_input_tokens` with a
 *    whole-number check. OpenRouter's Messages stream sends null for both in
 *    `message_start` (and `cache_creation_input_tokens` in `message_delta`)
 *    when the upstream provider reports no cache counters, so the adapter
 *    ends the turn with `MALFORMED_RESPONSE: invalid cache_read_input_tokens`
 *    before any text is produced. An upstream fix does not exist yet
 *    (0.2.3-alpha.3 and master still reject null). Those two usage fields are
 *    rewritten to 0 on the response stream only; the counters mean "no cached
 *    tokens", which is the same value OpenRouter reports once it has one, so
 *    cache accounting stays accurate.
 *
 * 2. Session affinity (todo 4597). The adapter sends attribution and api-key
 *    headers but no `x-session-id`, so OpenRouter cannot group a turn's
 *    requests for usage reporting. The host renders the chat id as
 *    `config.session_id`; every Messages request on an OpenRouter mount then
 *    carries it as `x-session-id`, before the response is awaited.
 *
 * 3. Reported cost (todo 4597). OpenRouter adds the billed `cost` (and, for a
 *    BYOK request, `cost_details`) to streamed `message_delta.usage`, which
 *    the adapter silently drops. When the host renders `config.cost_file`,
 *    each such delta appends `{"at": <epoch_ms>, "cost": <usd>}` to that
 *    spool, so the turn's real cost can be recorded in the ledger instead of
 *    a catalog estimate.
 *
 * 4. Thinking (todo 4616). dsh's route schema accepts only `off|low|high|max`
 *    and an enabled thinking block needs a `budget_tokens` the adapter does
 *    not send, so the launch patch keeps `thinking: disabled`. When the host
 *    renders `config.thinking` (`adaptive`) and `config.effort` (one of the
 *    five y-agent levels), every Messages POST on an OpenRouter mount instead
 *    carries `thinking: {type: adaptive}` plus `output_config.effort`. The
 *    provider accepts that shape at all five levels. Without the config, or
 *    with an invalid effort, the request body is left untouched.
 *
 * 5. Provider routing and service tier (todo 4752). The adapter sends no
 *    `provider` object and no top-level `service_tier`, so a bot cannot pin
 *    its endpoint pool or ask for priority capacity. When the host renders
 *    `config.provider_prefs` (JSON text of `{order|only|ignore|allow_fallbacks|
 *    sort|require_parameters}`) and/or `config.service_tier` (a JSON string),
 *    every Messages
 *    POST instead carries `provider` and `payload.service_tier`. Each field is
 *    validated on its own: an invalid one is skipped and the rest of the body
 *    is still rewritten.
 *
 * 6. Served provider (todo 4758). The request carries
 *    `X-OpenRouter-Metadata: enabled`, which makes the final streamed event
 *    (`message_stop`) describe the endpoint OpenRouter actually used:
 *    `openrouter_metadata.endpoints.available[]` with exactly one entry marked
 *    `selected`. That entry's `tag` (an endpoint slug like `morph/fp8`) when
 *    present, else its `provider` name, is appended to the same spool as
 *    `{"at": <epoch_ms>, "provider": <name>, "generation_id": <id|null>}`.
 *    The response header `X-Generation-Id` supplies the id. The cost row keeps
 *    its shape, so the cost reader skips these rows; nothing else about the
 *    request or the route changes. A stream that reports no selection (or a
 *    host that renders no `cost_file`) appends nothing.
 *
 * Everything else, including the model, passes through unchanged. An older
 * host that renders no plugin config (todo 4598 contract) gets the todo-4583
 * normalization alone. Items 4 and 5 share one body read: the request body is
 * read once and left as the caller's init when nothing is valid.
 *
 * This file is staged beside the launch patch on the execution node by
 * `agent.dsh_overrides`, which sources its bytes from the `agent` module's
 * `overrides/plugins/` (todo 4598). It imports Node built-ins only: it cannot
 * resolve the dsh packages from the stage directory.
 */

import { appendFileSync } from 'node:fs'

export const name = 'dsh-openrouter-usage'

const ORIGIN = 'https://openrouter.ai'
// The Cloudflare AI Gateway OpenRouter passthrough (`.../v1/<id>/<gateway>/openrouter`)
// forwards the same Messages stream, null counters and billing fields
// included, so a bot routed through the gateway needs the same treatment.
const GATEWAY_HOST = 'gateway.ai.cloudflare.com'
const GATEWAY_SUFFIX = '/openrouter'
const MESSAGES_PATH = '/v1/messages'
const SESSION_HEADER = 'x-session-id'
// Asking for the routing metadata changes no route: the response just gains
// the selected endpoint in its terminal event (todo 4758).
const METADATA_HEADER = 'X-OpenRouter-Metadata'
const METADATA_VALUE = 'enabled'
const GENERATION_HEADER = 'x-generation-id'
const ADAPTIVE_THINKING = 'adaptive'
const EFFORT_LEVELS = new Set(['low', 'medium', 'high', 'xhigh', 'max'])
const PROVIDER_LIST_KEYS = ['order', 'only', 'ignore']
const PROVIDER_BOOL_KEYS = ['allow_fallbacks', 'require_parameters']
const PROVIDER_SORTS = new Set(['price', 'throughput', 'latency'])
const SERVICE_TIERS = new Set(['default', 'flex', 'priority', 'fast', 'ultrafast'])
const MAX_PROVIDER_SLUGS = 16
const MAX_PROVIDER_SLUG_LENGTH = 64
const PROVIDER_SLUG = /^[a-z0-9][a-z0-9._-]*(\/[a-z0-9][a-z0-9._-]*)*$/u
const NULL_COUNTERS = [
  [/"cache_read_input_tokens"\s*:\s*null/gu, '"cache_read_input_tokens":0'],
  [/"cache_creation_input_tokens"\s*:\s*null/gu, '"cache_creation_input_tokens":0'],
]

/** The request URL, or null when the input carries none this plugin reads. */
function targetUrl(input) {
  try {
    if (typeof input === 'string') return new URL(input)
    if (input instanceof URL) return input
    return new URL(input.url)
  } catch {
    return null
  }
}

/** Whether the URL is a Messages request on either OpenRouter mount. */
function isMessagesMount(url) {
  if (url === null) return false
  const mountIndex = url.pathname.indexOf(MESSAGES_PATH)
  if (mountIndex === -1) return false
  if (url.origin === ORIGIN) return true
  // The gateway's own path ends with the gateway name; the route suffix is
  // this launch's provider base (`.../openrouter`), not the request path.
  const mountPath = url.pathname.slice(0, mountIndex).replace(/\/+$/u, '')
  return url.hostname === GATEWAY_HOST && mountPath.endsWith(GATEWAY_SUFFIX)
}

/** Whether the response is the streamed Messages event body. */
function isEventStream(response) {
  return (response.headers.get('content-type') ?? '').includes('text/event-stream')
}

/**
 * The request init with the metadata header, plus `x-session-id` when a chat
 * id is known, preserving the adapter's headers. A Request input keeps its own
 * headers unless the init replaces them, which is the precedence fetch itself
 * applies.
 */
function withOutboundHeaders(input, init, sessionId) {
  const base = init !== undefined && init !== null && init.headers !== undefined
    ? init.headers
    : input instanceof Request ? input.headers : undefined
  const headers = new Headers(base)
  headers.set(METADATA_HEADER, METADATA_VALUE)
  if (sessionId !== '') headers.set(SESSION_HEADER, sessionId)
  return { ...(init ?? {}), headers }
}

/** The request method, which fetch takes from the init over the Request. */
function requestMethod(input, init) {
  if (init !== undefined && init !== null && typeof init.method === 'string') {
    return init.method.toUpperCase()
  }
  return input instanceof Request ? input.method.toUpperCase() : 'GET'
}

/** A JSON object body, or null when the text is not one. */
function parseJsonObject(text) {
  let value
  try {
    value = JSON.parse(text)
  } catch {
    return null
  }
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value : null
}

/** A plugin-config JSON string parsed into a value, or null when absent/bad. */
function parseConfigJson(value) {
  if (typeof value !== 'string' || value === '') return null
  try {
    return JSON.parse(value)
  } catch {
    return null
  }
}

/** A provider-slug list the host's own validator would accept. */
function isProviderSlugList(value) {
  return Array.isArray(value) && value.length > 0 && value.length <= MAX_PROVIDER_SLUGS
    && value.every((slug) => typeof slug === 'string'
      && slug.length <= MAX_PROVIDER_SLUG_LENGTH && PROVIDER_SLUG.test(slug))
}

/**
 * The `provider` object this plugin may write, or null when nothing usable.
 * The host renders an already-normalized object; this re-checks it so a stale
 * or hand-edited config can never put an unknown field on the wire.
 */
function sanitizeProviderPrefs(value) {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return null
  const clean = {}
  for (const key of PROVIDER_LIST_KEYS) {
    if (isProviderSlugList(value[key])) clean[key] = value[key]
  }
  for (const key of PROVIDER_BOOL_KEYS) {
    if (typeof value[key] === 'boolean') clean[key] = value[key]
  }
  if (PROVIDER_SORTS.has(value.sort)) clean.sort = value.sort
  return Object.keys(clean).length > 0 ? clean : null
}

/** The top-level service tier this plugin may write, or null. */
function sanitizeServiceTier(value) {
  return typeof value === 'string' && SERVICE_TIERS.has(value) ? value : null
}

/**
 * The request init whose Messages body carries the thinking policy, the
 * provider prefs and/or the service tier, or the init unchanged when none of
 * them is valid or the body is not a JSON object this plugin can rewrite (a
 * stream body is left alone).
 *
 * The body is read once and every valid part is applied in that same pass;
 * with nothing valid the caller's init is returned untouched. `fetch` reads
 * the body from the init when it has one and from the Request otherwise; a
 * Request body is read on a clone so the original stays usable. The framing
 * headers that stop matching the rewritten bytes are dropped, and fetch
 * recomputes them for the string body.
 */
function withBodyPolicy(input, init, policy) {
  const thinkingOn = policy.thinking === ADAPTIVE_THINKING && EFFORT_LEVELS.has(policy.effort)
  const provider = policy.provider
  const serviceTier = policy.serviceTier
  if (!thinkingOn && provider === null && serviceTier === null) return Promise.resolve(init)
  const base = { ...(init ?? {}) }
  const readBody = async () => {
    if (base.body !== undefined && base.body !== null) return base.body
    if (!(input instanceof Request)) return null
    try {
      return await input.clone().text()
    } catch {
      return null
    }
  }
  return readBody().then((body) => {
    if (typeof body !== 'string') return init
    const payload = parseJsonObject(body)
    if (payload === null) return init
    if (thinkingOn) {
      payload.thinking = { type: ADAPTIVE_THINKING }
      const outputConfig = payload.output_config !== null && typeof payload.output_config === 'object'
        ? payload.output_config
        : {}
      payload.output_config = { ...outputConfig, effort: policy.effort }
    }
    if (provider !== null) payload.provider = provider
    if (serviceTier !== null) payload.service_tier = serviceTier
    const headerBase = base.headers !== undefined
      ? base.headers
      : input instanceof Request ? input.headers : undefined
    const headers = new Headers(headerBase)
    headers.delete('content-length')
    return { ...base, headers, body: JSON.stringify(payload) }
  })
}

function validCost(value) {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
}

/**
 * The cost OpenRouter billed for one `message_delta`, or null when the delta
 * reports none. A BYOK request bills the upstream provider separately, so its
 * `cost_details` share is added to the OpenRouter fee (the same rule pi-ai
 * applies; a missing upstream figure falls back to prompt + completion cost).
 */
function reportedCost(usage) {
  if (usage === null || typeof usage !== 'object' || !validCost(usage.cost)) return null
  let cost = usage.cost
  if (usage.is_byok === true) {
    const details = usage.cost_details
    if (details === null || typeof details !== 'object') return null
    let upstream = details.upstream_inference_cost
    if (!validCost(upstream)) {
      if (!validCost(details.upstream_inference_prompt_cost) ||
          !validCost(details.upstream_inference_completions_cost)) return null
      upstream = details.upstream_inference_prompt_cost + details.upstream_inference_completions_cost
    }
    cost += upstream
  }
  return cost
}

/**
 * The endpoint this stream was served from (todo 4758), or null when the event
 * reports no selection. OpenRouter marks exactly one entry of
 * `openrouter_metadata.endpoints.available` with `selected: true`; its `tag`
 * is the most specific label (an endpoint slug), so it wins over the plain
 * provider name when present.
 */
function selectedProvider(event) {
  const metadata = event.openrouter_metadata
  if (metadata === null || typeof metadata !== 'object') return null
  const endpoints = metadata.endpoints
  if (endpoints === null || typeof endpoints !== 'object') return null
  if (!Array.isArray(endpoints.available)) return null
  for (const endpoint of endpoints.available) {
    if (endpoint === null || typeof endpoint !== 'object' || endpoint.selected !== true) continue
    for (const key of ['tag', 'provider']) {
      const value = endpoint[key]
      if (typeof value === 'string' && value.trim() !== '') return value.trim()
    }
  }
  return null
}

/** Append one JSON row to the spool; a failed write never breaks the stream. */
function appendSpoolRow(costFile, row) {
  try {
    appendFileSync(costFile, `${JSON.stringify(row)}\n`)
  } catch {
    // Observation is best effort, like cost capture.
  }
}

/**
 * Append the reported cost and/or the served provider from this SSE line, if
 * it carries either. The cost row keeps its todo-4597 shape; the provider row
 * is a separate row shape the cost reader skips (todo 4758).
 */
function captureLine(line, costFile, generationId) {
  if (costFile === '' || !line.startsWith('data:')) return
  let event
  try {
    event = JSON.parse(line.slice('data:'.length).trim())
  } catch {
    return
  }
  if (event === null || typeof event !== 'object') return
  if (event.type === 'message_delta') {
    const cost = reportedCost(event.usage)
    if (cost !== null) appendSpoolRow(costFile, { at: Date.now(), cost })
  }
  const provider = selectedProvider(event)
  if (provider !== null) {
    const generation = generationId === '' ? null : generationId
    appendSpoolRow(costFile, { at: Date.now(), provider, generation_id: generation })
  }
}

function normalize(line) {
  let out = line
  for (const [pattern, replacement] of NULL_COUNTERS) out = out.replace(pattern, replacement)
  return out
}

/** Rewrite complete SSE lines so a split chunk can never touch a half key. */
function rewriteBody(body, costFile, generationId) {
  const decoder = new TextDecoder()
  const encoder = new TextEncoder()
  let buffer = ''
  return body.pipeThrough(new TransformStream({
    transform(chunk, controller) {
      buffer += decoder.decode(chunk, { stream: true })
      let index
      while ((index = buffer.indexOf('\n')) !== -1) {
        const line = buffer.slice(0, index + 1)
        captureLine(line, costFile, generationId)
        controller.enqueue(encoder.encode(normalize(line)))
        buffer = buffer.slice(index + 1)
      }
    },
    flush(controller) {
      buffer += decoder.decode()
      if (buffer !== '') {
        captureLine(buffer, costFile, generationId)
        controller.enqueue(encoder.encode(normalize(buffer)))
      }
    },
  }))
}

export function apply(ctx, config = {}) {
  const settings = config !== null && typeof config === 'object' ? config : {}
  const sessionId = typeof settings.session_id === 'string' ? settings.session_id : ''
  const costFile = typeof settings.cost_file === 'string' ? settings.cost_file : ''
  const thinking = typeof settings.thinking === 'string' ? settings.thinking : ''
  const effort = typeof settings.effort === 'string' ? settings.effort : ''
  const provider = sanitizeProviderPrefs(parseConfigJson(settings.provider_prefs))
  const serviceTier = sanitizeServiceTier(parseConfigJson(settings.service_tier))
  const original = globalThis.fetch
  if (typeof original !== 'function') return
  const wrapped = async (input, init) => {
    const onMount = isMessagesMount(targetUrl(input))
    let requestInit = init
    if (onMount && requestMethod(input, init) === 'POST') {
      requestInit = await withBodyPolicy(input, requestInit, {
        thinking, effort, provider, serviceTier,
      })
    }
    const response = await original(input, onMount
      ? withOutboundHeaders(input, requestInit, sessionId)
      : requestInit)
    if (!onMount || response.body === null || !isEventStream(response)) return response
    // The header names the exact response the metadata belongs to; it is a
    // diagnostic field only, never a routing input (todo 4758).
    const generationId = response.headers.get(GENERATION_HEADER) ?? ''
    // A reconstructed response must not carry the original framing headers.
    const headers = new Headers(response.headers)
    headers.delete('content-encoding')
    headers.delete('content-length')
    return new Response(rewriteBody(response.body, costFile, generationId), {
      status: response.status,
      statusText: response.statusText,
      headers,
    })
  }
  globalThis.fetch = wrapped
  ctx.effect(() => () => {
    if (globalThis.fetch === wrapped) globalThis.fetch = original
  })
}
