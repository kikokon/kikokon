import { describe, expect, it } from 'vitest';
import {
  TASK_STATUS_OPTIONS,
  taskPhaseBadge,
  taskPhaseStatusLabel,
  taskPhaseStatusOptions,
  taskStatusLabel,
} from './taskPhase';

describe('taskPhase', () => {
  it('liefert phasenabhängige Status-Labels für Dummy und Umsetzung', () => {
    expect(taskPhaseStatusLabel('DUMMY', 'REVIEW')).toBe('Oberfläche prüfen');
    expect(taskPhaseStatusLabel('UMSETZUNG', 'TODO')).toBe('Dummy freigegeben');
    expect(taskPhaseStatusLabel('', 'TODO', 'Bereit')).toBe('Bereit');
  });

  it('liefert ein Phasen-Badge für DUMMY und UMSETZUNG und null ohne Phase', () => {
    expect(taskPhaseBadge('DUMMY')).toEqual({
      label: 'Klick-Dummy',
      severity: 'warning',
      icon: 'pi pi-desktop',
    });
    expect(taskPhaseBadge('UMSETZUNG')).toEqual({
      label: 'Umsetzung',
      severity: 'info',
      icon: 'pi pi-code',
    });
    expect(taskPhaseBadge('')).toBeNull();
    expect(taskPhaseBadge(undefined)).toBeNull();
  });

  it('übersetzt Status-Optionen in der jeweiligen Phase', () => {
    const base = [
      { label: 'To Do (Bereit)', value: 'TODO' as const },
      { label: 'In Bearbeitung', value: 'IN_PROGRESS' as const },
      { label: 'Review / Test', value: 'REVIEW' as const },
    ];
    expect(taskPhaseStatusOptions('DUMMY', base)).toEqual([
      { label: 'Neu', value: 'TODO' },
      { label: 'Dummy in Arbeit', value: 'IN_PROGRESS' },
      { label: 'Oberfläche prüfen', value: 'REVIEW' },
    ]);
    expect(taskPhaseStatusOptions('', base)).toEqual(base);
  });

  it('liefert für DONE einheitlich „Erledigt“ statt „Abgeschlossen (Erledigt)“', () => {
    expect(TASK_STATUS_OPTIONS.find((o) => o.value === 'DONE')?.label).toBe('Erledigt');
    expect(taskStatusLabel('DONE')).toBe('Erledigt');
    expect(taskStatusLabel('CLOSED')).toBe('Geschlossen (in main)');
  });

  it('ordnet Status-Dropdown-Optionen entsprechend der Board-Spaltenreihenfolge (APPROVED vor REVIEW)', () => {
    expect(TASK_STATUS_OPTIONS.map((o) => o.value)).toEqual([
      'TODO',
      'REFINEMENT',
      'IN_PROGRESS',
      'APPROVED',
      'REVIEW',
      'BLOCKED',
      'DONE',
      'CLOSED',
      'WONT_DO',
    ]);
  });
});
