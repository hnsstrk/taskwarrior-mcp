"""MCP-Server für Taskwarrior 3.x — registriert alle Tools."""

import asyncio
import logging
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
    """

    def __init__(self, tw: TaskwarriorClient, delay: int) -> None:
        self.tw = tw
        self.delay = delay
        self._handle: asyncio.TimerHandle | None = None
        self.last_sync: str | None = None
        self.last_error: str | None = None

    @property
    def pending(self) -> bool:
        return self._handle is not None

    def touch(self) -> None:
        """Nach einer Änderung aufrufen."""
        if self.delay < 0:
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
    scheduler = SyncScheduler(tw, settings.sync_delay)
    try:
        yield AppContext(tw=tw, settings=settings, sync=scheduler)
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
) -> list[dict[str, Any]]:
    """Liste Tasks mit optionalen Filtern auf.

    filter_expr unterstützt native Taskwarrior-Syntax:
      'project:Work +urgent due.before:eow'
      '+OVERDUE', '+BLOCKED', '+READY', '+ACTIVE'
      'description.contains:meeting'
    status: pending (Standard), waiting, completed, deleted, recurring (Vorlagen)
    sort: urgency (Standard, höchste zuerst wie `task next`), due, entry, modified, none
    limit: Höchstzahl der Tasks; ohne Angabe gilt TW_MCP_DEFAULT_LIMIT.
    """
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
    return tasks[: inp.limit]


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
async def task_report(ctx: Context, name: str, filter_expr: str | None = None) -> str:
    """Ein Taskwarrior-Bericht als Text, nur lesend.

    name: next, list, long, ls, minimal, newest, oldest, overdue, ready, blocked,
    blocking, unblocked, waiting, active, completed, recurring, all, summary,
    timesheet, calendar, history.{daily,weekly,monthly,annual},
    ghistory.{…}, burndown.{…}
    """
    app = _app(ctx)
    inp = _validate(FilterInput, filter_expr=filter_expr)
    return _call(app.tw.report, name, _filter_args(app.tw, inp.filter_expr))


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
    """Stand des automatischen Syncs: pending = Änderungen warten auf den nächsten Sync
    (bis dahin geht task_undo), delay_seconds, last_sync (UTC), last_error."""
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
    return _write(ctx, app.tw.add_task, inp.description, **inp.attrs())


@mcp.tool(annotations=WRITE)
async def task_log(
    ctx: Context,
    description: str,
    project: str | None = None,
    priority: str | None = None,
    tags: list[str] | None = None,
    udas: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Trägt eine bereits erledigte Task nach (`task log`) und gibt sie zurück."""
    app = _app(ctx)
    inp = _validate(
        TaskAddInput, description=description, project=project, priority=priority,
        tags=tags, udas=udas,
    )
    return _write(ctx, app.tw.log_task, inp.description, **inp.attrs())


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
) -> dict[str, Any]:
    """Ändert Attribute eines bestehenden Tasks.

    Feld leeren: leeren String übergeben, z. B. priority="" oder due="" (auch bei udas).
    None bzw. weglassen lässt das Feld unverändert.
    depends_add / depends_remove: UUIDs von Voraussetzungen hinzufügen bzw. entfernen.
    Zyklen lehnt Taskwarrior ab.
    """
    app = _app(ctx)
    inp = _validate(
        TaskModifyInput, uuid=uuid, description=description, project=project,
        priority=priority, due=due, scheduled=scheduled, wait=wait, until=until, recur=recur,
        tags_add=tags_add, tags_remove=tags_remove, depends_add=depends_add,
        depends_remove=depends_remove, udas=udas,
    )
    return _write(ctx, app.tw.modify_task, inp.uuid, **inp.attrs())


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
) -> dict[str, Any]:
    """Kopiert eine Task als neue Task, optional mit geänderten Attributen; gibt die Kopie zurück."""
    app = _app(ctx)
    inp = _validate(
        TaskModifyInput, uuid=uuid, description=description, project=project,
        priority=priority, due=due, scheduled=scheduled, wait=wait, until=until,
        tags_add=tags_add, tags_remove=tags_remove,
    )
    return _write(ctx, app.tw.duplicate_task, inp.uuid, **inp.attrs())


@mcp.tool(annotations=WRITE)
async def task_annotate(ctx: Context, uuid: str, text: str) -> dict[str, Any]:
    """Hängt eine Annotation (Notiz mit Zeitstempel) an eine Task an."""
    inp = _validate(TextInput, uuid=uuid, text=text)
    return _write(ctx, _app(ctx).tw.annotate_task, inp.uuid, inp.text)


@mcp.tool(annotations=WRITE)
async def task_denotate(ctx: Context, uuid: str, text: str) -> dict[str, Any]:
    """Entfernt die Annotation mit genau diesem Text von einer Task."""
    inp = _validate(TextInput, uuid=uuid, text=text)
    return _write(ctx, _app(ctx).tw.denotate_task, inp.uuid, inp.text)


@mcp.tool(annotations=WRITE)
async def task_append(ctx: Context, uuid: str, text: str) -> dict[str, Any]:
    """Hängt Text an die Beschreibung einer Task an."""
    inp = _validate(TextInput, uuid=uuid, text=text)
    return _write(ctx, _app(ctx).tw.append_task, inp.uuid, inp.text)


@mcp.tool(annotations=WRITE)
async def task_prepend(ctx: Context, uuid: str, text: str) -> dict[str, Any]:
    """Stellt Text vor die Beschreibung einer Task."""
    inp = _validate(TextInput, uuid=uuid, text=text)
    return _write(ctx, _app(ctx).tw.prepend_task, inp.uuid, inp.text)


@mcp.tool(annotations=WRITE)
async def task_done(ctx: Context, uuid: str) -> dict[str, Any]:
    """Markiert einen Task als erledigt und gibt ihn mit Status 'completed' zurück.

    Fehler, wenn die UUID unbekannt oder der Task nicht offen ist.
    """
    inp = _validate(UUIDInput, uuid=uuid)
    return _write(ctx, _app(ctx).tw.complete_task, inp.uuid)


@mcp.tool(annotations=DESTRUCTIVE)
async def task_delete(ctx: Context, uuid: str) -> dict[str, Any]:
    """Löscht einen Task (Status 'deleted') und gibt ihn zurück.

    Bis zum nächsten Sync mit task_undo zurückzunehmen. Vorher beim Benutzer bestätigen lassen.
    """
    inp = _validate(UUIDInput, uuid=uuid)
    return _write(ctx, _app(ctx).tw.delete_task, inp.uuid)


@mcp.tool(annotations=WRITE)
async def task_start(ctx: Context, uuid: str) -> dict[str, Any]:
    """Startet die Zeiterfassung für einen Task (setzt ihn auf 'active')."""
    inp = _validate(UUIDInput, uuid=uuid)
    return _write(ctx, _app(ctx).tw.start_task, inp.uuid)


@mcp.tool(annotations=WRITE)
async def task_stop(ctx: Context, uuid: str) -> dict[str, Any]:
    """Stoppt die Zeiterfassung für einen aktiven Task."""
    inp = _validate(UUIDInput, uuid=uuid)
    return _write(ctx, _app(ctx).tw.stop_task, inp.uuid)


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
    output = await app.sync.run()
    if app.sync.last_error:
        raise ToolError(f"Sync fehlgeschlagen: {app.sync.last_error}")
    return {"output": output, **app.sync.status()}
