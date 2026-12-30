---
title: Unified Input/Output Center (Gateway Entry)
type: prd
project: y-agent
feature: entry
status: active
---

# Unified Input/Output Center (Gateway Entry)

## Motivation

Roy wants every input to 大拇哥 (Da Mu Ge) shown in one place and every output shown in one place so he can continuously improve input and output efficiency: remove unnecessary permission prompts and unnecessary information shown to him, keep internal organization hidden, and present only the input and output that matter (journals/2026-12-29.md entries 2320, 2321, 2341; todo 5197). The current web surface forces him to switch between sessions and type into each one because every session owns its own context, which is an artifact of the old interaction model rather than a user requirement. Todo 5193 delivered the first gateway entry chat (主入口) on the web; this PRD owns feature `entry` and supersedes the lightweight feature record `pages/feature-y-agent-entry.md`.

Rejected alternatives:

- Merging all internal sessions into one model context: rejected because context windows and cost are not controllable. The center is one continuous interface stream; internal sessions keep their own contexts.
- Keeping a complete internal log in the entry chat and filtering at display time: rejected because the entry chat itself is the necessary content; unnecessary internal information must not be written into it at all.
- Telegram-specific entry model or wiring: rejected; the entry chat talks only to the gateway abstraction and stays channel-neutral.

## Decisions

### Gateway boundary and content contract

- The unified input/output center is the web presentation of the gateway layer. The web "主入口" (Entry) is one gateway surface/channel rendering the user's entry chat; other web session entries remain internal/advanced views for now.
- All user-visible input and output goes through the gateway and is recorded in the entry chat; channel adapters only handle their own protocol. Entry chat inbound messages are only those arriving from a gateway channel or directly from the web center. Entry chat assistant messages are only those produced by an explicit gateway send call.
- General and tag Manager session final replies are not automatically written into the entry chat. Manager sessions decide themselves whether to call gateway send explicitly to reply, so the entry chat remains the unified output surface. The agent-config instruction layer must state this explicit-reply contract clearly.
- Output is explicit-only: every user-visible output is produced by an explicit `storage.service.gateway.send` call. No state transition, session accept, attachment attach, or web inbound action triggers an automatic send, and internal state such as context occupancy, duplicate mirrors, or child/phase progress never pushes to the user. Channel-protocol replies (unbound/unapproved refusals, binding codes, text-only unsupported notices) are sent by the channel adapter without gateway send and stay out of the entry chat.
- The entry chat contains only necessary content: user-visible inputs, explicitly sent replies, permission or decision requests, and result notifications. Internal phase progress, child-session callbacks, tool calls, routine success logs, and duplicate mirrors are never written into it. There is no second display-time filtering layer: the web center shows exactly the entry chat content.
- The entry chat is channel-neutral and interacts only with the gateway concept, never directly with Telegram or any other channel. Channel differences, channel-specific failure reasons, receipts, media handling, and external message ids stay inside gateway channel adapters; delivery states exposed to the entry chat are gateway-level. Every channel's inbound and outbound paths record through the gateway entry writer so the stream is complete; the WeChat outbox only writes back the delivery status of the same outbound record created by gateway send, never a separate entry writer or write point.
- The entry chat is the gateway layer's input/output record, not a general Manager transcript. It never enqueues worker turns and cannot be dispatched to. Underlying chat record, role, list-exclusion and storage-splitting mechanics are owned by [chat-core](chat-core.md); channel callers go through the gateway service only, and one gateway entry writer owns recording.

### Source footer

- Every user-visible text sent through `storage.service.gateway.send` carries a fixed source footer on its own last line, separated from the body by one newline. The footer is `[todo <id> · chat <id>]` when both a source todo and a source chat are supplied, `[todo <id>]` for a todo alone, `[chat <id>]` for a chat alone, and omitted when neither is supplied. The separator is ` · ` (U+00B7); the footer contains no `/` prefix, URL, link, or clickable Markdown structure, and appending is idempotent when the body already ends with the same footer.
- `gateway.send` is the single footer generation point and appends the footer to the final delivered text; callers must not hand-write it. The same final text is used for the entry outbound record, the channel delivery (the caption for image-only sends when a source exists), and the delivery ledger hash and preview, so entry and channel text are identical.
- The API accepts optional source `todo_id` and `chat_id` fields and rejects malformed explicit values with 422 / `ValueError`; the service never reads process environment. The CLI resolves them from explicit flags or its process environment (`--todo-id` over `$Y_TRACE_ID`; `--chat-id` over `--reply-chat` over `$Y_CHAT_ID`) and passes them explicitly; a terminal call with no source context sends no footer.
- `reply_chat` keeps its leading `/<chat_id> ` outbound prefix and chat-existence check; the source footer follows the prefix at the end. System paths without a single source (SLA/link digests, routine failure, node health, access requests, channel route notices) pass no source fields and send no footer; reminders and todo-share notices pass the associated todo.

### Interaction and routing

- The web center is one continuous conversation stream: the user does not perceive session switching. Internal routing and session organization (general Manager, tag Managers, todo/trace chats, session tree) stay as they are; model contexts are not merged.
- Input routing keeps the existing `/<chat_id>` and `/<todo_id>` slash prefix logic and also accepts the parallel typed prefixes `chat:<chat_id> `, `todo:<todo_id> ` and `tag:<tag> `; `@tag` routing is not supported, and the web reply-selection UI is not built in this round. Input defaults to the general Manager.
- Tag routing uses `/<tag> <message>` or `tag:<tag> <message>`: the first whitespace-delimited segment is the tag name itself, with no literal `/tag` keyword. Like the existing prefixes, the route requires trailing whitespace after the first segment; a slash-leading token or typed keyword without a following message segment stays ordinary text. It applies wherever the shared prefix parser runs: Telegram private chat, WeChat active peer (including voice captions/transcripts and leading-quote handling), and web entry input.
- Prefix precedence is unchanged across both syntaxes: existing commands are handled first, then the 6-hex chat id (`/<chat_id>` or `chat:<chat_id>`) and all-digit todo id (`/<todo_id>` or `todo:<todo_id>`) prefixes take priority over tag routing; a tag whose spelling collides with either shape is not reachable through the slash prefix. Only after those checks is a `/<word> <message>` or `tag:<tag> <message>` input treated as a tag-route candidate.
- Todo routing (`/<todo_id> <message>` or `todo:<todo_id> <message>`, on Telegram, WeChat and the web entry): resolves to the trace's leader chat. It prefers the leader chat holding the todo's claim when that chat still belongs to the same owner, trace and leader role; otherwise it takes the latest leader-role chat of the trace. It never routes to the handle chat, a worker chat or any non-leader chat, and never creates a chat. When an open todo has no leader chat, it replies with the existing `no chat for todo /<todo_id>` notice and delivers nothing.
- Outbound replies: when `gateway.send` is called with `reply_chat`, it prepends `/<chat_id> ` once to the delivered text so the reply can be long-pressed and copied back as an inbound route; the leading slash was restored at the user's request. A same-chat `/<chat_id> ` prefix stays unchanged and a same-chat `chat:<chat_id> ` prefix is normalized to `/<chat_id> `; copying the outbound prefix back as inbound input routes to the same chat. The inbound `/<chat_id>`, `/<todo_id>`, `/<tag>` syntax and the typed `chat:<chat_id> `, `todo:<todo_id> `, `tag:<tag> ` aliases both route, and the real command `/<command>` parsing is unchanged.
- The tag token is normalized like other tag input (trim, lowercase, `_` to `-`) and looked up exactly in the owner's tag vocabulary, with no fuzzy match, no parent-tag fallback, and no auto-creation. `general` is reserved and rejected; use no prefix for the general Manager.
- A registered tag with an empty message replies with a localized usage notice (`/<tag> <message>`). An unknown word or unregistered tag replies with a localized unknown-tag notice naming the word and its registration path, creates no vocabulary entry or Manager session, and routes nothing; it does not fall through to the default general Manager. The inbound message itself is still recorded in the entry chat as a gateway inbound message.
- A valid tag resolves to that tag's active root Manager session (`role=manager`, manager identity equal to the tag). If none is active, the tag Manager session is ensured empty and idle the same way as the Manager-ensure path, then the message is delivered to it. The routed target is recorded as the reply route.
- Other session views stay unchanged for now. If the entry center later covers all user needs, the web input boxes of other sessions can be removed because the entry center suffices. That removal is future work, not part of the current scope.

### Permission reduction

- User permission is required only for irreversible, external-facing, spending, production-data, credential, or destructive actions; everything else proceeds automatically under existing rules and standing authorizations. When permission is needed, it is requested with one gateway send so the request appears in the entry chat as an output.
- Permission requests, decision requests and result or fault notices sent explicitly through gateway send are the only system-originated outputs that should reach the entry chat; information the user does not need is not sent through the gateway.
- `y todo status <id> awaiting --note` is not an output path: the note is written only to the todo inbox/detail view and history and is never automatically sent, DM'd, or pushed on any status transition. This applies to every status write, including a session declaring blocked/done and the watchdog fault conversion to awaiting. Any user-visible notification, including permission or decision requests and system fault notices, must be sent explicitly by the session or system path through gateway send; the status write itself sends nothing. A system path such as the watchdog records state and history only, and if it needs the user to see a fault it makes an explicit gateway send, which then appears in the entry chat like any other output. See [todo-awaiting-inbox](todo-awaiting-inbox.md).

### Web entry surface

- The web entry center reuses the existing chat view and the right-sidebar Entry row above the Manager group; message presentation stays channel-neutral. Source, reply route and delivery metadata remain stored for diagnosis without channel-specific UI.
- The entry chat supports the same composer capabilities as the existing chat surface (text, files, images, voice) through the gateway. Web-origin input is recorded as an entry inbound message and forwarded to the routed target; the inbound record keeps its `received` delivery state and no channel echo is sent automatically (only an explicit gateway send produces an output).

## Out of Scope

- Removing the web input boxes of other sessions (future step after the entry center covers all needs).
- `@tag` mention routing and the web reply-selection UI (deferred this round).
- Agent-config wording itself: the explicit-reply contract is recorded here; the agent-config layer owns how it is stated.
- Merging internal session contexts into a single model conversation.
- Changing general Manager routing beyond the routing rules above; channel adapters' internal protocol details.
- Underlying chat storage/role/list mechanics and chat view rendering: owned by [chat-core](chat-core.md) and the chat module.
- Notification channel selection, delivery ledger and reply-routing mechanics: owned by [notify-gateway](notify-gateway.md); awaiting inbox semantics owned by [todo-awaiting-inbox](todo-awaiting-inbox.md).
- Redesigning the entry visual layout; todo 5193 already settled reusing the existing chat view.
