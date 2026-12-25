---
title: Design Language
type: prd
project: y-agent
feature: design-language
status: active
---

# Design Language

## Motivation

The y-agent interface has a recognizable Solarized visual foundation, but its design decisions were scattered across host and module source. A person making a UI change could not inspect the established palette, density, component patterns, and exceptions in one place, so similar controls drifted while the intended system stayed implicit. The design-language page is a conversation surface Roy can open in y-agent, preview without a build, and refine iteratively.

## Decisions

- Maintain one self-contained, previewable static HTML reference (`design-language.html`) next to this PRD as the approved visual and control-level authority for host and module work. Its filename is stable and non-todo-oriented; later control deliveries update it in place. Theming owns palette selection, persistence, and the host-to-module color-token contract; this feature owns the human-facing reference and the control-level CSS contract consuming those tokens.
- Solarized Light and Solarized Dark are the only documented polarities; semantic accent values are stable across them while neutral roles invert. The page is a compact desktop reference sheet with an inline polarity switch, not a proposal for app navigation or a React component library.
- Controls converge on host-owned conventions: 4px radius (`rounded` resolves to a 4px token; sized radius utilities are not used; `rounded-full` survives only for genuinely round objects), role-based floating elevation (`shadow-float` for menus, dialogs, drawers, toasts, FABs; deliberate exceptions like lightbox scrims), and two host CSS classes, `.y-check` and `.y-field`, shipped for both host and module UI. The class names and theme keys are an append-only host-to-module CSS contract that must never be renamed while older module versions stay rollback-reachable, and are independent of the browser contract version. Native checkbox appearance is not permitted; low-contrast unchecked hairline is accepted as designed.
- Entity reference chips in chat messages are label-less dotless badges: 4px radius, no border, mono medium at 0.857em (matching chat inline code). Clickable chips use cyan text on a cyan/12 tint; hover deepens to cyan/22 and keyboard focus draws a 2px cyan outline at a 1px offset. Non-clickable chips (public or read-only views, rejected targets) use base0 gray text on a base01/10 tint with default cursor and no hover or focus. The entity type appears only in the tooltip and aria-label, which read `<type> · <target>` (full note path, `#id` for chat/todo, name/title for other types); note chips show the basename, chat chips the 6-hex id, todo chips `#id`, and other entity types show the reference name/title with the leading localized type prefix stripped (a custom Markdown label without that prefix stays unchanged, with the id as fallback). Path-shaped note candidates that fail resolution keep their ordinary inline-code / file-path rendering or original prose text instead of becoming chips.
- Inline code in chat messages shares the chip geometry: 4px radius, no border, 1.5px/4px padding, cloned decoration across line breaks, no typography backtick pseudo-elements, and mono medium at 0.857em of the message body. Ordinary inline code uses the neutral base01/15 tint with base1 text. Clickable file-path code uses cyan text on a cyan/12 tint with no underline; hover deepens to cyan/22 and reveals the copy control, and keyboard focus draws a 2px cyan outline at a 1px offset. Read-only, rejected or missing targets use base0 gray text on the base01/10 tint with no pointer, hover or focus. Chat message body/prompt follow the compact 0.775rem scale at every width (inline code 0.857em, timestamp 0.65rem, system 0.7rem, turn title 0.725rem); chips share the inline-code 0.857em scale, while badges and other controls keep their own sizes.
- Typography keeps a mono-everywhere texture with host-owned font stacks: locally installed Source faces first, then platform Latin faces, then an explicit Simplified Chinese chain; emoji stays on the sans stack. Strategy is system/already-installed fonts only (no web fonts, remote font CDN, bundled CJK payload, per-component Chinese overrides, or runtime OS detection). Code editors and diff chrome consume the host mono token. A proportional Han face inside a mono run is deliberate.
- Sidebar record rows do not carry secondary inline action buttons; those live in one shared row menu (mouse right-click, touch hold, keyboard context-menu keys) that returns focus to the row. Primary navigation, metadata badges, and form/header controls stay inline. Textual record rows are single-line non-wrapping with truncation and bounded metadata (Todo stays fully displayed stacked; Photo stays a thumbnail grid).
- Analytics surfaces reuse these rules: one canvas with hairline sections and no card chrome, one section-header role, four type roles with numeric emphasis using tabular figures, blue for selection/primary action, sparse status accents, and limit tracks that change color at 60% and 80%. Chart/legend categorical order is explicit and known not colorblind-safe; no new palette is introduced. Below 720px container width the page orders by its question (model share before account status; balances always before limits); controls stay reachable at 320px.
- Table viewports obey one scroll box, one axis: horizontal tables use horizontal-only overflow and vertical panes vertical-only; a height-constrained table with a sticky header uses the shared two-axis pattern, never a second horizontal wrapper, and no per-table min-width solely to force sideways scrolling. Host markdown tables are not data tables and need no wrapper. Named exceptions (two-axis pinned matrix, code viewer, fit-to-scale grid, metadata popover) are recorded in source.
- Delivery order: host CSS and SDK theme land first so the editable CLI resolves the updated SDK; only then do module source changes merge and modules republish where needed. Font tokens referenced through CSS variables retint live modules without republish.

## Out of Scope

- Rebuilding the UI around a component library or a global visual restyle beyond the settled control conventions.
- Reintroducing plain light or dark themes removed by todo 3106.
- Runtime theme persistence, public-share theme rules, or the module color-token API (theming's responsibility).
- Native select, radio, and range appearance; CodeMirror editor radii and standalone export/markdown chrome (not app chrome).
- Publishing or deploying module versions (coordinator delivery step).
