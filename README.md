# Taskwarrior MCP

A complete [Taskwarrior](https://taskwarrior.org/) 3.x integration for [Claude Code](https://claude.ai/code), Claude Desktop, and any other MCP client — an MCP server with 33 tools, slash commands, specialized agents, and an auto-invoked skill.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-%3E%3D3.11-blue.svg)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-Compatible-green.svg)](https://modelcontextprotocol.io/)

## Features

- **33 MCP Tools** -- the full Taskwarrior workflow: create, log, duplicate, modify, complete, delete, start/stop, annotations, dependencies, UDAs, contexts, reports, undo, sync, purge and import, plus a change log with targeted revert
- **Undo with preview** -- `task_undo` first shows what would be reverted, then reverts on confirmation
- **Delayed sync** -- syncs with your Taskchampion sync server a configurable time after the last change, leaving a window for undo
- **Tool annotations** -- every tool declares whether it is read-only or destructive, so clients can skip or require confirmations accordingly
- **Structured output** -- tools return JSON objects and lists, not CLI text
- **4 Slash Commands** -- `/task-review`, `/task-plan`, `/task-inbox`, `/task-sync`
- **2 Specialized Agents** -- `task-manager` (full write access) and `task-reviewer` (read-only analysis)
- **Auto-Skill** -- Activates automatically when context involves tasks, todos, or deadlines
- **Shell-Injection Prevention** -- Pydantic validation on all inputs, `subprocess` with `shell=False`
- **Filter Injection Prevention** -- `filter_expr` may not contain Taskwarrior commands (`delete`, `execute`, …) or `rc` overrides; command abbreviations are disabled
- **Secrets stay private** -- `task_config` masks sync secrets, client IDs, passwords and tokens

## Prerequisites

- [Taskwarrior](https://taskwarrior.org/) **3.x** (must be in `$PATH`; 2.x is no longer supported since 0.2.0)
- Python >= 3.11
- [uv](https://docs.astral.sh/uv/)
- [Claude Code](https://claude.ai/code) and/or Claude Desktop

## Installation

### 1. Clone and Install the MCP Server

```bash
git clone https://github.com/hnsstrk/taskwarrior-mcp.git
cd taskwarrior-mcp
uv tool install -e ./mcp-server
```

This installs `taskwarrior-mcp` as an editable tool. Code changes take effect after the MCP client restarts the server.

### 2. Register the MCP Server

**Claude Code:**

```bash
claude mcp add --transport stdio --scope user taskwarrior \
  --env TW_MCP_LOG_LEVEL=WARNING \
  -- taskwarrior-mcp
```

**Claude Desktop** — add to `claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/`), using the absolute path from `which taskwarrior-mcp`, because Claude Desktop does not inherit your shell's `PATH`:

```json
{
  "mcpServers": {
    "taskwarrior": {
      "command": "/Users/you/.local/bin/taskwarrior-mcp",
      "env": {
        "TW_MCP_LOG_LEVEL": "WARNING",
        "TW_MCP_TASK_BINARY": "/opt/homebrew/bin/task"
      }
    }
  }
}
```

### 3. Load the Plugin (optional, Claude Code)

```bash
claude --plugin-dir /path/to/taskwarrior-mcp/plugin
```

For persistent access, add a shell alias to your `~/.zshrc` or `~/.bashrc`:

```bash
alias claude='claude --plugin-dir /path/to/taskwarrior-mcp/plugin'
```

The plugin's own `.mcp.json` starts the server from GitHub via `uvx`. If you registered a local install in step 2, both point to the same tools.

## Quick Start

Once installed, you can interact with Taskwarrior directly through Claude Code:

```
> What are my open tasks?
> Create a task "Review PR #42" with high priority, due end of week, in project Dev
> Add a note to the PR task: "waiting for CI"
> The release task depends on the review task
> Undo that
> /task-review
```

The skill activates automatically whenever you mention tasks, todos, or deadlines. You can also use the slash commands for structured workflows.

## Desktop App: Vergissmeinnicht

[Vergissmeinnicht](https://claude.ai/artifact/YQX1H5WJiWVjDixKyGYmWc) is a task app built on this server. It runs as a Claude artifact and can be installed from the Claude desktop app as an app with its own window. You talk to it in plain language ("Remind me to call the dentist on Friday", "Move everything overdue to tomorrow"), and Claude carries the request out through this server. Every change can be taken back from the app's history, deleted tasks can be restored from its trash, and Taskwarrior's standard reports are one click away. The app follows the system language: German on a German system, English everywhere else.

**What you need**

- The Claude desktop app for macOS or Windows. In a browser the app cannot reach Taskwarrior.
- Taskwarrior 3 and this server, version 0.3.0 or newer.
- No sync server. Without one, your tasks stay on this computer and the app shows "Nur lokal". With one, the app shows the sync state.

### Setup on macOS

1. Install Taskwarrior and uv with [Homebrew](https://brew.sh/):

   ```bash
   brew install task uv
   ```

2. Install the server:

   ```bash
   uv tool install "git+https://github.com/hnsstrk/taskwarrior-mcp#subdirectory=mcp-server"
   ```

3. Register it in the Claude desktop app. Open `~/Library/Application Support/Claude/claude_desktop_config.json` and add the server. The name must be `taskwarrior`, because that is the name the app asks for. Use absolute paths, because the Claude app does not inherit your shell's `PATH`: `which taskwarrior-mcp` and `which task` print them.

   ```json
   {
     "mcpServers": {
       "taskwarrior": {
         "command": "/Users/you/.local/bin/taskwarrior-mcp",
         "env": { "TW_MCP_TASK_BINARY": "/opt/homebrew/bin/task" }
       }
     }
   }
   ```

4. Quit the Claude app completely and open it again.
5. Open [Vergissmeinnicht](https://claude.ai/artifact/YQX1H5WJiWVjDixKyGYmWc) in the Claude desktop app. To get an app of its own, choose "Als App installieren" at the bottom left.

### Setup on Windows (not tested)

Taskwarrior runs on Windows only inside the Windows Subsystem for Linux (WSL); the [Taskwarrior download page](https://taskwarrior.org/download/) says so. The server therefore runs in WSL, and the Claude app starts it there.

1. Install WSL with a Linux distribution, for example Ubuntu: `wsl --install` in PowerShell.
2. Inside WSL, install Taskwarrior 3 and [uv](https://docs.astral.sh/uv/). Many distributions still ship Taskwarrior 2; then build Taskwarrior 3 from source as described on the download page.
3. Inside WSL, install the server with the `uv tool install` command from the macOS steps.
4. Register it in `%APPDATA%\Claude\claude_desktop_config.json`, again under the name `taskwarrior`, with the absolute path that `which taskwarrior-mcp` prints inside WSL:

   ```json
   {
     "mcpServers": {
       "taskwarrior": {
         "command": "wsl.exe",
         "args": ["-e", "/home/you/.local/bin/taskwarrior-mcp"]
       }
     }
   }
   ```

5. Restart the Claude app and open [Vergissmeinnicht](https://claude.ai/artifact/YQX1H5WJiWVjDixKyGYmWc) as on macOS.

## Sync and Undo

Taskwarrior 3 can only undo changes that have **not been synced yet** — after `task sync` there is nothing left to undo. The server therefore syncs **delayed**: every write restarts a timer, and `TW_MCP_SYNC_DELAY` seconds (default 120) after the last change it runs `task synchronize`. Until then, `task_undo` works. On shutdown, pending changes are synced. `task_sync` syncs immediately, `task_sync_status` shows whether changes are waiting.

Sync is optional and configured in Taskwarrior itself (`sync.server.url`, `sync.server.client_id` and `sync.encryption_secret` for a Taskchampion sync server, or `sync.local.server_dir`, `sync.gcp.*`, `sync.aws.*`). Without a sync target the server works locally: it never syncs on its own, `task_sync_status` reports `configured: false`, and `task_sync` refuses with a clear message. The server checks this at startup, so restart it after setting up sync.

`task_undo` reverts the **last change in the whole task database** — including one made in the terminal. Call it without `confirm` first to see the operations, then with `confirm=true`.

### Change log and revert

Every write through the server is recorded with the task's state before and after in `$XDG_STATE_HOME/taskwarrior-mcp/changes.jsonl` (default `~/.local/state/...`, override with `TW_MCP_CHANGE_LOG`). Write tools accept an optional `run_id` that groups the changes of one request, and `if_modified` (the task's `modified` value) to refuse a write when the task changed in the meantime.

- `task_changes` lists the log, newest first.
- `task_revert` reverts one request (`run_id`) or single changes (`change_ids`) by writing counter-changes — this works **after a sync**, unlike `task_undo`. Fields changed by someone else in the meantime are left alone and reported as conflicts.
- `task_reopen` sets a completed or deleted task back to pending.

Only changes made through the server are logged, not those from the terminal.

## Configuration

All settings are configured via environment variables with the prefix `TW_MCP_`:

| Variable | Default | Description |
|----------|---------|-------------|
| `TW_MCP_TASK_BINARY` | `task` | Path to the Taskwarrior binary |
| `TW_MCP_TASK_DATA` | -- | Override for `rc.data.location` |
| `TW_MCP_TASKRC` | -- | Path to an alternative `.taskrc` |
| `TW_MCP_DEFAULT_LIMIT` | `50` | Default limit for task listings |
| `TW_MCP_COMMAND_TIMEOUT` | `30` | Timeout in seconds |
| `TW_MCP_LOG_LEVEL` | `INFO` | Log level (DEBUG, INFO, WARNING, ERROR) |
| `TW_MCP_CHANGE_LOG` | `~/.local/state/taskwarrior-mcp/changes.jsonl` | Path of the change log for `task_changes` / `task_revert` |
| `TW_MCP_SYNC_DELAY` | `120` | Seconds after the last change until the automatic sync; `0` = after every change, negative = never automatically |

`TW_MCP_AUTO_SYNC` from 0.1.x is gone; use `TW_MCP_SYNC_DELAY`.

Set environment variables when registering the MCP server:

```bash
claude mcp add --transport stdio --scope user taskwarrior \
  --env TW_MCP_LOG_LEVEL=WARNING \
  --env TW_MCP_SYNC_DELAY=300 \
  -- taskwarrior-mcp
```

## Available Tools

### Read Tools (annotated read-only)

| Tool | Description |
|------|-------------|
| `task_list` | List tasks with filters (project, tags, status incl. `waiting`/`completed`/`deleted`/`recurring`, filter expression); sorted by urgency, due, entry or modified; optional `fields` returns only the named attributes |
| `task_get` | Retrieve a single task by UUID (supports UUID prefixes, min. 8 chars) |
| `task_info` | Detail view of a task incl. urgency breakdown and change history |
| `task_count` | Count tasks matching a filter |
| `task_projects` | Projects of pending tasks with counts (JSON) |
| `task_tags` | Tags of pending tasks with counts (JSON) |
| `task_stats` | `task stats` as key/value pairs |
| `task_calc` | Evaluate a date or number expression (`eow`, `now + 2d`) |
| `task_report` | A built-in report as text, with column headers: `next`, `summary`, `history.*`, `ghistory.*`, `burndown.*`, `timesheet`, `calendar`, … Optional `width` (40–400 characters, default 160) |
| `task_config` | Read configuration, optionally by prefix; secrets are masked |
| `task_udas` | Names of user-defined attributes |
| `task_contexts` | Defined contexts with read/write filters and the active one |
| `task_sync_status` | Whether changes are waiting for the delayed sync; last sync and last error |
| `task_changes` | Change log of writes made through the server, optionally per `run_id` |

### Write Tools

| Tool | Description |
|------|-------------|
| `task_add` | Add a task: project, priority, due, scheduled, wait, until, recur, tags, depends, UDAs |
| `task_log` | Record an already completed task |
| `task_duplicate` | Copy a task, optionally with changed attributes |
| `task_modify` | Modify attributes; add/remove tags and dependencies; set or clear UDAs |
| `task_annotate` / `task_denotate` | Add or remove an annotation |
| `task_append` / `task_prepend` | Add text to the end or start of the description |
| `task_done` | Mark a task as completed |
| `task_delete` | Delete a task (status `deleted`; `task_reopen` brings it back) — annotated destructive |
| `task_reopen` | Set a completed or deleted task back to pending |
| `task_start` / `task_stop` | Start or stop time tracking |
| `task_context_set` | Activate a defined context or clear it (`none`) |
| `task_undo` | Two-step: preview, then revert the last change — annotated destructive |
| `task_revert` | Two-step: revert logged changes of one `run_id` or by number, also after a sync — annotated destructive |
| `task_purge` | Two-step: permanently remove deleted tasks, on all synced devices — annotated destructive |
| `task_import` | Two-step: import tasks in `task export` JSON; existing UUIDs are overwritten — annotated destructive |
| `task_sync` | Sync immediately with the Taskchampion sync server |

Deliberately **not** exposed: `execute` (runs shell commands), `edit` (interactive editor), `config` writes, and display-only commands (`colors`, `logo`, `news`, `help`).

### Filter Syntax

The `filter_expr` parameter supports native Taskwarrior filter syntax:

```
project:Work              # Filter by project
+urgent +OVERDUE          # Tags and virtual tags
+BLOCKED +READY           # Dependency state
due.before:eow            # Due before end of week
priority:H                # High priority
description.contains:meeting
```

### Date Formats

```
today, tomorrow, eow, eom, eoq, +2d, +1w, +3m, 2026-03-15
```

Use `task_calc` to check what a date expression resolves to.

## Plugin Features

### Slash Commands

| Command | Description |
|---------|-------------|
| `/task-review` | Daily task review workflow |
| `/task-plan [project]` | Weekly planning session |
| `/task-inbox` | GTD inbox processing |
| `/task-sync` | Sync with server and show status |

### Agents

| Agent | Model | Access | Use Case |
|-------|-------|--------|----------|
| `task-manager` | Sonnet | Full read/write | Creating, modifying, and completing tasks |
| `task-reviewer` | Haiku | Read-only | Project overviews, progress reports, workload analysis |

### Skill

The Taskwarrior skill auto-activates when conversation context involves tasks, todos, deadlines, project planning, or reviews. It provides Claude with complete knowledge of all available tools, filter syntax, date formats, and best practices.

### Hooks

Post-tool-use hooks provide visual confirmation after write operations.

## Development

All commands run from the `mcp-server/` directory:

```bash
cd mcp-server
uv sync                                          # Install dependencies
uv run pytest                                    # Run all tests
uv run pytest tests/unit/                        # Unit tests only
uv run pytest tests/integration/                 # Integration tests (requires Taskwarrior 3)
uv run ruff check .                              # Lint
uv run mcp dev src/taskwarrior_mcp/server.py     # MCP Inspector
```

After changes to `pyproject.toml`, reinstall (run from the repo root):

```bash
uv tool install -e ./mcp-server --force
```

### Testing

- **Unit tests** mock `subprocess.run` and verify `shell=False` in every test
- **Integration tests** use a real Taskwarrior instance in an isolated environment via `tmp_path`; sync tests sync into a local directory (`sync.local.server_dir`), never to a real server
- **Protocol tests** call the tools through the in-memory MCP client, including annotations and error messages

### Plugin Testing

```bash
claude --plugin-dir plugin/
```

Verify: MCP connection, slash commands, agent availability, and automatic skill activation.

## Architecture

This project is a monorepo with two components:

```
taskwarrior-mcp/
├── .claude-plugin/                 # Marketplace metadata
│   └── marketplace.json           # Claude Code plugin registry entry
├── mcp-server/                    # Python MCP server (not on PyPI)
│   ├── src/taskwarrior_mcp/
│   │   ├── server.py              # MCPServer instance, 33 tools, delayed sync
│   │   ├── taskwarrior.py         # CLI wrapper (subprocess, shell=False)
│   │   ├── models.py              # Pydantic v2 input validation
│   │   └── config.py              # pydantic-settings, env prefix TW_MCP_
│   └── tests/
│       ├── unit/                   # Mocked subprocess tests
│       └── integration/            # Real Taskwarrior and MCP protocol tests
│
└── plugin/                         # Claude Code plugin
    ├── .claude-plugin/plugin.json  # Plugin manifest
    ├── .mcp.json                   # MCP server registration (uvx from GitHub)
    ├── commands/                    # Slash commands
    ├── agents/                     # Specialized agents
    ├── skills/taskwarrior/         # Auto-invoked skill
    └── hooks/                      # Post-tool-use hooks
```

### Key Design Decisions

- **UUIDs only** -- Integer task IDs change on every mutation; all operations use UUIDs
- **`shell=False` enforced** -- All subprocess calls use list arguments, never shell execution
- **`shlex.split()` for filters** -- Properly handles quoted strings in filter expressions
- **Exit code 1 is not an error for queries** -- Taskwarrior returns 1 for "no matching tasks"; for single-task mutations and sync it is
- **Full command names** -- command abbreviations are disabled, so the server calls `synchronize`, `information`, etc. by their full names
- **Previews by declining** -- undo and purge previews run with `rc.confirmation=yes` and no input, so Taskwarrior itself declines after listing what it would do
- **No `print()` in MCP server** -- stdio is reserved for the MCP protocol; logging goes to stderr

## Contributing

Contributions are welcome. Please ensure:

1. All tests pass (`uv run pytest`)
2. Code passes linting (`uv run ruff check .`)
3. `subprocess.run()` calls use `shell=False` with list arguments
4. Input validation uses Pydantic models with shell-injection prevention

## License

[MIT](LICENSE)
