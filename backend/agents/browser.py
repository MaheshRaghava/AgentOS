"""
Browser agent — reads one specific web page and extracts what the task needs.
Called by dispatcher when task.worker == WorkerType.BROWSER

If the task has no URL, or the page cannot be read (blocked, timeout),
the task is passed to the researcher agent instead of returning nothing.
"""
import asyncio
import re

from graph.models import Task
from tools.http_fetch import http_fetch
from agents.base import BaseAgent
from agents.researcher import researcher_agent

BROWSER_PROMPT = """You are a web content analyst. Extract the most relevant information from the page content below.

TASK: {description}
PAGE URL: {url}

PAGE CONTENT:
{content}

Extract and summarize:
- The main topic or purpose of the page
- Key facts, data, or information relevant to the task
- Any important links or references mentioned

Use only the page content above. Do not add facts from your own memory.
If the page does not answer the task, say so clearly.
Do NOT add a Sources section — it is added automatically.
Be concise and factual.
"""


class BrowserAgent(BaseAgent):

    def __init__(self):
        super().__init__()  # BaseAgent handles model chain
        self._playwright_available = False
        self._check_playwright()

    def _check_playwright(self):
        try:
            import playwright  # noqa: F401
            self._playwright_available = True
            print("[Browser] Playwright available ✓")
        except ImportError:
            print("[Browser] Playwright not installed — using http_fetch fallback")

    async def run(self, task: Task) -> str:
        print(f"[Browser] Starting: {task.name}")

        # No URL: the browser cannot work, so do a normal web search instead
        url = self._extract_url(task.description)
        if not url:
            print("[Browser] No URL in the task → using the researcher instead")
            return await researcher_agent.run(task)

        # Fetch the page
        if self._playwright_available:
            content = await self._fetch_with_playwright(url)
        else:
            content = await http_fetch(url)

        # Remove menus and ads if we received raw HTML
        content = await self._clean_if_html(content, url)

        # Page could not be read: use the researcher instead
        if not content or len(content.strip()) < 200:
            print(f"[Browser] Could not read {url[:60]} → using the researcher instead")
            return await researcher_agent.run(task)

        prompt = BROWSER_PROMPT\
            .replace("{description}", task.description)\
            .replace("{url}", url)\
            .replace("{content}", content[:8000])

        output = await self.generate_with_fallback(prompt)

        print(f"[Browser] Done: {task.name}")
        return output + f"\n\n**Sources:**\n- {url}"

    def _extract_url(self, text: str) -> str:
        """Pull the first URL out of the task description."""
        match = re.search(r'https?://[^\s"\'<>]+', text)
        return match.group(0).rstrip(".,;:)") if match else ""

    async def _clean_if_html(self, content: str, url: str) -> str:
        """If the content looks like raw HTML, extract the article text."""
        if not content:
            return content
        head = content[:3000].lower()
        if "<html" in head or "<body" in head or "<div" in head:
            cleaned = await asyncio.to_thread(
                researcher_agent._extract_article_text, content, url
            )
            return cleaned or content
        return content

    async def _fetch_with_playwright(self, url: str) -> str:
        """Use Playwright for JS-rendered pages. Falls back to http_fetch on any error."""
        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.goto(url, timeout=15000)
                await page.wait_for_load_state("networkidle", timeout=10000)
                content = await page.inner_text("body")
                await browser.close()
                return content[:10000]
        except Exception as e:
            print(f"[Browser] Playwright error: {e} — falling back to http_fetch")
            return await http_fetch(url)


browser_agent = BrowserAgent()

async def run_browser(task: Task) -> str:
    return await browser_agent.run(task)