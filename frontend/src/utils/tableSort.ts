export type SortOrderValue = 1 | -1 | 0;

export interface SortState {
  /** undefined = keine Spalte sortiert (Server-Standard greift). */
  field: string | undefined;
  order: SortOrderValue;
}

/**
 * Normalisiert das onSort-Ergebnis einer PrimeReact-DataTable mit `removableSort`.
 *
 * Der 3. Klick auf eine Spalte hebt die Sortierung auf (sortOrder 0/null, sortField leer).
 * Früher wurde dann sortField auf 'created_at' zurückgesetzt, sortOrder blieb aber 0 –
 * jeder weitere Klick auf „Zeitpunkt“ ergab 0 * -1 = 0 und die Sortierung hing (TW-97).
 * Jetzt gilt nach dem Aufheben: keine Spalte sortiert (field undefined, order 0); der Server
 * nutzt seine Standard-Sortierung und der nächste Klick startet wieder mit aufsteigend.
 */
export function normalizeSort(sortField: string | null | undefined, sortOrder: number | null | undefined): SortState {
  if (!sortField || (sortOrder !== 1 && sortOrder !== -1)) {
    return { field: undefined, order: 0 };
  }
  return { field: sortField, order: sortOrder };
}
