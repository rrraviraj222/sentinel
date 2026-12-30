"""Confluence wiki search tool."""

import requests
from requests.auth import HTTPBasicAuth
from bs4 import BeautifulSoup
from langchain_core.tools import tool
from src.core.config import CONFLUENCE_EMAIL, CONFLUENCE_TOKEN, CONFLUENCE_BASE_URL

STOP_WORDS = {"tell", "me", "about", "what", "is", "how", "does", "the", "a", "an",
              "do", "you", "know", "can", "explain", "describe", "show", "give",
              "i", "want", "to", "of", "in", "for", "and", "or", "my", "this", "that"}

MAX_CHARS_PER_PAGE = 15000


def _get_auth():
    return HTTPBasicAuth(CONFLUENCE_EMAIL, CONFLUENCE_TOKEN)


def _extract_keywords(query: str) -> str:
    words = [w for w in query.lower().split() if w not in STOP_WORDS and len(w) > 1]
    return " ".join(words) if words else query


def _search_confluence_api(query: str, max_results: int = 3) -> list:
    keywords = _extract_keywords(query)
    if not keywords:
        return []

    try:
        keyword_list = keywords.split()
        title_clauses = " OR ".join(f'title~"{w}"' for w in keyword_list)
        cql = f"type=page AND ({title_clauses})"

        resp = requests.get(
            f"{CONFLUENCE_BASE_URL}/rest/api/content/search",
            params={"cql": cql, "limit": max_results, "expand": "body.storage,space"},
            auth=_get_auth(),
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json().get("results", [])
    except Exception as e:
        return []


def fetch_confluence_pages(query: str) -> tuple:
    pages = _search_confluence_api(query)
    if not pages:
        return "", []

    contexts = []
    sources = []
    for page in pages:
        title = page.get("title", "Unknown")
        html_content = page.get("body", {}).get("storage", {}).get("value", "")
        space = page.get("space", {}).get("name", "")
        page_path = page.get("_links", {}).get("webui", "")
        page_url = f"{CONFLUENCE_BASE_URL}{page_path}" if page_path else ""

        soup = BeautifulSoup(html_content, "html.parser")
        clean_text = soup.get_text(separator=" ")

        if len(clean_text) > MAX_CHARS_PER_PAGE:
            clean_text = clean_text[:MAX_CHARS_PER_PAGE] + "\n... [truncated]"

        contexts.append(f"SOURCE: Confluence - {title} ({space})\nCONTENT: {clean_text}")
        sources.append({"title": title, "url": page_url, "space": space})

    return "\n\n".join(contexts), sources


@tool
def search_confluence(query: str) -> str:
    """Search Confluence wiki pages by topic.
    Use this for questions about team documentation, project pages,
    internal products or any internal wiki content."""
    from src.tools import _add_sources

    context, sources = fetch_confluence_pages(query)
    if not context:
        return "No relevant Confluence pages found."

    for s in sources:
        _add_sources({
            "title": s["title"],
            "url": s["url"],
            "score": "Live Fetch",
            "type": "Confluence",
        })

    if len(context) > 15000:
        context = context[:15000] + "\n... [truncated]"
    return context
