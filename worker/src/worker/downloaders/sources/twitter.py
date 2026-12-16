"""X/Twitter download through the owner's `grok-x` (xai_x) bot."""

import re
from urllib.parse import urlparse

from agent.xai_search import resolve_base_url, resolve_model, search_xai


def extract_twitter_info(url: str) -> tuple[str, str]:
    match = re.search(r'/([^/]+)/status/(\d+)', urlparse(url).path)
    if not match:
        raise ValueError(f"Could not extract Twitter info from URL: {url}")
    return match.group(1), match.group(2)


def normalize_twitter_url(url: str) -> str:
    username, status_id = extract_twitter_info(url)
    return f"https://x.com/{username}/status/{status_id}"


def format_xai_markdown(url: str, answer: str, citations: list[dict]) -> str:
    username, _status_id = extract_twitter_info(url)
    normalized = normalize_twitter_url(url)
    lines = [
        f"# Tweet by @{username}",
        "",
        f"- **User**: @{username}",
        f"- **Link**: {normalized}",
        "",
        "---",
        "",
        answer.strip(),
    ]
    if citations:
        lines.extend(["", "## Citations", ""])
        for citation in citations:
            citation_url = citation.get("url")
            if not isinstance(citation_url, str) or not citation_url:
                continue
            title = citation.get("title") or citation_url
            lines.append(f"- [{title}]({citation_url})")
    return '\n'.join(lines)


async def fetch_twitter(url: str, bot_config) -> str:
    backend = (getattr(bot_config, "backend", None) or getattr(bot_config, "api_type", None) or "").strip()
    if backend != "xai_x":
        raise Exception("grok-x bot is not configured with xai_x backend")
    api_key = (getattr(bot_config, "api_key", None) or "").strip()
    if not api_key:
        raise Exception("grok-x bot requires api_key")
    normalized = normalize_twitter_url(url)
    model = resolve_model(getattr(bot_config, "model", None))
    base_url = resolve_base_url(getattr(bot_config, "base_url", None))
    prompt = (
        f"Find the X post or thread at {normalized} and summarize its content, "
        "author, and any quoted or linked context. Cite the source posts."
    )
    content, citations, _response_data = await search_xai(
        api_key=api_key,
        base_url=base_url,
        model=model,
        tool="x_search",
        messages=[{"role": "user", "content": prompt}],
        timeout=180.0,
    )
    if not content.strip():
        raise Exception("xAI search returned empty content for X post")
    return format_xai_markdown(url, content, citations)
