"""Integration-Tests für die erweiterten Werkzeuge (v0.2).

Echte Taskwarrior-Installation, isolierte Umgebung, Sync nur in ein lokales
Verzeichnis (rich_client). Echte Daten und der echte Server bleiben unberührt.
"""

import pytest

from taskwarrior_mcp.taskwarrior import TaskwarriorClient, TaskwarriorError
from tests.conftest import requires_taskwarrior


@requires_taskwarrior
class TestAnnotationsAndText:
    def test_annotate_and_denotate(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Mit Notiz")["uuid"]
        task = isolated_client.annotate_task(uuid, "Link https://example.org/?a=1 due:tomorrow")
        assert [a["description"] for a in task["annotations"]] == [
            "Link https://example.org/?a=1 due:tomorrow"
        ]
        assert "due" not in task  # Text in der Annotation wird nicht als Attribut gelesen
        task = isolated_client.denotate_task(uuid, "Link https://example.org/?a=1 due:tomorrow")
        assert not task.get("annotations")

    def test_denotate_unknown_text_raises(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Ohne Notiz")["uuid"]
        with pytest.raises(TaskwarriorError, match="Keine Annotation"):
            isolated_client.denotate_task(uuid, "gibt es nicht")

    def test_append_and_prepend(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Mitte")["uuid"]
        isolated_client.append_task(uuid, "Ende")
        assert isolated_client.prepend_task(uuid, "Anfang")["description"] == "Anfang Mitte Ende"


@requires_taskwarrior
class TestDependencies:
    def test_add_with_depends_blocks(self, isolated_client: TaskwarriorClient):
        first = isolated_client.add_task("Zuerst")["uuid"]
        second = isolated_client.add_task("Danach", depends=[first])
        assert second["depends"] == [first]
        blocked = isolated_client.export_tasks(["+BLOCKED"])
        assert [t["uuid"] for t in blocked] == [second["uuid"]]

    def test_depends_add_merges_and_resolves_prefix(self, isolated_client: TaskwarriorClient):
        a = isolated_client.add_task("A")["uuid"]
        b = isolated_client.add_task("B")["uuid"]
        c = isolated_client.add_task("C")["uuid"]
        isolated_client.modify_task(c, depends_add=[a])
        task = isolated_client.modify_task(c, depends_add=[b[:8], a])
        assert sorted(task["depends"]) == sorted([a, b])

    def test_depends_remove(self, isolated_client: TaskwarriorClient):
        a = isolated_client.add_task("A")["uuid"]
        b = isolated_client.add_task("B")["uuid"]
        c = isolated_client.add_task("C", depends=[a, b])["uuid"]
        assert isolated_client.modify_task(c, depends_remove=[a])["depends"] == [b]


@requires_taskwarrior
class TestMoreAttributesAndCommands:
    def test_until(self, isolated_client: TaskwarriorClient):
        assert "until" in isolated_client.add_task("Verfällt", until="tomorrow")

    def test_uda_set_and_clear(self, rich_client: TaskwarriorClient):
        uuid = rich_client.add_task("Schätzen", udas={"estimate": "3"})["uuid"]
        assert rich_client.get_task(uuid)["estimate"] == 3
        assert "estimate" not in rich_client.modify_task(uuid, udas={"estimate": ""})

    def test_unknown_uda_rejected(self, rich_client: TaskwarriorClient):
        with pytest.raises(TaskwarriorError, match="Unbekannte UDA"):
            rich_client.add_task("X", udas={"gibtsnicht": "1"})
        assert rich_client.export_tasks(["status:pending"]) == []

    def test_log_returns_completed(self, isolated_client: TaskwarriorClient):
        task = isolated_client.log_task("Schon erledigt", project="Nachtrag")
        assert task["status"] == "completed"
        assert task["project"] == "Nachtrag"

    def test_duplicate_with_override(self, isolated_client: TaskwarriorClient):
        source = isolated_client.add_task("Vorlage", project="A")
        copy = isolated_client.duplicate_task(source["uuid"], project="B")
        assert copy["uuid"] != source["uuid"]
        assert (copy["description"], copy["project"]) == ("Vorlage", "B")

    def test_info_count_calc(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Info-Task")["uuid"]
        assert "Info-Task" in isolated_client.info(uuid)
        assert isolated_client.count(["status:pending"]) == 1
        assert isolated_client.calc("2026-01-01 + 1d").startswith("2026-01-02")

    def test_info_unknown_raises(self, isolated_client: TaskwarriorClient):
        with pytest.raises(TaskwarriorError):
            isolated_client.info("00000000-0000-0000-0000-000000000000")

    def test_report_allowed_and_rejected(self, isolated_client: TaskwarriorClient):
        isolated_client.add_task("Im Bericht", project="Bericht")
        assert "Bericht" in isolated_client.report("summary")
        with pytest.raises(TaskwarriorError, match="nicht erlaubter Bericht"):
            isolated_client.report("purge")

    def test_report_has_no_escape_codes(self, isolated_client: TaskwarriorClient):
        # Taskwarrior unterstreicht Überschriften auch bei rc.color=off
        isolated_client.add_task("Ohne Steuerzeichen", project="Bericht")
        for name in ("summary", "next", "history.monthly"):
            assert "\x1b" not in isolated_client.report(name), name

    def test_list_report_has_column_headers(self, isolated_client: TaskwarriorClient):
        # rc.verbose=nothing unterdrückt sonst die Spaltenköpfe
        isolated_client.add_task("Mit Spaltenkopf")
        assert "Description" in isolated_client.report("next")

    def test_report_width(self, isolated_client: TaskwarriorClient):
        isolated_client.add_task("Schmaler Bericht")
        lines = isolated_client.report("ghistory.monthly", width=60).splitlines()
        assert max(len(line) for line in lines) <= 60


@requires_taskwarrior
class TestConfigAndContexts:
    def test_secret_is_masked(self, rich_client: TaskwarriorClient):
        config = rich_client.get_config("sync")
        assert config["sync.encryption_secret"] == "***"
        assert "geheim-nicht-zeigen" not in str(rich_client.get_config())

    def test_udas_listed(self, rich_client: TaskwarriorClient):
        assert "estimate" in rich_client.get_udas()

    def test_contexts_set_and_clear(self, rich_client: TaskwarriorClient):
        names = {c["name"]: c for c in rich_client.get_contexts()}
        assert names["arbeit"]["read"] == "project:Arbeit"
        assert not any(c["active"] for c in names.values())
        active = {c["name"] for c in rich_client.set_context("arbeit") if c["active"]}
        assert active == {"arbeit"}
        assert not any(c["active"] for c in rich_client.set_context("none"))

    def test_unknown_context_rejected(self, rich_client: TaskwarriorClient):
        with pytest.raises(TaskwarriorError, match="nicht definiert"):
            rich_client.set_context("gibtsnicht")


@requires_taskwarrior
class TestUndoAndSync:
    def test_undo_preview_changes_nothing(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Bleibt")["uuid"]
        preview = isolated_client.undo(confirm=False)
        assert preview["possible"] and preview["preview"] and not preview["undone"]
        assert uuid in preview["operations"]
        assert isolated_client.get_task(uuid)["status"] == "pending"

    def test_undo_reverts_last_change(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Notiz zurück")["uuid"]
        isolated_client.annotate_task(uuid, "weg damit")
        result = isolated_client.undo(confirm=True)
        assert result["undone"]
        assert not isolated_client.get_task(uuid).get("annotations")

    def test_undo_restores_deleted(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Versehentlich gelöscht")["uuid"]
        isolated_client.delete_task(uuid)
        isolated_client.undo(confirm=True)
        assert isolated_client.get_task(uuid)["status"] == "pending"

    def test_nothing_to_undo_after_sync(self, rich_client: TaskwarriorClient):
        rich_client.add_task("Vor dem Sync")
        rich_client.sync()
        result = rich_client.undo(confirm=True)
        assert not result["possible"] and not result["undone"]
        assert len(rich_client.export_tasks(["status:pending"])) == 1

    def test_sync_without_config_raises(self, isolated_client: TaskwarriorClient):
        with pytest.raises(TaskwarriorError, match="sync"):
            isolated_client.sync()


@requires_taskwarrior
class TestPurgeAndImport:
    def test_purge_preview_then_confirm(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Endgültig weg")["uuid"]
        isolated_client.delete_task(uuid)
        preview = isolated_client.purge([uuid], confirm=False)
        assert preview["tasks"] == [{"uuid": uuid, "description": "Endgültig weg"}]
        assert isolated_client.export_tasks([uuid])  # noch da
        isolated_client.purge([uuid], confirm=True)
        assert isolated_client.export_tasks([uuid]) == []

    def test_purge_rejects_pending(self, isolated_client: TaskwarriorClient):
        uuid = isolated_client.add_task("Noch offen")["uuid"]
        with pytest.raises(TaskwarriorError, match="Nicht gelöscht"):
            isolated_client.purge([uuid], confirm=True)
        assert isolated_client.get_task(uuid)["status"] == "pending"

    def test_import_preview_then_confirm(self, isolated_client: TaskwarriorClient):
        existing = isolated_client.add_task("Alt")
        tasks = [
            {"description": "Neu importiert", "status": "pending", "entry": "20261222T100000Z"},
            {**existing, "description": "Überschrieben"},
        ]
        preview = isolated_client.import_tasks(tasks, confirm=False)
        assert (preview["new"], preview["overwrite"]) == (1, [existing["uuid"]])
        assert isolated_client.get_task(existing["uuid"])["description"] == "Alt"
        isolated_client.import_tasks(tasks, confirm=True)
        descriptions = {t["description"] for t in isolated_client.export_tasks(["status:pending"])}
        assert descriptions == {"Neu importiert", "Überschrieben"}
