import { describe, expect, it } from 'vitest';
import { normalizeSort, type SortState } from './tableSort';

/** Vereinfachter PrimeReact-Zyklus mit removableSort: aus → 1 → -1 → aus (gleiche Spalte). */
function primeClick(state: SortState, column: string): { sortField: string | undefined; sortOrder: number } {
  if (state.field !== column || state.order === 0) return { sortField: column, sortOrder: 1 };
  if (state.order === 1) return { sortField: column, sortOrder: -1 };
  return { sortField: undefined, sortOrder: 0 };
}

describe('normalizeSort (TW-97)', () => {
  it('übernimmt auf- und absteigende Sortierung', () => {
    expect(normalizeSort('duration_ms', 1)).toEqual({ field: 'duration_ms', order: 1 });
    expect(normalizeSort('duration_ms', -1)).toEqual({ field: 'duration_ms', order: -1 });
  });

  it('hebt die Sortierung nach dem 3. Klick vollständig auf (keine Spalte, Order 0)', () => {
    expect(normalizeSort(undefined, 0)).toEqual({ field: undefined, order: 0 });
    expect(normalizeSort(null, null)).toEqual({ field: undefined, order: 0 });
    expect(normalizeSort('created_at', 0)).toEqual({ field: undefined, order: 0 });
  });

  it('wechselt beim wiederholten Klicken auf „Zeitpunkt“ dauerhaft zwischen den Zuständen', () => {
    let state: SortState = { field: 'created_at', order: -1 }; // Startzustand der Prompt-Historie
    const seen: SortOrderOf[] = [];
    for (let click = 0; click < 9; click++) {
      const e = primeClick(state, 'created_at');
      state = normalizeSort(e.sortField, e.sortOrder);
      seen.push(state.order);
    }
    // aus → auf → ab → aus → auf → ab …, also nie hängen bleiben
    expect(seen).toEqual([0, 1, -1, 0, 1, -1, 0, 1, -1]);
  });
});

type SortOrderOf = SortState['order'];
