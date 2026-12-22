"""Pydantic v2 Input-Validation für MCP Tool-Parameter.

Shell-Injection-Prevention: Blockiert gefährliche Zeichen in Freitext-Feldern.
"""

import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

# Regex für UUID-Matching (vollständig oder Prefix ≥8 Zeichen)
_UUID_PATTERN = re.compile(
    r"^[0-9a-f]{8}(?:-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12})?$",
    re.IGNORECASE,
)

# Gefährliche Zeichen für Shell-Injection
_SHELL_INJECTION_CHARS = re.compile(r"[;&|$\\`{}]")

# Erlaubte Zeichen für Tags
_TAG_PATTERN = re.compile(r"^[\w\-\.]+$")

# Erlaubte Namen für UDAs und Kontexte
_NAME_PATTERN = re.compile(r"^[A-Za-z_][\w\-]*$")

# Erlaubte Priority-Werte
_VALID_PRIORITIES = {"H", "M", "L"}

# Erlaubte Status-Werte für task_list
_VALID_STATUSES = {"pending", "completed", "deleted", "waiting", "recurring"}

# Sortierungen für task_list
VALID_SORTS = {"urgency", "due", "entry", "modified", "none"}

# Freitext-Felder, die gegen Shell-Zeichen geprüft werden
_TEXT_FIELDS = ("description", "project", "due", "scheduled", "wait", "until", "recur")


def _check_uuid(value: str) -> str:
    """Validiert UUID-Format (vollständig oder Prefix >= 8 Zeichen, nur Hex und Bindestriche)."""
    if not _UUID_PATTERN.match(value):
        raise ValueError(
            f"Ungültiges UUID-Format: '{value}'. Nur Hex-Zeichen und Bindestriche erlaubt."
        )
    return value


def _check_uuids(values: list[str] | None) -> list[str] | None:
    if values is not None:
        for value in values:
            _check_uuid(value)
    return values


def _check_shell_injection(value: str) -> str:
    """Blockiert Shell-Injection-Zeichen in Freitext-Feldern."""
    if _SHELL_INJECTION_CHARS.search(value):
        raise ValueError(
            "Ungültige Zeichen im Text. Folgende Zeichen sind nicht erlaubt: ; | & $ \\ ` { }"
        )
    return value


def _check_tags(values: list[str] | None) -> list[str] | None:
    if values is not None:
        for tag in values:
            if not _TAG_PATTERN.match(tag):
                raise ValueError(
                    f"Tag '{tag}' enthält ungültige Zeichen. Nur Wörter, Bindestriche und Punkte erlaubt."
                )
    return values


def _check_udas(values: dict[str, str] | None) -> dict[str, str] | None:
    if values is not None:
        for name, value in values.items():
            if not _NAME_PATTERN.match(name):
                raise ValueError(f"Ungültiger UDA-Name '{name}'")
            _check_shell_injection(value)
    return values


class _TaskFields(BaseModel):
    """Gemeinsame Attribute für Anlegen, Nachtragen, Kopieren und Ändern."""

    project: str | None = Field(default=None, max_length=256)
    priority: str | None = Field(default=None)
    due: str | None = Field(default=None, max_length=64)
    scheduled: str | None = Field(default=None, max_length=64)
    wait: str | None = Field(default=None, max_length=64)
    until: str | None = Field(default=None, max_length=64)
    recur: str | None = Field(default=None, max_length=64)
    udas: dict[str, str] | None = Field(default=None)

    @field_validator(*[f for f in _TEXT_FIELDS if f != "description"], mode="before")
    @classmethod
    def no_shell_injection(cls, v: str | None) -> str | None:
        if v is not None:
            _check_shell_injection(v)
        return v

    @field_validator("priority")
    @classmethod
    def valid_priority(cls, v: str | None) -> str | None:
        # Leerer String entfernt die Priorität (nur bei Änderungen sinnvoll)
        if v is not None and v != "" and v not in _VALID_PRIORITIES:
            raise ValueError(f"Priority muss H, M, L oder leer sein, nicht '{v}'")
        return v

    @field_validator("udas", mode="before")
    @classmethod
    def valid_udas(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return _check_udas(v)

    def attrs(self, *exclude: str) -> dict[str, Any]:
        """Gesetzte Attribute für den Client; None bleibt weg."""
        return {
            k: v for k, v in self.model_dump().items()
            if v is not None and k not in {"uuid", "description", *exclude}
        }


class TaskAddInput(_TaskFields):
    """Parameter für task_add und task_log."""

    description: str = Field(min_length=1, max_length=4096)
    tags: list[str] | None = Field(default=None)
    depends: list[str] | None = Field(default=None)

    @field_validator("description", mode="before")
    @classmethod
    def description_safe(cls, v: str) -> str:
        return _check_shell_injection(v)

    @field_validator("tags", mode="before")
    @classmethod
    def valid_tags(cls, v: list[str] | None) -> list[str] | None:
        return _check_tags(v)

    @field_validator("depends", mode="before")
    @classmethod
    def valid_depends(cls, v: list[str] | None) -> list[str] | None:
        return _check_uuids(v)


class TaskModifyInput(_TaskFields):
    """Parameter für task_modify und task_duplicate."""

    uuid: str = Field(min_length=8)
    description: str | None = Field(default=None, min_length=1, max_length=4096)
    tags_add: list[str] | None = Field(default=None)
    tags_remove: list[str] | None = Field(default=None)
    depends_add: list[str] | None = Field(default=None)
    depends_remove: list[str] | None = Field(default=None)

    @field_validator("uuid")
    @classmethod
    def valid_uuid(cls, v: str) -> str:
        return _check_uuid(v)

    @field_validator("description", mode="before")
    @classmethod
    def description_safe(cls, v: str | None) -> str | None:
        if v is not None:
            _check_shell_injection(v)
        return v

    @field_validator("tags_add", "tags_remove", mode="before")
    @classmethod
    def valid_tags(cls, v: list[str] | None) -> list[str] | None:
        return _check_tags(v)

    @field_validator("depends_add", "depends_remove", mode="before")
    @classmethod
    def valid_depends(cls, v: list[str] | None) -> list[str] | None:
        return _check_uuids(v)

    def attrs(self, *exclude: str) -> dict[str, Any]:
        """Wie die Basis, aber description gehört bei Änderungen zu den Attributen."""
        result = super().attrs(*exclude)
        if self.description is not None and "description" not in exclude:
            result["description"] = self.description
        return result


class TaskListInput(BaseModel):
    """Parameter für task_list."""

    filter_expr: str | None = Field(default=None, max_length=1024)
    project: str | None = Field(default=None, max_length=256)
    tags: list[str] | None = Field(default=None)
    status: str = Field(default="pending")
    limit: int = Field(default=50, ge=1, le=10000)
    sort: str = Field(default="urgency")

    @field_validator("status")
    @classmethod
    def valid_status(cls, v: str) -> str:
        if v not in _VALID_STATUSES:
            raise ValueError(
                f"Ungültiger Status '{v}'. Erlaubt: {', '.join(sorted(_VALID_STATUSES))}"
            )
        return v

    @field_validator("sort")
    @classmethod
    def valid_sort(cls, v: str) -> str:
        if v not in VALID_SORTS:
            raise ValueError(f"Ungültige Sortierung '{v}'. Erlaubt: {', '.join(sorted(VALID_SORTS))}")
        return v

    @field_validator("filter_expr", "project", mode="before")
    @classmethod
    def no_shell_injection(cls, v: str | None) -> str | None:
        if v is not None:
            _check_shell_injection(v)
        return v

    @field_validator("tags", mode="before")
    @classmethod
    def valid_tags(cls, v: list[str] | None) -> list[str] | None:
        return _check_tags(v)


class FilterInput(BaseModel):
    """Optionaler Filterausdruck für task_count und task_report."""

    filter_expr: str | None = Field(default=None, max_length=1024)

    @field_validator("filter_expr", mode="before")
    @classmethod
    def no_shell_injection(cls, v: str | None) -> str | None:
        if v is not None:
            _check_shell_injection(v)
        return v


class UUIDInput(BaseModel):
    """Einfache UUID-Eingabe für task_get, task_done, task_delete, task_start, task_stop."""

    uuid: str = Field(min_length=8)

    @field_validator("uuid")
    @classmethod
    def valid_uuid(cls, v: str) -> str:
        return _check_uuid(v)


class TextInput(UUIDInput):
    """UUID plus Text für annotate, denotate, append und prepend."""

    text: str = Field(min_length=1, max_length=4096)

    @field_validator("text", mode="before")
    @classmethod
    def text_safe(cls, v: str) -> str:
        return _check_shell_injection(v)


class CalcInput(BaseModel):
    """Ausdruck für task_calc."""

    expression: str = Field(min_length=1, max_length=256)

    @field_validator("expression", mode="before")
    @classmethod
    def expression_safe(cls, v: str) -> str:
        return _check_shell_injection(v)


class NameInput(BaseModel):
    """Name eines Kontexts (oder "none") bzw. Präfix eines Konfigurationsschlüssels."""

    name: str = Field(min_length=1, max_length=128)

    @field_validator("name")
    @classmethod
    def valid_name(cls, v: str) -> str:
        if not _NAME_PATTERN.match(v):
            raise ValueError(f"Ungültiger Name '{v}'")
        return v


class PurgeInput(BaseModel):
    """UUIDs gelöschter Tasks für task_purge."""

    uuids: list[str] = Field(min_length=1, max_length=1000)

    @field_validator("uuids")
    @classmethod
    def valid_uuids(cls, v: list[str]) -> list[str]:
        return _check_uuids(v) or []


class ImportInput(BaseModel):
    """Tasks im Taskwarrior-JSON-Format für task_import."""

    tasks: list[dict[str, Any]] = Field(min_length=1, max_length=10000)

    @field_validator("tasks")
    @classmethod
    def valid_tasks(cls, v: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for i, task in enumerate(v):
            description = task.get("description")
            if not isinstance(description, str) or not description.strip():
                raise ValueError(f"Task {i} hat keine Beschreibung ('description')")
            if "uuid" in task:
                if not isinstance(task["uuid"], str):
                    raise ValueError(f"Task {i}: 'uuid' muss ein String sein")
                _check_uuid(task["uuid"])
        return v
