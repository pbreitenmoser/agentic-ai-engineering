"""Wikipedia access via the public MediaWiki APIs (no API key needed).

* Search:  https://www.mediawiki.org/wiki/API:REST_API/Reference#Search_pages
* Extract: https://www.mediawiki.org/wiki/Extension:TextExtracts#API
"""

import re

import httpx

# Wikimedia asks API clients to send a descriptive User-Agent.
_HEADERS = {"User-Agent": "agentic-ai-engine-wiki-report/0.1 (educational project)"}
_TIMEOUT_S = 20.0
_SUPPORTED_LANGUAGES = {"en", "de", "fr", "it", "es", "rm"}
MAX_ARTICLE_CHARS = 40_000  # keeps the summarizer prompt reasonably small


def _lang(language: str) -> str:
    language = (language or "en").strip().lower()[:2]
    return language if language in _SUPPORTED_LANGUAGES else "en"


def _page_url(language: str, title: str) -> str:
    return f"https://{language}.wikipedia.org/wiki/{title.replace(' ', '_')}"


async def search_wikipedia(query: str, language: str = "en") -> dict:
    """Search Wikipedia and return the best matching article candidates.

    Use short keyword queries (e.g. "Rayleigh scattering", "Matterhorn"), not full
    questions. Call it again with a different query if the results do not fit.

    Args:
        query: Search keywords describing the topic.
        language: Wikipedia language edition, e.g. "en", "de", "fr", "it".

    Returns:
        A dict with "results": a list of {title, description, excerpt, url}.
    """
    lang = _lang(language)
    async with httpx.AsyncClient(headers=_HEADERS, timeout=_TIMEOUT_S) as client:
        resp = await client.get(
            f"https://{lang}.wikipedia.org/w/rest.php/v1/search/page",
            params={"q": query, "limit": 6},
        )
        resp.raise_for_status()
        pages = resp.json().get("pages") or []
    return {
        "language": lang,
        "results": [
            {
                "title": p.get("title"),
                "description": p.get("description") or "",
                "excerpt": re.sub(r"<[^>]+>", "", p.get("excerpt") or ""),
                "url": _page_url(lang, p.get("key") or p.get("title", "")),
            }
            for p in pages
        ],
    }


async def fetch_wikipedia_article(title: str, language: str = "en") -> dict:
    """Fetch the plain-text content of a Wikipedia article (follows redirects).

    Returns:
        {"title", "url", "language", "text", "truncated"}; "text" is empty if the
        page does not exist.
    """
    lang = _lang(language)
    async with httpx.AsyncClient(headers=_HEADERS, timeout=_TIMEOUT_S) as client:
        resp = await client.get(
            f"https://{lang}.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "prop": "extracts|info",
                "inprop": "url",
                "explaintext": 1,
                "redirects": 1,
                "format": "json",
                "formatversion": 2,
                "titles": title,
            },
        )
        resp.raise_for_status()
        pages = resp.json().get("query", {}).get("pages") or [{}]
    page = pages[0]
    text = (page.get("extract") or "").strip()
    return {
        "title": page.get("title", title),
        "url": page.get("fullurl") or _page_url(lang, title),
        "language": lang,
        "text": text[:MAX_ARTICLE_CHARS],
        "truncated": len(text) > MAX_ARTICLE_CHARS,
    }
