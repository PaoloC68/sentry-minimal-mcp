"""Tests for sentry_minimal MCP server.

All HTTP calls are mocked via httpx.MockTransport — no real Sentry API needed.
"""

import json
import os
from unittest.mock import patch

import httpx
import pytest

from sentry_minimal import (
    _extract_context_lines,
    _extract_tag,
    _format_frame,
    _format_stacktrace,
)
# @mcp.tool() wraps functions into FunctionTool objects.
# Access the original async function via .fn for direct testing.
from sentry_minimal import (
    get_issue_details as _get_issue_details_tool,
    get_stacktrace as _get_stacktrace_tool,
    list_events as _list_events_tool,
    resolve_issue as _resolve_issue_tool,
    search_issues as _search_issues_tool,
)

search_issues = _search_issues_tool.fn
get_issue_details = _get_issue_details_tool.fn
get_stacktrace = _get_stacktrace_tool.fn
list_events = _list_events_tool.fn
resolve_issue = _resolve_issue_tool.fn


# ---------------------------------------------------------------------------
# Fixtures: fake Sentry API responses
# ---------------------------------------------------------------------------

FAKE_ISSUE = {
    "id": "12345",
    "title": "TypeError: Cannot read property 'map' of undefined",
    "status": "unresolved",
    "type": "error",
    "count": "42",
    "userCount": 7,
    "firstSeen": "2025-01-01T00:00:00Z",
    "lastSeen": "2025-01-02T12:00:00Z",
    "culprit": "app/components/Dashboard.tsx",
    "permalink": "https://sentry.io/issues/12345/",
    "metadata": {"value": "Cannot read property 'map' of undefined"},
}

FAKE_EVENT = {
    "eventID": "abc123def456",
    "dateCreated": "2025-01-02T12:00:00Z",
    "platform": "javascript",
    "tags": [
        {"key": "environment", "value": "production"},
        {"key": "release", "value": "v1.2.3"},
        {"key": "level", "value": "error"},
        {"key": "browser", "value": "Chrome 120"},
    ],
    "entries": [
        {
            "type": "exception",
            "data": {
                "values": [
                    {
                        "type": "TypeError",
                        "value": "Cannot read property 'map' of undefined",
                        "mechanism": {"type": "generic", "handled": False},
                        "stacktrace": {
                            "frames": [
                                {
                                    "filename": "node_modules/react/index.js",
                                    "function": "renderComponent",
                                    "lineNo": 142,
                                    "inApp": False,
                                },
                                {
                                    "filename": "app/components/Dashboard.tsx",
                                    "function": "render",
                                    "lineNo": 55,
                                    "inApp": True,
                                    "context": [
                                        [53, "  const items = data.items;"],
                                        [54, "  // BUG: data can be null"],
                                        [55, "  return items.map(i => <Item key={i.id} />);"],
                                        [56, "}"],
                                    ],
                                },
                                {
                                    "filename": "app/pages/index.tsx",
                                    "function": "HomePage",
                                    "lineNo": 12,
                                    "inApp": True,
                                    "context": [
                                        [11, "  return ("],
                                        [12, "    <Dashboard data={fetchedData} />"],
                                        [13, "  );"],
                                    ],
                                },
                            ],
                        },
                    }
                ]
            },
        },
        {
            "type": "request",
            "data": {
                "method": "GET",
                "url": "https://app.example.com/dashboard",
            },
        },
    ],
    "user": {"email": "user@example.com"},
}

FAKE_EVENTS_LIST = [
    {
        "eventID": "abc123def456",
        "dateCreated": "2025-01-02T12:00:00Z",
        "tags": [
            {"key": "environment", "value": "production"},
            {"key": "release", "value": "v1.2.3"},
        ],
        "user": {"email": "user@example.com"},
    },
    {
        "eventID": "def789ghi012",
        "dateCreated": "2025-01-02T11:00:00Z",
        "tags": {"environment": "staging", "release": "v1.2.2"},
        "user": {"id": "42"},
    },
]


# ---------------------------------------------------------------------------
# Mock transport helper
# ---------------------------------------------------------------------------

def make_mock_transport(response_data, status_code=200):
    """Create an httpx mock transport that returns a fixed JSON response."""
    def handler(request):
        return httpx.Response(status_code, json=response_data)
    return handler


@pytest.fixture(autouse=True)
def set_env_vars():
    """Set required env vars for all tests."""
    with patch.dict(os.environ, {
        "SENTRY_AUTH_TOKEN": "fake-token-for-tests",
        "SENTRY_ORG": "test-org",
        "SENTRY_BASE_URL": "https://sentry.io/api/0/",
    }):
        yield


def _patch_client(response_data, status_code=200):
    """Patch _get_client to return a mock transport client."""
    handler = make_mock_transport(response_data, status_code)
    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return patch("sentry_minimal._get_client", return_value=mock_client)


# ---------------------------------------------------------------------------
# Tests: helper functions (pure, no I/O)
# ---------------------------------------------------------------------------

def test_format_frame_with_line():
    frame = {"filename": "app/main.py", "function": "run", "lineNo": 42, "inApp": True}
    assert _format_frame(frame) == "  app/main.py:42 in run *"


def test_format_frame_without_line():
    frame = {"filename": "lib/utils.py", "function": "helper", "inApp": False}
    assert _format_frame(frame) == "  lib/utils.py in helper"


def test_format_frame_fallback_to_absPath():
    frame = {"absPath": "/abs/path.py", "function": "fn", "lineNo": 1}
    assert _format_frame(frame) == "  /abs/path.py:1 in fn"


def test_format_frame_all_missing():
    assert _format_frame({}) == "  ? in ?"


def test_extract_context_lines():
    frame = {"context": [[10, "a"], [11, "b"], [12, "c"], [13, "d"], [14, "e"], [15, "f"]]}
    lines = _extract_context_lines(frame, surrounding=3)
    assert len(lines) == 6
    assert lines[0] == "    10: a"


def test_extract_context_lines_empty():
    assert _extract_context_lines({}) == []
    assert _extract_context_lines({"context": []}) == []


def test_extract_tag_dict_style():
    assert _extract_tag({"environment": "prod"}, "environment") == "prod"
    assert _extract_tag({"environment": "prod"}, "release") == ""


def test_extract_tag_list_style():
    tags = [{"key": "environment", "value": "prod"}, {"key": "release", "value": "v1"}]
    assert _extract_tag(tags, "environment") == "prod"
    assert _extract_tag(tags, "missing") == ""


def test_extract_tag_other_type():
    assert _extract_tag(None, "anything") == ""
    assert _extract_tag(42, "anything") == ""


# ---------------------------------------------------------------------------
# Tests: _format_stacktrace (pure transformation)
# ---------------------------------------------------------------------------

def test_format_stacktrace_full():
    result = _format_stacktrace(FAKE_EVENT)

    assert result["event_id"] == "abc123def456"
    assert result["platform"] == "javascript"
    assert result["tags"]["environment"] == "production"
    assert result["tags"]["release"] == "v1.2.3"
    assert "server_name" not in result["tags"]  # not in fake data

    assert len(result["exceptions"]) == 1
    exc = result["exceptions"][0]
    assert exc["type"] == "TypeError"
    assert exc["value"] == "Cannot read property 'map' of undefined"
    assert exc["handled"] is False

    # Frames are reversed (most recent first)
    assert len(exc["frames"]) == 3
    assert "HomePage" in exc["frames"][0]  # most recent = index.tsx
    assert "*" in exc["frames"][0]  # in_app
    assert "Dashboard" in exc["frames"][1]
    assert "renderComponent" in exc["frames"][2]
    assert "*" not in exc["frames"][2]  # not in_app

    # Context from first in-app frame found (walking from top = index.tsx)
    assert "context" in exc
    assert any("Dashboard" in line for line in exc["context"])

    # Request extracted
    assert result["request"]["method"] == "GET"
    assert result["request"]["url"] == "https://app.example.com/dashboard"


def test_format_stacktrace_no_entries():
    result = _format_stacktrace({"eventID": "x", "tags": []})
    assert result["exceptions"] == []
    assert "request" not in result


def test_format_stacktrace_no_mechanism():
    """Exception without mechanism should have handled=None."""
    event = {
        "eventID": "x",
        "tags": [],
        "entries": [{
            "type": "exception",
            "data": {"values": [{"type": "Err", "value": "msg", "stacktrace": {"frames": []}}]},
        }],
    }
    result = _format_stacktrace(event)
    assert result["exceptions"][0]["handled"] is None


# ---------------------------------------------------------------------------
# Tests: MCP tools (with mocked HTTP)
# ---------------------------------------------------------------------------

async def test_search_issues():
    with _patch_client([FAKE_ISSUE]):
        result = await search_issues(query="TypeError", status="unresolved")

    assert len(result) == 1
    assert result[0]["id"] == "12345"
    assert result[0]["title"] == "TypeError: Cannot read property 'map' of undefined"
    assert "culprit" not in result[0]  # search_issues doesn't return culprit


async def test_search_issues_with_project():
    with _patch_client([FAKE_ISSUE]):
        result = await search_issues(project="my-project")

    assert len(result) == 1


async def test_search_issues_empty():
    with _patch_client([]):
        result = await search_issues()

    assert result == []


async def test_get_issue_details():
    with _patch_client(FAKE_ISSUE):
        result = await get_issue_details("12345")

    assert result["id"] == "12345"
    assert result["culprit"] == "app/components/Dashboard.tsx"
    assert result["message"] == "Cannot read property 'map' of undefined"
    assert result["type"] == "error"


async def test_get_stacktrace():
    with _patch_client(FAKE_EVENT):
        result = await get_stacktrace("12345")

    assert result["event_id"] == "abc123def456"
    assert len(result["exceptions"]) == 1
    assert result["exceptions"][0]["type"] == "TypeError"
    assert len(result["exceptions"][0]["frames"]) == 3
    assert result["request"]["method"] == "GET"


async def test_get_stacktrace_specific_event():
    with _patch_client(FAKE_EVENT):
        result = await get_stacktrace("12345", event_id="abc123def456")

    assert result["event_id"] == "abc123def456"


async def test_list_events():
    with _patch_client(FAKE_EVENTS_LIST):
        result = await list_events("12345", limit=2)

    assert len(result) == 2

    # First event: list-of-dicts tags
    assert result[0]["event_id"] == "abc123def456"
    assert result[0]["environment"] == "production"
    assert result[0]["release"] == "v1.2.3"
    assert result[0]["user"] == "user@example.com"

    # Second event: dict-style tags
    assert result[1]["event_id"] == "def789ghi012"
    assert result[1]["environment"] == "staging"
    assert result[1]["user"] == "42"


async def test_resolve_issue():
    with _patch_client({"status": "resolved"}):
        result = await resolve_issue("12345")

    assert result["success"] is True
    assert result["issue_id"] == "12345"
    assert result["status"] == "resolved"


async def test_resolve_issue_with_version():
    with _patch_client({"status": "resolved"}):
        result = await resolve_issue("12345", resolved_in_version="v1.2.4")

    assert result["success"] is True


# ---------------------------------------------------------------------------
# Tests: error handling
# ---------------------------------------------------------------------------

async def test_missing_token():
    with patch.dict(os.environ, {"SENTRY_AUTH_TOKEN": ""}, clear=False):
        # Unset the token
        os.environ.pop("SENTRY_AUTH_TOKEN", None)
        with pytest.raises(RuntimeError, match="SENTRY_AUTH_TOKEN"):
            await search_issues()


async def test_api_error():
    with _patch_client({"detail": "Not found"}, status_code=404):
        with pytest.raises(httpx.HTTPStatusError):
            await get_issue_details("nonexistent")