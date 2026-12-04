/**
 * Live-steer channel for a headless dsh turn (y-agent, todo 4584).
 *
 * dsh's headless runner reads its task from stdin to EOF, so that surface has
 * no interactive channel. The core Agent does support steering: `agent.steer()`
 * queues a user message for the next step boundary, after the current model
 * request and its tool calls settle. This plugin is inserted into the launch
 * `--patch` and watches a per-chat spool directory, calling that method.
 *
 * Protocol, all files under `config.dir`:
 *   ready              a live agent exists and this plugin is polling
 *   <msg_id>.json      y-agent wrote `{ "text": ... }` for this message
 *   <msg_id>.ack       `agent/inbox/inserted`: dsh accepted it into the inbox
 *   <msg_id>.consumed  `agent/inbox/claimed`: a step took it
 *   <msg_id>.discarded `agent/inbox/discarded`: a cancel or disposal removed it
 *
 * Only `ready` absence changes y-agent behavior: without it y-agent keeps its
 * pre-plugin kill-and-relaunch steer path. The timer is unref'd so this plugin
 * never outlives the turn.
 *
 * This file is staged beside the launch patch on the execution node by
 * `agent.dsh_overrides`, which sources its bytes from the `agent` module's
 * `overrides/plugins/` (todo 4598). The frame protocol stays host-owned; only
 * the plugin source is module-supplied. It imports Node built-ins only: it
 * cannot resolve the dsh packages from the stage directory.
 */

import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

export const name = 'y-agent-steer'
export const inject = ['agents']

const FRAME_SUFFIX = '.json'
const ACK_SUFFIX = '.ack'
const CONSUMED_SUFFIX = '.consumed'
const DISCARDED_SUFFIX = '.discarded'
const READY_FILE = 'ready'
const POLL_MS = 250

function log(message) {
  try {
    process.stderr.write(`[y-agent-steer] ${message}\n`)
  } catch {
    // stderr may already be closed during shutdown
  }
}

function writeAtomic(path, content) {
  const tmp = `${path}.tmp`
  writeFileSync(tmp, content)
  renameSync(tmp, path)
}

/**
 * Frame the user's message as guidance for the running task.
 *
 * `source.kind: 'user'` keeps dsh's `job_output` wait release working, but the
 * model otherwise treats a user-role message as a new task. The frame is the
 * low-risk mitigation; the kind is revisited only if A6 shows a restart.
 */
function guidanceText(text) {
  return [
    '<system-reminder>',
    'The user sent this message while the current task was still running.',
    'Treat it as guidance for the current task, not as a new task.',
    '',
    text,
    '</system-reminder>',
  ].join('\n')
}

function messageIdOf(payload) {
  const message = payload !== null && typeof payload === 'object' ? payload.message : null
  return message !== null && typeof message === 'object' && typeof message.id === 'string' ? message.id : ''
}

/**
 * Install the steer spool poller.
 * @param {import('@deepseek-ai/cordis').Context} ctx - plugin context.
 * @param {{ dir?: string }} config - spool directory supplied by the launch patch.
 */
export function apply(ctx, config = {}) {
  const dir = config && typeof config.dir === 'string' ? config.dir : ''
  if (dir === '') {
    log('missing config.dir; live steer disabled')
    return
  }
  const readyPath = join(dir, READY_FILE)
  let agent = null
  // Steered by this process and not yet claimed or discarded. Registered
  // before `steer()` so an event dispatched during it still finds the id.
  const pending = new Set()

  function writeMarker(id, suffix) {
    try {
      writeAtomic(join(dir, id + suffix), '1')
    } catch (error) {
      log(`marker ${suffix} failed for ${id}: ${error instanceof Error ? error.message : String(error)}`)
    }
  }

  function queuedIds() {
    const ids = new Set()
    const inbox = agent === null ? null : agent.inbox
    for (const queue of [inbox && inbox.nextStep, inbox && inbox.nextTurn]) {
      if (!Array.isArray(queue)) continue
      for (const message of queue) {
        if (message !== null && typeof message === 'object' && typeof message.id === 'string') ids.add(message.id)
      }
    }
    return ids
  }

  function poll() {
    if (agent === null) return
    let entries
    try {
      entries = readdirSync(dir)
    } catch {
      return
    }
    const queued = queuedIds()
    for (const entry of entries) {
      if (!entry.endsWith(FRAME_SUFFIX)) continue
      const id = entry.slice(0, -FRAME_SUFFIX.length)
      if (id === '' || pending.has(id)) continue
      if (existsSync(join(dir, id + ACK_SUFFIX))) continue
      if (queued.has(id)) {
        // A retried frame whose message already sits in the inbox: it was
        // delivered, so record that and let the claim event finish the state.
        pending.add(id)
        writeMarker(id, ACK_SUFFIX)
        continue
      }
      let frame
      try {
        frame = JSON.parse(readFileSync(join(dir, entry), 'utf8'))
      } catch {
        // A partial write; the next poll sees the completed frame.
        continue
      }
      const text = frame !== null && typeof frame === 'object' && typeof frame.text === 'string'
        ? frame.text
        : ''
      if (text === '') continue
      const message = Object.freeze({
        id,
        role: 'user',
        content: Object.freeze([Object.freeze({ type: 'text', text: guidanceText(text) })]),
        source: Object.freeze({ kind: 'user' }),
      })
      // Register first: `steer()` wakes the driver, and the inserted/claimed
      // events can be dispatched before it returns.
      pending.add(id)
      try {
        agent.steer(message)
      } catch (error) {
        // A duplicate pending id (or a torn-down inbox) must not kill the poll
        // timer; leave the frame for a later attempt or closeout.
        pending.delete(id)
        log(`steer failed for ${id}: ${error instanceof Error ? error.message : String(error)}`)
      }
    }
  }

  ctx.effect(() => {
    try {
      mkdirSync(dir, { recursive: true })
    } catch (error) {
      log(`spool dir unavailable: ${error instanceof Error ? error.message : String(error)}`)
    }
    const timer = setInterval(poll, POLL_MS)
    if (typeof timer.unref === 'function') timer.unref()
    return () => {
      clearInterval(timer)
      try {
        rmSync(readyPath, { force: true })
      } catch {
        // Best effort: y-agent only reads readiness, and the turn is ending.
      }
    }
  })

  // The headless runner creates the root agent before any subagent, so the
  // first live agent is the turn's agent. Later creations are ignored.
  ctx.on('agent/created', ({ agent: created }) => {
    if (agent !== null || created === null || typeof created !== 'object') return
    if (typeof created.steer !== 'function') return
    agent = created
    try {
      writeAtomic(readyPath, '1')
    } catch (error) {
      log(`ready write failed: ${error instanceof Error ? error.message : String(error)}`)
    }
  }, { global: true })

  ctx.on('agent/inbox/inserted', payload => {
    const id = messageIdOf(payload)
    if (id === '' || !pending.has(id)) return
    writeMarker(id, ACK_SUFFIX)
  }, { global: true })

  ctx.on('agent/inbox/claimed', payload => {
    const id = messageIdOf(payload)
    if (id === '' || !pending.has(id)) return
    pending.delete(id)
    writeMarker(id, CONSUMED_SUFFIX)
  }, { global: true })

  ctx.on('agent/inbox/discarded', payload => {
    const id = messageIdOf(payload)
    if (id === '' || !pending.has(id)) return
    pending.delete(id)
    writeMarker(id, DISCARDED_SUFFIX)
  }, { global: true })
}
