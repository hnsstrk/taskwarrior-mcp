---
description: "Taskwarrior task management. Use when the user discusses tasks, todos, deadlines, project planning, reviews, or needs help organizing and prioritizing work."
---

# Taskwarrior Integration

## MCP Tools (Server: taskwarrior)

### Lesen (nur lesend)
- `task_list(filter_expr?, project?, tags?, status?, limit?, sort?, fields?)` — Tasks filtern; status: pending (Standard), waiting, completed, deleted, recurring; sort: urgency (Standard), due, entry, modified, none; fields: nur diese Attribute (uuid immer), spart Platz bei langen Notizen
- `task_get(uuid)` — Einzelnen Task per UUID abrufen
- `task_info(uuid)` — Detailansicht mit Dringlichkeits-Rechnung und Änderungsverlauf
- `task_count(filter_expr?)` — Anzahl passender Tasks
- `task_projects()` / `task_tags()` — Projekte bzw. Tags offener Tasks mit Anzahl (JSON)
- `task_stats()` — Statistik als Schlüssel-Wert-Paare
- `task_calc(expression)` — Datumsausdruck prüfen, z. B. `eow`, `now + 2d`
- `task_report(name, filter_expr?, width?)` — Bericht als Text mit Spaltenköpfen: next, summary, history.weekly, ghistory.monthly, burndown.daily, timesheet, calendar … `width` = Breite in Zeichen (40–400, Standard 160)
- `task_config(prefix?)` — Konfiguration lesen; Geheimnisse erscheinen als `***`
- `task_udas()` — eigene Attribute (UDAs)
- `task_contexts()` — Kontexte mit Filtern und aktivem Kontext
- `task_sync_status()` — warten Änderungen auf den Sync? (bis dahin geht Rückgängig)

### Schreiben
- `task_add(description, project?, priority?, due?, tags?, scheduled?, wait?, until?, recur?, depends?, udas?)` — Task erstellen, gibt sie mit UUID zurück
- `task_log(description, project?, priority?, tags?, udas?)` — Erledigtes nachtragen
- `task_duplicate(uuid, …)` — Task kopieren, optional mit Änderungen
- `task_modify(uuid, description?, project?, priority?, due?, scheduled?, wait?, until?, recur?, tags_add?, tags_remove?, depends_add?, depends_remove?, udas?)` — leerer String leert ein Feld (z. B. `priority=""`, `due=""`)
- `task_annotate(uuid, text)` / `task_denotate(uuid, text)` — Annotation anhängen bzw. entfernen
- `task_append(uuid, text)` / `task_prepend(uuid, text)` — Beschreibung ergänzen
- `task_done(uuid)` — erledigt
- `task_delete(uuid)` — löschen (Bestätigung einholen; `task_reopen` holt die Task zurück)
- `task_reopen(uuid)` — erledigte oder gelöschte Task wieder öffnen
- `task_start(uuid)` / `task_stop(uuid)` — Zeiterfassung
- `task_context_set(name)` — Kontext aktivieren oder mit `none` aufheben (wirkt auch im Terminal)
- `task_undo(confirm?)` — **zweistufig**: ohne `confirm` zeigen, was zurückgenommen würde, dem Benutzer vorlegen, dann `confirm=true`
- `task_purge(uuids, confirm?)` — gelöschte Tasks endgültig entfernen, zweistufig, nur nach ausdrücklicher Zustimmung
- `task_import(tasks, confirm?)` — JSON einspielen, zweistufig; vorhandene UUIDs werden überschrieben
- `task_sync()` — sofort synchronisieren (danach kein `task_undo` mehr)
- `task_changes(run_id?, since_id?, limit?)` — Änderungsprotokoll des Servers
- `task_revert(run_id | change_ids, confirm?)` — **zweistufig**: protokollierte Änderungen gezielt zurücknehmen, auch nach dem Sync

## Sync und Rückgängig

Der Server synchronisiert von selbst einige Minuten nach der letzten Änderung (`TW_MCP_SYNC_DELAY`). Bis dahin nimmt `task_undo` die **letzte Änderung im gesamten Bestand** zurück — auch eine aus dem Terminal. Deshalb immer erst die Vorschau zeigen. Nach einem Sync geht `task_undo` nicht mehr; dann nimmt `task_revert` Änderungen über das Änderungsprotokoll gezielt zurück. Mehrere zusammengehörige Änderungen mit derselben `run_id` schreiben, damit sie sich gemeinsam zurücknehmen lassen. `task_sync` nur aufrufen, wenn der Benutzer es will.

## Filter-Syntax (für filter_expr)

```
project:Work          # Bestimmtes Projekt
+urgent               # Tag vorhanden
-urgent               # Tag nicht vorhanden
due.before:eow        # Fällig vor Ende der Woche
status:pending        # Status (pending/completed/deleted/waiting)
priority:H            # Priorität (H/M/L)
+OVERDUE              # Überfällige Tasks (virtuelles Tag)
+TODAY                # Heute fällige Tasks
+ACTIVE               # Aktuell gestartete Tasks
+BLOCKED              # Blockierte Tasks
description.contains:meeting  # Beschreibung enthält Text
project.not:Work      # Nicht in Projekt Work
```

Befehlswörter (`delete`, `done`, `list` …) und `rc`-Angaben sind im Filter gesperrt. Für eine Textsuche nach so einem Wort `description.contains:<wort>` verwenden.

## Datumsformate

| Format | Bedeutung |
|--------|-----------|
| `today` | Heute |
| `tomorrow` | Morgen |
| `eow` | Ende der Woche (Sonntag) |
| `eom` | Ende des Monats |
| `eoq` | Ende des Quartals |
| `+2d` | In 2 Tagen |
| `+1w` | In 1 Woche |
| `+3m` | In 3 Monaten |
| `2026-03-15` | Exaktes Datum (ISO) |

Im Zweifel mit `task_calc` prüfen, worauf ein Ausdruck aufgelöst wird.

## Prioritäten

- `H` — Hoch (High)
- `M` — Mittel (Medium)
- `L` — Niedrig (Low)

## Regeln

1. **IMMER UUIDs verwenden** — Integer-IDs ändern sich bei jeder Mutation, niemals für Schreiboperationen nutzen
2. **Vor `task_delete`, `task_undo`, `task_purge` und `task_import` Bestätigung einholen** — bei den zweistufigen Werkzeugen die Vorschau zeigen
3. **Sprache**: Deutsch wenn der User Deutsch spricht
4. **Tags**: Alphanumerisch mit Bindestrichen und Punkten (`[\w\-\.]+`)
5. **Neuer Task → UUID merken**: `task_add` gibt direkt das Task-Objekt mit UUID zurück

## Beispiele

```
# Alle offenen Tasks im Projekt Work
task_list(project="Work", status="pending")

# Überfällige Tasks
task_list(filter_expr="+OVERDUE")

# Task mit hoher Priorität und Deadline erstellen
task_add(description="Präsentation vorbereiten", project="Work", priority="H", due="eow", tags=["präsentation"])

# Abhängigkeit: Freigabe erst nach der Präsentation
task_modify(uuid="<freigabe>", depends_add=["<präsentation>"])

# Notiz anhängen
task_annotate(uuid="a1b2c3d4", text="Folien liegen im Projektordner")

# Rückgängig: erst Vorschau, dann ausführen
task_undo()
task_undo(confirm=True)

# Task abschließen (mit UUID)
task_done(uuid="a1b2c3d4-...")
```
