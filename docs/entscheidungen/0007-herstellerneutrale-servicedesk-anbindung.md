# ADR 0007: Herstellerneutrale Servicedesk-Anbindung

- **Status:** Angenommen
- **Datum:** 2026-12-23
- **Entschieden von:** Projektleitung
- **Verweis:** Task TW-508, Task TW-509

## Kontext

Installationen nutzen unterschiedliche Ticketsysteme. KIKokon soll Tickets aus jedem dieser Systeme
annehmen können, ohne sich an ein bestimmtes Produkt zu binden.

## Entscheidung

- Die Servicedesk-Anbindung ist **herstellerneutral**: Jedes Ticketsystem liefert per **Webhook** an
  `/api/v1/servicedesk/webhook/{adapter}`.
- Standard ist der **generische Adapter**.
- **Produktspezifische Adapter sind optional** und liegen unter
  `backend/apps/servicedesk/adapters/optional/`.
- Bereits veröffentlichte Git-Historie wird dafür **nicht umgeschrieben**.

## Folgen

- Neue Ticketsysteme lassen sich meist ohne Code über den generischen Adapter anbinden.
- Optionale Adapter können außerhalb des öffentlichen Exports bleiben.
- Öffentliche Dokumentation nennt keine Ticketsystem-Produkte.
