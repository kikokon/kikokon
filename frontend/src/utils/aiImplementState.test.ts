import { describe, expect, it } from 'vitest';
import {
  describeAiStop,
  describeExistingAiCode,
  findFollowupStep,
  getAiDialogStartBlock,
  getAiImplementState,
  getTaskDialogAiButton,
  parseAiStop,
  shouldOfferSnippetSave, isAiDoneAwaitingRelease } from './aiImplementState';

const base = {
  status: 'IN_PROGRESS' as const,
  is_paused: false,
  is_for_developer: false,
  has_active_ai_run: false,
  has_ai_result: false,
};

describe('getAiImplementState', () => {
  it('bietet ohne bisherigen KI-Lauf „KI-Umsetzung starten“ an', () => {
    const s = getAiImplementState(base);
    expect(s.canStart).toBe(true);
    expect(s.isFollowUp).toBe(false);
    expect(s.label).toBe('KI-Umsetzung starten');
    expect(s.icon).toBe('pi pi-sparkles');
  });

  it('wird nach einem abgeschlossenen KI-Lauf zur „KI-Nachbesserung“ und bleibt startbar', () => {
    const s = getAiImplementState({ ...base, has_ai_result: true });
    expect(s.canStart).toBe(true);
    expect(s.isFollowUp).toBe(true);
    expect(s.label).toBe('KI-Nachbesserung');
    expect(s.icon).toBe('pi pi-wrench');
    expect(s.tooltip).toContain('nichts wird verworfen');
  });

  it('sperrt weiterhin bei Not-Aus, Human Challenge, laufendem Lauf und falschem Status', () => {
    expect(getAiImplementState({ ...base, is_paused: true }).canStart).toBe(false);
    expect(getAiImplementState({ ...base, is_for_developer: true }).canStart).toBe(false);
    expect(getAiImplementState({ ...base, has_active_ai_run: true, has_ai_result: true }).canStart).toBe(false);
    expect(getAiImplementState({ ...base, status: 'REFINEMENT' }).canStart).toBe(false);
    expect(getAiImplementState({ ...base, status: 'REVIEW', has_ai_result: true }).canStart).toBe(false);
  });
});

describe('getTaskDialogAiButton (TW-115)', () => {
  it.each(['TODO', 'REFINEMENT'] as const)('deaktiviert den Knopf im Status %s und zeigt einen Hinweis', (status) => {
    const b = getTaskDialogAiButton({ ...base, status });
    expect(b.disabled).toBe(true);
    expect(b.hint).toContain('In Bearbeitung');
    expect(b.tooltip).toBe(b.hint);
  });

  it('erlaubt den Start im Status IN_PROGRESS ohne Hinweis', () => {
    const b = getTaskDialogAiButton(base);
    expect(b.disabled).toBe(false);
    expect(b.hint).toBeNull();
    expect(b.label).toBe('KI-Umsetzung starten');
    expect(b.icon).toBe('pi pi-sparkles');
  });

  it('bietet im IN_PROGRESS nach einem Lauf die KI-Nachbesserung an', () => {
    const b = getTaskDialogAiButton({ ...base, has_ai_result: true });
    expect(b.disabled).toBe(false);
    expect(b.label).toBe('KI-Nachbesserung');
  });

  it('deaktiviert den Knopf während eines laufenden KI-Laufs', () => {
    const b = getTaskDialogAiButton({ ...base, has_active_ai_run: true });
    expect(b.disabled).toBe(true);
    expect(b.label).toBe('KI-Umsetzung läuft…');
    expect(b.icon).toBe('pi pi-spin pi-spinner');
  });

  it('öffnet im REVIEW weiterhin Worktree & Test-Preview', () => {
    const b = getTaskDialogAiButton({ ...base, status: 'REVIEW', has_ai_result: true });
    expect(b.disabled).toBe(false);
    expect(b.label).toBe('Worktree & Test-Preview');
  });

  it('öffnet im Status „Freigegeben“ den PR-/Worktree-Dialog (PR mergen, Abgleich)', () => {
    const b = getTaskDialogAiButton({ ...base, status: 'APPROVED', has_ai_result: true });
    expect(b.disabled).toBe(false);
    expect(b.label).toBe('Pull-Request & Worktree');
    expect(b.hint).toBeNull();
  });

  it('deaktiviert den Knopf bei blockierten Tasks', () => {
    expect(getTaskDialogAiButton({ ...base, status: 'BLOCKED' }).disabled).toBe(true);
  });

  it('öffnet bei fertigen Tasks den Worktree zum Aufräumen (TW-767)', () => {
    for (const status of ['DONE', 'CLOSED', 'WONT_DO'] as const) {
      expect(getTaskDialogAiButton({ ...base, status })).toMatchObject({ disabled: false, label: 'Worktree aufräumen' });
    }
  });
});

describe('describeExistingAiCode', () => {
  it('liefert null ohne Worktree oder ohne Änderungen', () => {
    expect(describeExistingAiCode(null)).toBeNull();
    expect(describeExistingAiCode({ exists: false, has_changes: true })).toBeNull();
    expect(describeExistingAiCode({ exists: true, has_changes: false, changed_files: [] })).toBeNull();
  });

  it('nennt Branch und Anzahl geänderter Dateien', () => {
    const hint = describeExistingAiCode({
      exists: true,
      has_changes: true,
      branch: 'ai/tw-80',
      changed_files: ['a.ts', 'b.ts', 'c.py'],
    });
    expect(hint).toContain('ai/tw-80');
    expect(hint).toContain('3 Dateien geändert');
    expect(hint).toContain('nicht verworfen');
  });

  it('formuliert eine einzelne Datei im Singular', () => {
    expect(
      describeExistingAiCode({ exists: true, has_changes: true, branch: 'ai/tw-1', changed_files: ['x.ts'] })
    ).toContain('1 Datei geändert');
  });
});

describe('shouldOfferSnippetSave', () => {
  it('zeigt den Snippet-Knopf nur ohne Worktree und nur mit Ergebnis', () => {
    expect(shouldOfferSnippetSave({ hasResult: true, worktreeMode: false })).toBe(true);
    expect(shouldOfferSnippetSave({ hasResult: false, worktreeMode: false })).toBe(false);
    expect(shouldOfferSnippetSave({ hasResult: true, worktreeMode: true })).toBe(false);
    expect(shouldOfferSnippetSave({ hasResult: true, worktreeMode: false, worktreeExists: true })).toBe(false);
  });
});

describe('parseAiStop', () => {
  it('erkennt einen wegen veralteter Beschreibung gestoppten Lauf', () => {
    expect(parseAiStop('NEEDS_REDESIGN: Modell existiert schon.\n\n---\n\nVolle Ausgabe …')).toEqual({
      kind: 'NEEDS_REDESIGN',
      reason: 'Modell existiert schon.',
    });
  });

  it('erkennt einen Duplikat-Task (gibt es schon)', () => {
    const stop = parseAiStop('ALREADY_DONE: Steckt seit #111 in utils/tableSort.ts.\n\n---\n\n…');
    expect(stop).toEqual({ kind: 'ALREADY_DONE', reason: 'Steckt seit #111 in utils/tableSort.ts.' });
    expect(describeAiStop(stop!).title).toBe('Gibt es schon');
  });

  it('liefert null für normale Läufe', () => {
    expect(parseAiStop('Umgesetzt. NEEDS_REDESIGN: nicht nötig')).toBeNull();
    expect(parseAiStop(undefined)).toBeNull();
  });
});

describe('findFollowupStep', () => {
  it('findet den Folgetask-Schritt eines Laufs', () => {
    const steps = [
      { type: 'STARTED', title: 'Umsetzung gestartet', detail: '' },
      { type: 'FOLLOWUPS', title: '2 Folgetask(s) angelegt', detail: '- TW-120: A\n- TW-121: B' },
    ];
    expect(findFollowupStep(steps)).toEqual({ title: '2 Folgetask(s) angelegt', detail: '- TW-120: A\n- TW-121: B' });
    expect(findFollowupStep([{ type: 'COMPLETED', title: 'fertig' }])).toBeNull();
    expect(findFollowupStep(undefined)).toBeNull();
  });
});

describe('getAiDialogStartBlock (TW-129)', () => {
  const task = (status: string, extra: Record<string, boolean> = {}) =>
    ({ status, is_paused: false, is_for_developer: false, ...extra }) as Parameters<typeof getAiDialogStartBlock>[0];

  it('lässt den Start nur in „In Bearbeitung“ zu und nennt sonst den Grund', () => {
    expect(getAiDialogStartBlock(task('IN_PROGRESS'), false)).toBeNull();
    expect(getAiDialogStartBlock(task('TODO'), false)).toContain('In Bearbeitung');
    expect(getAiDialogStartBlock(task('REFINEMENT'), false)).toContain('In Bearbeitung');
    for (const status of ['REVIEW', 'APPROVED', 'DONE', 'CLOSED', 'BLOCKED']) {
      expect(getAiDialogStartBlock(task(status), false)).toContain('nur im Status „In Bearbeitung“');
    }
  });

  it('sperrt bei Not-Aus und Human Challenge', () => {
    expect(getAiDialogStartBlock(task('IN_PROGRESS', { is_paused: true }), false)).toContain('Not-Aus');
    expect(getAiDialogStartBlock(task('IN_PROGRESS', { is_for_developer: true }), false)).toContain('Entwickler');
  });

  it('lässt einen lesenden Schärfungslauf in jedem Status zu und entscheidet ohne Status nichts', () => {
    expect(getAiDialogStartBlock(task('REFINEMENT'), true)).toBeNull();
    expect(getAiDialogStartBlock(null, false)).toBeNull();
  });
});

describe('isAiDoneAwaitingRelease (TW-105)', () => {
  const t = (status: string, over: Record<string, unknown> = {}) => ({ status, has_ai_result: true, has_active_ai_run: false, ...over }) as any;

  it('gilt nur für Tasks in Arbeit mit fertigem KI-Ergebnis und ohne laufenden Lauf', () => {
    expect(isAiDoneAwaitingRelease(t('IN_PROGRESS'))).toBe(true);
    expect(isAiDoneAwaitingRelease(t('IN_PROGRESS', { has_active_ai_run: true }))).toBe(false); // Nachbesserung läuft
    expect(isAiDoneAwaitingRelease(t('IN_PROGRESS', { has_ai_result: false }))).toBe(false);
    expect(isAiDoneAwaitingRelease(t('APPROVED'))).toBe(false); // schon freigegeben
    expect(isAiDoneAwaitingRelease(t('REVIEW'))).toBe(false);
    expect(isAiDoneAwaitingRelease(t('TODO'))).toBe(false);
  });
});
