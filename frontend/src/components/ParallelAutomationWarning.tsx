import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { Tag } from 'primereact/tag';
import type { ParallelAutomationRun } from '../types';
import { withBase } from '../utils/basePath';

/** Liest bei einem 409-Konflikt (PARALLEL_AUTOMATION_RUN) die gemeldeten parallelen Läufe aus dem Fehlerobjekt. */
export function extractParallelRunsError(err: unknown): ParallelAutomationRun[] | null {
  if (!err || typeof err !== 'object') return null;
  const candidate = err as { status?: unknown; code?: unknown; data?: { code?: unknown; parallel_runs?: unknown } };
  const code = candidate.code ?? candidate.data?.code;
  const runs = candidate.data?.parallel_runs;
  if (candidate.status === 409 && code === 'PARALLEL_AUTOMATION_RUN' && Array.isArray(runs) && runs.length > 0) {
    return runs as ParallelAutomationRun[];
  }
  return null;
}

function stateLabel(run: ParallelAutomationRun): string {
  return run.state_label || (run.state === 'ACTIVE' ? 'läuft' : 'hält an');
}

function taskSummary(run: ParallelAutomationRun): string {
  if (!run.current_task_key && !run.current_task_title) return '';
  return run.current_task_key
    ? `${run.current_task_key}${run.current_task_title ? ` · ${run.current_task_title}` : ''}`
    : run.current_task_title;
}

interface DialogProps {
  runs: ParallelAutomationRun[];
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

/**
 * Eigener Bestätigungsdialog vor dem Start eines zweiten Automatiklaufs in derselben Anwendung (TW-579).
 */
export function ParallelAutomationDialog({ runs, busy = false, onConfirm, onCancel }: DialogProps) {
  return (
    <Dialog
      visible={runs.length > 0}
      modal
      header="Weiterer Automatiklauf in derselben Anwendung"
      style={{ width: '560px', maxWidth: '95vw' }}
      onHide={onCancel}
      footer={
        <div className="flex flex-wrap justify-content-end gap-2">
          <Button type="button" text severity="secondary" label="Abbrechen" disabled={busy} onClick={onCancel} />
          <Button
            type="button"
            severity="warning"
            icon="pi pi-play"
            label="Trotzdem starten"
            loading={busy}
            disabled={busy}
            onClick={onConfirm}
          />
        </div>
      }
    >
      <div className="flex flex-column gap-3 text-sm">
        <p className="m-0">
          In demselben Projekt bzw. für dieselbe Anwendung ist bereits ein anderer Automatiklauf aktiv oder angehalten.
          Zwei parallele Läufe können sich gegenseitig überschneiden.
        </p>
        <ul className="m-0 pl-0 flex flex-column gap-2" style={{ listStyle: 'none' }}>
          {runs.map((run) => {
            const taskText = taskSummary(run);
            return (
              <li
                key={`${run.kind}-${run.id}`}
                className="p-2 border-round border-1 border-orange-200 bg-orange-50 flex flex-column gap-1"
              >
                <div className="flex flex-wrap align-items-center justify-content-between gap-2">
                  <a href={withBase(run.route)} className="tw-touch-target inline-flex align-items-center text-primary font-semibold">
                    {run.label}
                  </a>
                  <Tag value={stateLabel(run)} severity={run.state === 'ACTIVE' ? 'info' : 'warning'} />
                </div>
                {run.kind !== 'RELEASE' && run.release_version && (
                  <div className="text-xs text-700">
                    Release: {run.release_version}
                    {run.release_title ? ` – ${run.release_title}` : ''}
                  </div>
                )}
                {taskText && <div className="text-xs text-700">Aktueller Task: {taskText}</div>}
              </li>
            );
          })}
        </ul>
      </div>
    </Dialog>
  );
}

/**
 * Kompakter Hinweis im laufenden Automatiklauf-Panel, wenn ein weiterer Lauf in derselben Anwendung offen ist.
 */
export function ParallelAutomationNotice({ runs }: { runs: ParallelAutomationRun[] }) {
  if (runs.length === 0) return null;
  return (
    <div
      className="p-2 border-round bg-orange-50 border-1 border-orange-200 text-xs flex flex-wrap align-items-center gap-1"
      role="status"
      data-testid="parallel-automation-notice"
    >
      <i className="pi pi-exclamation-triangle text-orange-600" aria-hidden="true" />
      <span className="font-semibold">Weiterer Automatiklauf aktiv:</span>
      {runs.map((run, index) => (
        <span key={`${run.kind}-${run.id}`} className="inline-flex align-items-center gap-1">
          {index > 0 && <span className="text-600">·</span>}
          <a href={withBase(run.route)} className="tw-touch-target inline-flex align-items-center text-primary font-semibold">
            {run.label}
          </a>
          {run.current_task_key && <span className="text-600">({run.current_task_key})</span>}
          {run.state === 'HALTED' && <span className="text-orange-700">({stateLabel(run)})</span>}
        </span>
      ))}
    </div>
  );
}
