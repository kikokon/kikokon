import { describe, expect, it } from 'vitest';
import { TASK_FLOW_CODE, TASK_FLOW_STEPS, locateTask } from './taskFlow';

const t = (over: Record<string, unknown> = {}) =>
  ({ status: 'IN_PROGRESS', is_paused: false, has_active_ai_run: false, has_ai_result: false, links: [], release_version: 'DRAFT-2', ...over }) as any;

describe('locateTask (TW-100)', () => {
  it('ordnet jeden Status einem Schritt zu', () => {
    const cases: Array<[Record<string, unknown>, string]> = [
      [{ status: 'TODO' }, 'BEREIT'],
      [{ status: 'REFINEMENT' }, 'SCHAERFUNG'],
      [{}, 'INARBEIT'],
      [{ has_active_ai_run: true }, 'KILAEUFT'],
      [{ has_ai_result: true }, 'KIFERTIG'],
      [{ has_ai_result: true, has_active_ai_run: true }, 'KILAEUFT'], // Nachbesserung läuft
      [{ status: 'APPROVED' }, 'FREIGEGEBEN'],
      [{ status: 'REVIEW' }, 'REVIEW'],
      [{ status: 'DONE' }, 'ERLEDIGT'],
      [{ status: 'CLOSED' }, 'GESCHLOSSEN'],
      [{ status: 'BLOCKED' }, 'BLOCKIERT'],
      [{ status: 'WONT_DO' }, 'VERWORFEN'],
    ];
    for (const [over, step] of cases) expect(locateTask(t(over)).stepId, JSON.stringify(over)).toBe(step);
  });

  it('nennt, worauf der Task wartet, samt Vorgänger und Nachfolger', () => {
    const done = locateTask(t({ has_ai_result: true }));
    expect(done.label).toBe('KI fertig, wartet auf Freigabe');
    expect(done.waitingFor).toContain('Freigeben');
    expect(done.next).toBe('Freigegeben (Pull-Request)');
    expect(done.previous).toBe('KI-Umsetzung läuft');

    expect(locateTask(t({ status: 'APPROVED', forgejo_pr_number: 251 })).waitingFor).toContain('Pull-Request #251');
    expect(locateTask(t({ release_version: null })).waitingFor).toContain('Zuordnung zu einem Release');
    expect(locateTask(t({ status: 'CLOSED' })).waitingFor).toBe('Auf nichts mehr.');
  });

  it('stellt offene Blocker und den Not-Aus voran, aber nicht bei erledigten Tasks', () => {
    const links = [
      { link_type: 'BLOCKS', direction: 'INCOMING', related_task_key: 'TW-139', related_task_title: 'Datenmodell', related_task_status: 'IN_PROGRESS' },
      { link_type: 'BLOCKS', direction: 'INCOMING', related_task_key: 'TW-140', related_task_title: 'Fertig', related_task_status: 'CLOSED' },
      { link_type: 'BLOCKS', direction: 'OUTGOING', related_task_key: 'TW-150', related_task_title: 'Später', related_task_status: 'TODO' },
    ];
    const waiting = locateTask(t({ status: 'TODO', links })).waitingFor;
    expect(waiting).toMatch(/^Auf TW-139 \(hängt davon ab\)/);
    expect(waiting).not.toContain('TW-140');
    expect(waiting).not.toContain('TW-150');
    expect(locateTask(t({ is_paused: true, links })).waitingFor).toContain('pausiert (Not-Aus)');
    expect(locateTask(t({ status: 'DONE', is_paused: true, links })).waitingFor).not.toContain('Not-Aus');
  });

  it('der Diagrammtext enthält jeden Schritt als Knoten', () => {
    for (const step of TASK_FLOW_STEPS) expect(TASK_FLOW_CODE).toContain(`${step.id}["${step.label}"]`);
    expect(TASK_FLOW_CODE.startsWith('flowchart LR')).toBe(true);
  });
});
