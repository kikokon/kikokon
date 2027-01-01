import { useMemo } from 'react';
import type { Task } from '../types';
import { TASK_FLOW_CODE, TASK_FLOW_STEPS, locateTask } from '../utils/taskFlow';
import { MermaidDiagram, type DiagramNodeMeta } from './MermaidDiagram';

interface Props {
  /** Mit Task: Der aktuelle Schritt ist markiert. Ohne Task: die allgemeine Übersicht für die Hilfe. */
  task?: Pick<Task, 'task_key' | 'title' | 'status' | 'is_paused' | 'has_active_ai_run' | 'has_ai_result' | 'forgejo_pr_number' | 'forgejo_pr_merged' | 'links' | 'release_version'> | null;
}

/** „So läuft ein Task durch KIKokon“ (TW-100): der Ablauf als Diagramm, am Task mit Markierung. */
export function TaskFlowView({ task }: Props) {
  const position = task ? locateTask(task) : null;
  const nodes = useMemo(() => {
    const meta: Record<string, DiagramNodeMeta> = {};
    for (const step of TASK_FLOW_STEPS) meta[step.id] = { title: step.what };
    if (position) {
      meta[position.stepId] = {
        ...meta[position.stepId],
        fill: '#fde68a',
        stroke: '#b45309',
        strokeWidth: 3,
        title: `Hier steht der Task. ${meta[position.stepId]?.title ?? ''}`.trim(),
      };
    }
    return meta;
  }, [position?.stepId]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="flex flex-column gap-3 text-sm" data-testid="task-flow">
      {position && task && (
        <div className="p-2 border-round border-1 border-yellow-300 bg-yellow-50 flex flex-column gap-1" role="status">
          <div>
            <strong>{task.task_key ? `${task.task_key} ` : ''}steht bei: {position.label}</strong>
          </div>
          <div>Darauf wartet er: {position.waitingFor}</div>
          {(position.previous || position.next) && (
            <div className="text-700">
              {position.previous && <>Davor: {position.previous}. </>}
              {position.next && <>Danach: {position.next}.</>}
            </div>
          )}
        </div>
      )}
      <MermaidDiagram code={TASK_FLOW_CODE} nodes={nodes} ariaLabel="Ablauf eines Tasks in KIKokon" />
      <ol className="m-0 pl-3 flex flex-column gap-1">
        {TASK_FLOW_STEPS.map((step) => (
          <li key={step.id} className={position?.stepId === step.id ? 'font-semibold' : undefined}>
            <span className="font-semibold">{step.label}:</span> {step.what}
            {step.next && <span className="text-700"> Weiter: {step.next}</span>}
          </li>
        ))}
      </ol>
      <p className="m-0 text-700">
        Gemergt und auf Prod ausgerollt wird nie von selbst: „PR mergen“ und die Promotion entscheidet immer der PO.
        Ob ein gemergter Task schon auf Test oder Prod läuft, zeigt die Auslieferung am Task.
      </p>
    </div>
  );
}
