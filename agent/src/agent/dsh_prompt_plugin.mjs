/**
 * Anti-redundant-`cd` system-prompt section for y-agent dsh turns (todo 4592).
 *
 * dsh starts every bash call in the session's working directory, but the model
 * often re-anchors with `cd <that same directory> &&` first. The prompt lacks a
 * positive statement that the fresh shell already starts there, so this plugin
 * adds one section after the bash tool description. It is inserted into the
 * launch `--patch` and staged beside it by `agent.dsh_prompt`.
 *
 * This is prompt text only: it changes no shell behavior. A command's own `cd`
 * still applies to the rest of that command, and another directory is reached
 * through the bash `workdir` argument or the `working_directory` tool.
 */

export const name = 'y-agent-prompt'
export const inject = ['systemPrompt']

/** Registered between the bash tool section (1000) and the read tool (1100). */
const SECTION_NAME = 'y-agent:bash-cwd'
const SECTION_ORDER = 1050
const SECTION_TEXT = "Every bash call already starts in the session's current working directory (shown in your context), not the workspace root. Do not prefix a command with `cd <that directory> && `; omit it. For another directory use the bash `workdir` argument or the `working_directory` tool. A `cd` inside a command still applies to the rest of that command."

/**
 * Register the static section with the prompt registry.
 * @param {import('@deepseek-ai/cordis').Context} ctx - plugin context.
 */
export function apply(ctx) {
  ctx.systemPrompt.section({
    name: SECTION_NAME,
    order: SECTION_ORDER,
    interpolate: false,
    text: SECTION_TEXT,
  })
}
