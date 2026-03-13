#!/usr/bin/env python3
"""
Minimal Sentry MCP Server - search, debug, and resolve issues.
Token usage: ~1200-1500 tokens (vs 8,000-12,000 for official server).

Tools:
    search_issues     - Find issues by query/project/status
    get_issue_details - Issue metadata (title, culprit, counts)
    get_stacktrace    - Latest event's stacktrace + exception, compacted
    list_events       - Recent events for an issue
    resolve_issue     - Mark issue resolved
"""

import logging
import os
from typing import Optional

import httpx
from fastmcp import FastMCP

logger = logging.getLogger("sentry-minimal-mcp")

mcp = FastMCP("sentry-minimal")

SENTRY_BASE_URL = os.getenv("SENTRY_BASE_URL", "https://sentry.io/api/0/")
SENTRY_ORG = os.getenv("SENTRY_ORG")


def _get_client() -> httpx.AsyncClient:
    """Build an authenticated httpx client. Token read at call time, not import time."""
    token = os.getenv("SENTRY_AUTH_TOKEN")
    if not token:
        raise RuntimeError("SENTRY_AUTH_TOKEN environment variable is not set")
    return httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=30.0,
    )


# ---------------------------------------------------------------------------
# Tool 1: Search issues
# ---------------------------------------------------------------------------

@mcp.tool()
async def search_issues(
    query: str = "",
    project: Optional[str] = None,
    status: str = "unresolved",
    limit: int = 10,
) -> list[dict]:
    """Search Sentry issues. Returns id, title, status, count, userCount, firstSeen, lastSeen, permalink."""
    async with _get_client() as client:
        q = f"{query} is:{status}".strip() if status else query

        if project:
            url = f"{SENTRY_BASE_URL}projects/{SENTRY_ORG}/{project}/issues/"
        else:
            url = f"{SENTRY_BASE_URL}organizations/{SENTRY_ORG}/issues/"

        resp = await client.get(url, params={"query": q, "limit": limit, "statsPeriod": "24h"})
        resp.raise_for_status()

        return [
            {
                "id": i["id"],
                "title": i["title"],
                "status": i["status"],
                "count": i["count"],
                "userCount": i.get("userCount", 0),
                "firstSeen": i["firstSeen"],
                "lastSeen": i["lastSeen"],
                "permalink": i["permalink"],
            }
            for i in resp.json()
        ]


# ---------------------------------------------------------------------------
# Tool 2: Get issue details
# ---------------------------------------------------------------------------

@mcp.tool()
async def get_issue_details(issue_id: str) -> dict:
    """Get metadata for a Sentry issue: title, status, type, count, culprit, message."""
    async with _get_client() as client:
        resp = await client.get(f"{SENTRY_BASE_URL}issues/{issue_id}/")
        resp.raise_for_status()
        issue = resp.json()

        return {
            "id": issue["id"],
            "title": issue["title"],
            "status": issue["status"],
            "type": issue.get("type", "error"),
            "count": issue["count"],
            "userCount": issue.get("userCount", 0),
            "firstSeen": issue["firstSeen"],
            "lastSeen": issue["lastSeen"],
            "culprit": issue.get("culprit", ""),
            "permalink": issue["permalink"],
            "message": issue.get("metadata", {}).get("value", ""),
        }


# ---------------------------------------------------------------------------
# Tool 3: Get stacktrace (compact)
# ---------------------------------------------------------------------------

def _format_frame(frame: dict) -> str:
    """Format a single stack frame as a compact one-liner."""
    filename = frame.get("filename") or frame.get("absPath") or "?"
    func = frame.get("function") or "?"
    line = frame.get("lineNo")
    in_app = frame.get("inApp", False)
    marker = " *" if in_app else ""

    if line:
        return f"  {filename}:{line} in {func}{marker}"
    return f"  {filename} in {func}{marker}"


def _extract_context_lines(frame: dict, surrounding: int = 3) -> list[str]:
    """Extract source context lines around the error for a single frame."""
    context = frame.get("context")
    if not context:
        return []

    lines = []
    for lineno, code in context[-surrounding * 2:]:
        lines.append(f"    {lineno}: {code}")
    return lines


def _format_stacktrace(event: dict) -> dict:
    """Extract and compact the stacktrace from a Sentry event response."""
    result = {
        "event_id": event.get("eventID", ""),
        "timestamp": event.get("dateCreated", ""),
        "platform": event.get("platform", ""),
        "tags": {t["key"]: t["value"] for t in event.get("tags", []) if t["key"] in (
            "environment", "release", "browser", "os", "device", "level", "server_name",
        )},
    }

    entries = event.get("entries", [])

    # Extract exceptions with compact stacktraces
    exceptions = []
    for entry in entries:
        if entry.get("type") != "exception":
            continue
        for exc in entry.get("data", {}).get("values", []):
            exc_info = {
                "type": exc.get("type", ""),
                "value": exc.get("value", ""),
                "handled": (exc.get("mechanism") or {}).get("handled"),
            }

            frames = (exc.get("stacktrace") or {}).get("frames", [])
            formatted_frames = []
            first_in_app_context = []

            # Walk frames in reverse (most recent first) to find first in-app frame
            found_in_app = False
            for frame in reversed(frames):
                formatted_frames.append(_format_frame(frame))
                if not found_in_app and frame.get("inApp"):
                    first_in_app_context = _extract_context_lines(frame)
                    found_in_app = True

            exc_info["frames"] = formatted_frames
            if first_in_app_context:
                exc_info["context"] = first_in_app_context

            exceptions.append(exc_info)

    result["exceptions"] = exceptions

    # Extract request info (small, always safe)
    for entry in entries:
        if entry.get("type") != "request":
            continue
        data = entry.get("data", {})
        req = {}
        if data.get("method"):
            req["method"] = data["method"]
        if data.get("url"):
            req["url"] = data["url"]
        if req:
            result["request"] = req
        break

    return result


@mcp.tool()
async def get_stacktrace(
    issue_id: str,
    event_id: str = "latest",
) -> dict:
    """Get compact stacktrace for a Sentry issue event. Frames marked * are in-app.
    Use event_id='latest' (default), 'oldest', or a specific event ID."""
    async with _get_client() as client:
        url = (
            f"{SENTRY_BASE_URL}organizations/{SENTRY_ORG}"
            f"/issues/{issue_id}/events/{event_id}/"
        )
        resp = await client.get(url)
        resp.raise_for_status()
        return _format_stacktrace(resp.json())


# ---------------------------------------------------------------------------
# Tool 4: List events
# ---------------------------------------------------------------------------

def _extract_tag(tags, key: str) -> str:
    """Extract a tag value from either dict-style or list-of-dicts-style tags."""
    if isinstance(tags, dict):
        return tags.get(key, "")
    if isinstance(tags, list):
        return next((t["value"] for t in tags if t.get("key") == key), "")
    return ""


@mcp.tool()
async def list_events(
    issue_id: str,
    limit: int = 5,
) -> list[dict]:
    """List recent events for a Sentry issue. Returns event_id, timestamp, environment, release, user."""
    async with _get_client() as client:
        url = f"{SENTRY_BASE_URL}organizations/{SENTRY_ORG}/issues/{issue_id}/events/"
        resp = await client.get(url, params={"per_page": limit})
        resp.raise_for_status()

        results = []
        for e in resp.json():
            tags = e.get("tags", {})
            user = e.get("user") or {}
            results.append({
                "event_id": e.get("eventID", ""),
                "timestamp": e.get("dateCreated", ""),
                "environment": _extract_tag(tags, "environment"),
                "release": _extract_tag(tags, "release"),
                "user": user.get("email") or user.get("id", ""),
            })
        return results


# ---------------------------------------------------------------------------
# Tool 5: Resolve issue
# ---------------------------------------------------------------------------

@mcp.tool()
async def resolve_issue(issue_id: str, resolved_in_version: Optional[str] = None) -> dict:
    """Mark a Sentry issue as resolved, optionally in a specific release."""
    async with _get_client() as client:
        data: dict = {"status": "resolved"}
        if resolved_in_version:
            data["statusDetails"] = {"inRelease": resolved_in_version}

        resp = await client.put(f"{SENTRY_BASE_URL}issues/{issue_id}/", json=data)
        resp.raise_for_status()

        return {
            "success": True,
            "issue_id": issue_id,
            "status": "resolved",
        }


def main():
    mcp.run()


if __name__ == "__main__":
    main()