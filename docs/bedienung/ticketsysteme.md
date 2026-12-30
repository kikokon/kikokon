# Ticketsysteme anbinden

Jedes System, das Webhooks senden kann, kann Tickets an KIKokon schicken. Sie erscheinen unter *Service Desk*, und KIKokon legt
zu jedem Ticket einen Task an. Kommt dieselbe Ticketnummer noch einmal, entsteht kein zweiter Task.

```bash
curl -X POST https://kikokon.example.org/api/v1/servicedesk/webhook/generic \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Secret: $WEBHOOK_SECRET" \
  -d '{
        "external_ticket_id": "TICKET-2026-0042",
        "title": "Export schlägt bei Umlauten fehl",
        "description": "Beim CSV-Export bricht der Download mit HTTP 500 ab.",
        "reporter": {"email": "melder@example.org"},
        "priority": "high",
        "type": "incident"
      }'
```

`X-Webhook-Secret` muss den Wert von `WEBHOOK_SECRET` tragen, sonst antwortet KIKokon mit `401`.

## Andere Feldnamen

Der allgemeine Empfänger versteht auch `ticket_id` oder `id`, `subject` oder `summary`, `body` oder `message` und `severity`.
Zusätzliche Angaben gehören in `metadata`. Meist genügt es deshalb, die Felder im Ticketsystem passend zu benennen.

## Eigenes Format

Für ein festes Format schreibst du einen Adapter als Modul in `backend/apps/servicedesk/adapters/optional/` (Liste `ADAPTERS`).
Er ist dann unter `/api/v1/servicedesk/webhook/<kennung>` erreichbar. `GET /api/v1/servicedesk/adapters` zeigt alle
Adapter mit Beispieldaten.
