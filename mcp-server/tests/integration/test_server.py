"""Tests über das MCP-Protokoll (In-Memory-Client) und für den verzögerten Sync."""

import asyncio
from pathlib import Path

import pytest
from mcp import Client

from taskwarrior_mcp.server import SyncScheduler, mcp
from taskwarrior_mcp.taskwarrior import TaskwarriorError
from tests.conftest import requires_taskwarrior

READ_ONLY = {
    "task_list", "task_get", "task_info", "task_count", "task_projects", "task_tags",
    "task_stats", "task_calc", "task_report", "task_config", "task_udas", "task_contexts",
    "task_sync_status",
}
DESTRUCTIVE = {"task_delete", "task_undo", "task_purge", "task_import"}


class FakeTw:
    """Zählt Sync-Aufrufe; optional schlägt der Sync fehl."""

    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    def sync(self) -> str:
        self.calls += 1
        if self.fail:
            raise TaskwarriorError("kein Server")
        return "ok"


class TestSyncScheduler:
    async def test_sync_runs_after_delay(self):
        tw = FakeTw()
        scheduler = SyncScheduler(tw, delay=0)
        scheduler.touch()
        assert scheduler.pending
        await asyncio.sleep(0.05)
        assert tw.calls == 1
        assert not scheduler.pending
        assert scheduler.status()["last_sync"]

    async def test_touch_restarts_delay(self):
        tw = FakeTw()
        scheduler = SyncScheduler(tw, delay=1)
        scheduler.touch()
        scheduler.touch()
        await asyncio.sleep(0.05)
        assert tw.calls == 0
        await scheduler.run()
        assert tw.calls == 1
        assert not scheduler.pending

    async def test_negative_delay_disables(self):
        tw = FakeTw()
        scheduler = SyncScheduler(tw, delay=-1)
        scheduler.touch()
        assert not scheduler.pending

    async def test_failure_is_remembered_not_raised(self):
        scheduler = SyncScheduler(FakeTw(fail=True), delay=0)
        assert await scheduler.run() == ""
        assert "kein Server" in scheduler.status()["last_error"]


@pytest.fixture()
def server_env(tw_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Server gegen isolierte Replica mit lokalem Datei-Sync, Auto-Sync aus."""
    server_dir = tmp_path / "syncserver"
    server_dir.mkdir()
    with open(tw_env["taskrc"], "a", encoding="utf-8") as rc:
        rc.write(f"sync.local.server_dir={server_dir}\n")
    monkeypatch.setenv("TW_MCP_TASKRC", tw_env["taskrc"])
    monkeypatch.setenv("TW_MCP_TASK_DATA", tw_env["data_dir"])
    monkeypatch.setenv("TW_MCP_SYNC_DELAY", "-1")
    return server_dir


@requires_taskwarrior
class TestProtocol:
    async def test_annotations(self, server_env: Path):
        async with Client(mcp) as client:
            tools = {t.name: t.annotations for t in (await client.list_tools()).tools}
        assert {n for n, a in tools.items() if a.read_only_hint} == READ_ONLY
        assert {n for n, a in tools.items() if a.destructive_hint} == DESTRUCTIVE

    async def test_errors_reach_the_model(self, server_env: Path):
        async with Client(mcp) as client:
            invalid = await client.call_tool("task_add", {"description": "a;b"})
            unknown = await client.call_tool("task_done", {"uuid": "deadbeef"})
        assert invalid.is_error and "Ungültige Eingabe" in invalid.content[0].text
        assert unknown.is_error and "nichts geändert" in unknown.content[0].text

    async def test_list_sorted_by_urgency_and_limited(self, server_env: Path):
        async with Client(mcp) as client:
            await client.call_tool("task_add", {"description": "Unwichtig"})
            await client.call_tool("task_add", {"description": "Wichtig", "priority": "H"})
            await client.call_tool("task_add", {"description": "Mittel", "priority": "M"})
            result = await client.call_tool("task_list", {"limit": 2})
        names = [t["description"] for t in result.structured_content["result"]]
        assert names == ["Wichtig", "Mittel"]

    async def test_undo_two_steps_and_sync(self, server_env: Path):
        async with Client(mcp) as client:
            added = (await client.call_tool("task_add", {"description": "Weg"})).structured_content
            preview = (await client.call_tool("task_undo", {})).structured_content
            assert preview["possible"] and added["uuid"] in preview["operations"]
            done = (await client.call_tool("task_undo", {"confirm": True})).structured_content
            assert done["undone"]
            await client.call_tool("task_add", {"description": "Bleibt"})
            synced = await client.call_tool("task_sync", {})
            assert not synced.is_error and synced.structured_content["last_sync"]
            after = (await client.call_tool("task_undo", {})).structured_content
            assert not after["possible"]
        assert any(server_env.iterdir())  # Sync hat in das lokale Server-Verzeichnis geschrieben
