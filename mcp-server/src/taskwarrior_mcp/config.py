"""Konfiguration für den Taskwarrior MCP Server via Pydantic BaseSettings."""

import os
from pathlib import Path

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Server-Konfiguration. Alle Werte können über Umgebungsvariablen mit Präfix TW_MCP_ gesetzt werden.

    Beispiele:
        TW_MCP_TASK_BINARY=task
        TW_MCP_DEFAULT_LIMIT=100
        TW_MCP_LOG_LEVEL=DEBUG
        TW_MCP_SYNC_DELAY=120
    """

    task_binary: str = "task"
    task_data: str | None = None        # Override rc.data.location
    taskrc: str | None = None           # Override TASKRC path
    default_limit: int = 50
    command_timeout: int = 30
    log_level: str = "INFO"
    # Sekunden zwischen der letzten Schreiboperation und dem automatischen
    # `task sync`. 0 = sofort nach jeder Änderung, negativ = nie automatisch.
    # Nach einem Sync lässt sich in Taskwarrior 3 nichts mehr rückgängig
    # machen — die Verzögerung ist das Fenster für task_undo.
    sync_delay: int = 120
    # Änderungsprotokoll für task_changes und task_revert.
    # Leer = $XDG_STATE_HOME/taskwarrior-mcp/changes.jsonl (sonst ~/.local/state/...)
    change_log: str | None = None

    model_config = {"env_prefix": "TW_MCP_"}

    def change_log_path(self) -> Path:
        if self.change_log:
            return Path(self.change_log).expanduser()
        state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
        return Path(state) / "taskwarrior-mcp" / "changes.jsonl"
