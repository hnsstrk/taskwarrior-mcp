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
    "task_sync_status", "task_changes",
}
DESTRUCTIVE = {"task_delete", "task_undo", "task_purge", "task_import", "task_revert"}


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

    async def test_without_sync_target_nothing_waits(self):
        tw = FakeTw()
        scheduler = SyncScheduler(tw, delay=0, configured=False)
        scheduler.touch()
        assert not scheduler.pending
        assert scheduler.status()["configured"] is False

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


@pytest.fixture()
def local_env(tw_env: dict[str, str], monkeypatch: pytest.MonkeyPatch):
    """Server gegen isolierte Replica ohne jedes Sync-Ziel."""
    monkeypatch.setenv("TW_MCP_TASKRC", tw_env["taskrc"])
    monkeypatch.setenv("TW_MCP_TASK_DATA", tw_env["data_dir"])
    monkeypatch.setenv("TW_MCP_SYNC_DELAY", "0")


@requires_taskwarrior
class TestWithoutSync:
    async def test_works_locally_without_sync_errors(self, local_env):
        async with Client(mcp) as client:
            added = await client.call_tool("task_add", {"description": "Nur lokal"})
            assert not added.is_error
            status = (await client.call_tool("task_sync_status", {})).structured_content
            assert status["configured"] is False
            assert status["pending"] is False
            assert status["last_error"] is None
            synced = await client.call_tool("task_sync", {})
            assert synced.is_error
            assert "Kein Sync eingerichtet" in synced.content[0].text

    async def test_status_reports_configured(self, server_env: Path):
        async with Client(mcp) as client:
            status = (await client.call_tool("task_sync_status", {})).structured_content
            assert status["configured"] is True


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
        assert unknown.is_error and "nicht gefunden" in unknown.content[0].text

    async def test_list_fields(self, server_env: Path):
        async with Client(mcp) as client:
            await client.call_tool("task_add", {"description": "Mit Feldern", "project": "P"})
            slim = await client.call_tool("task_list", {"fields": ["description"]})
            wrong = await client.call_tool("task_list", {"fields": ["a;b"]})
        (task,) = slim.structured_content["result"]
        assert set(task) == {"uuid", "description"}
        assert wrong.is_error and "fields" in wrong.content[0].text

    async def test_report_width_checked(self, server_env: Path):
        async with Client(mcp) as client:
            await client.call_tool("task_add", {"description": "Im Bericht"})
            narrow = await client.call_tool("task_report", {"name": "next", "width": 60})
            wrong = await client.call_tool("task_report", {"name": "next", "width": 10})
        assert max(len(line) for line in narrow.structured_content["result"].splitlines()) <= 60
        assert wrong.is_error and "width" in wrong.content[0].text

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


async def _call(client: Client, tool: str, **args):
    result = await client.call_tool(tool, args)
    assert not result.is_error, result.content[0].text
    content = result.structured_content
    return content["result"] if isinstance(content, dict) and set(content) == {"result"} else content


@requires_taskwarrior
class TestChangeLogAndRevert:
    async def test_run_is_logged_and_reverted_after_sync(self, server_env: Path):
        async with Client(mcp) as client:
            a = await _call(client, "task_add", description="Alt", project="haus", tags=["x"])
            b = await _call(client, "task_add", description="Zwei")
            await _call(client, "task_modify", uuid=a["uuid"], run_id="r1", description="Neu",
                        project="arbeit.planung", priority="H", due="2027-01-15T23:59:00",
                        tags_add=["y"], tags_remove=["x"])
            await _call(client, "task_done", uuid=b["uuid"], run_id="r1")
            await _call(client, "task_annotate", uuid=a["uuid"], text="Notiz", run_id="r1")
            created = await _call(client, "task_add", description="Neu angelegt", run_id="r1")
            await _call(client, "task_sync")

            log = await _call(client, "task_changes", run_id="r1")
            assert [e["op"] for e in log] == ["add", "annotate", "done", "modify"]
            assert log[3]["changes"]["project"] == ["haus", "arbeit.planung"]

            preview = await _call(client, "task_revert", run_id="r1")
            assert len(preview["steps"]) == 4 and not preview["conflicts"]
            assert (await _call(client, "task_get", uuid=a["uuid"]))["description"] == "Neu"

            done = await _call(client, "task_revert", run_id="r1", confirm=True)
            assert done["reverted"] and not done["failed"]

            a2 = await _call(client, "task_get", uuid=a["uuid"])
            assert a2["description"] == "Alt" and a2["project"] == "haus"
            assert "priority" not in a2 and "due" not in a2
            assert a2["tags"] == ["x"] and not a2.get("annotations")
            assert (await _call(client, "task_get", uuid=b["uuid"]))["status"] == "pending"
            assert (await _call(client, "task_get", uuid=created["uuid"]))["status"] == "deleted"

            again = await _call(client, "task_revert", run_id="r1")
            assert again["message"] == "Nichts zurückzunehmen"
            reverts = await _call(client, "task_changes", run_id="revert")
            assert len(reverts) == 4 and all(e["reverts"] for e in reverts)

    async def test_later_change_is_not_overwritten(self, server_env: Path):
        async with Client(mcp) as client:
            t = await _call(client, "task_add", description="Konflikt", project="a")
            await _call(client, "task_modify", uuid=t["uuid"], run_id="ki", project="b", priority="L")
            await _call(client, "task_modify", uuid=t["uuid"], project="c")
            result = await _call(client, "task_revert", run_id="ki", confirm=True)
            after = await _call(client, "task_get", uuid=t["uuid"])
        assert after["project"] == "c" and "priority" not in after
        assert "project" in result["conflicts"][0]["reason"]

    async def test_same_field_twice_in_one_run(self, server_env: Path):
        async with Client(mcp) as client:
            t = await _call(client, "task_add", description="Zweimal", project="a")
            await _call(client, "task_modify", uuid=t["uuid"], run_id="r", project="b")
            await _call(client, "task_modify", uuid=t["uuid"], run_id="r", project="c")
            result = await _call(client, "task_revert", run_id="r", confirm=True)
            after = await _call(client, "task_get", uuid=t["uuid"])
        assert after["project"] == "a" and not result["conflicts"]

    async def test_reopen_and_single_change_revert(self, server_env: Path):
        async with Client(mcp) as client:
            t = await _call(client, "task_add", description="Weg damit")
            await _call(client, "task_delete", uuid=t["uuid"])
            reopened = await _call(client, "task_reopen", uuid=t["uuid"])
            assert reopened["status"] == "pending" and "end" not in reopened
            open_again = await client.call_tool("task_reopen", {"uuid": t["uuid"]})
            assert open_again.is_error
            last = (await _call(client, "task_changes", limit=1))[0]
            assert last["op"] == "reopen"
            await _call(client, "task_revert", change_ids=[last["id"]], confirm=True)
            assert (await _call(client, "task_get", uuid=t["uuid"]))["status"] == "deleted"

    async def test_if_modified_guards_and_input_checks(self, server_env: Path):
        async with Client(mcp) as client:
            t = await _call(client, "task_add", description="Geschützt")
            stale = await client.call_tool(
                "task_modify", {"uuid": t["uuid"], "project": "x", "if_modified": "20000101T000000Z"}
            )
            ok = await client.call_tool(
                "task_modify", {"uuid": t["uuid"], "project": "y", "if_modified": t["modified"]}
            )
            bad_run = await client.call_tool("task_done", {"uuid": t["uuid"], "run_id": "a b;c"})
            both = await client.call_tool("task_revert", {"run_id": "r", "change_ids": [1]})
            unknown = await client.call_tool("task_revert", {"change_ids": [999]})
            after = await _call(client, "task_get", uuid=t["uuid"])
        assert stale.is_error and "inzwischen geändert" in stale.content[0].text
        assert not ok.is_error and after["project"] == "y" and after["status"] == "pending"
        assert bad_run.is_error and both.is_error and unknown.is_error
