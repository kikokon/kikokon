import type { Task } from '../types';
import { isAiDoneAwaitingRelease } from './aiImplementState';

/** Die Schritte, die ein Task in KIKokon durchläuft (TW-100). Die IDs sind zugleich die Knoten im Diagramm. */
export const TASK_FLOW_STEPS = [
  { id: 'BEREIT', label: 'Bereit', what: 'Der Task ist angelegt und wartet darauf, geschärft oder begonnen zu werden.', next: 'Schärfen oder direkt auf „In Arbeit“ ziehen.' },
  { id: 'SCHAERFUNG', label: 'Schärfung', what: 'Die Anforderung wird geklärt, auf Wunsch mit der KI (Rückfragen, Akzeptanzkriterien).', next: 'Wenn klar ist, was zu tun ist: auf „In Arbeit“ ziehen.' },
  { id: 'INARBEIT', label: 'In Arbeit', what: 'Der Task ist begonnen. Ein Release muss zugeordnet sein; die Überschneidungsprüfung läuft beim Wechsel.', next: '„Mit KI umsetzen“ starten, den Automatiklauf starten oder von Hand umsetzen.' },
  { id: 'KILAEUFT', label: 'KI-Umsetzung läuft', what: 'Die KI arbeitet im geschützten Zweig des Tasks auf dem Worker.', next: 'Abwarten. Rückfragen der KI erscheinen im Posteingang.' },
  { id: 'KIFERTIG', label: 'KI fertig, wartet auf Freigabe', what: 'Die Umsetzung liegt auf dem Zweig des Tasks. Der Status bleibt „In Arbeit“.', next: 'Ergebnis ansehen, dann „Freigeben“ (Push und Pull-Request) oder nachbessern lassen.' },
  { id: 'FREIGEGEBEN', label: 'Freigegeben (Pull-Request)', what: 'Der Pull-Request ist offen. Die CI prüft; bei Repos ohne CI der Prüflauf im Worktree.', next: '„PR mergen“, sobald die Prüfung grün ist. Das entscheidet immer der PO.' },
  { id: 'REVIEW', label: 'Review / Test', what: 'Der Code ist im Zielbranch. Test-Bereitstellung und Abnahme folgen.', next: 'Auf Test prüfen, dann erledigen. Prod wird über das Release ausgerollt.' },
  { id: 'ERLEDIGT', label: 'Erledigt', what: 'Abgenommen. Der Task bleibt sichtbar, bis Thread und Abhängigkeiten fertig sind.', next: 'Schließen, wenn nichts mehr offen ist.' },
  { id: 'GESCHLOSSEN', label: 'Geschlossen', what: 'Nichts mehr offen, der Code ist im Hauptbranch. Das Forgejo-Issue wird geschlossen.', next: '' },
] as const;

export type TaskFlowStepId = (typeof TASK_FLOW_STEPS)[number]['id'] | 'BLOCKIERT' | 'VERWORFEN';

/** Der Ablauf als Diagrammtext. Die Seitenäste (blockiert, verworfen) hängen an den Stellen, an denen sie vorkommen. */
export const TASK_FLOW_CODE = [
  'flowchart LR',
  ...TASK_FLOW_STEPS.map((s) => `  ${s.id}["${s.label}"]`),
  '  BLOCKIERT["Blockiert"]',
  '  VERWORFEN["Verworfen"]',
  '  BEREIT --> SCHAERFUNG --> INARBEIT --> KILAEUFT --> KIFERTIG --> FREIGEGEBEN --> REVIEW --> ERLEDIGT --> GESCHLOSSEN',
  '  BEREIT --> INARBEIT',
  '  INARBEIT -->|von Hand| FREIGEGEBEN',
  '  KIFERTIG -->|nachbessern| KILAEUFT',
  '  INARBEIT -.-> BLOCKIERT -.-> INARBEIT',
  '  BEREIT -.-> VERWORFEN',
].join('\n');

type FlowTask = Pick<Task, 'status' | 'is_paused' | 'has_active_ai_run' | 'has_ai_result' | 'forgejo_pr_number' | 'forgejo_pr_merged' | 'links' | 'release_version'>;

const FINISHED = ['DONE', 'CLOSED', 'WONT_DO'];

export interface TaskFlowPosition {
  stepId: TaskFlowStepId;
  label: string;
  /** Worauf der Task gerade wartet, in einem Satz. */
  waitingFor: string;
  previous: string;
  next: string;
}

/** Wo steht der Task im Ablauf, und worauf wartet er? Ohne Personen (TW-14 gibt es noch nicht). */
export function locateTask(task: FlowTask): TaskFlowPosition {
  const stepId: TaskFlowStepId =
    task.status === 'WONT_DO' ? 'VERWORFEN'
    : task.status === 'BLOCKED' ? 'BLOCKIERT'
    : task.status === 'CLOSED' ? 'GESCHLOSSEN'
    : task.status === 'DONE' ? 'ERLEDIGT'
    : task.status === 'REVIEW' ? 'REVIEW'
    : task.status === 'APPROVED' ? 'FREIGEGEBEN'
    : task.status === 'REFINEMENT' ? 'SCHAERFUNG'
    : task.status === 'TODO' ? 'BEREIT'
    : task.has_active_ai_run ? 'KILAEUFT'
    : isAiDoneAwaitingRelease(task) ? 'KIFERTIG'
    : 'INARBEIT';

  const index = TASK_FLOW_STEPS.findIndex((s) => s.id === stepId);
  const step = index >= 0 ? TASK_FLOW_STEPS[index] : null;
  const blockers = (task.links ?? []).filter(
    (l) => l.link_type === 'BLOCKS' && l.direction === 'INCOMING' && !FINISHED.includes(l.related_task_status),
  );

  let waitingFor = step?.next || '';
  if (stepId === 'VERWORFEN') waitingFor = 'Auf nichts. Der Task wurde verworfen und lässt sich über den Status wieder öffnen.';
  else if (stepId === 'BLOCKIERT') waitingFor = 'Darauf, dass der Blocker gelöst und der Task wieder auf „In Arbeit“ gesetzt wird.';
  else if (stepId === 'GESCHLOSSEN') waitingFor = 'Auf nichts mehr.';
  else if (stepId === 'FREIGEGEBEN' && task.forgejo_pr_number && !task.forgejo_pr_merged)
    waitingFor = `Auf die Prüfung und den Merge von Pull-Request #${task.forgejo_pr_number} durch den PO.`;
  else if (stepId === 'INARBEIT' && !task.release_version)
    waitingFor = 'Auf die Zuordnung zu einem Release; ohne sie startet keine Umsetzung.';

  const open = !FINISHED.includes(task.status);
  if (open && task.is_paused) waitingFor = 'Der Task ist pausiert (Not-Aus). Bis das aufgehoben ist, läuft keine KI.';
  else if (open && blockers.length > 0) {
    const names = blockers.map((b) => b.related_task_key || `„${b.related_task_title}“`).join(', ');
    waitingFor = `Auf ${names} (hängt davon ab). ${waitingFor}`.trim();
  }

  return {
    stepId,
    label: step?.label ?? (stepId === 'BLOCKIERT' ? 'Blockiert' : 'Verworfen'),
    waitingFor,
    previous: index > 0 ? TASK_FLOW_STEPS[index - 1].label : '',
    next: index >= 0 && index < TASK_FLOW_STEPS.length - 1 ? TASK_FLOW_STEPS[index + 1].label : '',
  };
}
