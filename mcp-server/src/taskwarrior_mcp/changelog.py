"""Änderungsprotokoll mit Gegenbuchung.

Jede Schreiboperation auf eine einzelne Task wird mit ihrem Zustand vorher
und nachher als JSON-Zeile festgehalten. Daraus lässt sich eine Änderung
später gezielt zurücknehmen — anders als `task undo` auch nach einem Sync
und unabhängig davon, was inzwischen sonst geändert wurde.
"""

import json
import logging
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Felder, die sich ohne eigenes Zutun ändern oder eigene Rücknahmewege haben
_NOT_FIELDS = frozenset({
    "id", "uuid", "urgency", "modified", "entry", "end", "status", "start",
    "annotations", "tags", "depends", "mask", "imask", "parent",
})

# Operationen, die eine Task neu anlegen
_CREATING = frozenset({"add", "log", "duplicate"})


def snapshot(task: dict[str, Any] | None) -> dict[str, Any] | None:
    """Speicherbare Fassung einer Task: ohne wechselnde Felder, Notizen nur als Text."""
    if task is None:
        return None
    snap = {k: v for k, v in task.items() if k not in {"id", "urgency"}}
    if "annotations" in snap:
        snap["annotations"] = [a.get("description", "") for a in snap["annotations"]]
    return snap


def field_changes(before: dict[str, Any] | None, after: dict[str, Any] | None) -> dict[str, list]:
    """Geänderte Felder als {feld: [alt, neu]}, ohne Verwaltungsfelder."""
    before, after = before or {}, after or {}
    skip = {"id", "uuid", "urgency", "modified", "entry", "mask", "imask"}
    return {
        key: [before.get(key), after.get(key)]
        for key in sorted(set(before) | set(after))
        if key not in skip and before.get(key) != after.get(key)
    }


class ChangeLog:
    """JSON-Lines-Datei mit fortlaufend nummerierten Einträgen."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._next_id: int | None = None

    def entries(self) -> list[dict[str, Any]]:
        """Alle Einträge, älteste zuerst. Unlesbare Zeilen werden übergangen."""
        if not self.path.exists():
            return []
        result = []
        with self.path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    result.append(json.loads(line))
                except json.JSONDecodeError:
                    logger.warning("Unlesbare Zeile im Änderungsprotokoll übergangen")
        return result

    def append(
        self,
        op: str,
        uuid: str,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
        run: str | None = None,
        reverts: int | None = None,
    ) -> dict[str, Any]:
        """Hängt einen Eintrag an und gibt ihn zurück."""
        with self._lock:
            if self._next_id is None:
                self._next_id = max((e.get("id", 0) for e in self.entries()), default=0) + 1
            entry = {
                "id": self._next_id,
                "ts": datetime.now(UTC).isoformat(timespec="seconds"),
                "run": run,
                "op": op,
                "uuid": uuid,
                "before": snapshot(before),
                "after": snapshot(after),
                "reverts": reverts,
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._next_id += 1
            return entry

    def summary(
        self, run: str | None = None, since_id: int | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Einträge für die Anzeige, neueste zuerst, mit geänderten Feldern statt Schnappschüssen."""
        all_entries = self.entries()
        reverted = {e["reverts"]: e["id"] for e in all_entries if e.get("reverts")}
        rows = []
        for entry in reversed(all_entries):
            if run is not None and entry.get("run") != run:
                continue
            if since_id is not None and entry["id"] <= since_id:
                continue
            task = entry.get("after") or entry.get("before") or {}
            rows.append({
                "id": entry["id"],
                "ts": entry["ts"],
                "run": entry.get("run"),
                "op": entry["op"],
                "uuid": entry["uuid"],
                "description": task.get("description", ""),
                "changes": field_changes(entry.get("before"), entry.get("after")),
                "reverts": entry.get("reverts"),
                "reverted_by": reverted.get(entry["id"]),
            })
            if len(rows) >= limit:
                break
        return rows


def plan_revert(
    entries: list[dict[str, Any]], current: dict[str, dict[str, Any] | None]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Plant die Gegenbuchung für die übergebenen Einträge.

    entries: die zurückzunehmenden Einträge, neueste zuerst.
    current: heutiger Zustand je UUID (None = Task nicht mehr vorhanden).

    Geplant wird gegen einen fortgeschriebenen Zustand, damit mehrere
    Änderungen an derselben Task in einem Lauf richtig zusammenspielen.
    Ein Feld, das inzwischen jemand anders geändert hat, wird nicht
    überschrieben, sondern als Konflikt gemeldet.

    Rückgabe: (Schritte, Konflikte). Ein Schritt ist
    {"change_id", "uuid", "description", "action", "args"}.
    """
    state = {uuid: (dict(task) if task else None) for uuid, task in current.items()}
    steps: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    for entry in entries:
        uuid, op = entry["uuid"], entry["op"]
        before, after = entry.get("before") or {}, entry.get("after") or {}
        cur = state.get(uuid)
        base = {
            "change_id": entry["id"],
            "uuid": uuid,
            "description": after.get("description") or before.get("description", ""),
        }

        def conflict(reason: str, base: dict = base) -> None:
            conflicts.append({**base, "reason": reason})

        def step(action: str, args: dict[str, Any], base: dict = base) -> None:
            steps.append({**base, "action": action, "args": args})

        if cur is None:
            conflict("Task ist nicht mehr vorhanden")
            continue
        status = cur.get("status")

        if op in _CREATING:
            if status == "deleted":
                conflict("Task ist schon gelöscht")
            else:
                step("delete", {})
                cur["status"] = "deleted"
        elif op in ("done", "delete"):
            if status != after.get("status"):
                conflict("Status wurde inzwischen geändert")
            else:
                step("reopen", {})
                cur["status"] = "pending"
        elif op == "reopen":
            if status not in ("pending", "waiting"):
                conflict("Task ist nicht mehr offen")
            else:
                action = "done" if before.get("status") == "completed" else "delete"
                step(action, {})
                cur["status"] = before.get("status")
        elif op == "start":
            if "start" not in cur:
                conflict("Task läuft nicht mehr")
            else:
                step("stop", {})
                cur.pop("start", None)
        elif op == "stop":
            if "start" in cur:
                conflict("Task läuft schon wieder")
            else:
                step("start", {})
                cur["start"] = "now"
        elif op == "annotate":
            added = [a for a in after.get("annotations", []) if a not in before.get("annotations", [])]
            present = [a for a in added if a in cur.get("annotations", [])]
            if not present:
                conflict("Notiz ist schon entfernt")
            for text in present:
                step("denotate", {"text": text})
                cur["annotations"] = [a for a in cur.get("annotations", []) if a != text]
        elif op == "denotate":
            removed = [a for a in before.get("annotations", []) if a not in after.get("annotations", [])]
            for text in removed:
                step("annotate", {"text": text})
                cur.setdefault("annotations", []).append(text)
        else:
            _plan_fields(before, after, cur, step, conflict)

    return steps, conflicts


def _plan_fields(before: dict, after: dict, cur: dict, step: Any, conflict: Any) -> None:
    """Gegenbuchung einer Feldänderung (modify, append, prepend, revert)."""
    attrs: dict[str, Any] = {}
    skipped: list[str] = []

    for key in sorted((set(before) | set(after)) - _NOT_FIELDS):
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        if cur.get(key) != new:
            skipped.append(key)
            continue
        attrs[key] = "" if old is None else old
        if old is None:
            cur.pop(key, None)
        else:
            cur[key] = old

    old_tags, new_tags = set(before.get("tags") or []), set(after.get("tags") or [])
    have = set(cur.get("tags") or [])
    to_remove = sorted((new_tags - old_tags) & have)
    to_add = sorted((old_tags - new_tags) - have)
    if to_remove:
        attrs["tags_remove"] = to_remove
    if to_add:
        attrs["tags_add"] = to_add
    cur["tags"] = sorted((have - set(to_remove)) | set(to_add))

    old_dep, new_dep = before.get("depends") or [], after.get("depends") or []
    if sorted(old_dep) != sorted(new_dep):
        if sorted(cur.get("depends") or []) != sorted(new_dep):
            skipped.append("depends")
        else:
            attrs["depends"] = list(old_dep)
            cur["depends"] = list(old_dep)

    if attrs:
        step("modify", attrs)
    if skipped:
        conflict("Inzwischen anders geändert: " + ", ".join(skipped))
    elif not attrs:
        conflict("Nichts mehr zurückzunehmen")
