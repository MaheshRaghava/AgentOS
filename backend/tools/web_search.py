"""
web_search.py: Tavily API wrapper.

The Tavily client is a normal (blocking) client, so it runs in a thread.
This keeps the server free to answer Redis, WebSocket and other requests.
"""
import asyncio
from typing import Any

from config import settings


async def web_search(query: str, max_results: int = 5) -> list[dict[str, Any]]:
    """
    Search the web with Tavily.
    Returns a list of {title, url, content, score}.
    Returns a mock result if no API key is set.
    """
    if not settings.tavily_api_key:
        print("[WebSearch] No Tavily key — returning mock results")
        return [
            {
                "title":   f"Mock result for: {query}",
                "url":     "https://example.com",
                "content": f"Mock result because TAVILY_API_KEY is not set. Query: {query}",
                "score":   0.0,
            }
        ]

    try:
        from tavily import TavilyClient

        def _search():
            client = TavilyClient(api_key=settings.tavily_api_key)
            return client.search(
                query=query,
                max_results=max_results,
                search_depth="basic",
                include_answer=False,
                include_raw_content=False,
            )

        response = await asyncio.to_thread(_search)

        results = [
            {
                "title":   r.get("title", ""),
                "url":     r.get("url", ""),
                "content": r.get("content", ""),
                "score":   r.get("score", 0.0),
            }
            for r in response.get("results", [])
        ]
        results.sort(key=lambda x: x.get("score", 0), reverse=True)

        print(f"[WebSearch] '{query[:50]}' → {len(results)} results")
        return results

    except Exception as e:
        print(f"[WebSearch] Error: {e}")
        return [{"title": "Search failed", "url": "", "content": str(e), "score": 0}]


def format_results_for_llm(results: list[dict]) -> str:
    """Basic formatter for search results."""
    if not results:
        return "No search results found."

    lines = []
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r['title']}")
        lines.append(f"   URL: {r['url']}")
        lines.append(f"   {r.get('content', '')[:300]}")
        lines.append("")
    return "\n".join(lines)