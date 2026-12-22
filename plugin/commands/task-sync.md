---
description: "Taskwarrior sync and status overview"
disable-model-invocation: true
---

# Task Sync und Status

Synchronisiere Taskwarrior mit dem konfigurierten Server und zeige den aktuellen Status.

## Argumente

$ARGUMENTS (optional: "status" für nur Status ohne Sync, "full" für vollständigen Bericht)

## Ablauf

### 1. Aktueller Status (vor Sync)
- `task_sync_status` aufrufen: Warten Änderungen auf den automatischen Sync?
- `task_stats` aufrufen
- Zeige: Gesamt offen, überfällig, heute fällig, aktive Tasks

### 2. Synchronisation
Sofern `$ARGUMENTS` nicht "status" ist:
- `task_sync` aufrufen. Vorher darauf hinweisen: Danach lässt sich nichts mehr rückgängig machen.
- Sync muss in Taskwarrior 3 konfiguriert sein (Taskchampion-Sync-Server: `sync.server.url`, `sync.server.client_id`, `sync.encryption_secret`)
- Bei Fehler: Zeige die Fehlermeldung und mögliche Ursachen (Server erreichbar? Konfiguration gesetzt?)

### 3. Status nach Sync
- `task_stats` erneut aufrufen
- Vergleiche mit Vorher-Status
- Zeige Änderungen (neue Tasks von anderen Geräten, abgeschlossene Tasks)

### 4. Schnellübersicht
Kompakter Überblick des aktuellen Zustands:
- `task_list` mit `filter_expr="+TODAY"` — Heute
- `task_list` mit `filter_expr="+OVERDUE"` — Überfällig
- `task_list` mit `filter_expr="+ACTIVE"` — Aktiv in Arbeit

### 5. Vollständiger Bericht (nur bei "full")
Wenn `$ARGUMENTS` "full" enthält, zusätzlich:
- `task_projects` — Alle Projekte mit Counts
- `task_tags` — Alle aktiven Tags
- `task_list` mit `limit=5` — Top 5 Tasks nach Dringlichkeit

## Format

Kompakter, übersichtlicher Output. Antworte auf Deutsch.
Nutze Emojis sparsam für Status-Anzeige (✓ synced, ⚠ überfällig, ▶ aktiv).
