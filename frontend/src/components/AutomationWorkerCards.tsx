import type { AutomationWorkerCard } from '../types';
import { formatDateTime } from '../utils/dateTime';
import { formatDuration } from '../utils/runDisplay';
import { QuotaList } from './QuotaInfo';

export function HiddenRuns({ count = 0 }: { count?: number }) {
  if (!count) return null;
  return <div className="text-sm text-600">{count === 1 ? '1 weiterer Lauf' : `${count} weitere Läufe`} ausgeblendet</div>;
}

export function AutomationWorkerCards({ workers }: { workers: AutomationWorkerCard[] }) {
  return (
    <div className="automation-workers" data-testid="queue-holder">
      {workers.map((worker) => {
        const free = Math.max(0, worker.max_parallel - worker.occupied);
        const off = worker.operating_state === 'OFF';
        const draining = worker.operating_state === 'DRAINING';
        const status = off ? 'absichtlich aus' : worker.reachable === null ? 'noch nicht abgefragt' : worker.reachable ? 'erreichbar'
          : worker.token_rejected ? 'Token passt nicht' : 'nicht erreichbar';
        return (
          <section key={worker.name} aria-label={`Worker ${worker.name}`}
            className="bg-white border-1 surface-border border-round p-3 flex flex-column gap-2 text-sm">
            <div className="flex flex-wrap align-items-center justify-content-between gap-2">
              <strong>{worker.name}</strong>
              <span className={worker.reachable === false && !off ? 'text-red-600' : 'text-700'}>{status}</span>
            </div>
            <div className="flex flex-wrap gap-2">
              <strong>belegt {worker.occupied}/{worker.max_parallel}</strong>
              {draining && <span>wird geleert, nimmt nichts Neues an</span>}
              {worker.reachable && !off && !draining && <span>{free === 1 ? '1 Platz frei' : `${free} Plätze frei`}</span>}
            </div>
            {worker.status_checked_at && (
              <span className="text-xs text-600">Letzte Statusabfrage {formatDateTime(worker.status_checked_at)}</span>
            )}
            <QuotaList quota={worker.quota} />
            {worker.running.map((run) => (
              <div key={run.id} className="border-top-1 surface-border pt-2">
                <strong>{run.task_label || run.title}</strong>
                <div className="text-xs text-600">
                  {run.project_name || 'Ohne Projekt'} · {run.profile_name || run.model_name} · {formatDuration(run.runtime_seconds ?? 0)}
                </div>
              </div>
            ))}
            {worker.waiting.map((run) => (
              <div key={run.id} className="border-top-1 surface-border pt-2">
                <strong>#{run.position} {run.task_label || run.title}</strong>
                <div className="text-xs text-600">wartet {run.wait_minutes} Min. · {run.wait_reason}</div>
              </div>
            ))}
            <HiddenRuns count={worker.hidden} />
            {worker.messages.map((message) => <span key={message} className="text-red-600">{message}</span>)}
            {worker.events.length > 0 && (
              <details className="text-xs text-600">
                <summary>Selbstreparatur</summary>
                {worker.events.map((event) => (
                  <div key={event.timestamp}>{formatDateTime(event.timestamp)} · {event.title}</div>
                ))}
              </details>
            )}
          </section>
        );
      })}
    </div>
  );
}
