import { describe, expect, it } from 'vitest';
import { cliOutcomeLabel, formatDuration, isQuotaPause, runFacts, runPhase, runPhaseLabel } from './runDisplay';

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

  it('nennt den Exit-Code und einen unveränderten Worktree', () => {
    expect(runFacts({ ...base, status: 'WARNING', cli_outcome: 'OK', cli_exit_code: 0, worktree_has_changes: false })).toEqual([
      { label: 'CLI', value: 'sauber beendet (Exit-Code 0)' },
      { label: 'Worktree', value: 'keine Änderung' },
    ]);
  });

  it('ist leer bei alten Läufen ohne diese Angaben', () => {
    expect(runFacts({ ...base, status: 'SUCCESS' })).toEqual([]);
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
