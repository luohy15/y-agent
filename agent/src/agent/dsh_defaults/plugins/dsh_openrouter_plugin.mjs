/**
 * Normalize OpenRouter's Anthropic Messages usage counters for dsh (y-agent,
 * todo 4583).
 *
 * dsh 0.2.2-rc.5 translates `cache_read_input_tokens` and
 * `cache_creation_input_tokens` with a whole-number check. OpenRouter's
 * Messages stream sends null for both in `message_start` (and
 * `cache_creation_input_tokens` in `message_delta`) when the upstream provider
 * reports no cache counters, so the adapter ends the turn with
 * `MALFORMED_RESPONSE: invalid cache_read_input_tokens` before any text is
 * produced. An upstream fix does not exist yet (0.2.3-alpha.3 and master still
 * reject null).
 *
 * This plugin wraps the process's fetch and rewrites those two usage fields to
 * 0 on OpenRouter Messages event streams only. Everything else, including the
 * request shape, the model and the provider route, passes through unchanged.
 * The counters mean "no cached tokens", which is the same value OpenRouter
 * reports once it has one, so cache accounting stays accurate.
 *
 * This file is staged beside the launch patch on the execution node by
 * `agent.dsh_overrides`, which sources its bytes from the `agent` module's
 * `overrides/plugins/` (todo 4598). It imports Node built-ins only: it cannot
 * resolve the dsh packages from the stage directory.
 */

export const name = 'dsh-openrouter-usage'

const ORIGIN = 'https://openrouter.ai'
// The Cloudflare AI Gateway OpenRouter passthrough (`.../v1/<id>/<gateway>/openrouter`)
// forwards the same Messages stream, null counters included, so a bot routed
// through the gateway needs the same normalization.
const GATEWAY_HOST = 'gateway.ai.cloudflare.com'
const GATEWAY_SUFFIX = '/openrouter'
const MESSAGES_PATH = '/v1/messages'
const NULL_COUNTERS = [
  [/"cache_read_input_tokens"\s*:\s*null/gu, '"cache_read_input_tokens":0'],
  [/"cache_creation_input_tokens"\s*:\s*null/gu, '"cache_creation_input_tokens":0'],
]

function isTarget(input, response) {
  let url
  try {
    url = typeof input === 'string' ? new URL(input) : input instanceof URL ? input : new URL(input.url)
  } catch {
    return false
  }
  const onOpenRouter = url.origin === ORIGIN
  // The gateway's own path ends with the gateway name; the route suffix is
  // this launch's provider base (`.../openrouter`), not the request path.
  const mountIndex = url.pathname.indexOf(MESSAGES_PATH)
  const mountPath = (mountIndex === -1 ? url.pathname : url.pathname.slice(0, mountIndex)).replace(/\/+$/u, '')
  const onGateway = url.hostname === GATEWAY_HOST && mountPath.endsWith(GATEWAY_SUFFIX)
  return (onOpenRouter || onGateway) && mountIndex !== -1 &&
    (response.headers.get('content-type') ?? '').includes('text/event-stream')
}

function normalize(line) {
  let out = line
  for (const [pattern, replacement] of NULL_COUNTERS) out = out.replace(pattern, replacement)
  return out
}

/** Rewrite complete SSE lines so a split chunk can never touch a half key. */
function normalizeBody(body) {
  const decoder = new TextDecoder()
  const encoder = new TextEncoder()
  let buffer = ''
  return body.pipeThrough(new TransformStream({
    transform(chunk, controller) {
      buffer += decoder.decode(chunk, { stream: true })
      let index
      while ((index = buffer.indexOf('\n')) !== -1) {
        controller.enqueue(encoder.encode(normalize(buffer.slice(0, index + 1))))
        buffer = buffer.slice(index + 1)
      }
    },
    flush(controller) {
      buffer += decoder.decode()
      if (buffer !== '') controller.enqueue(encoder.encode(normalize(buffer)))
    },
  }))
}

export function apply(ctx) {
  const original = globalThis.fetch
  if (typeof original !== 'function') return
  const wrapped = async (input, init) => {
    const response = await original(input, init)
    if (response.body === null || !isTarget(input, response)) return response
    // A reconstructed response must not carry the original framing headers.
    const headers = new Headers(response.headers)
    headers.delete('content-encoding')
    headers.delete('content-length')
    return new Response(normalizeBody(response.body), {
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
