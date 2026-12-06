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
 * Everything else, including the request shape, the model and the provider
 * route, passes through unchanged. An older host that renders no plugin
 * config (todo 4598 contract) gets the todo-4583 normalization alone.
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
 * The request init with `x-session-id` added, preserving the adapter's headers.
 * A Request input keeps its own headers unless the init replaces them, which is
 * the precedence fetch itself applies.
 */
function withSessionHeader(input, init, sessionId) {
  const base = init !== undefined && init !== null && init.headers !== undefined
    ? init.headers
    : input instanceof Request ? input.headers : undefined
  const headers = new Headers(base)
  headers.set(SESSION_HEADER, sessionId)
  return { ...(init ?? {}), headers }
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

/** Append one reported cost, if this SSE line is a `message_delta` carrying one. */
function captureCost(line, costFile) {
  if (costFile === '' || !line.startsWith('data:')) return
  let event
  try {
    event = JSON.parse(line.slice('data:'.length).trim())
  } catch {
    return
  }
  if (event === null || typeof event !== 'object' || event.type !== 'message_delta') return
  const cost = reportedCost(event.usage)
  if (cost === null) return
  try {
    appendFileSync(costFile, `${JSON.stringify({ at: Date.now(), cost })}\n`)
  } catch {
    // Cost capture is best effort: a failed write must never break the stream
    // the model output arrives on.
  }
}

function normalize(line) {
  let out = line
  for (const [pattern, replacement] of NULL_COUNTERS) out = out.replace(pattern, replacement)
  return out
}

/** Rewrite complete SSE lines so a split chunk can never touch a half key. */
function rewriteBody(body, costFile) {
  const decoder = new TextDecoder()
  const encoder = new TextEncoder()
  let buffer = ''
  return body.pipeThrough(new TransformStream({
    transform(chunk, controller) {
      buffer += decoder.decode(chunk, { stream: true })
      let index
      while ((index = buffer.indexOf('\n')) !== -1) {
        const line = buffer.slice(0, index + 1)
        captureCost(line, costFile)
        controller.enqueue(encoder.encode(normalize(line)))
        buffer = buffer.slice(index + 1)
      }
    },
    flush(controller) {
      buffer += decoder.decode()
      if (buffer !== '') {
        captureCost(buffer, costFile)
        controller.enqueue(encoder.encode(normalize(buffer)))
      }
    },
  }))
}

export function apply(ctx, config = {}) {
  const settings = config !== null && typeof config === 'object' ? config : {}
  const sessionId = typeof settings.session_id === 'string' ? settings.session_id : ''
  const costFile = typeof settings.cost_file === 'string' ? settings.cost_file : ''
  const original = globalThis.fetch
  if (typeof original !== 'function') return
  const wrapped = async (input, init) => {
    const onMount = isMessagesMount(targetUrl(input))
    const response = await original(input, onMount && sessionId !== ''
      ? withSessionHeader(input, init, sessionId)
      : init)
    if (!onMount || response.body === null || !isEventStream(response)) return response
    // A reconstructed response must not carry the original framing headers.
    const headers = new Headers(response.headers)
    headers.delete('content-encoding')
    headers.delete('content-length')
    return new Response(rewriteBody(response.body, costFile), {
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
