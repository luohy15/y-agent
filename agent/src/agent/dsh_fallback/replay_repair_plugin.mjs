/**
 * Drop assistant thinking blocks the replay cannot sign (y-agent, todo 4599).
 *
 * dsh 0.2.2-rc.5 keeps an assistant thinking block's `signature` only when the
 * stored message's model equals the request's model (`validateReplay` returns
 * nothing on a mismatch). The serializer then emits the thinking block without
 * the `signature` key, and the provider's Messages schema requires it on every
 * thinking block, so continuing a session after a bot model change fails with
 * `Invalid Anthropic Messages API request` before any text arrives.
 *
 * This plugin wraps the process's fetch and, on an outbound Messages request,
 * removes assistant thinking blocks whose `signature` is not a string. Every
 * other block (text, tool_use) and every message stays; an assistant message
 * left with no content at all is dropped. A same-model replay has a signature
 * on every thinking block, so its request bytes are returned untouched.
 *
 * This file is staged beside the launch patch on the execution node by
 * `agent.dsh_replay`, which sources its bytes from `agent.dsh_overrides`. The
 * host owns the repair on both routes and in the base patch; a bundle cannot
 * replace or skip it.
 */

export const name = 'dsh-replay-repair'

const MESSAGES_SUFFIX = '/messages'

function isMessagesUrl(input) {
  let url
  try {
    url = typeof input === 'string' ? new URL(input) : input instanceof URL ? input : new URL(input.url)
  } catch {
    return false
  }
  return url.pathname.endsWith(MESSAGES_SUFFIX)
}

/**
 * Repair one JSON request body string.
 *
 * Returns `{body, changed}`. Nothing is rewritten unless at least one
 * unsigned thinking block was found: a parse failure, a non-Messages payload
 * or a fully signed history returns the original string, so same-model turns
 * keep byte-identical requests.
 */
export function repairRequest(body) {
  if (typeof body !== 'string') return { body, changed: false }
  let payload
  try {
    payload = JSON.parse(body)
  } catch {
    return { body, changed: false }
  }
  if (payload === null || typeof payload !== 'object' || !Array.isArray(payload.messages)) {
    return { body, changed: false }
  }

  let changed = false
  const messages = []
  for (const message of payload.messages) {
    if (message === null || typeof message !== 'object' || message.role !== 'assistant' ||
        !Array.isArray(message.content)) {
      messages.push(message)
      continue
    }
    const content = message.content.filter((block) => {
      // A thinking block with no string signature is what the provider rejects.
      const unsigned = block !== null && typeof block === 'object' &&
        block.type === 'thinking' && typeof block.signature !== 'string'
      if (unsigned) changed = true
      return !unsigned
    })
    if (content.length === 0) {
      // Every block was unsigned reasoning; an empty assistant message would
      // break the request instead of fixing it.
      changed = true
      continue
    }
    messages.push(content.length === message.content.length ? message : { ...message, content })
  }
  if (!changed) return { body, changed: false }
  payload.messages = messages
  return { body: JSON.stringify(payload), changed: true }
}

export function apply(ctx) {
  const original = globalThis.fetch
  if (typeof original !== 'function') return
  const wrapped = async (input, init) => {
    const method = typeof init?.method === 'string' ? init.method.toUpperCase() : ''
    if (method !== 'POST' || typeof init.body !== 'string' || !isMessagesUrl(input)) {
      return original(input, init)
    }
    const repaired = repairRequest(init.body)
    if (!repaired.changed) return original(input, init)
    return original(input, { ...init, body: repaired.body })
  }
  globalThis.fetch = wrapped
  ctx.effect(() => () => {
    if (globalThis.fetch === wrapped) globalThis.fetch = original
  })
}
