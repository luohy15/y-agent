---
title: xAI Inline Search Backends
type: prd
project: y-agent
feature: xai-inline-search
status: active
---

# xAI Inline Search Backends

## Motivation

y-agent needs grounded, current answers from two sources ordinary model knowledge cannot cover reliably: the public web and public posts on X. The existing Perplexity integration covers general web fact-checking but provides no explicit X search, and the existing agentic Grok bot is a coding-session backend rather than a one-shot search service. Treating them as interchangeable tier members would let routing pick a backend with no resumable session. Users and dispatching agents need two explicit source-specific search targets whose answers and citations flow through normal chat surfaces, use xAI's native search tools, stay independent of other repositories, and fail promptly and visibly instead of leaving a synchronous caller waiting on a chat with no assistant result.

## Decisions

- Provide two non-agentic inline backends over xAI's native Responses API: `xai_web` enables the server-side web search tool, `xai_x` enables the server-side X search tool. Conventional bot configurations are `grok-web` and `grok-x`. A caller selects the source explicitly by pinning the bot or backend; the system never infers search mode from query text. Both are model-type configurations reachable by explicit name/backend pin but excluded from automatic tier pools (routing owned by [bot-routing](bot-routing.md)); the existing agentic Grok bot is unrelated and unchanged.
- Native xAI Responses API only: the configured base URL's Responses endpoint with the conventional base URL `https://api.x.ai/v1` and model `grok-4-1-fast`. OpenRouter model aliases are not a substitute because they do not expose xAI's server-side web and X tools. An existing bot API key is required; base URL and model use conventional values when absent and may be overridden through existing bot fields. No new secret, capability, or backend-configuration column is introduced.
- One request uses one search tool, non-streaming, with the selected tool as its sole server-side tool; textual conversation roles are translated to typed text input. Optimized for one-shot queries; no xAI-side conversation is created or resumed. Output parsing is structural: scan every output item, accept message items, aggregate every text segment in response order, and ignore reasoning/tool-call items rather than assuming the first item is the answer.
- Every valid URL citation annotation on accepted text becomes an entry in the assistant message's links in response order with URL and available title, so existing CLI and web sources presentation works with no provider-specific UI.
- Empty assistant text has one bounded retry of the same request; if the retry is also empty, emit an empty assistant result. Empty text is not transport failure, and the backend neither invents fallback prose nor loops again. Request timeout is 180 seconds; authentication, HTTP, timeout, malformed-response, and other errors fail the run through the shared inline lifecycle, which clears running state, appends one visible assistant error, persists it, and re-raises for operational visibility.
- Inline lifecycle is shared across Perplexity, OpenAI, `xai_web`, and `xai_x`: one worker runner validates the history ends in a user message, runs the backend, always clears running state, and on success performs unread marking, notification delivery, and post-hooks once. Successful assistant messages record provider `xai`, resolved model, message identity/timestamps, content, and citation links under the normal message contract. The worker uses its existing async HTTP stack rather than adding an SDK, and has no dependency on or import from TradingAgents (which supplied only prior protocol evidence).
- Credentialed smoke verification per source is required before declaring either bot operational; offline parser/request/lifecycle tests are not proof the account has xAI search enabled. Credentials never appear in tests, docs, logs, commits, or callbacks.

## Out of Scope

- Bot candidate resolution, tier policy, route weights, and the general rule that model-type bots are pin-reachable but absent from tier candidacy (owned by [bot-routing](bot-routing.md)).
- Changes to the existing agentic Grok bot or resuming an agentic session through these inline backends.
- Automatic source selection, combined web-and-X search, query rewriting, or fallback between sources/providers.
- xAI-side multi-turn continuation through stored response ids or other remote conversation state.
- Usage or spend accounting for inline backends (inline usage payloads are discarded; Grok subscription credit data is not API-key spend accounting).
- Cancellation or live steer during an inline request; image input for inline search chats.
- Citation ranking, independent source verification, or provider-specific citation UI beyond existing message links.
- Account provisioning, API-key acquisition, xAI billing setup, or automated production bot creation without a valid credential.
- A new structured capability field or backend-specific JSON configuration on bot configs; any dependency on TradingAgents.
