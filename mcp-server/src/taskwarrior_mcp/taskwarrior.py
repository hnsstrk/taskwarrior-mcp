"""CLI-Wrapper für Taskwarrior 3.x — kapselt alle subprocess-Aufrufe."""

import json
import logging
import re
import shlex
import shutil
import subprocess
import threading
from typing import Any

from taskwarrior_mcp.config import Settings

logger = logging.getLogger(__name__)


class TaskwarriorError(Exception):
    """Fehler bei der Taskwarrior-Ausführung."""


# Konfigurationsschlüssel, deren Werte nie herausgegeben werden
_SECRET_KEY = re.compile(
    r"(secret|password|passwd|token|credential|client_id|private|api[._-]?key)",
    re.IGNORECASE,
)

# Berichte, die task_report als Text liefern darf (nur lesend)
REPORTS = frozenset({
    "next", "list", "long", "ls", "minimal", "newest", "oldest", "overdue",
    "ready", "blocked", "blocking", "unblocked", "waiting", "active",
    "completed", "recurring", "all", "summary", "timesheet", "calendar",
    "history.daily", "history.weekly", "history.monthly", "history.annual",
    "ghistory.daily", "ghistory.weekly", "ghistory.monthly", "ghistory.annual",
    "burndown.daily", "burndown.weekly", "burndown.monthly", "burndown.annual",
})


class TaskwarriorClient:
    """Wrapper um die Taskwarrior-CLI (ab Version 3).

    Alle subprocess-Aufrufe nutzen shell=False mit Liste als Argumente.
    Exit-Code 1 bedeutet "keine Ergebnisse" und ist kein Fehler.
    Nur Exit-Code ≥2 ist ein tatsächlicher Fehler.
    Aufrufe laufen nacheinander (Lock), damit ein Sync im Hintergrund nicht
    gleichzeitig mit einer Änderung auf die Datenbank zugreift.
    """

    STANDARD_OVERRIDES = (
        "rc.verbose=nothing",
        "rc.bulk=0",
        "rc.json.array=on",
        "rc.color=off",
        # Überschriften sonst trotz color=off mit ANSI-Unterstreichung
        "rc.fontunderline=off",
        "rc.detection=off",
        "rc.defaultwidth=160",
        # Keine abgekürzten Befehle: sonst wird ein Filterwort wie "del" zu "delete"
        "rc.abbreviation.minimum=100",
    )

    # Befehle, die im Filter nie vorkommen dürfen — auch falls "_commands" versagt
    _ALWAYS_BLOCKED = frozenset({
        "add", "annotate", "append", "config", "context", "delete", "denotate",
        "done", "duplicate", "edit", "execute", "import", "log", "modify",
        "prepend", "purge", "start", "stop", "synchronize", "sync", "undo",
    })

    def __init__(self, settings: Settings) -> None:
        self.task_bin = settings.task_binary
        self.data_location = settings.task_data
        self.taskrc = settings.taskrc
        self.timeout = settings.command_timeout
        self._lock = threading.Lock()
        self._verify_installation()
        self.commands = self._ALWAYS_BLOCKED | self._load_commands()

    # ------------------------------------------------------------------
    # Ausführung
    # ------------------------------------------------------------------

    def _verify_installation(self) -> None:
        """Prüft, ob Taskwarrior ≥3 installiert ist, und merkt sich die Version."""
        if not shutil.which(self.task_bin):
            raise TaskwarriorError(f"'{self.task_bin}' not found in PATH")
        # Für --version keine STANDARD_OVERRIDES nutzen
        result = subprocess.run(
            [self.task_bin, "--version"],
            capture_output=True,
            text=True,
            timeout=self.timeout,
            shell=False,
            check=False,
        )
        self.version = result.stdout.strip()
        try:
            self.major_version = int(self.version.split(".")[0])
        except (ValueError, IndexError):
            self.major_version = 0
        if self.major_version < 3:
            raise TaskwarriorError(
                f"Taskwarrior 3.x wird benötigt, gefunden: '{self.version or 'unbekannt'}'"
            )
        logger.info("Taskwarrior %s gefunden", self.version)

    def _load_commands(self) -> frozenset[str]:
        """Liest alle Befehlsnamen der installierten Taskwarrior-Version."""
        try:
            raw = self._run(["_commands"])
        except TaskwarriorError as exc:
            logger.warning("Befehlsliste nicht lesbar, nur feste Sperrliste aktiv: %s", exc)
            return frozenset()
        return frozenset(line.strip().lower() for line in raw.splitlines() if line.strip())

    def _build_command(self, args: list[str], confirm: bool = False) -> list[str]:
        """Baut den vollständigen Befehl mit Overrides auf.

        confirm=True lässt Taskwarrior nachfragen; ohne Eingabe auf stdin lehnt
        es dann selbst ab. So entstehen die Vorschauen von undo und purge.
        """
        cmd = [self.task_bin]
        if self.taskrc:
            cmd.append(f"rc:{self.taskrc}")
        if self.data_location:
            cmd.append(f"rc.data.location={self.data_location}")
        cmd.extend(self.STANDARD_OVERRIDES)
        cmd.append("rc.confirmation=yes" if confirm else "rc.confirmation=no")
        cmd.extend(args)
        return cmd

    def _run(
        self,
        args: list[str],
        require_match: bool = False,
        stdin: str | None = None,
        confirm: bool = False,
    ) -> str:
        """Führt einen Taskwarrior-Befehl aus und gibt stdout zurück.

        WICHTIG: shell=False ist Pflicht. Niemals shell=True verwenden.
        Exit-Code 1 = "no matching tasks" — bei Abfragen kein Fehler.
        Nur Exit-Code ≥2 ist ein tatsächlicher Fehler.

        require_match=True gilt für Änderungen an einer bestimmten Task: Dort
        heißt Exit-Code 1, dass nichts geändert wurde (UUID unbekannt, Task
        schon erledigt o. ä.). Das wird als Fehler gemeldet statt still
        verschluckt.
        """
        cmd = self._build_command(args, confirm=confirm)
        logger.debug("Ausführen: %s", cmd)
        try:
            with self._lock:
                result = subprocess.run(
                    cmd,
                    input=stdin if stdin is not None else "",
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    shell=False,        # ← NIEMALS True
                    check=False,
                )
        except subprocess.TimeoutExpired as exc:
            raise TaskwarriorError(f"Timeout nach {self.timeout}s") from exc
        except FileNotFoundError as exc:
            raise TaskwarriorError(f"Binary '{self.task_bin}' nicht gefunden") from exc

        if result.returncode == 1 and require_match:
            raise TaskwarriorError(
                result.stderr.strip() or "Keine passende Task gefunden, nichts geändert"
            )
        if result.returncode == 1 and result.stderr.strip():
            logger.debug("Exit-Code 1 mit stderr: %s", result.stderr.strip())
        if result.returncode >= 2:
            error_msg = result.stderr.strip() or result.stdout.strip()
            raise TaskwarriorError(error_msg or f"Taskwarrior-Fehler (Exit-Code {result.returncode})")
        return result.stdout

    def split_filter(self, filter_expr: str) -> list[str]:
        """Zerlegt einen Filterausdruck und lehnt gefährliche Bestandteile ab.

        Taskwarrior wertet den Filter selbst aus. Ein Befehlswort darin
        (delete, done, execute …) würde ausgeführt, eine rc-Angabe liest
        fremde Konfigurationsdateien oder lenkt den Datenordner um.
        """
        tokens = shlex.split(filter_expr)  # shlex, NICHT str.split
        for token in tokens:
            word = token.strip("()").lower()
            if word.startswith(("rc.", "rc:", "rc=")):
                raise TaskwarriorError(f"rc-Überschreibungen sind im Filter nicht erlaubt: '{token}'")
            if word in self.commands:
                raise TaskwarriorError(
                    f"Befehlswort '{token}' ist im Filter nicht erlaubt. "
                    f"Für eine Textsuche description.contains:{word} verwenden."
                )
        return tokens

    # ------------------------------------------------------------------
    # Lesen
    # ------------------------------------------------------------------

    def export_tasks(self, filter_args: list[str] | None = None) -> list[dict]:
        """Exportiert Tasks als JSON-Liste.

        Args:
            filter_args: Taskwarrior-Filterargumente als Liste (bereits aufgesplittet).
                         Für Filter-Strings: shlex.split() verwenden, NICHT str.split()!
        """
        args = (filter_args or []) + ["export"]
        raw = self._run(args)
        if not raw.strip():
            return []
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise TaskwarriorError(f"Ausgabe von export ist kein JSON: {exc}") from exc

    def get_task(self, uuid: str) -> dict:
        """Gibt einen einzelnen Task per UUID zurück."""
        tasks = self.export_tasks([uuid])
        if not tasks:
            raise TaskwarriorError(f"Task {uuid} nicht gefunden")
        return tasks[0]

    def info(self, uuid: str) -> str:
        """Detailansicht samt Änderungsverlauf (`task <uuid> information`)."""
        self.get_task(uuid)  # unbekannte UUID als Fehler melden
        return self._run([uuid, "information"]).strip()

    def count(self, filter_args: list[str] | None = None) -> int:
        """Anzahl der Tasks, die auf den Filter passen."""
        raw = self._run((filter_args or []) + ["count"]).strip()
        try:
            return int(raw or 0)
        except ValueError as exc:
            raise TaskwarriorError(f"Unerwartete Ausgabe von count: '{raw}'") from exc

    def calc(self, expression: str) -> str:
        """Rechnet einen Datums- oder Zahlenausdruck aus (`task calc`)."""
        return self._run(["calc", expression]).strip()

    def get_projects(self) -> list[dict[str, Any]]:
        """Projekte offener Tasks mit Anzahl, alphabetisch."""
        counts: dict[str, int] = {}
        for task in self.export_tasks(["status:pending"]):
            project = task.get("project")
            if project:
                counts[project] = counts.get(project, 0) + 1
        return [{"project": p, "pending": n} for p, n in sorted(counts.items())]

    def get_tags(self) -> list[dict[str, Any]]:
        """Tags offener Tasks mit Anzahl, alphabetisch."""
        counts: dict[str, int] = {}
        for task in self.export_tasks(["status:pending"]):
            for tag in task.get("tags") or []:
                counts[tag] = counts.get(tag, 0) + 1
        return [{"tag": t, "pending": n} for t, n in sorted(counts.items())]

    def get_stats(self) -> dict[str, str]:
        """`task stats` als Schlüssel-Wert-Paare."""
        stats: dict[str, str] = {}
        for line in self._run(["stats"]).splitlines():
            parts = re.split(r"\s{2,}", line.strip(), maxsplit=1)
            if len(parts) == 2 and not set(parts[0]) <= {"-"} and parts[0] != "Category":
                stats[parts[0]] = parts[1]
        return stats

    def report(self, name: str, filter_args: list[str] | None = None, width: int | None = None) -> str:
        """Gibt einen lesenden Bericht als Text zurück, optional in `width` Zeichen Breite."""
        if name not in REPORTS:
            raise TaskwarriorError(
                f"Unbekannter oder nicht erlaubter Bericht '{name}'. "
                f"Erlaubt: {', '.join(sorted(REPORTS))}"
            )
        # Spaltenköpfe zeigen; verbose=nothing aus STANDARD_OVERRIDES unterdrückt sie
        overrides = ["rc.verbose=label"] + ([f"rc.defaultwidth={width}"] if width else [])
        return self._run(overrides + (filter_args or []) + [name]).rstrip()

    def get_config(self, prefix: str | None = None) -> dict[str, str]:
        """Konfiguration (`task _show`) ohne Geheimnisse, optional nach Präfix gefiltert."""
        config: dict[str, str] = {}
        for line in self._run(["_show"]).splitlines():
            key, sep, value = line.partition("=")
            if not sep or (prefix and not key.startswith(prefix)):
                continue
            config[key] = "***" if _SECRET_KEY.search(key) else value
        return config

    def get_udas(self) -> list[str]:
        """Namen der benutzerdefinierten Attribute (UDAs)."""
        return [line.strip() for line in self._run(["_udas"]).splitlines() if line.strip()]

    def get_contexts(self) -> list[dict[str, Any]]:
        """Definierte Kontexte mit Lese-/Schreibfilter und Aktiv-Markierung."""
        config = self.get_config("context")
        active = config.get("context", "")
        # context.NAME.read/.write (aktuell) oder context.NAME (ältere Form)
        names = sorted({key.split(".")[1] for key in config if key.startswith("context.")})
        return [
            {
                "name": name,
                "read": config.get(f"context.{name}.read", config.get(f"context.{name}", "")),
                "write": config.get(f"context.{name}.write", ""),
                "active": name == active,
            }
            for name in names
        ]

    # ------------------------------------------------------------------
    # Schreiben
    # ------------------------------------------------------------------

    @staticmethod
    def _attr_args(attrs: dict[str, Any]) -> list[str]:
        """Übersetzt Attribute in Taskwarrior-Argumente. None wird übergangen."""
        args: list[str] = []
        for key, value in attrs.items():
            if value is None:
                continue
            if key == "tags" or key == "tags_add":
                args.extend(f"+{tag}" for tag in value)
            elif key == "tags_remove":
                args.extend(f"-{tag}" for tag in value)
            elif key == "depends":
                args.append(f"depends:{','.join(value)}")
            elif key == "depends_remove":
                args.extend(f"depends:-{dep}" for dep in value)
            elif key == "udas":
                args.extend(f"{name}:{val}" for name, val in value.items())
            else:
                args.append(f"{key}:{value}")
        return args

    def _check_udas(self, attrs: dict[str, Any]) -> None:
        """Lehnt unbekannte UDA-Namen ab, bevor Taskwarrior sie als Text deutet."""
        udas = attrs.get("udas")
        if not udas:
            return
        known = set(self.get_udas())
        unknown = sorted(set(udas) - known)
        if unknown:
            raise TaskwarriorError(
                f"Unbekannte UDA(s): {', '.join(unknown)}. Definiert: {', '.join(sorted(known))}"
            )

    def add_task(self, description: str, **attrs) -> dict:
        """Fügt einen neuen Task hinzu und gibt ihn mit UUID zurück.

        Nach dem Hinzufügen wird +LATEST export aufgerufen um die UUID zu erhalten.
        """
        self._check_udas(attrs)
        self._run(["add", description, *self._attr_args(attrs)])
        tasks = self.export_tasks(["+LATEST", "limit:1"])
        if not tasks:
            raise TaskwarriorError("Task erstellt, aber Abruf fehlgeschlagen")
        return tasks[0]

    def log_task(self, description: str, **attrs) -> dict:
        """Trägt eine bereits erledigte Task nach (`task log`).

        `log` setzt kein +LATEST; die Task wird über die neueste erledigte
        mit gleicher Beschreibung gefunden.
        """
        self._check_udas(attrs)
        self._run(["log", description, *self._attr_args(attrs)])
        done = [
            t for t in self.export_tasks(["status:completed"])
            if t.get("description") == description
        ]
        if not done:
            raise TaskwarriorError("Task nachgetragen, aber Abruf fehlgeschlagen")
        return max(done, key=lambda t: t.get("entry", ""))

    def duplicate_task(self, uuid: str, **attrs) -> dict:
        """Kopiert eine Task, optional mit geänderten Attributen."""
        self._check_udas(attrs)
        self._run([uuid, "duplicate", *self._attr_args(attrs)], require_match=True)
        tasks = self.export_tasks(["+LATEST", "limit:1"])
        if not tasks:
            raise TaskwarriorError("Task kopiert, aber Abruf fehlgeschlagen")
        return tasks[0]

    def modify_task(self, uuid: str, **attrs) -> dict:
        """Ändert Attribute eines Tasks und gibt den aktualisierten Task zurück.

        depends_add wird mit den bestehenden Abhängigkeiten zusammengeführt:
        Taskwarrior kennt `depends:-UUID`, aber kein `depends:+UUID`.
        """
        self._check_udas(attrs)
        add = attrs.pop("depends_add", None)
        if add:
            current = self.get_task(uuid).get("depends") or []
            merged = list(dict.fromkeys([*current, *(self._full_uuid(d) for d in add)]))
            if attrs.get("depends") is None:
                attrs["depends"] = merged
        args = self._attr_args(attrs)
        if not args:
            return self.get_task(uuid)
        return self._mutate(uuid, ["modify", *args])

    def _full_uuid(self, uuid: str) -> str:
        """Löst ein UUID-Präfix zur vollständigen UUID auf."""
        return self.get_task(uuid)["uuid"]

    def complete_task(self, uuid: str) -> dict:
        """Markiert einen Task als erledigt und gibt ihn zurück."""
        return self._mutate(uuid, ["done"])

    def delete_task(self, uuid: str) -> dict:
        """Löscht einen Task und gibt ihn zurück (Status 'deleted')."""
        return self._mutate(uuid, ["delete"])

    def reopen_task(self, uuid: str) -> dict:
        """Setzt eine erledigte oder gelöschte Task zurück auf offen."""
        if self.get_task(uuid).get("status") not in ("completed", "deleted"):
            raise TaskwarriorError(f"Task {uuid} ist weder erledigt noch gelöscht")
        return self._mutate(uuid, ["modify", "status:pending"])

    def start_task(self, uuid: str) -> dict:
        """Startet die Zeiterfassung für einen Task."""
        return self._mutate(uuid, ["start"])

    def stop_task(self, uuid: str) -> dict:
        """Stoppt die Zeiterfassung für einen Task."""
        return self._mutate(uuid, ["stop"])

    def annotate_task(self, uuid: str, text: str) -> dict:
        """Hängt eine Annotation an."""
        return self._mutate(uuid, ["annotate", text])

    def denotate_task(self, uuid: str, text: str) -> dict:
        """Entfernt die Annotation mit genau diesem Text."""
        task = self.get_task(uuid)
        texts = [a.get("description") for a in task.get("annotations") or []]
        if text not in texts:
            raise TaskwarriorError(f"Keine Annotation mit dem Text '{text}' an Task {uuid}")
        return self._mutate(uuid, ["denotate", text])

    def append_task(self, uuid: str, text: str) -> dict:
        """Hängt Text an die Beschreibung an."""
        return self._mutate(uuid, ["append", text])

    def prepend_task(self, uuid: str, text: str) -> dict:
        """Stellt Text vor die Beschreibung."""
        return self._mutate(uuid, ["prepend", text])

    def _mutate(self, uuid: str, command: list[str]) -> dict:
        """Ändert genau eine Task und gibt sie danach zurück.

        Ein Exit-Code 1 bedeutet hier, dass nichts geändert wurde, und wird
        als Fehler gemeldet. Mit rc.verbose=nothing schreibt Taskwarrior
        keine Bestätigung; deshalb liefert die Methode die Task selbst.
        """
        self._run([uuid, *command], require_match=True)
        return self.get_task(uuid)

    def set_context(self, name: str) -> list[dict[str, Any]]:
        """Aktiviert einen definierten Kontext oder hebt ihn auf ("none")."""
        if name != "none" and name not in {c["name"] for c in self.get_contexts()}:
            raise TaskwarriorError(f"Kontext '{name}' ist nicht definiert")
        self._run(["context", name])
        return self.get_contexts()

    # ------------------------------------------------------------------
    # Undo, Purge, Import — mit Vorschau
    # ------------------------------------------------------------------

    @staticmethod
    def _undo_text(raw: str) -> str:
        """Schneidet die Rückfrage von der Undo-Ausgabe ab."""
        return raw.split("The undo command is not reversible")[0].strip()

    def undo(self, confirm: bool) -> dict[str, Any]:
        """Nimmt die letzte Änderung im gesamten Bestand zurück.

        confirm=False zeigt nur, was zurückgenommen würde. Nach einem Sync
        gibt es nichts mehr zurückzunehmen.
        """
        raw = self._run(["undo"], confirm=not confirm)
        text = self._undo_text(raw)
        possible = "would be reverted" in text
        return {
            "preview": not confirm,
            "possible": possible,
            "undone": confirm and possible,
            "operations": text if possible else "",
            "message": "" if possible else "Nichts rückgängig zu machen (seit dem letzten Sync keine Änderung).",
        }

    def purge(self, uuids: list[str], confirm: bool) -> dict[str, Any]:
        """Entfernt gelöschte Tasks endgültig. Nicht rückgängig zu machen.

        Nur Tasks mit Status 'deleted'. confirm=False zeigt nur die Auswahl.
        """
        tasks = self.export_tasks([*uuids, "status:deleted"])
        found = {t["uuid"] for t in tasks}
        missing = [u for u in uuids if not any(f.startswith(u.lower()) for f in found)]
        if missing:
            raise TaskwarriorError(
                f"Nicht gelöscht oder unbekannt, wird nicht entfernt: {', '.join(missing)}"
            )
        summary = [{"uuid": t["uuid"], "description": t.get("description", "")} for t in tasks]
        if confirm:
            self._run([*(t["uuid"] for t in tasks), "purge"], require_match=True)
        return {"preview": not confirm, "purged": confirm, "tasks": summary}

    def import_tasks(self, tasks: list[dict[str, Any]], confirm: bool) -> dict[str, Any]:
        """Spielt Tasks im Taskwarrior-JSON-Format ein (`task import`).

        Eine Task mit vorhandener UUID wird überschrieben. confirm=False
        zählt nur, was neu wäre und was überschrieben würde.
        """
        existing = {t["uuid"] for t in self.export_tasks([])}
        overwrite = [t["uuid"] for t in tasks if t.get("uuid") in existing]
        result: dict[str, Any] = {
            "preview": not confirm,
            "new": len(tasks) - len(overwrite),
            "overwrite": overwrite,
        }
        if confirm:
            result["output"] = self._run(["import"], stdin=json.dumps(tasks)).strip()
        return result

    # ------------------------------------------------------------------
    # Sync
    # ------------------------------------------------------------------

    # Schlüssel, von denen einer gesetzt sein muss, damit `task synchronize` ein Ziel hat
    _SYNC_TARGETS = frozenset({
        "sync.server.url", "sync.server.origin", "sync.local.server_dir",
        "sync.gcp.bucket", "sync.aws.bucket",
    })

    def sync_configured(self) -> bool:
        """Ist ein Sync-Ziel eingerichtet? Ohne eines arbeitet Taskwarrior nur lokal."""
        for line in self._run(["_show"]).splitlines():
            key, sep, value = line.partition("=")
            if sep and key in self._SYNC_TARGETS and value.strip():
                return True
        return False

    def sync(self) -> str:
        """Synchronisiert mit dem Taskchampion-Sync-Server.

        Voller Befehlsname: Mit rc.abbreviation.minimum=100 ist "sync" keine
        Abkürzung mehr, sondern ein Filterwort — der Aufruf liefe still ins Leere.
        Jeder Exit-Code ungleich 0 ist hier ein Fehler.
        """
        try:
            return self._run(["synchronize"], require_match=True).strip()
        except TaskwarriorError as exc:
            raise TaskwarriorError(
                f"Sync fehlgeschlagen ({exc}). Sind sync.server.* oder sync.local.server_dir "
                "in der Taskwarrior-Konfiguration gesetzt?"
            ) from exc
