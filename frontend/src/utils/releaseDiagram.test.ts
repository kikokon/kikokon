import { describe, expect, it, vi } from 'vitest';
import { buildReleaseDiagram, diagramTaskNodeIds, nodeIdForTask, nodeMetaForTasks } from './releaseDiagram';

const task = (n: number, over: Record<string, unknown> = {}) =>
  ({ id: `t${n}`, task_key: `TW-${n}`, task_number: n, title: `Task ${n}`, status: 'TODO', links: [], release_id: 'r1', ...over }) as any;
const blocks = (other: number, direction: 'OUTGOING' | 'INCOMING') => ({ link_type: 'BLOCKS', direction, related_task_id: `t${other}` });

describe('buildReleaseDiagram (TW-111)', () => {
  it('macht aus Tasks Knoten und aus Abhängigkeiten Pfeile in der richtigen Richtung', () => {
    const a = task(12, { title: 'Datenmodell', links: [blocks(13, 'OUTGOING')] });
    const b = task(13, { title: 'Filter', links: [blocks(12, 'INCOMING'), { link_type: 'RELATES_TO', direction: 'OUTGOING', related_task_id: 't14' }] });
    const c = task(14);
    const code = buildReleaseDiagram([b, c, a], [a, b, c]);
    expect(code.split('\n')).toEqual([
      'flowchart LR',
      '  TW12["TW-12: Datenmodell"]',
      '  TW13["TW-13: Filter"]',
      '  TW14["TW-14: Task 14"]',
      '  TW12 --> TW13', // einmal, obwohl beide Tasks die Beziehung nennen
    ]);
  });

  it('zeigt Blocker aus anderen Releases gestrichelt und entschärft Sonderzeichen im Titel', () => {
    const outside = task(7, { title: 'Vorarbeit', release_id: 'r0' });
    const inside = task(8, { title: 'Filter "A|B" <b>[x]</b> ' + 'sehr lang '.repeat(10), links: [blocks(7, 'INCOMING')] });
    const code = buildReleaseDiagram([inside], [outside, inside]);
    expect(code).toContain('TW7(["TW-7: Vorarbeit (anderes Release)"])');
    expect(code).toContain('  TW7 -.-> TW8');
    const line = code.split('\n').find((l) => l.startsWith('  TW8['))!;
    expect(line).not.toMatch(/[<>|]|\[x\]/);
    expect(line.slice(line.indexOf('"') + 1, line.lastIndexOf('"'))).not.toContain('"');
    expect(line.length).toBeLessThan(90);
  });

  it('sagt bei einem leeren Release, dass nichts zugeordnet ist', () => {
    expect(buildReleaseDiagram([], [])).toContain('noch keine Tasks zugeordnet');
  });
});

describe('nodeMetaForTasks (TW-111)', () => {
  const tasks = [task(12, { status: 'IN_PROGRESS', title: 'Datenmodell' }), task(13, { status: 'CLOSED' })];

  it('findet Task-Knoten auch in von Hand geschriebenem Text und färbt sie nach Status', () => {
    const code = 'flowchart LR\n  START(["Antrag"]) --> TW12["Modell"]\n  TW12 --> TW13\n  TW13 --> TW99["gibt es nicht"]\n  TW12 --> ENDE{"Abnahme?"}';
    expect(diagramTaskNodeIds(code)).toEqual(['TW12', 'TW13', 'TW99']);
    const open = vi.fn();
    const meta = nodeMetaForTasks(code, tasks, open);
    expect(meta.TW12).toMatchObject({ fill: '#dbeafe', title: 'TW-12: Datenmodell – In Arbeit' });
    expect(meta.TW13.fill).toBe('#dcfce7');
    expect(meta.TW99.title).toContain('gibt es nicht');
    expect(meta.TW99.onClick).toBeUndefined();
    expect(meta.START).toBeUndefined(); // eigene Schritte bleiben, wie sie sind
    meta.TW12.onClick!();
    expect(open).toHaveBeenCalledWith(tasks[0]);
  });

  it('leitet die Knoten-ID aus der Task-Nummer ab', () => {
    expect(nodeIdForTask({ task_key: 'TW-12', task_number: 12 })).toBe('TW12');
    expect(nodeIdForTask({ task_key: 'TW-7', task_number: undefined } as any)).toBe('TW7');
    expect(nodeIdForTask({ task_key: '', task_number: undefined } as any)).toBe('');
  });
});
