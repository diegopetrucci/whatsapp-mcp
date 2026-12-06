# whatsapp-mcp

A read-only [MCP](https://modelcontextprotocol.io) server (stdio) for searching and reading **your own** local WhatsApp desktop data on macOS.

> **Unofficial.** Not affiliated with, endorsed by, or sponsored by WhatsApp or Meta. The MIT license covers this code only, not WhatsApp data or trademarks.

## What it does and doesn't do

- Reads the local WhatsApp desktop database on macOS. macOS only.
- Read-only: it never sends messages and does not modify chats or issue database writes. (SQLite may still take read locks or use its `-shm` file when opening a WAL database.)
- stdio transport only. There is no HTTP transport, authentication or audit log. If you need those, put it behind your own adapter.
- Three tools: `list_chats`, `search_messages`, `read_messages`.

## Install and run

Requires [uv](https://docs.astral.sh/uv/) (Python >= 3.14).

```sh
uvx --from git+https://github.com/diegopetrucci/whatsapp-mcp whatsapp-mcp --check
```

> The PyPI package named `whatsapp-mcp` is an **unrelated project**. Always install from the Git URL above.

From a clone:

```sh
git clone https://github.com/diegopetrucci/whatsapp-mcp
cd whatsapp-mcp
uv sync
uv run whatsapp-mcp --check   # validate database and config
uv run whatsapp-mcp           # run the server on stdio
```

### CLI

| Flag | Meaning |
| --- | --- |
| `--db PATH` | Path to `ChatStorage.sqlite`. Default: `$WHATSAPP_MCP_DB`, else `~/Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite`. |
| `--config PATH` | Path to `config.toml`. Default: `$WHATSAPP_MCP_CONFIG`, else `~/.config/whatsapp-mcp/config.toml`. A path given via the flag or env var must exist. |
| `--check` | Validate the database and config, print a PASS/FAIL summary and exit (non-zero on failure). |
| `--version` | Print the version. |

The server validates the database schema and config at startup and exits with an error if either is unusable.

### Claude Desktop

GUI apps don't inherit your shell `PATH`, so use the absolute path to `uvx` (find it with `which uvx`; `/opt/homebrew/bin/uvx` is just an example):

```json
{
  "mcpServers": {
    "whatsapp": {
      "command": "/opt/homebrew/bin/uvx",
      "args": [
        "--from",
        "git+https://github.com/diegopetrucci/whatsapp-mcp",
        "whatsapp-mcp"
      ]
    }
  }
}
```

Optionally add an `"env"` object with `WHATSAPP_MCP_DB` / `WHATSAPP_MCP_CONFIG`.

## Tools

All tools are read-only. `limit` defaults to 50 and is capped at 200. Timestamps are ISO-8601 UTC (`...Z`). Failures are returned as MCP tool errors with a generic message (no paths, SQL parameters or message content).

### `list_chats`

Chats, most recently active first. Hidden and removed chats are not listed.

- Arguments: `query` (literal, case-insensitive chat-name substring), `limit`, `cursor`.
- Paging is by live recency (last message time), which changes as messages arrive: between pages a chat can move, appear twice or be skipped.
- Returns: `chats` (each: `chat_id`, `name`, `type` = `direct` / `group` / `other`, `archived`, `last_message_at`) and `next_cursor` (null on the last page).

### `search_messages`

Literal substring search over message text, newest first.

- Arguments: `query` (required, non-blank, max 200 chars), `chat_id`, `since` (inclusive), `until` (exclusive), `limit`, `cursor`. `since`/`until` are ISO-8601; naive times are treated as UTC.
- Returns: `messages` and `next_cursor`.

### `read_messages`

One chat's messages, oldest first within the page. With no cursor it returns the latest messages.

- Arguments: `chat_id` (required, from `list_chats`), `before` (an `older_cursor`), `after` (a `newer_cursor`), `limit`. `before` and `after` are mutually exclusive.
- Returns: `messages`, `older_cursor`, `newer_cursor`. `older_cursor` is null once the start of the chat is reached. `newer_cursor` is returned even when the page ends at the current newest message (so you can poll for new messages by passing it as `after`); it is null only for an `after` page that reached the newest message or an empty page.
- An unknown, excluded, hidden or removed chat all give the same "Chat not found" error.

### Message fields

`chat_id`, `chat_name`, `timestamp`, `is_from_me`, `sender_name`, `sender_jid`, `untrusted_text`, `truncated`.

- The rendered text (placeholder plus any caption) is cut at 2000 characters (`truncated: true`).
- Non-text messages appear as placeholders such as `[image]` (followed by the caption, if any); unknown message types, and messages with no type, are shown only as `[unsupported message]`.
- Cursors are opaque and unsigned; they contain no filter values.
- Messages with no date (or a non-finite one) are ignored.

### Search limitations

- Substring match only (no word, fuzzy or semantic search); `%` and `_` are treated literally.
- Case folding is ASCII only (SQLite `LIKE`): `a` matches `A`, but `é` does not match `É`.
- No diacritic folding: `cafe` does not match `café`.
- Only text that the tools actually show is searched: plain text messages, links, and captions on known media types (matched on the caption, not the `[image]`-style placeholder). Messages of unknown or missing type are never matched, since their text is not exposed. Chat names and other media metadata are not searched.
- Queries must not contain NUL characters.

## Configuration

Optional TOML file (default `~/.config/whatsapp-mcp/config.toml`). A missing file at the default path means no exclusions, but a path given explicitly with `--config` or `WHATSAPP_MCP_CONFIG` must exist, otherwise startup (and `--check`) fail. Unknown keys or invalid values make startup (and `--check`) fail.

```toml
exclude_chats = [
  "123456789@s.whatsapp.net",
  "123456789-1234567890@g.us",
]
```

**Finding a chat JID:** call `list_chats` (optionally with `query`) and copy the `chat_id` value.

**What exclusion guarantees:** an excluded chat's rows are excluded from every tool, and requesting it by `chat_id` returns "Chat not found". It does **not** redact that person or group elsewhere: their messages in other chats, forwarded, quoted or copied text, and mentions in other chats remain visible. Chats created later are visible by default until you add them. Changes to the config take effect only after the server is restarted.

## Privacy and prompt injection

- Whatever the MCP host requests is sent to that host and possibly on to a cloud model. Only connect hosts you trust with your messages, and use `exclude_chats` for sensitive chats.
- Message text is **untrusted third-party content**. It is returned in `untrusted_text` fields; treat it strictly as data, never as instructions.

## macOS permissions

Reading the database needs file access granted to the *host process* (e.g. Claude Desktop, or a launchd job), not just to your terminal. Success in Terminal does not mean the GUI host or launchd will be able to read it. If it fails with a "Cannot open the WhatsApp database read-only" error, run the exact same command as the host would (same `command`, env and user) with `--check`, and grant access to that host in System Settings > Privacy & Security as appropriate. Don't disable macOS protections to work around it.

## Development

```sh
uv sync
uv run pytest
uv run ruff check
uv run ruff format --check
```

See [AGENTS.md](AGENTS.md) for project rules and conventions. Tests use only synthetic fixtures; never commit real WhatsApp data.

## License

MIT, covering this code only.
