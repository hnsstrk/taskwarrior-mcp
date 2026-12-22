# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Taskwarrior MCP — a Claude Code plugin that integrates Taskwarrior via two components in a monorepo:

1. **MCP Server** (`mcp-server/`) — Python backend, invoked via `uvx --from git+https://github.com/hnsstrk/taskwarrior-mcp#subdirectory=mcp-server`. **Not on PyPI:** the PyPI name `taskwarrior-mcp` belongs to an unrelated project (`tylyan/taskwarrior-mcp`) — never use a bare `uvx taskwarrior-mcp`
2. **Claude Code Plugin** (`plugin/`) — Commands, Agents, Skills, Hooks, `.mcp.json`
3. **Marketplace Metadata** (`.claude-plugin/`) — `marketplace.json` for Claude Code plugin registry

## Build & Development Commands

All commands run from `mcp-server/`:

```bash
uv sync                                          # Install dependencies
uv run pytest                                    # All tests
uv run pytest tests/unit/                        # Unit tests only
uv run pytest tests/unit/test_models.py::test_x  # Single test
uv run pytest tests/integration/                 # Integration tests (needs Taskwarrior installed)
uv run ruff check .                              # Lint
uv run mcp dev src/taskwarrior_mcp/server.py     # MCP Inspector at localhost:6274
```

Plugin local testing:
```bash
claude --plugin-dir plugin/
```

## Architecture

### MCP Server (`mcp-server/src/taskwarrior_mcp/`)

- **`server.py`** — `MCPServer` instance (MCP SDK 2.x), lifespan pattern for client init, `SyncScheduler` for the delayed sync, 33 tools with `ToolAnnotations` (read-only / destructive). Tool errors are raised as `ToolError` so the model sees the message
- **`changelog.py`** — `ChangeLog` (JSON lines, state before/after per write) and `plan_revert` for counter-changes; used by `task_changes` / `task_revert`
- **`taskwarrior.py`** — `TaskwarriorClient` class wrapping the Taskwarrior 3.x CLI via `subprocess.run()`; a lock serializes calls so the background sync never runs concurrently with a write
- **`models.py`** — Pydantic v2 input validation with shell-injection prevention
- **`config.py`** — `pydantic-settings` BaseSettings, env prefix `TW_MCP_`

### Plugin (`plugin/`)

- **Commands**: `/task-review`, `/task-plan`, `/task-inbox`, `/task-sync`
- **Agents**: `task-manager` (Sonnet, full write access), `task-reviewer` (Haiku, read-only)
- **Skill**: `taskwarrior/SKILL.md` — auto-activates on task/todo/deadline keywords

## Critical Rules

1. **`subprocess.run()` must always use `shell=False`** with list arguments — never shell=True, never string commands
2. **`shlex.split()` for filter parsing** — never `str.split()`, it breaks on quoted strings
3. **Exit code 1 is NOT an error for queries** — Taskwarrior returns 1 for "no matching tasks", only ≥2 is an error. For mutations of a single task (`_mutate`, `require_match=True`) exit code 1 means nothing changed and IS reported as an error
4. **No `print()` in MCP server** — stdio is reserved for the MCP protocol, use `logging` only
5. **Always use UUIDs**, never integer task IDs (IDs change on every mutation)
6. **`task_add` must return UUID** — call `+LATEST export` after adding
7. **Shell-injection prevention** — block `; | & $ \ { }` and backticks in text input fields via Pydantic validation
8. **Agents must run in foreground** — background subagents have no MCP tool access
9. **`${PLUGIN_DIR}` does not exist** in Claude Code — `.mcp.json` must use `uvx` or absolute paths
10. **`pydantic-settings` is a separate package** since Pydantic v2
11. **Taskwarrior-level injection** — `filter_expr` is parsed by Taskwarrior itself. `TaskwarriorClient.split_filter()` rejects command words (from `task _commands` plus a fixed list) and `rc.`/`rc:` overrides; `rc.abbreviation.minimum=100` stops abbreviations like `del` → `delete`. This, not the shell-character block, is what protects against injected filters (`shell=False` means no shell is involved)
12. **Full command names only** — `rc.abbreviation.minimum=100` disables abbreviations, so `sync` is *not* `synchronize` any more but a filter word (silent no-op, exit 1). Always call commands by their full name (`synchronize`, `information`)
13. **Undo vs. sync** — Taskwarrior 3 cannot undo anything after a sync. Writes call `SyncScheduler.touch()`; the sync runs `TW_MCP_SYNC_DELAY` seconds after the last write. Never sync directly after a write
14. **Previews by declining** — `task_undo`, `task_purge` and `task_import` are two-step (`confirm=False` first). Undo/purge previews run with `rc.confirmation=yes` and empty stdin so Taskwarrior declines by itself
15. **Taskwarrior 3.x only** — the client refuses to start on 2.x
16. **Every write goes through `_logged`** in `server.py`, so it lands in the change log; a write that bypasses it cannot be reverted with `task_revert`
17. **Tests never touch real data or the real sync server** — integration tests use `tmp_path` replicas; sync tests use `sync.local.server_dir`; an autouse fixture points `TW_MCP_CHANGE_LOG` into `tmp_path`

## Key Dependencies

- Python ≥3.11, `mcp[cli]>=2.3,<3` (MCP SDK 2.x: `from mcp.server import MCPServer`), `pydantic>=2.0`, `pydantic-settings>=2.0`
- Dev: `pytest>=8.0`, `pytest-asyncio>=0.23`, `ruff>=0.4`
- Build backend: `hatchling`
- Package manager: `uv`

## Testing Patterns

- **Unit tests**: mock `subprocess.run`, verify `shell=False` in every test
- **Integration tests**: real Taskwarrior in isolated environment via `tmp_path` fixture in `conftest.py`
- **Async**: use `pytest-asyncio` for async tool tests
- **Protocol tests**: `from mcp import Client`; `async with Client(mcp)` runs the server in memory (`tests/integration/test_server.py`)

## MCP Tool Naming

In agent configs, tools are referenced as `mcp__taskwarrior__<toolname>` (e.g., `mcp__taskwarrior__task_list`).

## Documentation

Projektdokumentation: Siehe Obsidian Vault [[Taskwarrior MCP Architekturdokumentation]]

## Task Management

Offene Tasks fuer dieses Projekt werden in **Taskwarrior** verwaltet (Projekt: `taskwarrior_mcp`).

```bash
task project:taskwarrior_mcp list    # Alle offenen Tasks
```
