"""A simple MCP server exposing read tools over a MediaWiki / Wikipedia Action API.

Point it at any MediaWiki ``api.php`` with the ``WIKI_API_URL`` environment
variable. It defaults to English Wikipedia, so it works out of the box.
"""

from __future__ import annotations

import asyncio
import html
import os
import re
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

# --- Configuration ----------------------------------------------------------
# The MediaWiki Action API endpoint (the URL ending in ``/api.php``).
# Examples:
#   https://en.wikipedia.org/w/api.php       (default — public Wikipedia)
#   http://localhost:8880/api.php            (a local MediaWiki install)
API_URL = os.environ.get("WIKI_API_URL", "https://en.wikipedia.org/w/api.php")

# MediaWiki/Wikimedia asks clients to send a descriptive User-Agent.
USER_AGENT = os.environ.get(
    "WIKI_USER_AGENT",
    "wiki-mcp/0.1 (Model Context Protocol server; +https://modelcontextprotocol.io)",
)

HTTP_TIMEOUT = float(os.environ.get("WIKI_HTTP_TIMEOUT", "30"))

# Optional credentials for reading protected pages. The recommended way is a
# "bot password" created at Special:BotPasswords on the wiki: set
# WIKI_USERNAME to "User@botname" and WIKI_PASSWORD to the generated password.
# Leave both unset for anonymous (public) access.
USERNAME = os.environ.get("WIKI_USERNAME")
PASSWORD = os.environ.get("WIKI_PASSWORD")

mcp = FastMCP(
    "wiki",
    host=os.environ.get("MCP_HOST", "0.0.0.0"),
    port=int(os.environ.get("MCP_PORT", "8000")),
)

_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(text: str) -> str:
    """Strip HTML tags and unescape entities (search snippets are HTML)."""
    return html.unescape(_TAG_RE.sub("", text or "")).strip()


_SESSION_EXPIRED_CODES = frozenset(
    {"readapidenied", "assertuserfailed", "assertbotfailed", "notloggedin"}
)

# A single shared client keeps the login session (cookies) across requests,
# so once we authenticate, every subsequent read is authenticated too.
_client: httpx.AsyncClient | None = None
_login_lock = asyncio.Lock()
_logged_in = False
_session_gen = 0


async def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=HTTP_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )
    return _client


def _check(data: dict[str, Any]) -> dict[str, Any]:
    """Raise on a MediaWiki API error envelope; otherwise return the data."""
    if "error" in data:
        err = data["error"]
        raise RuntimeError(f"MediaWiki API error [{err.get('code')}]: {err.get('info')}")
    return data


async def _login(
    client: httpx.AsyncClient,
    *,
    force: bool = False,
    failed_gen: int | None = None,
) -> int:
    """Log in with a bot password so protected pages become readable."""
    global _logged_in, _session_gen
    if not (USERNAME and PASSWORD):
        return _session_gen
    if _logged_in and not force:
        return _session_gen
    async with _login_lock:
        if not force and _logged_in:
            return _session_gen
        if force and failed_gen is not None and _session_gen != failed_gen:
            return _session_gen
        if force:
            _logged_in = False
            client.cookies.clear()
        # 1. Fetch a login token (stored in the shared cookie jar).
        resp = await client.get(
            API_URL,
            params={
                "action": "query",
                "meta": "tokens",
                "type": "login",
                "format": "json",
                "formatversion": "2",
            },
        )
        resp.raise_for_status()
        token = _check(resp.json())["query"]["tokens"]["logintoken"]
        # 2. Submit credentials (login must be a POST).
        resp = await client.post(
            API_URL,
            data={
                "action": "login",
                "lgname": USERNAME,
                "lgpassword": PASSWORD,
                "lgtoken": token,
                "format": "json",
                "formatversion": "2",
            },
        )
        resp.raise_for_status()
        result = _check(resp.json()).get("login", {})
        if result.get("result") != "Success":
            reason = result.get("reason") or result.get("result") or "unknown error"
            raise RuntimeError(f"Wiki login failed for {USERNAME!r}: {reason}")
        _logged_in = True
        _session_gen += 1
        return _session_gen


async def _api(params: dict[str, Any]) -> dict[str, Any]:
    """Call the MediaWiki Action API (logging in first if credentials are set)."""
    client = await _get_client()
    authenticated = bool(USERNAME and PASSWORD)
    gen = await _login(client)
    query = {"format": "json", "formatversion": "2", **params}
    if authenticated:
        query.setdefault("assert", "user")

    resp = await client.get(API_URL, params=query)
    resp.raise_for_status()
    data = resp.json()

    if (
        authenticated
        and isinstance(data, dict)
        and data.get("error", {}).get("code") in _SESSION_EXPIRED_CODES
    ):
        await _login(client, force=True, failed_gen=gen)
        resp = await client.get(API_URL, params=query)
        resp.raise_for_status()
        data = resp.json()

    return _check(data)


async def _raw_wikitext(title: str) -> str:
    """Fetch raw wikitext via revisions — works on any wiki, no extensions needed."""
    data = await _api(
        {
            "action": "query",
            "prop": "revisions",
            "rvprop": "content",
            "rvslots": "main",
            "redirects": "1",
            "titles": title,
        }
    )
    pages = data.get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing"):
        return f"No page titled {title!r} exists on this wiki."
    revisions = pages[0].get("revisions", [])
    if not revisions:
        return f"Page {title!r} has no content."
    return revisions[0]["slots"]["main"]["content"]


async def _extract(title: str, intro_only: bool) -> str:
    """Fetch a plain-text extract, falling back to raw wikitext if unavailable.

    Uses the TextExtracts extension (installed on Wikipedia and most wikis).
    If a wiki doesn't have it, falls back to raw wikitext so the tool still works.
    """
    params: dict[str, Any] = {
        "action": "query",
        "prop": "extracts",
        "explaintext": "1",
        "redirects": "1",
        "titles": title,
    }
    if intro_only:
        params["exintro"] = "1"
    try:
        data = await _api(params)
    except RuntimeError:
        return await _raw_wikitext(title)

    pages = data.get("query", {}).get("pages", [])
    if not pages:
        return f"No page found for {title!r}."
    page = pages[0]
    if page.get("missing"):
        return f"No page titled {title!r} exists on this wiki."
    extract = page.get("extract")
    if extract:
        return extract
    # TextExtracts not installed (or empty lead): fall back to raw wikitext.
    return await _raw_wikitext(title)


# --- Tools ------------------------------------------------------------------


@mcp.tool()
async def search(query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Full-text search the wiki and return matching pages.

    Args:
        query: The search terms.
        limit: Maximum number of results to return (1-50).

    Returns:
        A list of {title, pageid, snippet, wordcount} dictionaries.
    """
    limit = max(1, min(limit, 50))
    data = await _api(
        {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": limit,
        }
    )
    results = data.get("query", {}).get("search", [])
    return [
        {
            "title": r["title"],
            "pageid": r.get("pageid"),
            "snippet": _strip_html(r.get("snippet", "")),
            "wordcount": r.get("wordcount"),
        }
        for r in results
    ]


@mcp.tool()
async def get_summary(title: str) -> str:
    """Return the lead-section (intro) plain-text summary of a wiki page.

    Args:
        title: The exact page title. Redirects are followed automatically.
    """
    return await _extract(title, intro_only=True)


@mcp.tool()
async def get_page(title: str) -> str:
    """Return the full plain-text content of a wiki page.

    Args:
        title: The exact page title. Redirects are followed automatically.
    """
    return await _extract(title, intro_only=False)


@mcp.tool()
async def get_page_links(title: str, limit: int = 50) -> list[str]:
    """List the titles of other wiki pages linked from the given page.

    Args:
        title: The exact page title.
        limit: Maximum number of links to return (1-500).
    """
    limit = max(1, min(limit, 500))
    data = await _api(
        {
            "action": "query",
            "prop": "links",
            "plnamespace": "0",
            "pllimit": limit,
            "redirects": "1",
            "titles": title,
        }
    )
    pages = data.get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing"):
        return []
    return [link["title"] for link in pages[0].get("links", [])]


@mcp.tool()
async def random_pages(count: int = 1) -> list[str]:
    """Return the titles of random content (article) pages from the wiki.

    Args:
        count: How many random titles to return (1-20).
    """
    count = max(1, min(count, 20))
    data = await _api(
        {
            "action": "query",
            "list": "random",
            "rnnamespace": "0",
            "rnlimit": count,
        }
    )
    return [p["title"] for p in data.get("query", {}).get("random", [])]


@mcp.tool()
async def site_info() -> dict[str, Any]:
    """Report which wiki this server is connected to (name, URL, software version).

    Useful for confirming the configured ``WIKI_API_URL`` is reachable.
    """
    data = await _api(
        {
            "action": "query",
            "meta": "siteinfo",
            "siprop": "general",
        }
    )
    general = data.get("query", {}).get("general", {})
    return {
        "api_url": API_URL,
        "sitename": general.get("sitename"),
        "base": general.get("base"),
        "generator": general.get("generator"),
        "lang": general.get("lang"),
    }


@mcp.tool()
async def whoami() -> dict[str, Any]:
    """Report the current user — confirms whether login succeeded.

    With a bot password configured (WIKI_USERNAME / WIKI_PASSWORD) the returned
    name is your account; otherwise it is the anonymous client IP.
    """
    data = await _api({"action": "query", "meta": "userinfo"})
    info = data.get("query", {}).get("userinfo", {})
    return {
        "name": info.get("name"),
        "id": info.get("id"),
        "anonymous": info.get("id", 0) == 0,
        "credentials_configured": bool(USERNAME and PASSWORD),
    }


def main() -> None:
    """Run the MCP server.

    Transport is chosen with the ``MCP_TRANSPORT`` env var:
      * ``stdio`` (default) — the client launches the process; used by
        ``docker run -i`` and by editors like Claude Code.
      * ``http`` — run as a long-lived service on ``MCP_HOST``/``MCP_PORT``
        (served at ``/mcp``); the natural fit for a docker-compose deployment.
      * ``sse`` — legacy Server-Sent Events transport.
    """
    transport = os.environ.get("MCP_TRANSPORT", "stdio").lower()
    if transport in ("http", "streamable-http"):
        mcp.run(transport="streamable-http")
    elif transport == "sse":
        mcp.run(transport="sse")
    else:
        mcp.run()


if __name__ == "__main__":
    main()
