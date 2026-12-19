"""Resolve canonical original WeChat article URLs from reposted pages.

Extraction prefers JSON-LD `citation`, then an `mp.weixin.qq.com` anchor that
follows the visible `本文来自微信公众号` label in the article body.
"""

import json
from typing import Iterable, Optional
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from storage.repository.link import strip_query

_VISIBLE_LABEL = "本文来自微信公众号"
_WEIXIN_HOST = "mp.weixin.qq.com"


def _canonical_wechat_url(url: Optional[str]) -> Optional[str]:
    if not isinstance(url, str):
        return None
    candidate = url.strip()
    if not candidate:
        return None
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    if (parsed.hostname or "").lower() != _WEIXIN_HOST:
        return None
    return strip_query(candidate)


def _citation_url(value) -> Optional[str]:
    if isinstance(value, dict):
        citation = value.get("citation")
        if isinstance(citation, str):
            url = _canonical_wechat_url(citation)
            if url:
                return url
        elif isinstance(citation, dict):
            for key in ("@id", "url"):
                url = _canonical_wechat_url(citation.get(key))
                if url:
                    return url
        elif isinstance(citation, list):
            for entry in citation:
                if isinstance(entry, str):
                    url = _canonical_wechat_url(entry)
                    if url:
                        return url
                elif isinstance(entry, dict):
                    for key in ("@id", "url"):
                        url = _canonical_wechat_url(entry.get(key))
                        if url:
                            return url
        for child in value.values():
            url = _citation_url(child)
            if url:
                return url
    elif isinstance(value, list):
        for child in value:
            url = _citation_url(child)
            if url:
                return url
    return None


def _extract_from_json_ld(soup) -> Optional[str]:
    for script in soup.find_all("script"):
        script_type = (script.get("type") or "").lower()
        if script_type != "application/ld+json":
            continue
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        url = _citation_url(data)
        if url:
            return url
    return None


def _extract_from_anchor(soup) -> Optional[str]:
    scope = soup.select_one("#article_content") or soup
    for node in scope.find_all(string=lambda text: text and _VISIBLE_LABEL in text):
        for anchor in node.find_all_next("a", href=True):
            if scope is not soup and not any(parent is scope for parent in anchor.parents):
                break
            url = _canonical_wechat_url(anchor.get("href"))
            if url:
                return url
    return None


def extract_wechat_original_url(html: Optional[str]) -> Optional[str]:
    """Return the canonical WeChat original URL in a reposted page, else None."""
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    return _extract_from_json_ld(soup) or _extract_from_anchor(soup)


def resolve_scrape_items(
    items: list[dict],
    previous_items: list[dict],
    existing_urls: Iterable[str],
    resolved_urls: dict[str, Optional[str]],
) -> list[dict]:
    """Apply cached/existing/resolved links while keeping `guid` = original URL.

    `previous_items` are the staged XML items whose `guid -> url` mapping is
    reused. `existing_urls` are original URLs already present in the link
    library (left unchanged). `resolved_urls` maps original URL to a canonical
    WeChat URL; missing or empty entries fall back to the original URL.
    """
    previous_links = {
        (item.get("guid") or item.get("url")): item.get("url")
        for item in (previous_items or [])
        if (item.get("guid") or item.get("url")) and item.get("url")
    }
    existing = set(existing_urls or ())
    resolved = resolved_urls or {}
    result = []
    for item in items or []:
        original = item.get("url")
        if not original:
            continue
        guid = item.get("guid") or original
        link = previous_links.get(guid)
        if not link:
            if original in existing:
                link = original
            else:
                link = resolved.get(original) or original
        resolved_item = dict(item)
        resolved_item["guid"] = guid
        resolved_item["url"] = link
        result.append(resolved_item)
    return result
