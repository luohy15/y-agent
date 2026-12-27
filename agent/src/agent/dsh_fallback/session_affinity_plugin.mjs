/**
 * Fireworks/Nexus session affinity for a headless dsh turn (y-agent, todo 5131).
 *
 * Fireworks routes a session's requests to a stable upstream only when the
 * client supplies an affinity key; without it an occasional cache miss raises
 * TTFT on the large (about 100k token) prompts dsh sends. The host renders the
 * chat id as `config.session_id`, and every request to `api.fireworks.ai`
 * (the Fireworks platform and the Nexus router on the same host) carries it as
 * `x-session-affinity` before the response is awaited.
 *
 * Everything else, including the route model and other headers, passes through
 * unchanged. Without a config session id, or for every other host, requests
 * are untouched. Nothing is logged: the header is a grouping key, not a
 * credential.
 *
 * This file is staged beside the launch patch on the execution node by
 * `agent.dsh_session_affinity`, which sources its bytes from
 * `agent.dsh_overrides`. It imports no modules.
 */

export const name = 'dsh-session-affinity'

const FIREWORKS_HOST = 'api.fireworks.ai'
const AFFINITY_HEADER = 'x-session-affinity'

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

/**
 * The headers fetch prefers: the init's over the Request's, which is the
 * precedence fetch itself applies when both carry a header set.
 */
function headerSource(input, init) {
  if (init !== undefined && init !== null && init.headers !== undefined) return init.headers
  return input instanceof Request ? input.headers : undefined
}

/**
 * The request init that also carries `x-session-affinity: <sessionId>`. The
 * copy goes onto a new `Headers` so a Request's immutable headers are never
 * written, and every header the adapter sent is preserved.
 */
function withAffinity(input, init, sessionId) {
  const headers = new Headers(headerSource(input, init))
  headers.set(AFFINITY_HEADER, sessionId)
  return { ...(init ?? {}), headers }
}

export function apply(ctx, config = {}) {
  const settings = config !== null && typeof config === 'object' ? config : {}
  const sessionId = typeof settings.session_id === 'string' ? settings.session_id : ''
  const original = globalThis.fetch
  if (typeof original !== 'function') return
  const wrapped = async (input, init) => {
    const url = targetUrl(input)
    const onFireworks = url !== null && url.hostname === FIREWORKS_HOST
    return original(input, onFireworks && sessionId !== ''
      ? withAffinity(input, init, sessionId)
      : init)
  }
  globalThis.fetch = wrapped
  ctx.effect(() => () => {
    if (globalThis.fetch === wrapped) globalThis.fetch = original
  })
}
