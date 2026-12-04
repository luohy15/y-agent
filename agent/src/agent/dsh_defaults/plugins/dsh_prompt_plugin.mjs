/**
 * Anti-redundant-`cd` prompt text for y-agent dsh turns (todo 4592).
 *
 * dsh starts every bash call in the session's working directory, but the model
 * often re-anchors with `cd <that same directory> &&` first. Two shipped texts
 * still invite that: the system prompt has no positive statement about the
 * starting directory, and the bash *tool description* says every call runs in
 * "a fresh shell; pass `workdir` instead of using `cd`" with a `workdir` default
 * of "the session workspace" — which reads as "the directory is lost".
 *
 * This plugin fixes both: one prompt section, plus a per-agent shadow of the
 * registry bash tool definition whose description and `workdir` parameter
 * description carry the positive statement instead. The shadow re-registers the
 * same definition through the agent's own scope, so the parameter schema, the
 * output contract and `execute` are carried over unchanged and only prose moves.
 *
 * It is prompt text only: no shell behavior changes. A command's own `cd` still
 * applies to the rest of that command, and another directory is reached through
 * the bash `workdir` argument or the `working_directory` tool.
 *
 * The section text is supplied through `config.text` by the launch patch. That
 * prose is authored in the `agent` module's `overrides/launch.yml` (todo 4598),
 * so a wording change is a module publish, not a redeploy. The host expands
 * the prose's `{name}` slots before writing it here; empty text means that
 * bundle contributes no section.
 *
 * The plugin is inserted into the launch `--patch` and staged beside it by
 * `agent.dsh_overrides`, so it may import node built-ins only — never dsh
 * packages.
 */

export const name = 'y-agent-prompt'
export const inject = ['systemPrompt', 'tools']

/** Registered between the bash tool section (1000) and the read tool (1100). */
const SECTION_NAME = 'y-agent:bash-cwd'
const SECTION_ORDER = 1050

/**
 * The registry bash description, projected with the positive cwd statement.
 * Same prose as the harness text otherwise, so a reader of the tools array sees
 * one coherent description rather than a patched-together sentence.
 */
const BASH_DESCRIPTION = [
  'Execute a bash command (`bash -c`) and return its stdout/stderr.',
  "Every call already starts in the session's current working directory (shown in your context), not the workspace root; do not prefix a command with `cd <that directory> && `.",
  'Managed `$DSH_*` variables expose current harness environment facts.',
  'Long output is truncated to its tail; the full output is saved to a file whose path is reported when available.',
  'Provide `description` before `command` in the arguments.',
  'Before any delete or move, verify that the resolved absolute target path is the intended one; never run it against a computed path you have not checked.',
  'An unset variable expands to an empty string, so guard variables in such paths with `${VAR:?}`.',
  'Commands may run under a file sandbox; a blocked file operation is reported as `[sandbox: file access denied under <mode> mode]`, a policy denial: do not retry another way.',
].join(' ')

/** `workdir` still resolves against the cwd; it names no "session workspace". */
const WORKDIR_DESCRIPTION = 'Working directory for this command. Defaults to the current working directory shown in your context; a relative path is resolved against it.'

/**
 * Shadow the registry bash definition for one agent with corrected prose.
 *
 * `Tools.view(scope)` applies the viewing scope's own registrations last, so
 * registering `bash` through the agent's scope overrides only the model-facing
 * text. The registration goes through the plugin's injected `ctx.tools` for the
 * lookup and through `agent.ctx.get('tools')` for the write: the agent scope
 * declares no `inject` of its own, and `ctx.get` is the documented read that
 * keeps the scoped receiver (`ctx.tools` on that scope would throw). Its
 * disposer is owned by the agent's fiber, so the shadow dies with the agent.
 *
 * A missing tool (not mounted, or restricted away) is skipped, and a failed
 * registration is swallowed: an advisory prompt nudge must never fail agent
 * creation or a turn.
 * @param {import('@deepseek-ai/cordis').Context} ctx - plugin context.
 * @param agent - the created Agent from the `agent/created` event.
 */
function shadowBash(ctx, agent) {
  try {
    const definition = ctx.tools.get('bash', agent)
    if (definition === undefined) return
    const tools = agent.ctx.get('tools')
    if (tools === undefined) return
    const shadowed = { ...definition, description: BASH_DESCRIPTION }
    const properties = definition.parameters?.properties
    if (properties?.workdir !== undefined) {
      shadowed.parameters = {
        ...definition.parameters,
        properties: {
          ...properties,
          workdir: { ...properties.workdir, description: WORKDIR_DESCRIPTION },
        },
      }
    }
    tools.register(shadowed)
  } catch (error) {
    // An advisory nudge must never fail creation, so even the log is contained.
    try {
      ctx.logger.warn(`y-agent-prompt: could not shadow the bash tool: ${String(error)}`)
    } catch {}
  }
}

/**
 * Register the static section with the prompt registry, and correct the bash
 * tool description for every agent created afterwards.
 * @param {import('@deepseek-ai/cordis').Context} ctx - plugin context.
 * @param {{ text?: string }} config - section text supplied by the launch patch.
 */
export function apply(ctx, config = {}) {
  // The patch supplies the section already expanded, so there is no `{}`
  // convention here: empty or absent text means "no section".
  const text = config && typeof config.text === 'string' ? config.text : ''
  if (text.trim() !== '') {
    ctx.systemPrompt.section({
      name: SECTION_NAME,
      order: SECTION_ORDER,
      interpolate: false,
      text,
    })
  }
  ctx.on('agent/created', ({ agent }) => {
    shadowBash(ctx, agent)
  })
}
