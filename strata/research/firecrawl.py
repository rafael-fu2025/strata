"""Clean web research powered by Firecrawl v2 (zero cookie-banner clicking) + direct fallback."""

from __future__ import annotations

import re
from html import unescape
from typing import Any

import httpx

from strata.config import StrataConfig
from strata.providers.keys import KeyPoolManager
from strata.models import ResearchDocument


def _html_to_clean_markdown(html: str) -> str:
    """Lightweight HTML-to-Markdown fallback when Firecrawl key is unset."""
    cleaned = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", "", html, flags=re.S | re.I)
    cleaned = re.sub(r"<h1[^>]*>(.*?)</h1>", r"\n# \1\n", cleaned, flags=re.S | re.I)
    cleaned = re.sub(r"<h2[^>]*>(.*?)</h2>", r"\n## \1\n", cleaned, flags=re.S | re.I)
    cleaned = re.sub(r"<h3[^>]*>(.*?)</h3>", r"\n### \1\n", cleaned, flags=re.S | re.I)
    cleaned = re.sub(r"<li[^>]*>(.*?)</li>", r"- \1\n", cleaned, flags=re.S | re.I)
    cleaned = re.sub(r"<p[^>]*>(.*?)</p>", r"\1\n\n", cleaned, flags=re.S | re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = unescape(cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


class ResearchClient:
    """Fetches clean Markdown research via Firecrawl v2 or direct HTTP fallback."""

    FIRECRAWL_SEARCH_URL = "https://api.firecrawl.dev/v2/search"
    FIRECRAWL_SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"

    def __init__(self, config: StrataConfig, key_pool: KeyPoolManager | None = None) -> None:
        self.config = config
        self.key_pool = key_pool or KeyPoolManager(config)

    async def search(self, query: str, limit: int = 3) -> list[ResearchDocument]:
        if self.config.research_provider == "firecrawl" and self.key_pool.has_any_key("firecrawl"):
            try:
                return await self.key_pool.execute_with_failover(
                    "firecrawl",
                    lambda key: self._firecrawl_search(key, query, limit),
                )
            except Exception:
                pass

        # Deterministic structured local research brief when offline / no Firecrawl key
        return [
            ResearchDocument(
                query=query,
                title=f"Research Brief: {query}",
                url="https://docs.firecrawl.dev/features/search",
                markdown=(
                    f"# {query}\n\n"
                    "Firecrawl API key is not configured yet, so Strata generated a local research stub.\n\n"
                    "## Next Steps\n"
                    "- Add `FIRECRAWL_API_KEY` in **Providers** (or `.env`) to pull live, cookie-banner-free Markdown directly into this tab.\n"
                    "- Or pass a direct `https://` URL to scrape and convert it to clean Markdown locally."
                ),
                source="local-fallback",
            )
        ]

    async def scrape_url(self, url: str) -> ResearchDocument:
        api_key = self.config.resolve_secret("firecrawl_api_key", "FIRECRAWL_API_KEY")
        if api_key and self.config.research_provider == "firecrawl":
            try:
                async with httpx.AsyncClient(timeout=20.0) as client:
                    resp = await client.post(
                        self.FIRECRAWL_SCRAPE_URL,
                        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                        json={"url": url, "formats": ["markdown"]},
                    )
                    resp.raise_for_status()
                    payload = resp.json().get("data", {})
                return ResearchDocument(
                    query=url,
                    title=payload.get("metadata", {}).get("title") or url,
                    url=url,
                    markdown=payload.get("markdown", "")[:16000],
                    source="firecrawl",
                )
            except Exception:
                pass

        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            resp = await client.get(
                url,
                headers={"User-Agent": "Strata-Research/0.1 (+https://github.com/rafael-fu2025/strata)"},
            )
            resp.raise_for_status()
            html = resp.text
        title_match = re.search(r"<title[^>]*>(.*?)</title>", html, flags=re.S | re.I)
        title = unescape(title_match.group(1)).strip() if title_match else url
        return ResearchDocument(
            query=url,
            title=title,
            url=url,
            markdown=_html_to_clean_markdown(html)[:16000],
            source="direct-http",
        )

    async def _firecrawl_search(self, api_key: str, query: str, limit: int) -> list[ResearchDocument]:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                self.FIRECRAWL_SEARCH_URL,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "query": query,
                    "limit": limit,
                    "scrapeOptions": {"formats": ["markdown"]},
                },
            )
            resp.raise_for_status()
            body: dict[str, Any] = resp.json()

        raw_items = body.get("data", [])
        if isinstance(raw_items, dict):
            raw_items = raw_items.get("web", [])

        docs: list[ResearchDocument] = []
        for item in raw_items[:limit]:
            docs.append(
                ResearchDocument(
                    query=query,
                    title=item.get("title") or item.get("url") or query,
                    url=item.get("url") or "",
                    markdown=(item.get("markdown") or item.get("description") or "")[:16000],
                    source="firecrawl",
                )
            )
        return docs
