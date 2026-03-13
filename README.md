# sentry-minimal-mcp

A minimal [MCP](https://modelcontextprotocol.io/) server for Sentry, built with [FastMCP](https://github.com/jlowin/fastmcp).

## Why?

The official Sentry MCP server (`getsentry/sentry-mcp`) exposes 23+ tools with verbose schemas that consume **8,000-12,000 tokens** just in tool definitions. Most coding sessions only need a handful of Sentry operations: find the error, read the stacktrace, resolve it.

This server ships **5 tools at ~1,200 tokens** — roughly 10x less context overhead. Every response is stripped to essential fields only, keeping LLM conversations lean.

## Tools

| Tool | What it does |
|------|-------------|
| `search_issues` | Find issues by query, project, status |
| `get_issue_details` | Issue metadata: title, culprit, counts, timestamps |
| `get_stacktrace` | Compact stacktrace from latest/oldest/specific event — in-app frames marked with `*`, source context for the top in-app frame only |
| `list_events` | Recent events for an issue: timestamp, environment, release, user |
| `resolve_issue` | Mark an issue resolved, optionally in a specific release |

### Stacktrace output example

```
{
  "event_id": "abc123...",
  "platform": "javascript",
  "tags": {"environment": "production", "release": "v1.2.3"},
  "exceptions": [{
    "type": "TypeError",
    "value": "Cannot read property 'map' of undefined",
    "handled": false,
    "frames": [
      "  app/pages/index.tsx:12 in HomePage *",
      "  app/components/Dashboard.tsx:55 in render *",
      "  node_modules/react/index.js:142 in renderComponent"
    ],
    "context": [
      "    53: const items = data.items;",
      "    54: // BUG: data can be null",
      "    55: return items.map(i => <Item key={i.id} />);"
    ]
  }],
  "request": {"method": "GET", "url": "https://app.example.com/dashboard"}
}
```

Frames are listed most-recent-first. Source context is included only for the first in-app frame to keep token usage minimal.

## Setup

### Requirements

- Python 3.12+
- A [Sentry auth token](https://docs.sentry.io/api/guides/create-auth-token/) with `event:read` and `event:write` scopes

### Install

```bash
git clone https://github.com/PaoloC68/sentry-minimal-mcp.git
cd sentry-minimal-mcp
python -m venv .venv && source .venv/bin/activate
pip install fastmcp httpx
```

### Environment variables

```bash
cp .env.example .env
# Edit .env with your values:
# SENTRY_AUTH_TOKEN=sntrys_...
# SENTRY_ORG=your-org-slug
# SENTRY_BASE_URL=https://sentry.io/api/0/  (optional, defaults to this)
```

### Run

```bash
python sentry_minimal.py
```

### OpenCode configuration

Add to your OpenCode config:

```json
{
  "mcp": {
    "sentry": {
      "type": "local",
      "command": ["python3", "/path/to/sentry_minimal.py"],
      "environment": {
        "SENTRY_AUTH_TOKEN": "sntrys_...",
        "SENTRY_ORG": "your-org-slug"
      }
    }
  }
}
```

### Claude Desktop / Cursor

```json
{
  "mcpServers": {
    "sentry": {
      "command": "python3",
      "args": ["/path/to/sentry_minimal.py"],
      "env": {
        "SENTRY_AUTH_TOKEN": "sntrys_...",
        "SENTRY_ORG": "your-org-slug"
      }
    }
  }
}
```

## Tests

```bash
pip install pytest pytest-asyncio
pytest test_sentry_minimal.py -v
```

All tests use `httpx.MockTransport` — no Sentry API calls required.

## Token comparison

| Server | Tools | Schema tokens |
|--------|-------|--------------|
| `getsentry/sentry-mcp` | 23 | ~8,000-12,000 |
| `getsentry/sentry-mcp-stdio` | 11 | ~3,000-5,000 |
| **sentry-minimal-mcp** | **5** | **~1,200** |
