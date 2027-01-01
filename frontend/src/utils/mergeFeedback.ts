import type { ReleaseGateTask, ReleaseMergeResult } from '../types';

type Entry = ReleaseMergeResult['skipped'][number];

/** Kurzer Name des Hindernisses. Der Text vom Server sagt oft nur, was zu tun ist. */
const REASON_LABEL: Record<string, string> = {
  approval_required: 'Nicht freigegeben',
  conflict: 'Konflikt',
  ci_failure: 'CI rot',
  ci_pending: 'CI läuft noch',
  ci_none: 'CI fehlt',
  ci_unknown: 'CI-Stand unbekannt',
};

function reasonText({ reason, message }: Entry): string {
  const label = REASON_LABEL[reason];
  if (!label) return message;
  return `${label}. ${message.replace(/^CI-Status: \w+\.\s*/, '')}`.trim();
}

/** Meldung nach „Merge freigeben“ (TW-737): zuerst das Ergebnis, dann nur echte Hindernisse. */
export function mergeFeedback(result: ReleaseMergeResult, tasks: Pick<ReleaseGateTask, 'task_id' | 'task_key'>[]): string {
  const keys = new Map(tasks.map((task) => [task.task_id, task.task_key]));
  const name = (item: { task_id: string; pr_number?: number | null }) =>
    keys.get(item.task_id) || (item.pr_number ? `PR #${item.pr_number}` : 'Task ohne Kürzel');

  const count = result.merged.length;
  const parts = [
    count === 0
      ? 'Kein Pull-Request gemergt.'
      : `${count} ${count === 1 ? 'Pull-Request' : 'Pull-Requests'} gemergt (${result.merged.map(name).join(', ')}).`,
  ];

  const obstacles = new Map<string, string[]>();
  let withoutPr = 0;
  for (const item of result.skipped) {
    if (item.reason === 'no_pr') {
      withoutPr += 1;
      continue;
    }
    const text = reasonText(item);
    obstacles.set(text, [...(obstacles.get(text) ?? []), name(item)]);
  }
  if (withoutPr) parts.push(withoutPr === 1 ? '1 Task hat noch keinen Pull-Request.' : `${withoutPr} Tasks haben noch keinen Pull-Request.`);
  if (obstacles.size) {
    parts.push(`Nicht gemergt: ${[...obstacles].map(([text, names]) => `${names.join(', ')}: ${text}`).join(' · ')}`);
  }
  return parts.join(' ');
}
