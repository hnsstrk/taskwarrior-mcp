"""MCP-Server für Taskwarrior 3.x — registriert alle Tools."""

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ValidationError

from taskwarrior_mcp.changelog import ChangeLog, plan_revert, snapshot
from taskwarrior_mcp.config import Settings
from taskwarrior_mcp.models import (
    CalcInput,
    FilterInput,
    ImportInput,
    NameInput,
    PurgeInput,
    TaskAddInput,
    TaskListInput,
    TaskModifyInput,
    TextInput,
    UUIDInput,
)
from taskwarrior_mcp.taskwarrior import TaskwarriorClient, TaskwarriorError

# Logging-Setup: KEIN print() — stdio ist für MCP-Protokoll reserviert
logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
logger = logging.getLogger(__name__)

M = TypeVar("M", bound=BaseModel)

# Hinweise für Clients: Lesen ändert nichts; Schreiben ändert, löscht aber nicht.
READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)
# Sync spricht den Taskchampion-Server an
SYNC = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)


class SyncScheduler:
    """Synchronisiert verzögert nach der letzten Schreiboperation.

    Jede Änderung startet die Wartezeit neu. Nach einem Sync lässt sich in
    Taskwarrior 3 nichts mehr rückgängig machen; die Wartezeit ist das
    Fenster für task_undo. delay < 0 schaltet den automatischen Sync ab.
    configured=False: kein Sync-Ziel eingerichtet, Taskwarrior arbeitet nur lokal.
    """

    def __init__(self, tw: TaskwarriorClient, delay: int, configured: bool = True) -> None:
        self.tw = tw
        self.delay = delay
        self.configured = configured
        self._handle: asyncio.TimerHandle | None = None
        self.last_sync: str | None = None
        self.last_error: str | None = None

    @property
    def pending(self) -> bool:
        return self._handle is not None

    def touch(self) -> None:
        """Nach einer Änderung aufrufen."""
        if self.delay < 0 or not self.configured:
            return
        self.cancel()
        loop = asyncio.get_running_loop()
        self._handle = loop.call_later(self.delay, lambda: loop.create_task(self.run()))

    def cancel(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None

    async def run(self) -> str:
        """Synchronisiert jetzt. Fehler werden gemerkt und protokolliert, nicht geworfen."""
        self.cancel()
        try:
            output = await asyncio.to_thread(self.tw.sync)
        except TaskwarriorError as exc:
            self.last_error = str(exc)
            logger.warning("Sync fehlgeschlagen: %s", exc)
            return ""
        self.last_sync = datetime.now(UTC).isoformat(timespec="seconds")
        self.last_error = None
        return output

    def status(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "pending": self.pending,
            "delay_seconds": self.delay,
            "last_sync": self.last_sync,
            "last_error": self.last_error,
        }


@dataclass
class AppContext:
    """Hält Client, Einstellungen und Sync-Zeitgeber für die Lebensdauer des Servers."""

    tw: TaskwarriorClient
    settings: Settings
    sync: SyncScheduler
    log: ChangeLog


@asynccontextmanager
async def lifespan(server: MCPServer) -> AsyncIterator[AppContext]:
    """Initialisiert den Client; synchronisiert ausstehende Änderungen beim Beenden."""
    settings = Settings()
    logging.getLogger().setLevel(settings.log_level)
    try:
        tw = TaskwarriorClient(settings)
    except TaskwarriorError as exc:
        logger.error("Taskwarrior-Initialisierung fehlgeschlagen: %s", exc)
        raise
    logger.info("TaskwarriorClient initialisiert (TW %s)", tw.version)
    configured = tw.sync_configured()
    if not configured:
        logger.info("Kein Sync-Ziel eingerichtet; automatischer Sync aus")
    scheduler = SyncScheduler(tw, settings.sync_delay, configured)
    try:
        yield AppContext(
            tw=tw, settings=settings, sync=scheduler, log=ChangeLog(settings.change_log_path())
        )
    finally:
        if scheduler.pending:
            await scheduler.run()


mcp = MCPServer("Taskwarrior", lifespan=lifespan)


def _app(ctx: Context) -> AppContext:
    return ctx.request_context.lifespan_context


def _validate(model: type[M], **values: Any) -> M:
    """Prüft Eingaben; Fehler gehen als lesbare ToolError an das Modell."""
    try:
        return model(**values)
    except ValidationError as exc:
        messages = "; ".join(err["msg"] for err in exc.errors())
        raise ToolError(f"Ungültige Eingabe: {messages}") from exc


def _call(func: Any, *args: Any, **kwargs: Any) -> Any:
    """Führt eine Client-Methode aus; TaskwarriorError wird zur ToolError."""
    try:
        return func(*args, **kwargs)
    except TaskwarriorError as exc:
        raise ToolError(str(exc)) from exc


def _write(ctx: Context, func: Any, *args: Any, **kwargs: Any) -> Any:
    """Wie _call, startet danach die Wartezeit bis zum Sync neu."""
    result = _call(func, *args, **kwargs)
    _app(ctx).sync.touch()
    return result


_RUN_ID = re.compile(r"^[\w.:-]{1,64}$")
_MODIFIED = re.compile(r"^\d{8}T\d{6}Z$")


def _check_meta(run_id: str | None, if_modified: str | None) -> None:
    if run_id is not None and not _RUN_ID.match(run_id):
        raise ToolError("Ungültige run_id: nur Buchstaben, Ziffern und _ . : - erlaubt, höchstens 64 Zeichen")
    if if_modified is not None and not _MODIFIED.match(if_modified):
        raise ToolError(
            "Ungültiges if_modified: erwartet wird das Feld 'modified' der Task, z. B. 20261222T150000Z"
        )


def _logged(
    ctx: Context,
    op: str,
    func: Any,
    *args: Any,
    target: str | None = None,
    run_id: str | None = None,
    if_modified: str | None = None,
    **kwargs: Any,
) -> Any:
    """Schreibt wie _write und hält die Änderung im Änderungsprotokoll fest.

    target: UUID der geänderten Task (None beim Anlegen). if_modified bricht
    ohne Änderung ab, wenn die Task seit dem Lesen geändert wurde.
    """
    _check_meta(run_id, if_modified)
    app = _app(ctx)
    before = _call(app.tw.get_task, target) if target else None
    if if_modified and before is not None and before.get("modified") != if_modified:
        raise ToolError(
            f"Task {target} wurde inzwischen geändert (modified {before.get('modified')}); nichts geändert"
        )
    result = _write(ctx, func, *args, **kwargs)
    try:
        app.log.append(op, result["uuid"], before, result, run=run_id)
    except OSError as exc:
        logger.warning("Änderungsprotokoll nicht schreibbar: %s", exc)
    return result


def _filter_args(tw: TaskwarriorClient, filter_expr: str | None) -> list[str]:
    return _call(tw.split_filter, filter_expr) if filter_expr else []


_SORT_KEYS = {
    "urgency": (lambda t: -float(t.get("urgency", 0))),
    "due": (lambda t: t.get("due") or "99999999T999999Z"),
    "entry": (lambda t: t.get("entry", "")),
    "modified": (lambda t: t.get("modified", "")),
}


# ---------------------------------------------------------------------------
# Lesen
# ---------------------------------------------------------------------------


@mcp.tool(annotations=READ)
async def task_list(
    ctx: Context,
    filter_expr: str | None = None,
    project: str | None = None,
    tags: list[str] | None = None,
    status: str = "pending",
    limit: int | None = None,
    sort: str = "urgency",
    fields: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Liste Tasks mit optionalen Filtern auf.

    filter_expr unterstützt native Taskwarrior-Syntax:
      'project:Work +urgent due.before:eow'
      '+OVERDUE', '+BLOCKED', '+READY', '+ACTIVE'
      'description.contains:meeting'
    status: pending (Standard), waiting, completed, deleted, recurring (Vorlagen)
    sort: urgency (Standard, höchste zuerst wie `task next`), due, entry, modified, none
    limit: Höchstzahl der Tasks; ohne Angabe gilt TW_MCP_DEFAULT_LIMIT.
    fields: nur diese Attribute zurückgeben (uuid immer), z. B. ["description", "end"];
      spart bei vielen Tasks mit langen Notizen Platz.
    """
    if fields is not None and not all(f.replace("_", "").replace(".", "").isalnum() for f in fields):
        raise ToolError("fields: nur Attributnamen aus Buchstaben, Ziffern, _ und .")
    app = _app(ctx)
    inp = _validate(
        TaskListInput,
        filter_expr=filter_expr,
        project=project,
        tags=tags,
        status=status,
        limit=limit if limit is not None else app.settings.default_limit,
        sort=sort,
    )
    args = _filter_args(app.tw, inp.filter_expr)
    if inp.project:
        args.append(f"project:{inp.project}")
    if inp.tags:
        args.extend(f"+{t}" for t in inp.tags)
    args.append(f"status:{inp.status}")
    tasks = _call(app.tw.export_tasks, args)
    if inp.sort != "none":
        tasks.sort(key=_SORT_KEYS[inp.sort])
    tasks = tasks[: inp.limit]
    if fields is not None:
        keep = set(fields) | {"uuid"}
        tasks = [{k: v for k, v in t.items() if k in keep} for t in tasks]
    return tasks


@mcp.tool(annotations=READ)
async def task_get(ctx: Context, uuid: str) -> dict[str, Any]:
    """Gibt einen einzelnen Task per UUID zurück (vollständig oder Präfix ≥8 Zeichen)."""
    inp = _validate(UUIDInput, uuid=uuid)
    return _call(_app(ctx).tw.get_task, inp.uuid)


@mcp.tool(annotations=READ)
async def task_info(ctx: Context, uuid: str) -> str:
    """Detailansicht einer Task samt Dringlichkeits-Rechnung und Änderungsverlauf."""
    inp = _validate(UUIDInput, uuid=uuid)
    return _call(_app(ctx).tw.info, inp.uuid)


@mcp.tool(annotations=READ)
async def task_count(ctx: Context, filter_expr: str | None = None) -> int:
    """Zählt Tasks, die auf den Filter passen (z. B. 'status:pending +OVERDUE')."""
    app = _app(ctx)
    inp = _validate(FilterInput, filter_expr=filter_expr)
    return _call(app.tw.count, _filter_args(app.tw, inp.filter_expr))


@mcp.tool(annotations=READ)
async def task_projects(ctx: Context) -> list[dict[str, Any]]:
    """Projekte offener Tasks mit Anzahl, z. B. [{"project": "Arbeit.Bericht", "pending": 3}]."""
    return _call(_app(ctx).tw.get_projects)


@mcp.tool(annotations=READ)
async def task_tags(ctx: Context) -> list[dict[str, Any]]:
    """Tags offener Tasks mit Anzahl, z. B. [{"tag": "home", "pending": 5}]."""
    return _call(_app(ctx).tw.get_tags)


@mcp.tool(annotations=READ)
async def task_stats(ctx: Context) -> dict[str, str]:
    """Taskwarrior-Statistik (`task stats`) als Schlüssel-Wert-Paare."""
    return _call(_app(ctx).tw.get_stats)


@mcp.tool(annotations=READ)
async def task_calc(ctx: Context, expression: str) -> str:
    """Rechnet einen Taskwarrior-Ausdruck aus, z. B. 'eow', 'now + 2d', 'som - 1d'.

    Nützlich, um Datumsangaben wie eow oder eom vor dem Setzen zu prüfen.
    """
    inp = _validate(CalcInput, expression=expression)
    return _call(_app(ctx).tw.calc, inp.expression)


@mcp.tool(annotations=READ)
async def task_report(
    ctx: Context, name: str, filter_expr: str | None = None, width: int | None = None
) -> str:
    """Ein Taskwarrior-Bericht als Text, nur lesend.

    name: next, list, long, ls, minimal, newest, oldest, overdue, ready, blocked,
    blocking, unblocked, waiting, active, completed, recurring, all, summary,
    timesheet, calendar, history.{daily,weekly,monthly,annual},
    ghistory.{…}, burndown.{…}

    width: Breite in Zeichen (40–400), Standard 160. Grafiken füllen die Breite aus.
    """
    if width is not None and not 40 <= width <= 400:
        raise ToolError("width muss zwischen 40 und 400 liegen")
    app = _app(ctx)
    inp = _validate(FilterInput, filter_expr=filter_expr)
    return _call(app.tw.report, name, _filter_args(app.tw, inp.filter_expr), width)


@mcp.tool(annotations=READ)
async def task_config(ctx: Context, prefix: str | None = None) -> dict[str, str]:
    """Taskwarrior-Konfiguration lesen, optional nur Schlüssel mit diesem Präfix
    (z. B. 'urgency', 'uda', 'report.next', 'weekstart').

    Werte geheimer Schlüssel (Sync-Secret, client_id, Passwörter, Tokens) erscheinen als ***.
    """
    if prefix is not None and not prefix.replace(".", "").replace("_", "").replace("-", "").isalnum():
        raise ToolError(f"Ungültiges Präfix '{prefix}'")
    return _call(_app(ctx).tw.get_config, prefix)


@mcp.tool(annotations=READ)
async def task_udas(ctx: Context) -> list[str]:
    """Namen der benutzerdefinierten Attribute (UDAs). Details: task_config(prefix='uda')."""
    return _call(_app(ctx).tw.get_udas)


@mcp.tool(annotations=READ)
async def task_contexts(ctx: Context) -> list[dict[str, Any]]:
    """Definierte Kontexte mit Lese- und Schreibfilter; 'active' markiert den aktiven."""
    return _call(_app(ctx).tw.get_contexts)


@mcp.tool(annotations=READ)
async def task_sync_status(ctx: Context) -> dict[str, Any]:
    """Stand des automatischen Syncs: configured = Sync-Ziel eingerichtet (sonst nur lokal),
    pending = Änderungen warten auf den nächsten Sync (bis dahin geht task_undo),
    delay_seconds, last_sync (UTC), last_error."""
    return _app(ctx).sync.status()


# ---------------------------------------------------------------------------
# Schreiben
# ---------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def task_add(
    ctx: Context,
    description: str,
    project: str | None = None,
    priority: str | None = None,
    due: str | None = None,
    tags: list[str] | None = None,
    scheduled: str | None = None,
    wait: str | None = None,
    until: str | None = None,
    recur: str | None = None,
    depends: list[str] | None = None,
    udas: dict[str, str] | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Fügt einen neuen Task hinzu und gibt ihn mit UUID zurück.

    priority: H (Hoch), M (Mittel), L (Niedrig)
    due/scheduled/wait/until: Taskwarrior-Datumsformat (today, tomorrow, eow, eom, +2d, 2026-03-15)
    until: Verfallsdatum — danach verschwindet die Task von selbst
    recur: Wiederholungsintervall (daily, weekly, monthly, +2w, ...), braucht due
    depends: UUIDs der Tasks, die vorher erledigt sein müssen
    udas: benutzerdefinierte Attribute, z. B. {"estimate": "3"} (siehe task_udas)
    Ein aktiver Kontext mit Schreibfilter ergänzt dessen Attribute (Taskwarrior-Verhalten).
    """
    app = _app(ctx)
    inp = _validate(
        TaskAddInput, description=description, project=project, priority=priority, due=due,
        tags=tags, scheduled=scheduled, wait=wait, until=until, recur=recur,
        depends=depends, udas=udas,
    )
    return _logged(ctx, "add", app.tw.add_task, inp.description, run_id=run_id, **inp.attrs())


@mcp.tool(annotations=WRITE)
async def task_log(
    ctx: Context,
    description: str,
    project: str | None = None,
    priority: str | None = None,
    tags: list[str] | None = None,
    udas: dict[str, str] | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Trägt eine bereits erledigte Task nach (`task log`) und gibt sie zurück."""
    app = _app(ctx)
    inp = _validate(
        TaskAddInput, description=description, project=project, priority=priority,
        tags=tags, udas=udas,
    )
    return _logged(ctx, "log", app.tw.log_task, inp.description, run_id=run_id, **inp.attrs())


@mcp.tool(annotations=WRITE)
async def task_modify(
    ctx: Context,
    uuid: str,
    description: str | None = None,
    project: str | None = None,
    priority: str | None = None,
    due: str | None = None,
    scheduled: str | None = None,
    wait: str | None = None,
    until: str | None = None,
    recur: str | None = None,
    tags_add: list[str] | None = None,
    tags_remove: list[str] | None = None,
    depends_add: list[str] | None = None,
    depends_remove: list[str] | None = None,
    udas: dict[str, str] | None = None,
    run_id: str | None = None,
    if_modified: str | None = None,
) -> dict[str, Any]:
    """Ändert Attribute eines bestehenden Tasks.

    Feld leeren: leeren String übergeben, z. B. priority="" oder due="" (auch bei udas).
    None bzw. weglassen lässt das Feld unverändert.
    depends_add / depends_remove: UUIDs von Voraussetzungen hinzufügen bzw. entfernen.
    Zyklen lehnt Taskwarrior ab.
    run_id fasst Änderungen eines Auftrags zusammen (task_revert); if_modified (Feld 'modified' der Task) bricht ab, wenn sie inzwischen geändert wurde.
    """
    app = _app(ctx)
    inp = _validate(
        TaskModifyInput, uuid=uuid, description=description, project=project,
        priority=priority, due=due, scheduled=scheduled, wait=wait, until=until, recur=recur,
        tags_add=tags_add, tags_remove=tags_remove, depends_add=depends_add,
        depends_remove=depends_remove, udas=udas,
    )
    return _logged(
        ctx, "modify", app.tw.modify_task, inp.uuid,
        target=inp.uuid, run_id=run_id, if_modified=if_modified, **inp.attrs(),
    )


@mcp.tool(annotations=WRITE)
async def task_duplicate(
    ctx: Context,
    uuid: str,
    description: str | None = None,
    project: str | None = None,
    priority: str | None = None,
    due: str | None = None,
    scheduled: str | None = None,
    wait: str | None = None,
    until: str | None = None,
    tags_add: list[str] | None = None,
    tags_remove: list[str] | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Kopiert eine Task als neue Task, optional mit geänderten Attributen; gibt die Kopie zurück."""
    app = _app(ctx)
    inp = _validate(
        TaskModifyInput, uuid=uuid, description=description, project=project,
        priority=priority, due=due, scheduled=scheduled, wait=wait, until=until,
        tags_add=tags_add, tags_remove=tags_remove,
    )
    return _logged(ctx, "duplicate", app.tw.duplicate_task, inp.uuid, run_id=run_id, **inp.attrs())


@mcp.tool(annotations=WRITE)
async def task_annotate(
    ctx: Context, uuid: str, text: str, run_id: str | None = None, if_modified: str | None = None
) -> dict[str, Any]:
    """Hängt eine Annotation (Notiz mit Zeitstempel) an eine Task an."""
    inp = _validate(TextInput, uuid=uuid, text=text)
    return _logged(
        ctx, "annotate", _app(ctx).tw.annotate_task, inp.uuid, inp.text,
        target=inp.uuid, run_id=run_id, if_modified=if_modified,
    )


@mcp.tool(annotations=WRITE)
async def task_denotate(
    ctx: Context, uuid: str, text: str, run_id: str | None = None, if_modified: str | None = None
) -> dict[str, Any]:
    """Entfernt die Annotation mit genau diesem Text von einer Task."""
    inp = _validate(TextInput, uuid=uuid, text=text)
    return _logged(
        ctx, "denotate", _app(ctx).tw.denotate_task, inp.uuid, inp.text,
        target=inp.uuid, run_id=run_id, if_modified=if_modified,
    )


@mcp.tool(annotations=WRITE)
async def task_append(
    ctx: Context, uuid: str, text: str, run_id: str | None = None, if_modified: str | None = None
) -> dict[str, Any]:
    """Hängt Text an die Beschreibung einer Task an."""
    inp = _validate(TextInput, uuid=uuid, text=text)
    return _logged(
        ctx, "append", _app(ctx).tw.append_task, inp.uuid, inp.text,
        target=inp.uuid, run_id=run_id, if_modified=if_modified,
    )


@mcp.tool(annotations=WRITE)
async def task_prepend(
    ctx: Context, uuid: str, text: str, run_id: str | None = None, if_modified: str | None = None
) -> dict[str, Any]:
    """Stellt Text vor die Beschreibung einer Task."""
    inp = _validate(TextInput, uuid=uuid, text=text)
    return _logged(
        ctx, "prepend", _app(ctx).tw.prepend_task, inp.uuid, inp.text,
        target=inp.uuid, run_id=run_id, if_modified=if_modified,
    )


@mcp.tool(annotations=WRITE)
async def task_done(
    ctx: Context, uuid: str, run_id: str | None = None, if_modified: str | None = None
) -> dict[str, Any]:
    """Markiert einen Task als erledigt und gibt ihn mit Status 'completed' zurück.

    Fehler, wenn die UUID unbekannt oder der Task nicht offen ist.
    """
    inp = _validate(UUIDInput, uuid=uuid)
    return _logged(
        ctx, "done", _app(ctx).tw.complete_task, inp.uuid,
        target=inp.uuid, run_id=run_id, if_modified=if_modified,
    )


@mcp.tool(annotations=DESTRUCTIVE)
async def task_delete(
    ctx: Context, uuid: str, run_id: str | None = None, if_modified: str | None = None
) -> dict[str, Any]:
    """Löscht einen Task (Status 'deleted') und gibt ihn zurück.

    Zurücknehmen: task_reopen oder task_revert, auch nach dem Sync. Vorher beim Benutzer bestätigen lassen.
    """
    inp = _validate(UUIDInput, uuid=uuid)
    return _logged(
        ctx, "delete", _app(ctx).tw.delete_task, inp.uuid,
        target=inp.uuid, run_id=run_id, if_modified=if_modified,
    )


@mcp.tool(annotations=WRITE)
async def task_start(
    ctx: Context, uuid: str, run_id: str | None = None, if_modified: str | None = None
) -> dict[str, Any]:
    """Startet die Zeiterfassung für einen Task (setzt ihn auf 'active')."""
    inp = _validate(UUIDInput, uuid=uuid)
    return _logged(
        ctx, "start", _app(ctx).tw.start_task, inp.uuid,
        target=inp.uuid, run_id=run_id, if_modified=if_modified,
    )


@mcp.tool(annotations=WRITE)
async def task_stop(
    ctx: Context, uuid: str, run_id: str | None = None, if_modified: str | None = None
) -> dict[str, Any]:
    """Stoppt die Zeiterfassung für einen aktiven Task."""
    inp = _validate(UUIDInput, uuid=uuid)
    return _logged(
        ctx, "stop", _app(ctx).tw.stop_task, inp.uuid,
        target=inp.uuid, run_id=run_id, if_modified=if_modified,
    )


@mcp.tool(annotations=WRITE)
async def task_reopen(
    ctx: Context, uuid: str, run_id: str | None = None, if_modified: str | None = None
) -> dict[str, Any]:
    """Öffnet eine erledigte oder gelöschte Task wieder (Status zurück auf 'pending').

    Geht auch nach dem Sync, anders als task_undo.
    """
    inp = _validate(UUIDInput, uuid=uuid)
    return _logged(
        ctx, "reopen", _app(ctx).tw.reopen_task, inp.uuid,
        target=inp.uuid, run_id=run_id, if_modified=if_modified,
    )


@mcp.tool(annotations=READ)
async def task_changes(
    ctx: Context, run_id: str | None = None, since_id: int | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    """Änderungsprotokoll dieses Servers, neueste zuerst.

    Jeder Eintrag: id, ts, run, op, uuid, description, changes ({feld: [alt, neu]}),
    reverts (Nummer der zurückgenommenen Änderung) und reverted_by.
    Erfasst sind nur Änderungen über diesen Server, nicht solche aus dem Terminal.
    run_id filtert auf einen Auftrag, since_id liefert nur neuere Einträge.
    """
    _check_meta(run_id, None)
    if not 1 <= limit <= 1000:
        raise ToolError("limit muss zwischen 1 und 1000 liegen")
    return _app(ctx).log.summary(run=run_id, since_id=since_id, limit=limit)


def _revert_step(tw: TaskwarriorClient, step: dict[str, Any]) -> dict[str, Any]:
    action, uuid, args = step["action"], step["uuid"], step["args"]
    if action == "modify":
        return tw.modify_task(uuid, **args)
    if action in ("annotate", "denotate"):
        return getattr(tw, f"{action}_task")(uuid, args["text"])
    simple = {
        "delete": tw.delete_task, "reopen": tw.reopen_task, "done": tw.complete_task,
        "start": tw.start_task, "stop": tw.stop_task,
    }
    return simple[action](uuid)


@mcp.tool(annotations=DESTRUCTIVE)
async def task_revert(
    ctx: Context,
    run_id: str | None = None,
    change_ids: list[int] | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Nimmt protokollierte Änderungen gezielt zurück — auch nach dem Sync.

    Genau eines angeben: run_id (alle Änderungen eines Auftrags) oder change_ids
    (Nummern aus task_changes). Zweistufig: ohne confirm kommt der Plan
    ('steps', 'conflicts'), mit confirm=true wird er ausgeführt.
    Gegenbuchung: Änderung → alte Werte, Anlegen → löschen, Erledigen/Löschen →
    wieder öffnen, Notiz → entfernen. Felder, die inzwischen anders geändert
    wurden, bleiben unangetastet und stehen in 'conflicts'.
    Die Rücknahme selbst wird mit run 'revert' protokolliert.
    """
    app = _app(ctx)
    if (run_id is None) == (change_ids is None):
        raise ToolError("Genau eines angeben: run_id oder change_ids")
    _check_meta(run_id, None)
    entries = app.log.entries()
    if run_id is not None:
        chosen = [e for e in entries if e.get("run") == run_id]
    else:
        wanted = set(change_ids or [])
        chosen = [e for e in entries if e["id"] in wanted]
        missing = wanted - {e["id"] for e in chosen}
        if missing:
            raise ToolError(f"Unbekannte Änderungsnummer(n): {', '.join(map(str, sorted(missing)))}")
    already = {e["reverts"] for e in entries if e.get("reverts")}
    chosen = [e for e in reversed(chosen) if e["id"] not in already]
    if not chosen:
        return {"steps": [], "conflicts": [], "failed": [], "reverted": False,
                "message": "Nichts zurückzunehmen"}

    current: dict[str, dict[str, Any] | None] = {}
    for uuid in {e["uuid"] for e in chosen}:
        try:
            current[uuid] = snapshot(app.tw.get_task(uuid))
        except TaskwarriorError:
            current[uuid] = None
    steps, conflicts = plan_revert(chosen, current)
    if not confirm:
        return {"steps": steps, "conflicts": conflicts, "failed": [], "reverted": False}

    done: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for step in steps:
        try:
            before = app.tw.get_task(step["uuid"])
            after = _revert_step(app.tw, step)
        except TaskwarriorError as exc:
            failed.append({**step, "error": str(exc)})
            continue
        done.append(step)
        try:
            app.log.append(step["action"], step["uuid"], before, after, run="revert",
                           reverts=step["change_id"])
        except OSError as exc:
            logger.warning("Änderungsprotokoll nicht schreibbar: %s", exc)
    if done:
        app.sync.touch()
    return {"steps": done, "conflicts": conflicts, "failed": failed, "reverted": bool(done)}


@mcp.tool(annotations=WRITE)
async def task_context_set(ctx: Context, name: str) -> list[dict[str, Any]]:
    """Aktiviert einen definierten Kontext oder hebt ihn mit name='none' auf.

    Ändert die Taskwarrior-Konfiguration (Schlüssel `context`) und wirkt damit auch im Terminal.
    """
    inp = _validate(NameInput, name=name)
    return _call(_app(ctx).tw.set_context, inp.name)


@mcp.tool(annotations=DESTRUCTIVE)
async def task_undo(ctx: Context, confirm: bool = False) -> dict[str, Any]:
    """Nimmt die LETZTE Änderung im gesamten Bestand zurück — auch eine aus dem Terminal.

    Zweistufig: erst ohne confirm aufrufen und dem Benutzer 'operations' zeigen,
    dann mit confirm=true ausführen. Nach einem Sync gibt es nichts mehr
    zurückzunehmen ('possible': false).
    """
    app = _app(ctx)
    result = _call(app.tw.undo, confirm)
    if result["undone"]:
        app.sync.touch()
    return result


@mcp.tool(annotations=DESTRUCTIVE)
async def task_purge(ctx: Context, uuids: list[str], confirm: bool = False) -> dict[str, Any]:
    """Entfernt GELÖSCHTE Tasks endgültig, auch auf allen synchronisierten Geräten.

    Nicht rückgängig zu machen. Zweistufig: ohne confirm nur die Auswahl zeigen,
    mit confirm=true ausführen. Tasks, die nicht gelöscht sind, werden abgelehnt.
    """
    app = _app(ctx)
    inp = _validate(PurgeInput, uuids=uuids)
    result = _call(app.tw.purge, inp.uuids, confirm)
    if confirm:
        app.sync.touch()
    return result


@mcp.tool(annotations=DESTRUCTIVE)
async def task_import(
    ctx: Context, tasks: list[dict[str, Any]], confirm: bool = False
) -> dict[str, Any]:
    """Spielt Tasks im JSON-Format von `task export` ein.

    Eine Task mit vorhandener UUID wird überschrieben. Zweistufig: ohne confirm
    nur zählen (new, overwrite), mit confirm=true einspielen.
    """
    app = _app(ctx)
    inp = _validate(ImportInput, tasks=tasks)
    result = _call(app.tw.import_tasks, inp.tasks, confirm)
    if confirm:
        app.sync.touch()
    return result


@mcp.tool(annotations=SYNC)
async def task_sync(ctx: Context) -> dict[str, Any]:
    """Synchronisiert sofort mit dem Taskchampion-Sync-Server.

    Danach lässt sich nichts mehr rückgängig machen. Normalerweise unnötig:
    der Server synchronisiert TW_MCP_SYNC_DELAY Sekunden nach der letzten Änderung.
    """
    app = _app(ctx)
    if not app.sync.configured:
        raise ToolError(
            "Kein Sync eingerichtet: Taskwarrior arbeitet nur lokal. "
            "Ein Sync-Ziel wird in der Taskwarrior-Konfiguration gesetzt (siehe task-sync(5))."
        )
    output = await app.sync.run()
    if app.sync.last_error:
        raise ToolError(f"Sync fehlgeschlagen: {app.sync.last_error}")
    return {"output": output, **app.sync.status()}
