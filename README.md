# wiki-mcp

A simple [MCP](https://modelcontextprotocol.io) server that talks to a
**MediaWiki / Wikipedia** installation through the MediaWiki
[Action API](https://www.mediawiki.org/wiki/API:Main_page) (`api.php`).

It works out of the box against public Wikipedia, and can be pointed at any
self-hosted MediaWiki by setting one environment variable.

## Tools

| Tool | Description |
| --- | --- |
| `search(query, limit=5)` | Full-text search; returns `{title, pageid, snippet, wordcount}`. |
| `get_summary(title)` | Lead-section (intro) plain text of a page. |
| `get_page(title)` | Full plain-text content of a page. |
| `get_page_links(title, limit=50)` | Titles of pages linked from a page. |
| `random_pages(count=1)` | Random article titles. |
| `site_info()` | Name / URL / software version of the connected wiki. |
| `whoami()` | Current user — confirms whether login succeeded. |

`get_summary` / `get_page` use the [TextExtracts](https://www.mediawiki.org/wiki/Extension:TextExtracts)
extension when available (it is on Wikipedia and most wikis) and fall back to
raw wikitext otherwise, so they work against any MediaWiki.

## Configuration

All optional, set via environment variables:

| Variable | Default | Purpose |
| --- | --- | --- |
| `WIKI_API_URL` | `https://en.wikipedia.org/w/api.php` | The `api.php` endpoint to talk to. |
| `WIKI_USERNAME` | _(unset)_ | Bot-password login name, e.g. `User@botname` (see below). |
| `WIKI_PASSWORD` | _(unset)_ | The generated bot password. |
| `WIKI_USER_AGENT` | `wiki-mcp/0.1 (...)` | Sent on every request (Wikimedia asks for a descriptive UA). |
| `WIKI_HTTP_TIMEOUT` | `30` | Per-request timeout in seconds. |

To target a local install, e.g. one of this host's wikis:

```bash
export WIKI_API_URL=http://localhost:8880/api.php   # "Digital Twin Descriptor"
# or :8881 (OHM Data Index), :8882 (popsoc)
```

### Authentication (protected pages)

To read pages that require login, set `WIKI_USERNAME` / `WIKI_PASSWORD`. The
server logs in and reuses the session across requests, automatically
re-authenticating if the MediaWiki session expires, so protected pages stay
readable in long-lived sessions.

Use a **bot password**, not your real account password:

1. On the wiki, go to `Special:BotPasswords` (e.g.
   `http://localhost:8880/index.php/Special:BotPasswords`).
2. Create a bot, grant it the rights you need (at minimum *Read* — *"Read
   pages"*), and copy the generated password.
3. Set the credentials — the username is `YourAccount@botname`:

   ```bash
   export WIKI_USERNAME='YourAccount@mcp'
   export WIKI_PASSWORD='xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'
   ```

Call the `whoami` tool to confirm: it returns your account name when login
worked, or the anonymous client IP when it didn't. A wrong username/password
surfaces MediaWiki's own error message (e.g. *"Incorrect username or password
entered"*). Plain account passwords are rejected by MediaWiki for API login by
design — bot passwords (or OAuth) are the supported path.

## Transports

The same image runs two ways, chosen by `MCP_TRANSPORT`:

* **`stdio`** (default) — the MCP client launches the container per session
  (`docker run -i`). This is what editors like Claude Code expect.
* **`http`** — a long-lived service speaking Streamable HTTP at `/mcp` on
  `MCP_PORT` (default `8000`). This is the docker-compose deployment.

## Run with Docker

Build the image:

```bash
docker build -t wiki-mcp .
```

### As a stdio server (for an MCP client)

The client runs the container; you don't run it by hand. Register it with
Claude Code:

```bash
claude mcp add wiki -- docker run -i --rm wiki-mcp
```

Point it at a local wiki instead of public Wikipedia:

```bash
claude mcp add wiki \
  -- docker run -i --rm \
       -e WIKI_API_URL=http://host.docker.internal:8880/api.php \
       --add-host host.docker.internal:host-gateway \
       wiki-mcp
```

Add credentials the same way (`-e WIKI_USERNAME=... -e WIKI_PASSWORD=...`) to
read protected pages.

Equivalent hand-written client config:

```json
{
  "mcpServers": {
    "wiki": {
      "command": "docker",
      "args": ["run", "-i", "--rm",
               "-e", "WIKI_API_URL=https://en.wikipedia.org/w/api.php",
               "wiki-mcp"]
    }
  }
}
```

### As an HTTP service (docker compose)

```bash
docker compose up --build -d
```

The MCP endpoint is then at `http://localhost:8000/mcp`. Edit `WIKI_API_URL`
in `docker-compose.yml` to target a local wiki (the compose file already wires
`host.docker.internal` so the container can reach wikis bound to this host).
Add it to a client that supports HTTP transport:

```bash
claude mcp add --transport http wiki http://localhost:8000/mcp
```

## Run without Docker

Requires Python ≥ 3.10. This repo uses [uv](https://docs.astral.sh/uv/):

```bash
uv sync
uv run wiki-mcp                       # stdio
MCP_TRANSPORT=http uv run wiki-mcp     # http on :8000
uv run mcp dev wiki_mcp/server.py      # MCP Inspector (needs the `mcp` CLI extra)
```
