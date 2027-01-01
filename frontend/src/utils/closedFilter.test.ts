import { describe, expect, it } from 'vitest';
import { compareThreadLabels, isClosedRelease, isClosedThread } from './closedFilter';

describe('Abgeschlossen im Aufgabenboard', () => {
  it('zählt nur Releases in Produktion', () => {
    expect(['PLANNED', 'READY', 'DEPLOYED_TEST', 'DEPLOYED_PROD'].filter((status) => isClosedRelease({ status }))).toEqual([
      'DEPLOYED_PROD',
    ]);
  });

  it('zählt Threads nach Status oder wenn alle Tasks geschlossen sind', () => {
    expect(isClosedThread({ status: 'COMPLETED' })).toBe(true);
    expect(isClosedThread({ status: 'ARCHIVED' })).toBe(true);
    expect(isClosedThread({ status: 'ACTIVE', task_count: 2, closed_task_count: 2 })).toBe(true);
    expect(isClosedThread({ status: 'ACTIVE', task_count: 2, closed_task_count: 1 })).toBe(false);
    expect(isClosedThread({ status: 'ACTIVE', task_count: 0, closed_task_count: 0 })).toBe(false);
  });

  it('sortiert Thread-Nummern als Zahlen', () => {
    expect(['TH-69 · A', 'TH-7 · B', 'TH-70 · C'].sort(compareThreadLabels)).toEqual(['TH-7 · B', 'TH-69 · A', 'TH-70 · C']);
  });
});
