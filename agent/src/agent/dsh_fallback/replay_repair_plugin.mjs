/**
 * Wire-level repairs for a resumed dsh turn (y-agent, todos 4599 / 4646).
 *
 * Outbound (`repairRequest`): dsh 0.2.2-rc.5 keeps an assistant thinking
 * block's `signature` only when the stored message's model equals the request's
 * model (`validateReplay` returns nothing on a mismatch). The serializer then
 * emits the thinking block without the `signature` key, and the provider's
 * Messages schema requires it on every thinking block, so continuing a session
 * after a bot model change fails with `Invalid Anthropic Messages API request`
 * before any text arrives. This plugin removes assistant thinking blocks whose
 * `signature` is not a string. Every other block (text, tool_use) and every
 * message stays; an assistant message left with no content at all is dropped. A
 * same-model replay has a signature on every thinking block, so its request
 * bytes are returned untouched.
 *
 * Inbound (`repairSseResponse` / `closeToolArguments`): the provider or its
 * gateway occasionally drops the final 2-char `input_json_delta` that closes a
 * tool call's arguments (`"}`). dsh's translator JSON-parses every tool call at
 * `message_stop` unless the stop reason is `max-tokens`, so that stream ends the
 * turn with `MALFORMED_RESPONSE: ... tool input is invalid JSON`. This wrapper
 * buffers the `content_block_*` frames of each `tool_use` block and reads
 * `message_delta.stop_reason`. Only when the stop reason is `tool_use` and
 * appending exactly `"}` or `}` yields a JSON object does it inject one
 * synthetic `input_json_delta` before that block's `content_block_stop`, with a
 * stderr diagnostic. Every other stream (text, valid tool JSON, `max_tokens`, an
 * unterminated or aborted stream) is forwarded byte-identically, so a genuinely
 * truncated tool payload keeps today's bounded one-turn failure.
 *
 * This file is staged beside the launch patch on the execution node by
 * `agent.dsh_replay`, which sources its bytes from `agent.dsh_overrides`. The
 * host owns both repairs on both routes and in the base patch; a bundle cannot
 * replace or skip them.
 */

export const name = 'dsh-replay-repair'

const MESSAGES_SUFFIX = '/messages'
const FRAME_SEPARATOR = /\r?\n\r?\n/
// The two closures a dropped final delta can leave missing, longest first.
const TOOL_ARGUMENT_CLOSURES = ['"}', '}']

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

/**
 * The exact closure a tool-argument string is missing, or `null`.
 *
 * Only the lost-closure shapes are accepted: the assembled arguments are not
 * valid JSON themselves, and appending exactly `"}` or `}` yields a JSON
 * object. Anything else (valid JSON, deeper truncation, a non-object) returns
 * `null` and is left to dsh's existing malformed-response handling.
 */
export function closeToolArguments(raw) {
  if (typeof raw !== 'string' || raw.length === 0) return null
  let assembled
  try {
    assembled = JSON.parse(raw)
  } catch {
    assembled = undefined
  }
  if (assembled !== null && typeof assembled === 'object' && !Array.isArray(assembled)) return null
  for (const closure of TOOL_ARGUMENT_CLOSURES) {
    let parsed
    try {
      parsed = JSON.parse(raw + closure)
    } catch {
      continue
    }
    if (parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed)) return closure
  }
  return null
}

function frameEvent(raw) {
  const data = []
  for (const line of raw.split(/\r?\n/)) {
    if (!line.startsWith('data:')) continue
    const value = line.slice(5)
    data.push(value.startsWith(' ') ? value.slice(1) : value)
  }
  if (data.length === 0) return null
  try {
    const event = JSON.parse(data.join('\n'))
    return event !== null && typeof event === 'object' ? event : null
  } catch {
    return null
  }
}

function injectedDelta(index, partialJson) {
  const event = {
    type: 'content_block_delta',
    index,
    delta: { type: 'input_json_delta', partial_json: partialJson },
  }
  return `event: content_block_delta\ndata: ${JSON.stringify(event)}\n\n`
}

/**
 * The body transformer behind `repairSseResponse`.
 *
 * Holds every frame from the first `tool_use` block until the stop reason is
 * known, then releases it in the original order with at most one injected
 * `input_json_delta` per repaired block. Order is preserved because a later
 * block's frames must not overtake a held one.
 */
function repairingStream(body) {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  const encoder = new TextEncoder()
  const tools = new Map()
  const held = []
  let pending = ''
  let holding = false
  let settled = false
  let stopped = false
  let controller
  let stopReason

  const enqueue = (text) => {
    if (!stopped) controller.enqueue(encoder.encode(text))
  }

  const flushHeld = (repair) => {
    for (const frame of held) {
      if (repair && frame.kind === 'stop' && stopReason === 'tool_use') {
        const block = tools.get(frame.index)
        if (block !== undefined && block.json.length > 0) {
          const closure = closeToolArguments(block.json)
          if (closure !== null) {
            enqueue(injectedDelta(frame.index, closure))
            process.stderr.write(
              `[dsh-replay-repair] injected missing tool-arguments closure ${JSON.stringify(closure)}` +
              ` on block ${frame.index}\n`,
            )
          }
        }
      }
      enqueue(frame.raw)
    }
    held.length = 0
  }

  const release = (repair) => {
    if (settled) return
    settled = true
    holding = false
    flushHeld(repair)
  }

  const settle = () => {
    if (settled) return
    settled = true
    holding = false
    flushHeld(true)
  }

  const accept = (raw) => {
    if (settled) {
      enqueue(raw)
      return
    }
    const event = frameEvent(raw)
    const type = event === null ? undefined : event.type
    if (!holding) {
      if (type === 'content_block_start' && Number.isSafeInteger(event.index) &&
          event.index >= 0 && event.content_block !== null &&
          typeof event.content_block === 'object' && event.content_block.type === 'tool_use') {
        holding = true
        tools.set(event.index, { json: '' })
        held.push({ raw, kind: 'start', index: event.index })
        return
      }
      enqueue(raw)
      return
    }
    if (type === 'content_block_start' && Number.isSafeInteger(event.index) &&
        event.content_block !== null && typeof event.content_block === 'object' &&
        event.content_block.type === 'tool_use' && !tools.has(event.index)) {
      tools.set(event.index, { json: '' })
      held.push({ raw, kind: 'start', index: event.index })
      return
    }
    if (type === 'content_block_delta') {
      const block = tools.get(event.index)
      const delta = event.delta
      if (block !== undefined && delta !== null && typeof delta === 'object' &&
          delta.type === 'input_json_delta' && typeof delta.partial_json === 'string') {
        block.json += delta.partial_json
      }
      held.push({ raw, kind: 'delta', index: event.index })
      return
    }
    if (type === 'content_block_stop' && tools.has(event.index)) {
      held.push({ raw, kind: 'stop', index: event.index })
      return
    }
    if (type === 'message_delta') {
      const delta = event.delta
      if (delta !== null && typeof delta === 'object' && typeof delta.stop_reason === 'string') {
        stopReason = delta.stop_reason
      }
      held.push({ raw, kind: 'other', index: event.index })
      settle()
      return
    }
    if (type === 'message_stop') {
      // No stop reason never repairs: the provider did not assert completion.
      release(false)
      enqueue(raw)
      return
    }
    held.push({ raw, kind: 'other', index: event.index })
  }

  const drain = (final) => {
    for (;;) {
      const match = FRAME_SEPARATOR.exec(pending)
      if (match === null) break
      const end = match.index + match[0].length
      const raw = pending.slice(0, end)
      pending = pending.slice(end)
      accept(raw)
    }
    if (final && pending.length > 0) {
      const raw = pending
      pending = ''
      accept(raw)
    }
  }

  const pump = async () => {
    try {
      for (;;) {
        const { done, value } = await reader.read()
        if (done || stopped) break
        pending += decoder.decode(value, { stream: true })
        drain(false)
      }
      if (stopped) return
      pending += decoder.decode()
      drain(true)
      release(false)
      controller.close()
    } catch (error) {
      release(false)
      if (!stopped) controller.error(error)
    }
  }

  return new ReadableStream({
    start(inner) {
      controller = inner
      void pump()
    },
    cancel(reason) {
      stopped = true
      void reader.cancel(reason)
    },
  })
}

/**
 * Wrap one inbound Messages response so a lost tool-argument closure is
 * repaired before dsh parses it.
 *
 * A non-OK response or one without a body is returned untouched; a repaired
 * response drops `content-encoding` / `content-length`, which no longer
 * describe the transformed bytes.
 */
export function repairSseResponse(response) {
  if (response === null || typeof response !== 'object' || response.ok !== true ||
      response.body === undefined || response.body === null) {
    return response
  }
  const headers = new Headers(response.headers)
  headers.delete('content-encoding')
  headers.delete('content-length')
  return new Response(repairingStream(response.body), {
    status: response.status,
    statusText: response.statusText,
    headers,
  })
}

export function apply(ctx) {
  const original = globalThis.fetch
  if (typeof original !== 'function') return
  const wrapped = async (input, init) => {
    const method = typeof init?.method === 'string'
      ? init.method.toUpperCase()
      : input instanceof Request ? input.method.toUpperCase() : ''
    if (method !== 'POST' || !isMessagesUrl(input)) {
      return original(input, init)
    }
    const repaired = typeof init?.body === 'string' ? repairRequest(init.body) : { body: undefined, changed: false }
    const response = await original(input, repaired.changed ? { ...init, body: repaired.body } : init)
    return repairSseResponse(response)
  }
  globalThis.fetch = wrapped
  ctx.effect(() => () => {
    if (globalThis.fetch === wrapped) globalThis.fetch = original
  })
}
