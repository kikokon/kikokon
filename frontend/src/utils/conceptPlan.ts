import { PlanDraft, PlanTaskDraft, PlanThreadDraft } from '../types';

export interface ConceptQuestion {
  question: string;
  options: string[];
}

/** Entfernt einen ```questions-Block aus einer KI-Antwort (für die Anzeige). */
export const stripQuestionsBlock = (content: string): string =>
  content.replace(/```questions\s*[\s\S]*?```/gi, '').trim();

/** Liest Rückfragen mit Optionen aus einem ```questions-Block (JSON). Ungültige Blöcke ergeben eine leere Liste. */
export const parseQuestionsBlock = (content: string): ConceptQuestion[] => {
  const match = content.match(/```questions\s*([\s\S]*?)```/i);
  if (!match) return [];
  try {
    const data = JSON.parse(match[1]);
    if (!Array.isArray(data)) return [];
    return data
      .filter((q) => q && typeof q.question === 'string' && q.question.trim())
      .map((q) => ({
        question: String(q.question).trim(),
        options: Array.isArray(q.options) ? q.options.map((o: unknown) => String(o)).filter(Boolean) : [],
      }))
      .slice(0, 6);
  } catch {
    return [];
  }
};

const clone = (draft: PlanDraft): PlanDraft => JSON.parse(JSON.stringify(draft));

const move = <T,>(list: T[], index: number, delta: number): T[] => {
  const target = index + delta;
  if (index < 0 || index >= list.length || target < 0 || target >= list.length) return list;
  const next = [...list];
  const [item] = next.splice(index, 1);
  next.splice(target, 0, item);
  return next;
};

export const moveThread = (draft: PlanDraft, index: number, delta: number): PlanDraft => {
  const next = clone(draft);
  next.threads = move(next.threads, index, delta);
  return next;
};

export const moveTask = (draft: PlanDraft, threadIndex: number, taskIndex: number, delta: number): PlanDraft => {
  const next = clone(draft);
  const thread = next.threads[threadIndex];
  if (!thread) return draft;
  thread.tasks = move(thread.tasks, taskIndex, delta);
  return next;
};

/** Entfernt einen Thread samt Tasks und alle Abhängigkeiten, die auf ihn oder seine Tasks zeigen. */
export const removeThread = (draft: PlanDraft, threadIndex: number): PlanDraft => {
  const next = clone(draft);
  const removed = next.threads[threadIndex];
  if (!removed) return draft;
  const taskKeys = new Set(removed.tasks.map((t) => t.key));
  next.threads.splice(threadIndex, 1);
  next.threads.forEach((th) => {
    th.depends_on = th.depends_on.filter((k) => k !== removed.key);
    th.tasks.forEach((t) => {
      t.depends_on = t.depends_on.filter((k) => !taskKeys.has(k));
    });
  });
  return next;
};

/** Entfernt einen Task und alle Abhängigkeiten, die auf ihn zeigen. */
export const removeTask = (draft: PlanDraft, threadIndex: number, taskIndex: number): PlanDraft => {
  const next = clone(draft);
  const thread = next.threads[threadIndex];
  const removed = thread?.tasks[taskIndex];
  if (!thread || !removed) return draft;
  thread.tasks.splice(taskIndex, 1);
  next.threads.forEach((th) =>
    th.tasks.forEach((t) => {
      t.depends_on = t.depends_on.filter((k) => k !== removed.key);
    }),
  );
  return next;
};

export const updateThreadField = <K extends keyof PlanThreadDraft>(
  draft: PlanDraft,
  threadIndex: number,
  field: K,
  value: PlanThreadDraft[K],
): PlanDraft => {
  const next = clone(draft);
  if (next.threads[threadIndex]) next.threads[threadIndex][field] = value;
  return next;
};

export const updateTaskField = <K extends keyof PlanTaskDraft>(
  draft: PlanDraft,
  threadIndex: number,
  taskIndex: number,
  field: K,
  value: PlanTaskDraft[K],
): PlanDraft => {
  const next = clone(draft);
  const task = next.threads[threadIndex]?.tasks[taskIndex];
  if (task) task[field] = value;
  return next;
};

/** Hinweise auf Abhängigkeiten, die gegen die Reihenfolge laufen (Vorgänger steht weiter hinten). */
export const orderWarnings = (draft: PlanDraft): string[] => {
  const warnings: string[] = [];
  const threadPos = new Map(draft.threads.map((t, i) => [t.key, i]));
  const taskPos = new Map<string, number>();
  let counter = 0;
  draft.threads.forEach((th) => th.tasks.forEach((t) => taskPos.set(t.key, counter++)));
  draft.threads.forEach((th, i) => {
    th.depends_on.forEach((dep) => {
      if ((threadPos.get(dep) ?? -1) > i) warnings.push(`Thread ${th.key} steht vor seinem Vorgänger ${dep}.`);
    });
    th.tasks.forEach((t) => {
      t.depends_on.forEach((dep) => {
        if ((taskPos.get(dep) ?? -1) > (taskPos.get(t.key) ?? 0)) warnings.push(`Task ${t.key} steht vor seinem Vorgänger ${dep}.`);
      });
    });
  });
  return warnings;
};

export const countTasks = (draft: PlanDraft): number => draft.threads.reduce((sum, t) => sum + t.tasks.length, 0);

export const PROVIDER_LABELS: Record<string, string> = {
  'worker-claude': 'Claude Code CLI (Worker)',
  'worker-agy': 'Google Antigravity CLI (Worker)',
  'worker-codex': 'Codex CLI (Worker, ChatGPT-Abo)',
  litellm: 'LiteLLM-Gateway (eigener API-Token)',
};

/** Sortiert nach Position (leere Positionen zuletzt) und behält sonst die bisherige Reihenfolge bei. */
export const sortByPosition = <T extends { position?: number | null }>(items: T[]): T[] =>
  items
    .map((item, index) => ({ item, index }))
    .sort((a, b) => {
      const pa = a.item.position ?? Number.POSITIVE_INFINITY;
      const pb = b.item.position ?? Number.POSITIVE_INFINITY;
      return pa === pb ? a.index - b.index : pa - pb;
    })
    .map(({ item }) => item);

export const CONCEPT_EXPORT_FORMAT = 'kikokon-concept-plan';
/**
 * Bestandsdaten (TW-505, dauerhaft): Exportdateien älterer Versionen liegen bei Anwendern als
 * Dateien und bleiben importierbar. Exportiert wird nur noch CONCEPT_EXPORT_FORMAT.
 */
export const LEGACY_CONCEPT_EXPORT_FORMATS = ['threadweaver-concept-plan'];

export interface ConceptExport {
  format: typeof CONCEPT_EXPORT_FORMAT;
  version: 1;
  exported_at: string;
  source_thread_key: string;
  title: string;
  objective: string;
  documentation_markdown: string;
  plan: PlanDraft;
}

export const buildConceptExport = (
  concept: { thread_key: string; title: string; objective: string; documentation_markdown: string },
  plan: PlanDraft,
): ConceptExport => ({
  format: CONCEPT_EXPORT_FORMAT,
  version: 1,
  exported_at: new Date().toISOString(),
  source_thread_key: concept.thread_key,
  title: concept.title,
  objective: concept.objective,
  documentation_markdown: concept.documentation_markdown,
  plan,
});

/** Liest eine Export-Datei. Wirft einen Fehler mit verständlicher Meldung, wenn sie nicht passt. */
export const parseConceptExport = (raw: string): ConceptExport => {
  let data: any;
  try {
    data = JSON.parse(raw);
  } catch {
    throw new Error('Die Datei ist kein gültiges JSON.');
  }
  if (!data || (data.format !== CONCEPT_EXPORT_FORMAT && !LEGACY_CONCEPT_EXPORT_FORMATS.includes(data.format))) {
    throw new Error('Die Datei ist kein KIKokon-Plan-Export.');
  }
  if (!data.plan || !Array.isArray(data.plan.threads) || data.plan.threads.length === 0) {
    throw new Error('Der Export enthält keinen Plan mit Threads.');
  }
  return {
    format: CONCEPT_EXPORT_FORMAT,
    version: 1,
    exported_at: String(data.exported_at || ''),
    source_thread_key: String(data.source_thread_key || ''),
    title: String(data.title || ''),
    objective: String(data.objective || ''),
    documentation_markdown: String(data.documentation_markdown || ''),
    plan: {
      summary_markdown: String(data.plan.summary_markdown || ''),
      target_structure_markdown: String(data.plan.target_structure_markdown || ''),
      release: {
        version: String(data.plan.release?.version || ''),
        title: String(data.plan.release?.title || ''),
        goal: String(data.plan.release?.goal || ''),
      },
      threads: data.plan.threads,
    },
  };
};
