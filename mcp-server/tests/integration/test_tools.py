"""Integration-Tests für Taskwarrior MCP Server Tools.

Nutzt echte Taskwarrior-Installation in isolierter Umgebung (tmp_path).
Tests werden übersprungen wenn Taskwarrior nicht installiert ist.
"""

import pytest

from taskwarrior_mcp.taskwarrior import TaskwarriorClient, TaskwarriorError
from tests.conftest import requires_taskwarrior


@requires_taskwarrior
class TestCRUDCycle:
    """Vollständiger CRUD-Zyklus mit echtem Taskwarrior."""

    def test_add_task_returns_uuid(self, isolated_client: TaskwarriorClient):
        task = isolated_client.add_task("Integration-Test Task")
        assert "uuid" in task
        assert len(task["uuid"]) == 36  # Standard UUID-Format
        assert task["description"] == "Integration-Test Task"
        assert task["status"] == "pending"

    def test_add_task_with_project(self, isolated_client: TaskwarriorClient):
        task = isolated_client.add_task("Task mit Projekt", project="TestProjekt")
        assert task["project"] == "TestProjekt"

    def test_add_task_with_priority(self, isolated_client: TaskwarriorClient):
        task = isolated_client.add_task("Wichtiger Task", priority="H")
        assert task["priority"] == "H"

    def test_add_task_with_tags(self, isolated_client: TaskwarriorClient):
        task = isolated_client.add_task("Tag-Task", tags=["urgent", "work"])
        tags = task.get("tags", [])
        assert "urgent" in tags
        assert "work" in tags

    def test_get_task_by_uuid(self, isolated_client: TaskwarriorClient):
        added = isolated_client.add_task("Task zum Abrufen")
        uuid = added["uuid"]
        retrieved = isolated_client.get_task(uuid)
        assert retrieved["uuid"] == uuid
        assert retrieved["description"] == "Task zum Abrufen"

    def test_get_task_by_prefix(self, isolated_client: TaskwarriorClient):
        added = isolated_client.add_task("Task mit UUID-Prefix")
        uuid = added["uuid"]
        prefix = uuid[:8]
        retrieved = isolated_client.get_task(prefix)
        assert retrieved["uuid"] == uuid

    def test_get_nonexistent_task_raises(self, isolated_client: TaskwarriorClient):
        with pytest.raises(TaskwarriorError):
            isolated_client.get_task("00000000-0000-0000-0000-000000000000")

    def test_modify_task_description(self, isolated_client: TaskwarriorClient):
        added = isolated_client.add_task("Original Beschreibung")
        uuid = added["uuid"]
        modified = isolated_client.modify_task(uuid, description="Neue Beschreibung")
        assert modified["description"] == "Neue Beschreibung"

    def test_modify_task_project(self, isolated_client: TaskwarriorClient):
        added = isolated_client.add_task("Task ohne Projekt")
        uuid = added["uuid"]
        modified = isolated_client.modify_task(uuid, project="NeuesProjekt")
        assert modified["project"] == "NeuesProjekt"

    def test_complete_task(self, isolated_client: TaskwarriorClient):
        added = isolated_client.add_task("Task abschließen")
        uuid = added["uuid"]
        isolated_client.complete_task(uuid)
        # Abgeschlossener Task sollte in pending nicht mehr auftauchen
        pending = isolated_client.export_tasks(["status:pending"])
        uuids = [t["uuid"] for t in pending]
        assert uuid not in uuids

    def test_delete_task(self, isolated_client: TaskwarriorClient):
        added = isolated_client.add_task("Task löschen")
        uuid = added["uuid"]
        isolated_client.delete_task(uuid)
        # Gelöschter Task nicht mehr in pending
        pending = isolated_client.export_tasks(["status:pending"])
        uuids = [t["uuid"] for t in pending]
        assert uuid not in uuids

    def test_start_and_stop_task(self, isolated_client: TaskwarriorClient):
        added = isolated_client.add_task("Zeiterfassung-Task")
        uuid = added["uuid"]

        started = isolated_client.start_task(uuid)
        assert started.get("start") is not None

        stopped = isolated_client.stop_task(uuid)
        # Nach stop: kein aktiver Start mehr
        assert stopped.get("start") is None


@requires_taskwarrior
class TestMutationResults:
    """Schreib-Tools liefern die Task zurück und melden Fehlschläge."""

    def test_complete_returns_completed_task(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Erledigen")["uuid"]
        done = isolated_client.complete_task(uuid)
        assert done["uuid"] == uuid
        assert done["status"] == "completed"

    def test_delete_returns_deleted_task(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Weg damit")["uuid"]
        assert isolated_client.delete_task(uuid)["status"] == "deleted"

    def test_complete_twice_raises(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Zweimal erledigen")["uuid"]
        isolated_client.complete_task(uuid)
        with pytest.raises(TaskwarriorError):
            isolated_client.complete_task(uuid)

    def test_complete_unknown_uuid_raises(self, isolated_client: TaskwarriorClient):
        with pytest.raises(TaskwarriorError):
            isolated_client.complete_task("deadbeef")

    def test_modify_without_change_is_no_error(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Gleich bleiben", priority="H")["uuid"]
        assert isolated_client.modify_task(uuid, priority="H")["priority"] == "H"

    def test_modify_empty_string_clears_field(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Priorität weg", priority="H", due="tomorrow")["uuid"]
        cleared = isolated_client.modify_task(uuid, priority="", due="")
        assert "priority" not in cleared
        assert "due" not in cleared


@requires_taskwarrior
class TestFilterInjection:
    """Ein Filter darf in echtem Taskwarrior nichts verändern."""

    def test_command_word_rejected_and_nothing_deleted(self, isolated_client: TaskwarriorClient):
        isolated_client.add_task("Opfer")
        with pytest.raises(TaskwarriorError):
            isolated_client.split_filter("Opfer delete")
        assert len(isolated_client.export_tasks(["status:pending"])) == 1

    def test_abbreviated_command_does_not_run(self, isolated_client: TaskwarriorClient):
        isolated_client.add_task("Opfer")
        # "del" ist kein gesperrtes Wort, darf aber dank abbreviation.minimum nicht löschen
        isolated_client.export_tasks(["Opfer", "del", "status:pending"])
        assert len(isolated_client.export_tasks(["status:pending"])) == 1

    def test_command_list_loaded(self, isolated_client: TaskwarriorClient):
        assert {"delete", "execute", "list"} <= isolated_client.commands

    """Tests für export_tasks mit verschiedenen Filtern."""

    def test_export_empty_returns_list(self, isolated_client: TaskwarriorClient):
        result = isolated_client.export_tasks(["status:pending"])
        assert isinstance(result, list)

    def test_export_with_project_filter(self, isolated_client: TaskwarriorClient):
        isolated_client.add_task("Arbeit-Task", project="Arbeit")
        isolated_client.add_task("Privat-Task", project="Privat")

        arbeit_tasks = isolated_client.export_tasks(["project:Arbeit", "status:pending"])
        assert all(t.get("project") == "Arbeit" for t in arbeit_tasks)
        assert len(arbeit_tasks) >= 1

    def test_export_nonexistent_project_returns_empty(self, isolated_client: TaskwarriorClient):
        result = isolated_client.export_tasks(["project:GibtEsNicht", "status:pending"])
        assert result == []


@requires_taskwarrior
class TestProjectsAndTags:
    """Tests für Metadaten-Abfragen."""

    def test_get_projects_counts_pending(self, isolated_client: TaskwarriorClient):
        isolated_client.add_task("A", project="Arbeit.Bericht")
        isolated_client.add_task("B", project="Arbeit.Bericht")
        isolated_client.add_task("C", project="Privat")
        assert isolated_client.get_projects() == [
            {"project": "Arbeit.Bericht", "pending": 2},
            {"project": "Privat", "pending": 1},
        ]

    def test_get_tags_counts_pending(self, isolated_client: TaskwarriorClient):
        isolated_client.add_task("A", tags=["home", "x"])
        isolated_client.add_task("B", tags=["home"])
        assert isolated_client.get_tags() == [
            {"tag": "home", "pending": 2},
            {"tag": "x", "pending": 1},
        ]

    def test_get_stats_is_dict(self, isolated_client: TaskwarriorClient):
        isolated_client.add_task("A")
        stats = isolated_client.get_stats()
        assert stats["Pending"] == "1"


@requires_taskwarrior
class TestVersionDetection:
    """Tests für Versions-Erkennung."""

    def test_client_detects_version(self, isolated_client: TaskwarriorClient):
        assert isolated_client.version != ""
        assert isolated_client.major_version >= 3
