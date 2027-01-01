import { describe, expect, it } from 'vitest';
import { cliOutcomeLabel, currentRunActivity, formatDuration, isQuotaPause, runFacts, runPhase, runPhaseLabel } from './runDisplay';

const now = new Date('2026-12-07T12:10:00Z').getTime();
const base = { status: 'PENDING' as const, created_at: '2026-12-07T12:00:00Z' };

describe('runPhase', () => {
  it('nimmt die Phase vom Backend', () => {
    expect(runPhase({ ...base, phase: 'WARTET', started_at: null })).toBe('WARTET');
    expect(runPhase({ ...base, phase: 'LAEUFT', started_at: '2026-12-07T12:06:00Z' })).toBe('LAEUFT');
  });

  it('ordnet Läufe ohne Phase über started_at ein', () => {
    expect(runPhase({ ...base })).toBe('WARTET');
    expect(runPhase({ ...base, phase: '', started_at: '2026-12-07T12:06:00Z' })).toBe('LAEUFT');
  });

  it('ist leer bei abgeschlossenen Läufen', () => {
    expect(runPhase({ ...base, status: 'SUCCESS', phase: 'LAEUFT' })).toBe('');
  });
});

describe('runPhaseLabel', () => {
  it('zählt Warten ab Anlage und Laufen ab Start', () => {
    expect(runPhaseLabel({ ...base, phase: 'WARTET' }, now)).toBe('Wartet seit 10 Min.');
    expect(runPhaseLabel({ ...base, phase: 'LAEUFT', started_at: '2026-12-07T12:06:00Z' }, now)).toBe('Läuft seit 4 Min.');
  });

  it('ist leer bei abgeschlossenen Läufen', () => {
    expect(runPhaseLabel({ ...base, status: 'WARNING' }, now)).toBe('');
  });
});

describe('formatDuration', () => {
  it('wählt die passende Einheit', () => {
    expect(formatDuration(42)).toBe('42 s');
    expect(formatDuration(125)).toBe('2 Min.');
    expect(formatDuration(3900)).toBe('1 Std. 5 Min.');
    expect(formatDuration(7200)).toBe('2 Std.');
  });
});

describe('runFacts', () => {
  it('nennt, ob Kommentare als Prompt-Kontext mitgingen (TW-513)', () => {
    expect(runFacts({ ...base, status: 'SUCCESS', include_comments: true })).toEqual([
      { label: 'Kommentare', value: 'als Prompt-Kontext mitgegeben' },
    ]);
    expect(runFacts({ ...base, status: 'SUCCESS', include_comments: false })).toEqual([
      { label: 'Kommentare', value: 'nicht mitgegeben' },
    ]);
    expect(runFacts({ ...base, status: 'SUCCESS', include_comments: null })).toEqual([]);
  });

  it('zeigt Ausgang der CLI, Worktree und Testnachweis getrennt', () => {
    expect(
      runFacts({
        ...base, status: 'WARNING', cli_outcome: 'ZEITLIMIT', cli_exit_code: null,
        worktree_has_changes: true, changed_files_count: 4, test_evidence: 'Ran 12 tests in 1.0s OK',
      })
    ).toEqual([
      { label: 'CLI', value: 'Zeitlimit erreicht' },
      { label: 'Worktree', value: '4 Datei(en) geändert' },
      { label: 'Tests laut CLI', value: 'Ran 12 tests in 1.0s OK' },
    ]);
  });

  it('nennt belegte übersprungene Socket-Tests nur, wenn es welche gibt', () => {
    expect(runFacts({ ...base, status: 'SUCCESS', sandbox_skipped_count: 30 })).toEqual([
      { label: 'In der Sandbox übersprungen', value: '30 Test(s) ohne Sockets, offen bis zur CI bzw. zum Prüflauf' },
    ]);
    expect(runFacts({ ...base, status: 'SUCCESS', sandbox_skipped_count: 0 })).toEqual([]);
  });

  it('nennt den Exit-Code und einen unveränderten Worktree', () => {
    expect(runFacts({ ...base, status: 'WARNING', cli_outcome: 'OK', cli_exit_code: 0, worktree_has_changes: false })).toEqual([
      { label: 'CLI', value: 'sauber beendet (Exit-Code 0)' },
      { label: 'Worktree', value: 'keine Änderung' },
    ]);
  });

  it('ist leer bei alten Läufen ohne diese Angaben', () => {
    expect(runFacts({ ...base, status: 'SUCCESS' })).toEqual([]);
  });

  it('zeigt Benutzer und Zeitpunkt bei einem abgebrochenen Lauf (TW-572)', () => {
    const facts = runFacts({
      ...base,
      status: 'CANCELLED',
      cli_outcome: 'ABGEBROCHEN',
      cancelled_by: 'po-user',
      cancelled_at: '2026-12-26T08:30:00Z',
    });
    expect(facts.some((f) => f.label === 'CLI' && f.value === 'abgebrochen')).toBe(true);
    const cancelledFact = facts.find((f) => f.label === 'Abgebrochen');
    expect(cancelledFact).toBeTruthy();
    expect(cancelledFact?.value).toContain('po-user');
  });
});

describe('isQuotaPause', () => {
  it('erkennt die Kontingentpause am Ausgang der CLI', () => {
    expect(isQuotaPause({ cli_outcome: 'KONTINGENT' })).toBe(true);
    expect(isQuotaPause({ cli_outcome: 'FEHLER' })).toBe(false);
    expect(isQuotaPause({})).toBe(false);
    expect(cliOutcomeLabel('KONTINGENT')).toBe('Kontingent erschöpft');
  });
});

describe('cliOutcomeLabel', () => {
  it('lässt unbekannte Werte lesbar durch', () => {
    expect(cliOutcomeLabel('KEINE_SCHREIBRECHTE')).toBe('keine Schreibrechte');
    expect(cliOutcomeLabel('NEU')).toBe('NEU');
    expect(cliOutcomeLabel('')).toBe('');
  });
});

describe('currentRunActivity', () => {
  it('liefert den letzten Fortschrittsschritt für einen laufenden Lauf (TW-527)', () => {
    expect(
      currentRunActivity({
        ...base,
        status: 'PENDING',
        phase: 'LAEUFT',
        steps: [
          { index: 1, step_type: '', type: 'STARTED', title: 'Gestartet', detail: '' },
          { index: 2, step_type: '', type: 'PROGRESS', title: 'liest router.py', detail: '' },
          { index: 3, step_type: '', type: 'PROGRESS', title: 'Tests: python manage.py test', detail: '' },
        ],
      })
    ).toBe('Tests: python manage.py test');
  });

  it('ist leer ohne PROGRESS-Schritt oder nach Abschluss', () => {
    expect(currentRunActivity({ ...base, status: 'PENDING', steps: [{ index: 1, step_type: 'STARTED', title: 'Start', detail: '' }] })).toBe('');
    expect(currentRunActivity({ ...base, status: 'SUCCESS', steps: [{ index: 1, step_type: 'PROGRESS', title: 'liest a.py', detail: '' }] })).toBe('');
  });
});
