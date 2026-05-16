#!/usr/bin/env python3
"""
General-purpose LLM-powered web scraper using Gemini 2.5 Flash.

Four-phase approach:
  Phase 1 — Explore   : Visit all discoverable pages concurrently and summarise them.
  Phase 2 — Plan      : LLM decides which pages have which fields and whether login is needed.
  Phase 2.5 — Auth    : Sample detail pages to confirm data is accessible; login if needed.
  Phase 3 — Execute   : For each section, run navigation loop to reach the actual data page,
                        then scrape. All sections run concurrently.

Azure-ready: credentials via env vars (SCRAPER_USERNAME / SCRAPER_PASSWORD) or constructor.
             No stdin interaction required.

Usage:
    python general_scraper.py --url https://conf.example.com --fields "name,title,company,bio,linkedin"
    python general_scraper.py --url URL --fields "..." --sections "speakers,exhibitors" --demo
"""

import asyncio
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd
from google import genai
from google.genai import types
from playwright.async_api import async_playwright, BrowserContext, Page, TimeoutError as PWTimeout
from key_manager import get_api_key

# ── Constants ──────────────────────────────────────────────────────────────────

PAGE_TIMEOUT        = 30_000   # ms — normal navigation
EXPLORE_TIMEOUT     = 15_000   # ms — shorter during exploration
DEMO_LIMIT          = 5
MAX_RETRIES         = 3        # extraction plan refinement attempts per section
MAX_NAV_STEPS       = 12       # max actions in the navigation loop per section
HTML_TRUNCATE       = 80_000   # chars — Gemini 2.5 Flash has 1M token context
EXPLORE_CONCURRENCY = 5        # concurrent pages during Phase 1
SCRAPE_CONCURRENCY  = 3        # concurrent section scrapers during Phase 3
MAX_EXPLORE_PAGES   = 30       # cap on candidate pages visited during exploration
MIN_API_ARRAY_SIZE  = 3        # minimum records in a JSON response to treat it as a data API

MODEL = "gemini-2.5-flash"

# ── Known field semantics — used so LLM can match site labels to our field names ──
_FIELD_SEMANTICS: dict[str, str] = {
    "name":         "person's full name — may appear as 'Speaker', 'Presenter', 'Panelist', 'Author'",
    "title":        "job/professional title — may appear as 'Position', 'Role', 'Designation', 'Job Title'",
    "company":      "employer or organisation — may appear as 'Organisation', 'Employer', 'Affiliation', 'Institution'",
    "about":        "biography or description — may appear as 'Bio', 'Overview', 'Profile', 'Description', 'Summary', 'About Us'",
    "bio":          "biography or description — may appear as 'About', 'Overview', 'Profile', 'Description', 'Summary'",
    "linkedin":     "LinkedIn profile URL",
    "website":      "company or personal website URL — may appear as 'Web', 'Homepage', 'URL', 'Site'",
    "email":        "email address",
    "phone":        "phone or telephone number",
    "exhibitor":    "exhibiting company name — may appear as 'Company', 'Brand', 'Organisation', 'Vendor', 'Manufacturer'",
    "booth_number": "location at the show — may appear as 'Booth', 'Stand', 'Space', 'Hall', 'Pavilion', 'Bay', 'Exhibit Space'",
    "links":        "any relevant URLs — website, LinkedIn, social media, etc.",
    "address":      "physical address or location",
    "speaker":      "speaker's full name",
    "sponsor":      "sponsoring company name",
}

# ── URL filter — skip obvious non-data pages during exploration ────────────────
_SKIP_URL_RE = re.compile(
    r"(privacy|cookie|terms|faq|contact|hotel|venue|travel|directions|"
    r"login|logout|signin|signout|register|cart|checkout|payment|"
    r"sitemap|rss|feed|\.jpg|\.png|\.gif|\.pdf|#)",
    re.IGNORECASE,
)

# ── Pre-written JS constants (self-executing — do NOT wrap in IIFE) ────────────

# Cross-subdomain: matches directory.site.com, app.site.com, etc. not just exact hostname
_ALL_LINKS_JS = """
(function() {
    const base = location.hostname.split('.').slice(-2).join('.');
    const seen = new Map();
    for (const a of document.querySelectorAll('a[href]')) {
        try {
            const url  = new URL(a.href);
            if (!url.hostname.endsWith(base)) continue;
            const href = url.href;
            const text = a.textContent.replace(/\\s+/g, ' ').trim();
            if (text && !seen.has(href)) seen.set(href, text);
        } catch (_) {}
    }
    return Array.from(seen.entries()).map(([href, text]) => ({ href, text }));
})();
"""

_PEEK_JS = """
(function() {
    const q  = s => document.querySelector(s);
    const qa = s => Array.from(document.querySelectorAll(s));
    const title = document.title || '';
    const h1    = q('h1')?.textContent?.trim() || '';
    const h2s   = qa('h2').map(h => h.textContent.trim()).slice(0, 6);
    const meta  = q('meta[name="description"]')?.content || '';
    const hasLoginForm = !!q('input[type="password"]');
    const itemCount = Math.max(...[
        '[class*="card"]', '[class*="speaker"]', '[class*="exhibitor"]',
        '[class*="sponsor"]', '[class*="attendee"]', '[class*="member"]',
        '[class*="profile"]', '[class*="person"]', '[class*="company"]',
        'article', 'li[class]',
    ].map(sel => qa(sel).length), 0);
    const bodyText = (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 2000);
    return { title, h1, h2s, meta, hasLoginForm, itemCount, bodyText };
})();
"""

# Collect all interactive elements for the navigation loop
_INTERACTIVE_JS = """
(function() {
    const items = [];
    const seen  = new Set();
    for (const el of document.querySelectorAll('a[href], button, [role="button"], input[type="submit"], input[type="search"], input[type="text"]')) {
        const text   = el.textContent.replace(/\\s+/g,' ').trim().slice(0, 100);
        const href   = el.href   || '';
        const tag    = el.tagName.toLowerCase();
        const type   = el.type   || '';
        const key    = text + href;
        if (!seen.has(key) && (text || href)) {
            seen.add(key);
            items.push({ tag, type, text, href });
        }
    }
    return items.slice(0, 60);
})();
"""


# ── Utilities ──────────────────────────────────────────────────────────────────

def truncate_html(html: str, limit: int = HTML_TRUNCATE) -> str:
    if len(html) <= limit:
        return html
    head_end = html.find("</head>")
    if 0 < head_end < limit // 3:
        body_budget = limit - head_end - 7
        return (
            html[: head_end + 7]
            + html[head_end + 7 : head_end + 7 + body_budget]
            + "\n<!-- HTML truncated -->"
        )
    return html[:limit] + "\n<!-- HTML truncated -->"


def parse_json_block(text: str) -> dict:
    m = re.search(r"```json\s*(.*?)\s*```", text, re.DOTALL)
    if m:
        return json.loads(m.group(1))
    depth = start = -1
    for i, ch in enumerate(text):
        if ch == "{":
            if depth < 0:
                start = i
            depth = (depth if depth >= 0 else 0) + 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise ValueError(f"No JSON found in LLM response:\n{text[:400]}")


def build_field_semantics(fields: list[str]) -> str:
    """Return a multi-line description of each field for the LLM."""
    lines = []
    for f in fields:
        desc = _FIELD_SEMANTICS.get(f.lower(), f'any field semantically matching "{f}"')
        lines.append(f'  "{f}": {desc}')
    return "\n".join(lines)


def _content_hash(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def _looks_like_data(obj) -> bool:
    """True if obj looks like a list of records or a dict containing one."""
    if isinstance(obj, list) and len(obj) >= MIN_API_ARRAY_SIZE and isinstance((obj or [{}])[0], dict):
        return True
    if isinstance(obj, dict):
        for v in obj.values():
            if isinstance(v, list) and len(v) >= MIN_API_ARRAY_SIZE and isinstance((v or [{}])[0], dict):
                return True
    return False


# ── Scraper ────────────────────────────────────────────────────────────────────

class LLMScraper:

    def __init__(
        self,
        url: str,
        fields: list[str],
        output: str,
        demo: bool,
        target_sections: list[str] | None = None,
        credentials: dict | None = None,
        debug: bool = False,
        api_key: str = None,
    ):
        self.base_url        = url
        self.fields          = fields
        self.output          = output
        self.demo            = demo
        self.debug           = debug
        self._credentials    = credentials or {}
        self._field_sem      = build_field_semantics(fields)

        # Parse --sections: supports "name" or "name:https://..." (direct URL)
        self.target_sections: list[str]       = []
        self.direct_sections: list[dict]      = []   # sections with explicit URLs
        for raw in (target_sections or []):
            raw = raw.strip()
            if ":" in raw and raw.index(":") < len(raw) - 1:
                # Could be "name:url" — check if the part after ':' looks like a URL
                idx  = raw.index(":")
                name = raw[:idx].strip().lower()
                rest = raw[idx + 1:].strip()
                if rest.startswith("http"):
                    self.direct_sections.append({
                        "name":            name,
                        "url":             rest,
                        "description":     f"Direct URL provided by user for {name}.",
                        "fields_expected": fields,
                        "check_auth":      False,
                        "direct":          True,   # skip nav loop
                    })
                    continue
            self.target_sections.append(raw.lower())

        # Vertex AI (commented out — using Gemini API instead)
        # self._client = genai.Client(
        #     vertexai=True,
        #     project="ascendo-gtm",
        #     location="us-central1",
        # )
        self._client = genai.Client(api_key=api_key or get_api_key())
        self._system = (
            "You are an expert web scraping engineer. "
            "Analyse page summaries and HTML to produce precise extraction plans. "
            "Always respond with valid JSON inside a ```json code block. "
            "JavaScript you write must run synchronously in browser context — "
            "document/window are available; no imports, no async/await, no fetch. "
            "Keep JS concise — use short variable names and avoid unnecessary whitespace. "
            "Field names requested by the user are standardised — the site may use "
            "different labels; match by meaning, not by exact text."
        )

    # ── LLM ───────────────────────────────────────────────────────────────────

    def _ask(self, prompt: str, screenshot: bytes | None = None) -> str:
        if screenshot:
            contents = types.Content(
                role="user",
                parts=[
                    types.Part.from_bytes(data=screenshot, mime_type="image/png"),
                    types.Part(text=prompt),
                ],
            )
        else:
            contents = prompt
        response = self._client.models.generate_content(
            model=MODEL,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=self._system,
                temperature=0.1,
                max_output_tokens=65536,
            ),
        )
        return response.text

    def _json(self, prompt: str, screenshot: bytes | None = None) -> dict:
        return parse_json_block(self._ask(prompt, screenshot))

    # ── Browser helpers ───────────────────────────────────────────────────────

    async def _goto(self, page: Page, url: str, timeout: int = PAGE_TIMEOUT):
        for strategy in ("networkidle", "load", "domcontentloaded"):
            try:
                await page.goto(url, wait_until=strategy, timeout=timeout)
                break
            except PWTimeout:
                if strategy == "domcontentloaded":
                    raise
        # Extra wait for hash-routed SPAs — give the JS framework time to render
        if "#" in page.url:
            try:
                await page.wait_for_function(
                    "() => (document.body?.innerText || '').trim().length > 300",
                    timeout=10_000,
                )
            except Exception:
                await asyncio.sleep(3)

    async def _eval(self, page: Page, js: str, label: str = ""):
        # Pre-written constants start with '(' — already self-executing, don't wrap.
        # LLM-generated snippets use top-level `return` — wrap in IIFE.
        wrapped = js if js.lstrip().startswith("(") else f"(() => {{ {js} }})()"
        try:
            return await page.evaluate(wrapped)
        except Exception as exc:
            if label:
                print(f"  [warn] [{label}] JS: {exc}")
            return None

    async def _page_hash(self, page: Page) -> str:
        """MD5 of visible body text — detects SPA re-renders even when URL is unchanged."""
        text = await self._eval(page, "(document.body?.innerText||'').replace(/\\s+/g,' ').trim().slice(0,5000)") or ""
        return _content_hash(text)

    async def _run_js(self, page: Page, js: str, label: str) -> tuple:
        """
        Run extraction JS and return (result, error_hint).
        error_hint is None on success; a descriptive string on failure.
        Used in the retry loop so the LLM can see exactly what went wrong.
        """
        if not js:
            return None, "no JS provided"
        try:
            r = await self._eval(page, js, label)
            if r is None:
                return None, "returned null/undefined"
            if isinstance(r, list) and not r:
                return [], "returned empty array — selectors likely wrong"
            if isinstance(r, dict) and all(v == "" for v in r.values()):
                return r, "all fields empty — selectors likely wrong"
            return r, None
        except Exception as exc:
            return None, str(exc)

    # ── Credentials (Azure-safe — no stdin) ───────────────────────────────────

    def _get_credentials(self) -> tuple[str, str] | None:
        username = self._credentials.get("username") or os.environ.get("SCRAPER_USERNAME")
        password = self._credentials.get("password") or os.environ.get("SCRAPER_PASSWORD")
        if username and password:
            return username, password
        return None

    # ── PHASE 1 — EXPLORE ─────────────────────────────────────────────────────

    async def _collect_candidate_links(self, page: Page) -> list[dict]:
        links = await self._eval(page, _ALL_LINKS_JS, "collect_links") or []
        seen:   set[str]   = set()
        unique: list[dict] = []
        for lnk in links:
            if not isinstance(lnk, dict):
                continue
            href = lnk.get("href", "")
            text = lnk.get("text", "")
            if (
                href.startswith("http")
                and href != self.base_url
                and not _SKIP_URL_RE.search(href)
                and not _SKIP_URL_RE.search(text)
                and href not in seen
            ):
                seen.add(href)
                unique.append(lnk)
        return unique[:MAX_EXPLORE_PAGES]

    async def _peek_page(self, ctx: BrowserContext, href: str, link_text: str) -> dict:
        page = await ctx.new_page()
        try:
            await self._goto(page, href, timeout=EXPLORE_TIMEOUT)
            info = await self._eval(page, _PEEK_JS, "peek") or {}
            return {"url": href, "link_text": link_text, **info}
        except Exception as exc:
            return {"url": href, "link_text": link_text, "error": str(exc)}
        finally:
            await page.close()

    async def _explore(self, ctx: BrowserContext, main_page: Page) -> list[dict]:
        print("\n── Phase 1: Exploring site ──────────────────────────────────")
        candidates = await self._collect_candidate_links(main_page)
        print(f"  {len(candidates)} candidate page(s) to explore.")

        sem = asyncio.Semaphore(EXPLORE_CONCURRENCY)

        async def bounded(lnk: dict) -> dict:
            async with sem:
                print(f"  → {lnk['text'][:50]:50s}  {lnk['href'][:70]}")
                return await self._peek_page(ctx, lnk["href"], lnk["text"])

        summaries = await asyncio.gather(*[bounded(lnk) for lnk in candidates])
        print(f"  Exploration complete — {len(summaries)} page(s) summarised.")
        return list(summaries)

    # ── PHASE 2 — PLAN ────────────────────────────────────────────────────────

    def _build_plan(self, summaries: list[dict]) -> list[dict]:
        print("\n── Phase 2: Planning extraction ─────────────────────────────")

        compact = [
            {
                "url":            s.get("url"),
                "link_text":      s.get("link_text"),
                "title":          s.get("title"),
                "h1":             s.get("h1"),
                "h2s":            s.get("h2s", []),
                "meta":           s.get("meta"),
                "item_count":     s.get("itemCount", 0),
                "has_login_form": s.get("hasLoginForm", False),
                "body_preview":   (s.get("bodyText") or "")[:500],
            }
            for s in summaries
        ]

        target_hint = (
            f"\nUser only wants sections matching: {self.target_sections}"
            if self.target_sections else ""
        )

        prompt = f"""You are planning a web scrape for a conference/event/trade-show site.

Base URL : {self.base_url}
Fields to extract (standardised names — site may use different labels):
{self._field_sem}
{target_hint}

IMPORTANT: Section names on the site may differ from standard names.
  "Faculty" / "Presenters" / "Keynotes" → speakers
  "Partners" / "Vendors" / "Companies" / "Exhibiting Companies" → exhibitors
  "Funders" / "Patrons" → sponsors
  A page labelled "Directory" or "Listing" may be the data page even without the exact keyword.

All discovered internal pages and their summaries:
{json.dumps(compact, indent=2)}

Tasks:
1. Identify every section page that likely leads to the requested data.
   Include pages that are ENTRY POINTS to the data even if the data is not directly visible
   (e.g. a directory landing page with a "See All" button is still the right starting URL).
2. For each section, list which fields it probably has.
3. Flag sections where login may be needed for actual data.
4. Exclude non-data pages (venue, FAQ, schedule overview, press, hotel, etc.).

Return ONLY this JSON:

```json
{{
  "sections": [
    {{
      "name": "exhibitors",
      "url": "https://...",
      "description": "One sentence about what this page shows.",
      "fields_expected": ["exhibitor", "about", "booth_number", "website"],
      "check_auth": false,
      "check_auth_reason": "Appears public."
    }}
  ],
  "site_auth_note": "Overall note about auth on this site, or empty string."
}}
```"""

        result   = self._json(prompt)
        sections = result.get("sections", [])

        if note := result.get("site_auth_note"):
            print(f"  Site auth note: {note}")

        if self.target_sections:
            sections = [
                s for s in sections
                if any(t in s["name"].lower() for t in self.target_sections)
                or any(s["name"].lower() in t for t in self.target_sections)
            ]

        for s in sections:
            tag = " [NEEDS AUTH CHECK]" if s.get("check_auth") else ""
            print(f"  ✓ [{s['name']}]{tag}")
            print(f"    {s['url']}")
            print(f"    Fields expected: {s.get('fields_expected', [])}")

        return sections

    # ── PHASE 2.5 — AUTH CHECKS ───────────────────────────────────────────────

    async def _first_detail_url(self, page: Page, listing_url: str) -> str | None:
        await self._goto(page, listing_url)
        domain = listing_url.split("/")[2]
        js = f"""
        (function() {{
            const domain  = '{domain}';
            const listing = '{listing_url}';
            for (const a of document.querySelectorAll('a[href]')) {{
                try {{
                    const u = new URL(a.href);
                    if (u.hostname === domain && u.href !== listing && u.pathname.length > 1)
                        return u.href;
                }} catch (_) {{}}
            }}
            return null;
        }})();
        """
        return await self._eval(page, js, "first_detail")

    async def _is_accessible(self, ctx: BrowserContext, section: dict) -> bool:
        page = await ctx.new_page()
        try:
            detail_url = await self._first_detail_url(page, section["url"])
            if not detail_url:
                return True

            await self._goto(page, detail_url)
            body     = await self._eval(page, "(document.body?.innerText||'').replace(/\\s+/g,' ').trim().slice(0,3000)") or ""
            html_hint = truncate_html(await page.content(), limit=5000)

            result = self._json(f"""Does this page show real content or a login/access wall?

URL      : {detail_url}
Body text: {body[:2000]}
HTML hint: {html_hint}

Return ONLY:
```json
{{"is_accessible": true, "reason": "brief reason"}}
```""")

            accessible = result.get("is_accessible", True)
            print(f"  Auth check [{section['name']}]: {'accessible' if accessible else 'GATED'} — {result.get('reason','')}")
            return accessible
        except Exception as exc:
            print(f"  Auth check [{section['name']}]: error ({exc}) — assuming accessible")
            return True
        finally:
            await page.close()

    async def _run_auth_checks(self, ctx: BrowserContext, sections: list[dict]) -> list[dict]:
        to_check = [s for s in sections if s.get("check_auth")]
        if not to_check:
            return []

        print("\n── Auth checks ──────────────────────────────────────────────")
        sem = asyncio.Semaphore(EXPLORE_CONCURRENCY)

        async def check(section: dict) -> tuple[dict, bool]:
            async with sem:
                return section, await self._is_accessible(ctx, section)

        results = await asyncio.gather(*[check(s) for s in to_check])
        return [s for s, ok in results if not ok]

    async def _login(self, ctx: BrowserContext, gated_section: dict):
        """
        Authenticate on the shared browser context.
        Reads credentials from env vars or constructor dict — no stdin.
        """
        creds = self._get_credentials()
        if not creds:
            raise RuntimeError(
                "Auth required but no credentials found. "
                "Set SCRAPER_USERNAME / SCRAPER_PASSWORD env vars, "
                "or pass credentials={'username':..., 'password':...} to LLMScraper."
            )
        username, password = creds

        page = await ctx.new_page()
        try:
            await self._goto(page, self.base_url)
            html = await page.content()

            form = self._json(f"""Find the login form for this site.

HTML:
{truncate_html(html, limit=15_000)}

Return ONLY:
```json
{{
  "login_url": "absolute URL or null if form is already on this page",
  "username_selector": "CSS selector",
  "password_selector": "CSS selector",
  "submit_selector"  : "CSS selector"
}}
```""")

            login_url = form.get("login_url") or self.base_url
            if login_url != page.url:
                await self._goto(page, login_url)

            if sel := form.get("username_selector"):
                await page.fill(sel, username)
            if sel := form.get("password_selector"):
                await page.fill(sel, password)
            if sel := form.get("submit_selector"):
                await page.click(sel)
                await page.wait_for_load_state("networkidle", timeout=PAGE_TIMEOUT)

            print("  Logged in — session shared across all scrapers via browser context.")
        finally:
            await page.close()

    # ── NAVIGATION LOOP ────────────────────────────────────────────────────────

    async def _navigate_to_data(self, page: Page, section_name: str) -> bool:
        """
        Agentic navigation loop: LLM observes the current page and decides
        the next action until it lands on a page that actually contains the
        target data list, or until MAX_NAV_STEPS is exhausted.

        Returns True if the LLM declares the current page has the data.
        """
        visited: set[str]    = {page.url}
        action_log: list[str] = []   # every step logged with outcome tag
        prev_hash = await self._page_hash(page)

        async def _try_click(locator, prev_url: str) -> bool:
            """
            Click locator robustly:
            1. If href + target="_blank" → navigate directly (skip new-tab).
            2. Try expect_popup (handles JS window.open).
            3. Normal click; if URL unchanged and href present → navigate directly.
            Returns True if the page URL changed.
            """
            try:
                if not await locator.is_visible(timeout=3_000):
                    return False
                href   = await locator.get_attribute("href") or ""
                target = await locator.get_attribute("target") or ""
                abs_href = (
                    href if href.startswith("http")
                    else urljoin(page.url, href) if href
                    else ""
                )

                # Case 1: explicit new-tab link → navigate directly
                if target == "_blank" and abs_href:
                    await self._goto(page, abs_href)
                    visited.add(page.url)
                    return page.url != prev_url

                # Case 2: JS popup (window.open)
                try:
                    async with page.expect_popup(timeout=2_000) as popup_info:
                        await locator.click()
                    popup     = await popup_info.value
                    popup_url = popup.url
                    await popup.close()
                    await self._goto(page, popup_url)
                    visited.add(page.url)
                    return page.url != prev_url
                except Exception:
                    pass

                # Case 3: normal click
                await locator.click()
                await page.wait_for_load_state("networkidle", timeout=PAGE_TIMEOUT)
                visited.add(page.url)

                # If URL didn't change but we have an href, navigate directly
                if page.url == prev_url and abs_href:
                    await self._goto(page, abs_href)
                    visited.add(page.url)

                return page.url != prev_url
            except Exception:
                return False

        for step in range(1, MAX_NAV_STEPS + 1):
            body_text    = await self._eval(page, "(document.body?.innerText||'').replace(/\\s+/g,' ').trim().slice(0,3000)") or ""
            elements     = await self._eval(page, _INTERACTIVE_JS, "nav_elements") or []
            html_snippet = truncate_html(await page.content(), limit=20_000)
            screenshot   = await page.screenshot(full_page=False)

            failed_ctx = (
                "\nFull action log (most recent 8):\n"
                + "\n".join(f"  - {n}" for n in action_log[-8:])
                if action_log else ""
            )

            action = self._json(f"""You are navigating a website to find the data listing page for: {section_name}
A screenshot of the current page is attached — use it alongside the HTML and element list to understand the visual layout.

Goal: reach the page that shows a LIST/TABLE/GRID of multiple {section_name} records.
      Do NOT stop on landing pages, teasers, or pages with only a few sample items.

Fields needed (standardised names — match by meaning on the site):
{self._field_sem}

Current URL    : {page.url}
Already visited: {sorted(visited)}
Step           : {step} / {MAX_NAV_STEPS}
{failed_ctx}

Page body text (first 2000 chars):
{body_text[:2000]}

All interactive elements on the page (tag, text, href):
{json.dumps(elements, indent=2)}

HTML snippet (first 20 000 chars):
{html_snippet}

Choose the SINGLE best next action:
- "found"           → This page already has the actual data list (multiple real records visible)
- "navigate"        → PREFERRED when an element has a visible href — go directly to that URL
- "click"           → Click an element that triggers JS (no direct href) to load or reveal data
- "scroll"          → Scroll down to reveal lazily-loaded content
- "type_and_search" → Fill a search/filter box and submit (use empty string to get all results)
- "give_up"         → Cannot find data despite multiple attempts

RULES:
- If an element you want to interact with has a non-empty "href" in the elements list, use
  "navigate" (not "click") and put the href as "url".
- Never repeat any action already in the full action log.
  Try a completely different approach instead.
- Do not give_up until you have explored all promising links and actions.

Return ONLY:
```json
{{
  "action": "navigate",
  "selector": "CSS selector to click (for click action only)",
  "link_text": "visible text of the link/button (for click fallback)",
  "url": "absolute URL (for navigate action)",
  "search_selector": "CSS selector of search input (for type_and_search)",
  "submit_selector": "CSS selector of submit/search button (for type_and_search)",
  "search_text": "text to type — use empty string to retrieve all results",
  "reason": "one sentence explaining why"
}}
```""", screenshot)

            act    = action.get("action", "give_up")
            reason = action.get("reason", "")
            print(f"  [{section_name.upper()}] Nav {step}/{MAX_NAV_STEPS}: {act} — {reason}")

            prev_url = page.url   # snapshot before any action this step

            if act == "found":
                return True

            if act == "give_up":
                return False

            if act == "click":
                sel      = action.get("selector", "")
                txt      = action.get("link_text", "")
                changed  = False

                if sel:
                    changed = await _try_click(page.locator(sel).first, prev_url)
                if not changed and txt:
                    changed = await _try_click(page.get_by_text(txt, exact=False).first, prev_url)

                new_hash = await self._page_hash(page)
                if page.url != prev_url:
                    outcome = f"[url_changed → {page.url[:60]}]"
                elif new_hash != prev_hash:
                    outcome = "[content_changed]"
                else:
                    outcome = "[no_change]"
                    print(f"  [{section_name.upper()}] Click had no effect")
                action_log.append(f"click '{sel or txt}' {outcome}")
                prev_hash = new_hash

            elif act == "navigate":
                url = action.get("url", "")
                if not url:
                    action_log.append("navigate — no URL provided [no_change]")
                elif url in visited:
                    action_log.append(f"navigate {url[:60]} [already_visited]")
                else:
                    await self._goto(page, url)
                    visited.add(page.url)
                    new_hash = await self._page_hash(page)
                    outcome  = f"[url_changed → {page.url[:60]}]" if page.url != prev_url else "[no_change]"
                    action_log.append(f"navigate → {page.url[:60]} {outcome}")
                    prev_hash = new_hash

            elif act == "scroll":
                prev = await page.evaluate("document.body.scrollHeight")
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                await asyncio.sleep(2)
                new = await page.evaluate("document.body.scrollHeight")
                if new == prev:
                    print(f"  [{section_name.upper()}] Scroll had no effect")
                    action_log.append("scroll [no_change — height unchanged]")
                else:
                    new_hash = await self._page_hash(page)
                    action_log.append("scroll [content_changed]" if new_hash != prev_hash else "scroll [height_grew]")
                    prev_hash = await self._page_hash(page)

            elif act == "type_and_search":
                search_sel = action.get("search_selector", "")
                submit_sel = action.get("submit_selector", "")
                text       = action.get("search_text", "")
                if search_sel:
                    try:
                        await page.fill(search_sel, text)
                        if submit_sel:
                            await page.click(submit_sel)
                        else:
                            await page.keyboard.press("Enter")
                        await page.wait_for_load_state("networkidle", timeout=PAGE_TIMEOUT)
                        visited.add(page.url)
                        new_hash = await self._page_hash(page)
                        outcome  = f"[url_changed → {page.url[:60]}]" if page.url != prev_url else (
                            "[content_changed]" if new_hash != prev_hash else "[no_change]"
                        )
                        action_log.append(f"type_and_search '{search_sel}' text='{text}' {outcome}")
                        prev_hash = new_hash
                    except Exception as exc:
                        print(f"  [{section_name.upper()}] Search failed: {exc}")
                        action_log.append(f"type_and_search '{search_sel}' [error: {exc}]")

        # Exhausted steps without finding data
        return False

    # ── PHASE 3 — EXTRACTION ──────────────────────────────────────────────────

    async def _next_page(self, page: Page, pag: dict) -> bool:
        ptype = pag.get("type", "none")
        if ptype == "button":
            sel = pag.get("next_selector")
            if sel:
                try:
                    btn = page.locator(sel).first
                    if await btn.is_visible(timeout=5_000) and await btn.is_enabled(timeout=5_000):
                        await btn.click()
                        await page.wait_for_load_state("networkidle", timeout=PAGE_TIMEOUT)
                        return True
                except Exception:
                    pass
        elif ptype == "url_increment":
            js = pag.get("next_url_js")
            if js:
                nxt = await self._eval(page, js, "next_url_js")
                if nxt and isinstance(nxt, str) and nxt.startswith("http"):
                    await self._goto(page, nxt)
                    return True
        elif ptype == "infinite_scroll":
            prev = await page.evaluate("document.body.scrollHeight")
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(2)
            return await page.evaluate("document.body.scrollHeight") > prev
        return False

    def _extraction_prompt(self, html: str, url: str, section_name: str, extra: str = "") -> str:
        return f"""Analyse this web page and produce a precise extraction plan.
A screenshot of the page is attached — use it to understand the visual layout and identify the correct elements.

Section : {section_name}
URL     : {url}
{extra}

Fields to extract — these are STANDARDISED names.
The site may use different labels; match by meaning, not exact text:
{self._field_sem}

HTML (may be truncated):
{truncate_html(html)}

Return ONLY this JSON:

```json
{{
  "page_description": "One sentence.",
  "extraction_type": "listing_with_details",
  "listing": {{
    "extract_js": "return Array.from(document.querySelectorAll('.card')).map(el => ({{exhibitor: el.querySelector('h3')?.textContent?.trim() || ''}}));",
    "detail_url_js": "return Array.from(document.querySelectorAll('.card a')).map(a => a.href).filter(h => h.startsWith('http'));"
  }},
  "detail": {{
    "extract_js": "const g = s => document.querySelector(s)?.textContent?.trim() || ''; return {{exhibitor: g('h1'), about: g('.description'), website: document.querySelector('a[href*=\\"http\\"]')?.href || ''}};"
  }},
  "pagination": {{
    "has_pagination": false,
    "type": "none",
    "next_selector": null,
    "next_url_js": null
  }}
}}
```

Rules:
- extraction_type: "listing_with_details" | "listing_only" | "single_page"
- All JS is synchronous browser-context JS (no async, no fetch, no imports)
- listing.extract_js    → returns Array of objects
- listing.detail_url_js → returns Array of absolute URL strings
- detail.extract_js    → returns a single Object
- Output object keys must EXACTLY match these field names: {self.fields}
  Even if the site uses a different label, map it to the correct standardised name.
- Use '' for missing values — never throw, never return null
- pagination.type: "none" | "button" | "url_increment" | "infinite_scroll"
- For "button": next_selector; for "url_increment": next_url_js"""

    async def _analyze(self, page: Page, section_name: str, extra: str = "") -> dict:
        html       = await page.content()
        screenshot = await page.screenshot(full_page=False)   # viewport screenshot
        return parse_json_block(
            self._ask(self._extraction_prompt(html, page.url, section_name, extra), screenshot)
        )

    async def _collect_detail_urls(self, page: Page, plan: dict) -> list[str]:
        seen: set[str]  = set()
        urls: list[str] = []
        p, max_p = 0, (2 if self.demo else 200)
        while p < max_p:
            js    = plan["listing"].get("detail_url_js", "")
            batch = (await self._eval(page, js, "detail_url_js") or []) if js else []
            fresh = [u for u in batch if isinstance(u, str) and u.startswith("http") and u not in seen]
            seen.update(fresh)
            urls.extend(fresh)
            if fresh:
                print(f"    Page {p+1}: +{len(fresh)} URLs (total {len(urls)})")
            if self.demo and len(urls) >= DEMO_LIMIT:
                break
            pag = plan.get("pagination", {})
            if not pag.get("has_pagination") or not await self._next_page(page, pag):
                break
            p += 1
        return urls[:DEMO_LIMIT] if self.demo else urls

    async def _collect_listing_items(self, page: Page, plan: dict) -> list[dict]:
        items: list[dict] = []
        p, max_p = 0, (2 if self.demo else 200)
        while p < max_p:
            js    = plan["listing"].get("extract_js", "")
            batch = (await self._eval(page, js, "listing extract_js") or []) if js else []
            if isinstance(batch, list):
                items.extend(batch)
                if batch:
                    print(f"    Page {p+1}: +{len(batch)} items (total {len(items)})")
            if self.demo and len(items) >= DEMO_LIMIT:
                break
            pag = plan.get("pagination", {})
            if not pag.get("has_pagination") or not await self._next_page(page, pag):
                break
            p += 1
        return items[:DEMO_LIMIT] if self.demo else items

    async def _scrape_detail(self, page: Page, url: str, detail_js: str) -> dict:
        await self._goto(page, url)
        result = await self._eval(page, detail_js, "detail extract_js")
        return result if isinstance(result, dict) else {}

    # ── PHASE 0 — API DISCOVERY ───────────────────────────────────────────────

    async def _api_fetch(self, page: Page, url: str):
        """Fetch url via Playwright's request context with XHR headers (inherits cookies)."""
        try:
            resp = await page.context.request.get(
                url,
                headers={
                    "Accept":           "application/json, text/plain, */*",
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer":          page.url,
                },
            )
            if resp.ok:
                return await resp.json()
            if self.debug:
                print(f"  [api_fetch] HTTP {resp.status}: {url[:80]}")
            return None
        except Exception as exc:
            if self.debug:
                print(f"  [api_fetch] {url[:80]}: {exc}")
            return None

    async def _field_fallback(self, page: Page, field: str) -> str:
        """
        Deterministic fallbacks for common fields when LLM-generated JS returns empty.
        These are robust heuristics that work across most sites.
        """
        js_map: dict[str, str] = {
            "website": (
                "(() => {"
                "  const root = location.hostname.split('.').slice(-2).join('.');"
                "  const a = Array.from(document.querySelectorAll('a[href]'))"
                "    .find(a => {"
                "      try {"
                "        const h = new URL(a.href).hostname;"
                "        return h && h !== location.hostname"
                "               && h !== root && !h.endsWith('.' + root)"
                "               && !/linkedin|twitter|facebook|instagram|youtube/i.test(a.href);"
                "      } catch(_) { return false; }"
                "    });"
                "  return a ? a.href : '';"
                "})()"
            ),
            "email": (
                "(() => {"
                "  const a = document.querySelector('a[href^=\"mailto:\"]');"
                "  return a ? a.href.replace('mailto:','') : '';"
                "})()"
            ),
            "linkedin": (
                "(() => {"
                "  const a = Array.from(document.querySelectorAll('a[href]'))"
                "    .find(a => a.href.includes('linkedin.com'));"
                "  return a ? a.href : '';"
                "})()"
            ),
            "phone": (
                "(() => {"
                "  const a = document.querySelector('a[href^=\"tel:\"]');"
                "  if (a) return a.href.replace('tel:','');"
                "  const m = document.body.innerText.match(/[\\+]?[0-9][\\s\\-\\.]?[(]?[0-9]{3}[)]?[\\s\\-\\.]?[0-9]{3}[\\s\\-\\.]?[0-9]{4}/);"
                "  return m ? m[0] : '';"
                "})()"
            ),
        }
        js = js_map.get(field.lower())
        if not js:
            return ""
        result = await self._eval(page, js, f"fallback_{field}")
        return str(result).strip() if result else ""

    async def _try_api_from_captured(
        self, page: Page, section_name: str, section_url: str, api_calls: list[dict]
    ) -> "list[dict] | None":
        """
        Given JSON API calls captured during the initial page load, ask the LLM to
        identify the data API, paginate it to collect all records, and optionally
        enrich records via detail pages for fields not present in the listing API.
        Returns records on success, None to fall back to DOM scraping.
        """
        if not api_calls:
            return None

        print(f"  [{section_name.upper()}] {len(api_calls)} JSON API call(s) captured — analysing …")
        for c in api_calls[:6]:
            print(f"    [{c['size']:>8}B]  {c['url']}")

        api_summary = [
            {"url": c["url"], "size": c["size"], "sample": c["sample"][:1500]}
            for c in api_calls[:8]
        ]

        plan = self._json(f"""You intercepted JSON API responses while loading the "{section_name}" section of a website.
Identify the best API to use to retrieve ALL {section_name} records and explain pagination.

Page URL    : {section_url}
Base origin : {section_url.split('/')[0]}//{section_url.split('/')[2]}

Fields needed (standardised names — match by semantic meaning):
{self._field_sem}

Intercepted JSON API calls (sorted by response size — largest first):
{json.dumps(api_summary, indent=2)}

RULES:
- Only include a field in "field_mapping" if the value at that path is a SCALAR (string, number)
  in the record object — NOT a dict or list. If a field is not directly in the listing API,
  leave it OUT of "field_mapping" so the scraper will fetch it from detail pages instead.
- If ANY requested fields are absent from the listing API, you MUST set "detail_url_field"
  to the record path that holds the exhibitor/item ID, and "detail_url_template" to the
  full absolute detail page URL pattern using {{id}} as the ID placeholder.
  EXAMPLE: if detail pages are at /8_0/exhibitor/exhibitor-details.cfm?exhid=12345 and
  the ID field is fields.exhid_l, set:
    "detail_url_field": "fields.exhid_l",
    "detail_url_template": "https://directory.conexpoconagg.com/8_0/exhibitor/exhibitor-details.cfm?exhid={{id}}"

Return ONLY:
```json
{{
  "has_data_api": true,
  "api_url": "exact URL of the API call to use, including all existing query params",
  "data_path": "dot-notation path to the records array, e.g. DATA.results.exhibitor.hit",
  "total_path": "dot-notation path to total record count, e.g. DATA.results.exhibitor.totalhits — or empty string",
  "field_mapping": {{
    "exhibitor": "fields.exhname_t",
    "about": "fields.exhdesc_t"
  }},
  "detail_url_field": "dot-path to the ID field per record, e.g. fields.exhid_l — or null if all fields are in the listing",
  "detail_url_template": "full absolute URL template using {{id}} placeholder — REQUIRED if detail_url_field is set",
  "pagination": {{
    "type": "none | offset_param | page_param",
    "param_name": "query param to increment (e.g. searchpage, start, page, offset) — empty string if none",
    "page_size": 50
  }},
  "reason": "one sentence"
}}
```""")

        if not plan.get("has_data_api"):
            print(f"  [{section_name.upper()}] No suitable data API identified — falling back to DOM.")
            return None

        api_url      = plan["api_url"]
        data_path    = plan.get("data_path") or ""
        total_path   = plan.get("total_path") or ""
        field_map    = plan.get("field_mapping") or {}
        detail_field = plan.get("detail_url_field") or ""
        detail_tmpl  = plan.get("detail_url_template") or ""
        pag          = plan.get("pagination") or {}
        pag_type     = pag.get("type", "none")
        page_size    = int(pag.get("page_size") or 50)
        param_name   = pag.get("param_name") or ""

        print(f"  [{section_name.upper()}] API: {api_url}")
        print(f"  [{section_name.upper()}] Path: {data_path}  Pagination: {pag_type}/{param_name or 'n/a'}")
        if self.debug:
            print(f"  [debug] field_mapping   : {field_map}")
            print(f"  [debug] detail_url_field: {detail_field}")
            print(f"  [debug] detail_url_tmpl : {detail_tmpl}")

        def deep_get(obj, dot_path: str):
            for key in (dot_path.split(".") if dot_path else []):
                if obj is None:
                    return None
                if isinstance(obj, dict):
                    obj = obj.get(key)
                elif isinstance(obj, list) and key.isdigit():
                    try:
                        obj = obj[int(key)]
                    except IndexError:
                        return None
                else:
                    return None
            return obj

        def map_record(raw: dict) -> dict:
            rec: dict = {}
            for field, raw_path in field_map.items():
                val = deep_get(raw, raw_path)
                # Reject dicts/lists — those are wrong mappings (field not in listing API)
                if val is None or val == "" or isinstance(val, (dict, list)):
                    rec[field] = ""
                else:
                    rec[field] = str(val).strip()
            if detail_field and detail_tmpl:
                id_val = deep_get(raw, detail_field)
                if id_val:
                    rec["__detail_url__"] = detail_tmpl.replace("{id}", str(id_val))
            return rec

        # ── Paginate through API ──────────────────────────────────────────────
        # For page 0, reuse the already-captured response body to avoid auth issues.
        page0_body = next((c["body"] for c in api_calls if c["url"] == api_url), None)

        records: list[dict] = []
        max_pages = 2 if self.demo else 300
        for page_num in range(max_pages):
            if page_num == 0 and page0_body is not None:
                # Use the response we already captured during page load
                data = page0_body
            else:
                if pag_type == "none" or not param_name:
                    break  # single page only, already processed above
                elif pag_type == "offset_param":
                    sep = "&" if "?" in api_url else "?"
                    fetch_url = f"{api_url}{sep}{param_name}={page_num * page_size}"
                else:  # page_param (1-indexed, page 2 onwards)
                    sep = "&" if "?" in api_url else "?"
                    fetch_url = f"{api_url}{sep}{param_name}={page_num + 1}"
                data = await self._api_fetch(page, fetch_url)

            if not data:
                print(f"  [{section_name.upper()}] API fetch returned nothing on page {page_num + 1}.")
                break

            hits = deep_get(data, data_path) if data_path else (data if isinstance(data, list) else None)
            if not isinstance(hits, list) or not hits:
                print(f"  [{section_name.upper()}] No records at '{data_path}' on page {page_num + 1}.")
                break

            batch = [map_record(h) for h in hits]
            records.extend(batch)
            print(f"  [{section_name.upper()}] API page {page_num + 1}: +{len(batch)} records (total {len(records)})")

            if self.demo and len(records) >= DEMO_LIMIT:
                records = records[:DEMO_LIMIT]
                break

            if total_path:
                try:
                    total = int(deep_get(data, total_path) or 0)
                    if total > 0 and len(records) >= total:
                        print(f"  [{section_name.upper()}] Reached total ({total}) — done.")
                        break
                except (ValueError, TypeError):
                    pass

            if pag_type == "none" or not param_name:
                break

        if not records:
            print(f"  [{section_name.upper()}] API returned no records — falling back to DOM.")
            return None

        # ── Enrich via detail pages for any fields not in the listing API ──────
        detail_urls_by_idx = {i: rec.pop("__detail_url__", "") for i, rec in enumerate(records)}
        missing = [f for f in self.fields if not any(r.get(f) for r in records[:5])]

        if missing and any(detail_urls_by_idx.values()):
            print(f"  [{section_name.upper()}] Fields {missing} empty — enriching via detail pages …")
            limit     = DEMO_LIMIT if self.demo else len(records)
            detail_js = ""
            for i, rec in enumerate(records[:limit]):
                du = detail_urls_by_idx.get(i, "")
                if not du:
                    continue
                try:
                    await self._goto(page, du)
                    if not detail_js:
                        html       = await page.content()
                        screenshot = await page.screenshot(full_page=False)
                        dplan = self._json(
                            f"A screenshot of this detail page is attached. Extract the following fields.\n"
                            f"Fields needed: {missing}\nField semantics:\n{self._field_sem}\n"
                            f"URL: {du}\n\n"
                            f"HINTS:\n"
                            f"- For 'website': find external company website links by excluding the current site's root domain. Use:\n"
                            f"  (() => {{ const root=location.hostname.split('.').slice(-2).join('.'); "
                            f"const a=Array.from(document.querySelectorAll('a[href]')).find(a=>{{try{{const h=new URL(a.href).hostname;"
                            f"return h&&h!==location.hostname&&h!==root&&!h.endsWith('.'+root)"
                            f"&&!/linkedin|twitter|facebook|instagram|youtube/i.test(a.href);}}catch(_){{return false;}}}}); return a?a.href:''; }})()\n"
                            f"- For all fields: use the screenshot to understand visual layout and find the right selectors.\n\n"
                            f"HTML:\n{truncate_html(html, 30_000)}\n\n"
                            f"Return ONLY:\n```json\n{{\"extract_js\": \""
                            f"synchronous browser JS returning an object with keys {missing}; "
                            f"use '' for missing values\"}}\n```",
                            screenshot,
                        )
                        detail_js = dplan.get("extract_js", "")
                        if self.debug:
                            print(f"  [debug] enrich detail_js: {detail_js[:300]}")
                        # Don't break if detail_js is empty — field fallbacks may still work
                    d = await self._eval(page, detail_js, "enrich") if detail_js else {}
                    if not isinstance(d, dict):
                        d = {}
                    # Field-specific fallbacks for fields the LLM got wrong
                    for f in missing:
                        if not d.get(f):
                            fb = await self._field_fallback(page, f)
                            if fb:
                                d[f] = fb
                    for f in missing:
                        if d.get(f) and not rec.get(f):
                            rec[f] = d[f]
                except Exception as exc:
                    print(f"  [{section_name.upper()}] Detail [{i}]: {exc}")

        print(f"  [{section_name.upper()}] API extraction complete — {len(records)} record(s).")
        return records

    async def _scrape_section(self, ctx: BrowserContext, section: dict) -> list[dict]:
        name = section["name"]
        url  = section["url"]
        page = await ctx.new_page()

        # ── Phase 0: intercept JSON API calls during the initial page load ─────
        captured_apis: list[dict] = []

        _ANALYTICS_HOSTS = (
            "google-analytics", "googletagmanager", "hotjar",
            "segment.com", "mixpanel", "heap.io", "doubleclick",
        )

        async def _on_api_response(resp):
            ct = resp.headers.get("content-type", "")
            if "json" not in ct or resp.status != 200:
                return
            rurl = resp.url
            if any(x in rurl for x in _ANALYTICS_HOSTS):
                return
            try:
                body = await resp.json()
                if not _looks_like_data(body):
                    return
                text = json.dumps(body)
                captured_apis.append(
                    {"url": rurl, "size": len(text), "body": body, "sample": text[:2000]}
                )
            except Exception:
                pass

        page.on("response", _on_api_response)

        try:
            print(f"\n  [{name.upper()}] Loading {url} …")
            await self._goto(page, url)
            await asyncio.sleep(2)   # let async XHR calls settle

            # Try API-based extraction first
            api_records = await self._try_api_from_captured(
                page, name, url, sorted(captured_apis, key=lambda x: -x["size"])
            )
            if api_records is not None:
                return api_records

            print(f"  [{name.upper()}] No API shortcut — using navigation + DOM extraction.")

            # ── Navigation loop: find the actual data page ─────────────────────
            if section.get("direct"):
                print(f"  [{name.upper()}] Direct URL — skipping navigation loop.")
            else:
                print(f"  [{name.upper()}] Running navigation loop …")
                found = await self._navigate_to_data(page, name)
                if not found:
                    print(f"  [{name.upper()}] Navigation loop exhausted — attempting extraction on current page anyway.")

            data_url = page.url
            print(f"  [{name.upper()}] Data page: {data_url}")

            # ── Re-check APIs captured during navigation (SPA: API fires on the real data page) ──
            if captured_apis:
                await asyncio.sleep(2)   # let Vue/React data XHR settle after networkidle
                api_records = await self._try_api_from_captured(
                    page, name, data_url, sorted(captured_apis, key=lambda x: -x["size"])
                )
                if api_records is not None:
                    return api_records
                print(f"  [{name.upper()}] No API match after navigation — falling back to DOM extraction.")

            # ── Extraction with retry loop ─────────────────────────────────────
            plan     = await self._analyze(page, name)
            ext_type = plan.get("extraction_type", "listing_with_details")
            print(f"  [{name.upper()}] {plan.get('page_description', '')}  (type: {ext_type})")
            if self.debug:
                listing = plan.get("listing", {})
                print(f"  [debug] listing.extract_js   : {str(listing.get('extract_js',''))[:300]}")
                print(f"  [debug] listing.detail_url_js: {str(listing.get('detail_url_js',''))[:300]}")
                print(f"  [debug] detail.extract_js    : {str(plan.get('detail',{}).get('extract_js',''))[:300]}")

            records: list[dict] = []
            last_js_feedback: str = ""   # shown to LLM on retry so it knows what went wrong

            for attempt in range(1, MAX_RETRIES + 1):
                await self._goto(page, data_url)

                if ext_type == "single_page":
                    js = plan["detail"].get("extract_js", "")
                    raw, err = await self._run_js(page, js, "single_page")
                    result = raw if isinstance(raw, dict) else {}
                    if result:
                        records = [result]
                        break
                    last_js_feedback = (
                        f"\nPrevious single_page JS returned: {json.dumps(raw)[:400]}"
                        f"\nError hint: {err}"
                    )

                elif ext_type == "listing_only":
                    items = await self._collect_listing_items(page, plan)
                    if items:
                        records = items
                        break
                    # Capture feedback from the listing JS for the retry prompt
                    listing_js = plan["listing"].get("extract_js", "")
                    raw, err = await self._run_js(page, listing_js, "listing_only_fb")
                    last_js_feedback = (
                        f"\nPrevious listing JS returned: {json.dumps(raw)[:400]}"
                        f"\nError hint: {err}"
                    )

                elif ext_type == "listing_with_details":
                    detail_urls = await self._collect_detail_urls(page, plan)

                    if not detail_urls:
                        await self._goto(page, data_url)
                        fallback_js = plan["listing"].get("extract_js", "")
                        fallback, err = await self._run_js(page, fallback_js, "fallback")
                        if fallback and isinstance(fallback, list):
                            print(f"  [{name.upper()}] No detail URLs — using listing data directly.")
                            records = fallback
                            break
                        last_js_feedback = (
                            f"\nNo detail URLs found and listing JS returned: {json.dumps(fallback)[:400]}"
                            f"\nError hint: {err}"
                        )

                    if detail_urls:
                        detail_js = plan["detail"].get("extract_js", "")
                        print(f"  [{name.upper()}] Visiting {len(detail_urls)} detail page(s) …")
                        for i, du in enumerate(detail_urls, 1):
                            print(f"    [{i}/{len(detail_urls)}] {du[:80]}")
                            rec = await self._scrape_detail(page, du, detail_js)
                            if rec:
                                records.append(rec)
                        if records:
                            break
                        # Sample what the detail JS actually returned on the last page
                        if detail_urls:
                            await self._goto(page, detail_urls[-1])
                            raw, err = await self._run_js(page, detail_js, "detail_fb")
                            last_js_feedback = (
                                f"\nDetail JS on {detail_urls[-1][:60]} returned: {json.dumps(raw)[:400]}"
                                f"\nError hint: {err}"
                            )

                if not records and attempt < MAX_RETRIES:
                    print(f"  [{name.upper()}] No data on attempt {attempt} — refining extraction plan …")
                    await self._goto(page, data_url)
                    plan = await self._analyze(
                        page, name,
                        extra=(
                            "\n[IMPORTANT] Previous extraction JS returned no results. "
                            "The selectors were wrong. Examine the HTML carefully and "
                            "use different, more robust selectors."
                            + last_js_feedback
                        ),
                    )
                    ext_type = plan.get("extraction_type", ext_type)
                    last_js_feedback = ""   # reset after passing to LLM
                    if self.debug:
                        listing = plan.get("listing", {})
                        print(f"  [debug] refined extract_js   : {str(listing.get('extract_js',''))[:300]}")
                        print(f"  [debug] refined detail_url_js: {str(listing.get('detail_url_js',''))[:300]}")

            print(f"  [{name.upper()}] Done — {len(records)} record(s).")
            return records

        except Exception as exc:
            print(f"  [{name.upper()}] ERROR: {exc}")
            return []
        finally:
            await page.close()

    async def _scrape_all(self, ctx: BrowserContext, sections: list[dict]) -> dict[str, list[dict]]:
        sem = asyncio.Semaphore(SCRAPE_CONCURRENCY)

        async def bounded(section: dict) -> tuple[str, list[dict]]:
            async with sem:
                return section["name"], await self._scrape_section(ctx, section)

        pairs = await asyncio.gather(*[bounded(s) for s in sections], return_exceptions=True)
        result: dict[str, list[dict]] = {}
        for item in pairs:
            if isinstance(item, BaseException):
                print(f"  [warn] Section raised: {item}")
                continue
            name, records = item  # type: ignore[misc]
            if records:
                result[name] = records
        return result

    # ── Save ──────────────────────────────────────────────────────────────────

    def _save(self, all_sections: dict[str, list[dict]]):
        out = Path(self.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        total = 0
        with pd.ExcelWriter(out, engine="openpyxl") as writer:
            for name, records in all_sections.items():
                if not records:
                    continue
                df = pd.DataFrame(records)
                for f in self.fields:
                    if f not in df.columns:
                        df[f] = ""
                ordered = self.fields + [c for c in df.columns if c not in self.fields]
                df = df[[c for c in ordered if c in df.columns]]
                df.to_excel(writer, sheet_name=name[:31], index=False)
                total += len(records)
                print(f"  Sheet '{name}': {len(records)} records  cols: {list(df.columns)}")
        print(f"\nSaved {total} total record(s) → {self.output}")

    # ── Main ──────────────────────────────────────────────────────────────────

    async def run(self) -> dict[str, list[dict]]:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",          # required in Docker / Azure containers
                    "--disable-gpu",
                    "--disable-blink-features=AutomationControlled",
                ],
            )
            ctx = await browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
                ),
                extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
                viewport={"width": 1280, "height": 900},
            )
            await ctx.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
            )

            # If all sections have direct URLs, skip Phase 1 & 2 entirely
            if self.direct_sections and not self.target_sections:
                print(f"\nDirect-URL mode — skipping exploration and planning.")
                sections = self.direct_sections
            else:
                # Phase 1: Explore
                main_page = await ctx.new_page()
                print(f"\nLoading {self.base_url} …")
                await self._goto(main_page, self.base_url)
                summaries = await self._explore(ctx, main_page)
                await main_page.close()

                # Phase 2: Plan
                sections = self._build_plan(summaries)
                if not sections:
                    print("\n[!] No relevant sections found — scraping the given URL directly.")
                    sections = [{"name": "data", "url": self.base_url, "description": "Target page", "check_auth": False}]

                # Merge any additional direct sections the user provided
                if self.direct_sections:
                    direct_names = {s["name"] for s in self.direct_sections}
                    sections = [s for s in sections if s["name"] not in direct_names]
                    sections = self.direct_sections + sections

            # Phase 2.5: Auth checks + login
            gated = await self._run_auth_checks(ctx, sections)
            if gated:
                await self._login(ctx, gated[0])

            # Phase 3: Scrape all sections concurrently
            print("\n── Phase 3: Scraping sections ──────────────────────────────")
            all_sections = await self._scrape_all(ctx, sections)

            await browser.close()

        if not all_sections:
            print("\nNo records scraped.")
            return {}

        print("\n── Summary ──────────────────────────────────────────────────")
        self._save(all_sections)
        return all_sections


# ── CLI ────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="General LLM-powered web scraper (Gemini 2.5 Flash)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Auth (for gated sites — no interactive prompts):
  export SCRAPER_USERNAME="your@email.com"
  export SCRAPER_PASSWORD="yourpassword"

Examples:
  python general_scraper.py --url https://conf.example.com --fields "name,title,company,bio,linkedin"
  python general_scraper.py --url https://expo.example.com --fields "exhibitor,about,booth_number,website" --sections "exhibitors" --demo
  python general_scraper.py --url https://expo.example.com --fields "exhibitor,about,booth_number,website" --sections "exhibitors:https://directory.expo.com/exhibitors" --demo
        """,
    )
    parser.add_argument("--url",      required=True,                   help="Base URL of the site")
    parser.add_argument("--fields",   required=True,                   help="Comma-separated field names to extract")
    parser.add_argument("--output",   default="scraped_output.xlsx",   help="Output Excel file")
    parser.add_argument("--sections", default="",                      help="Comma-separated section names (e.g. 'exhibitors') or name:url pairs to skip auto-discovery (e.g. 'exhibitors:https://...')")
    parser.add_argument("--demo",     action="store_true",             help=f"Demo mode — {DEMO_LIMIT} records per section")
    parser.add_argument("--debug",    action="store_true",             help="Print extraction plans and JS for diagnostics")
    args = parser.parse_args()

    fields   = [f.strip() for f in args.fields.split(",")   if f.strip()]
    sections = [s.strip() for s in args.sections.split(",") if s.strip()] if args.sections else []

    if not fields:
        parser.error("--fields must contain at least one field name")

    asyncio.run(
        LLMScraper(
            url=args.url,
            fields=fields,
            output=args.output,
            demo=args.demo,
            target_sections=sections or None,
            debug=args.debug,
        ).run()
    )


if __name__ == "__main__":
    main()
