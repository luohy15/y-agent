from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from loguru import logger
from pydantic import BaseModel

from storage.entity.dto import Chat, Message
from storage.service import bot_config as bot_service
from storage.service import chat as chat_service
from storage.service import english_word as vocab_service
from storage.util import generate_message_id, get_unix_timestamp, get_utc_iso8601_timestamp

router = APIRouter(prefix="/inline")

# Inline rewrites use a dedicated bot config (by convention named "inline"),
# so the user can pin a fast model — typically Gemini Flash via OpenRouter —
# independent of whatever the main agent backend is set to. The endpoint
# speaks OpenAI's /chat/completions shape; pick a bot whose base_url is
# compatible (OpenRouter, OpenAI itself, Google's OpenAI-compat endpoint…).
INLINE_BOT_NAME = "inline"
INLINE_MAX_TOKENS = 2000
INLINE_TIMEOUT = 30.0

SYSTEM_PROMPT = (
    "You are an inline writing assistant. The user has selected a piece of text "
    "and given an instruction. Apply the instruction to the selection and return "
    "ONLY the transformed text — no explanations, no quotes, no prefatory remarks. "
    "If the selection is empty, treat the instruction as a standalone request and "
    "answer concisely."
)


class InlineRequest(BaseModel):
    selection: str = ""
    instruction: str
    action: Optional[str] = None


class InlineResponse(BaseModel):
    result: str


def _message(role: str, content: str, *, provider: str = None, model: str = None) -> Message:
    return Message(
        role=role,
        content=content,
        timestamp=get_utc_iso8601_timestamp(),
        unix_timestamp=get_unix_timestamp(),
        id=generate_message_id(),
        provider=provider,
        model=model,
    )


async def _persist_inline_chat(
    user_id: int, bot_config, user_content: str, result: str, action: Optional[str] = None,
) -> Chat:
    timestamp = get_utc_iso8601_timestamp()

    def build(chat_id: str) -> Chat:
        return Chat(
            id=chat_id,
            create_time=timestamp,
            update_time=timestamp,
            messages=[
                _message("user", user_content),
                _message("assistant", result, provider="openai", model=bot_config.model),
            ],
            backend="openai",
            bot_name=bot_config.name,
            skill="inline",
            inline_action=action,
        )

    return await chat_service.insert_generated_chat(user_id, build)


def _capture_inline_vocab(
    user_id: int,
    chat: Chat,
    selection: str,
    instruction: str,
    result: str,
) -> None:
    """Best-effort vocabulary capture for yovy translate/lookup inline replies."""
    source = vocab_service.classify_inline_action(chat.inline_action, instruction)
    if source is None:
        return
    created_at = None
    if chat.messages and isinstance(chat.messages[0].unix_timestamp, int):
        created_at = chat.messages[0].unix_timestamp
    try:
        vocab_service.capture_word(
            user_id,
            source=source,
            source_ref=f"chat:{chat.id}",
            source_text=selection,
            result_text=result,
            source_created_at_unix=created_at,
        )
    except Exception as exc:  # noqa: BLE001 - capture must never break inline replies
        logger.warning("inline vocab capture failed chat_id={}: {}", chat.id, exc)


@router.post("", response_model=InlineResponse)
async def inline(req: InlineRequest, request: Request) -> InlineResponse:
    user_id = request.state.user_id
    bot_config = bot_service.get_config(user_id, INLINE_BOT_NAME)
    if not bot_config or not bot_config.api_key or not bot_config.model:
        raise HTTPException(
            status_code=502,
            detail=f"Bot {INLINE_BOT_NAME!r} is not configured for this user (api_key and model required)",
        )

    user_content = (
        f"<selection>\n{req.selection}\n</selection>\n\n"
        f"<instruction>\n{req.instruction}\n</instruction>"
    )

    from agent.openai_chat import openai_chat_completion
    try:
        result, _ = await openai_chat_completion(
            [{"role": "user", "content": user_content}],
            bot_config,
            max_tokens=INLINE_MAX_TOKENS,
            system_prompt=SYSTEM_PROMPT,
            timeout=INLINE_TIMEOUT,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"LLM request failed: {e}") from e

    result = (result or "").strip()
    action = (req.action or "").strip() or None
    chat = await _persist_inline_chat(user_id, bot_config, user_content, result, action=action)
    _capture_inline_vocab(user_id, chat, req.selection, req.instruction, result)
    return InlineResponse(result=result)
