import { describe, expect, it } from 'vitest';
import { PlanDraft } from '../types';
import {
  buildConceptExport,
  parseConceptExport,
  countTasks,
  moveTask,
  moveThread,
  orderWarnings,
  parseQuestionsBlock,
  removeTask,
  removeThread,
  sortByPosition,
  stripQuestionsBlock,
} from './conceptPlan';

const draft = (): PlanDraft => ({
  summary_markdown: '',
  threads: [
    {
      key: 'A', title: 'Rollen', objective: '', description: '', priority: 'HIGH', depends_on: [],
      tasks: [
        { key: 'A1', title: 'Modell', description: '', acceptance_criteria: [], required_skill: 'none', category: 'GENERAL', story_points: 1, depends_on: [] },
        { key: 'A2', title: 'API', description: '', acceptance_criteria: [], required_skill: 'none', category: 'GENERAL', story_points: 1, depends_on: ['A1'] },
      ],
    },
    {
      key: 'B', title: 'Katalog', objective: '', description: '', priority: 'MEDIUM', depends_on: ['A'],
      tasks: [{ key: 'B1', title: 'Modelle', description: '', acceptance_criteria: [], required_skill: 'none', category: 'GENERAL', story_points: 1, depends_on: ['A2'] }],
    },
  ],
});

describe('Rückfragen', () => {
  it('liest Optionen aus dem questions-Block und blendet ihn aus', () => {
    const text = 'Frage?\n```questions\n[{"question": "Proxy oder direkt?", "options": ["Proxy", "Direkt"]}]\n```';
    expect(parseQuestionsBlock(text)).toEqual([{ question: 'Proxy oder direkt?', options: ['Proxy', 'Direkt'] }]);
    expect(stripQuestionsBlock(text)).toBe('Frage?');
  });

  it('ignoriert ungültiges JSON', () => {
    expect(parseQuestionsBlock('```questions\nkein json\n```')).toEqual([]);
  });
});

describe('Plan-Entwurf bearbeiten', () => {
  it('verschiebt Threads und Tasks ohne das Original zu ändern', () => {
    const d = draft();
    expect(moveThread(d, 1, -1).threads.map((t) => t.key)).toEqual(['B', 'A']);
    expect(moveTask(d, 0, 0, 1).threads[0].tasks.map((t) => t.key)).toEqual(['A2', 'A1']);
    expect(d.threads[0].key).toBe('A');
    expect(moveThread(d, 0, -1)).toEqual(d);
  });

  it('bereinigt Abhängigkeiten beim Entfernen', () => {
    const withoutA = removeThread(draft(), 0);
    expect(withoutA.threads[0].depends_on).toEqual([]);
    expect(withoutA.threads[0].tasks[0].depends_on).toEqual([]);
    const withoutA1 = removeTask(draft(), 0, 0);
    expect(withoutA1.threads[0].tasks[0].depends_on).toEqual([]);
    expect(countTasks(withoutA1)).toBe(2);
  });

  it('warnt, wenn ein Vorgänger nach hinten rutscht', () => {
    expect(orderWarnings(draft())).toEqual([]);
    expect(orderWarnings(moveThread(draft(), 1, -1))).toEqual([
      'Thread B steht vor seinem Vorgänger A.',
      'Task B1 steht vor seinem Vorgänger A2.',
    ]);
  });
});

describe('sortByPosition', () => {
  it('lässt Listen ohne Position unverändert und stellt Positionen nach vorne', () => {
    const plain: { id: string; position?: number | null }[] = [{ id: 'a' }, { id: 'b' }, { id: 'c' }];
    expect(sortByPosition(plain).map((x) => x.id)).toEqual(['a', 'b', 'c']);
    const mixed = [{ id: 'a', position: null }, { id: 'b', position: 2 }, { id: 'c', position: 1 }];
    expect(sortByPosition(mixed).map((x) => x.id)).toEqual(['c', 'b', 'a']);
  });
});

describe('Export und Import', () => {
  it('liest einen eigenen Export wieder ein', () => {
    const exp = buildConceptExport({ thread_key: 'TH-3', title: 'K', objective: 'Z', documentation_markdown: '# Doc' }, draft());
    const back = parseConceptExport(JSON.stringify(exp));
    expect(back.plan.threads.map((t) => t.key)).toEqual(['A', 'B']);
    expect(back.documentation_markdown).toBe('# Doc');
    expect(back.source_thread_key).toBe('TH-3');
    expect(back.plan.target_structure_markdown).toBe('');
    const withStructure = parseConceptExport(JSON.stringify({ ...exp, plan: { ...exp.plan, target_structure_markdown: 'Backend in backend/apps/x/' } }));
    expect(withStructure.plan.target_structure_markdown).toBe('Backend in backend/apps/x/');
    expect(back.plan.release).toEqual({ version: '', title: '', goal: '' });
    const withRelease = parseConceptExport(JSON.stringify({ ...exp, plan: { ...exp.plan, release: { title: 'Rollen', version: 'v1.5.0' } } }));
    expect(withRelease.plan.release).toEqual({ version: 'v1.5.0', title: 'Rollen', goal: '' });
  });

  it('lehnt fremde oder leere Dateien ab', () => {
    expect(() => parseConceptExport('nope')).toThrow('kein gültiges JSON');
    expect(() => parseConceptExport('{"format": "x"}')).toThrow('kein KIKokon-Plan-Export');
    expect(() => parseConceptExport('{"format": "kikokon-concept-plan", "plan": {"threads": []}}')).toThrow('keinen Plan');
  });

  it('liest Exporte im alten Format weiter (Bestandsdaten, TW-505)', () => {
    const exp = buildConceptExport({ thread_key: 'TH-3', title: 'K', objective: 'Z', documentation_markdown: '' }, draft());
    expect(exp.format).toBe('kikokon-concept-plan');
    const legacy = { ...exp, format: 'threadweaver-concept-plan' };
    expect(parseConceptExport(JSON.stringify(legacy)).plan.threads.map((t) => t.key)).toEqual(['A', 'B']);
  });
});
