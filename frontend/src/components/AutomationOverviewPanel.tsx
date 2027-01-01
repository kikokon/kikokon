import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Button } from 'primereact/button';
import { Column } from 'primereact/column';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { DataTable, DataTablePageEvent } from 'primereact/datatable';
import { Dropdown } from 'primereact/dropdown';
import { IconField } from 'primereact/iconfield';
import { InputIcon } from 'primereact/inputicon';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { AutomationScopeFilters, savedScope } from './AutomationScopeFilters';
import { AutomationWorkerCards, HiddenRuns } from './AutomationWorkerCards';
import './AutomationOverviewPanel.css';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { formatDateTime } from '../utils/dateTime';
import type {
  AutomationLoadGroup, AutomationOverview, AutomationOverviewItem, AutomationQueueEntry, Project,
} from '../types';

/** TW-496: Zentrale Übersicht aller Automatikläufe (Task, Konzept, Release) mit Last-Sicht und Warteschlange. */

const POLL_MS = 8000;
const PAGE_SIZE = 25;

const STATE_OPTIONS = [
  { label: 'Offen (läuft, wartet, hält an, pausiert)', value: 'OPEN' },
  { label: 'Läuft', value: 'RUNNING' },
  { label: 'Wartet', value: 'WAITING' },
  { label: 'Hält an', value: 'HALTED' },
  { label: 'Pausiert', value: 'PAUSED' },
  { label: 'Abgeschlossen', value: 'DONE' },
  { label: 'Abgebrochen', value: 'CANCELLED' },
  { label: 'Alle', value: 'ALL' },
];
const KIND_OPTIONS = [
  { label: 'Alle Arten', value: '' },
  { label: 'Task', value: 'TASK' },
  { label: 'Konzept', value: 'CONCEPT' },
  { label: 'Projekt/Release', value: 'RELEASE' },
];
const STATE_SEVERITY: Record<string, 'success' | 'info' | 'warning' | 'danger' | 'secondary'> = {
  RUNNING: 'success',
  WAITING: 'info',
  HALTED: 'warning',
  PAUSED: 'secondary',
  DONE: 'secondary',
  CANCELLED: 'danger',
};

/** „3 laufen · 1 wartet · 2 angehalten · 1 pausiert“ – nur Zustände mit Läufen. */
export function countSummary(counts: AutomationOverview['counts']): string {
  const parts: string[] = [];
  if (counts.RUNNING) parts.push(`${counts.RUNNING} ${counts.RUNNING === 1 ? 'läuft' : 'laufen'}`);
  if (counts.WAITING) parts.push(`${counts.WAITING} ${counts.WAITING === 1 ? 'wartet' : 'warten'}`);
  if (counts.HALTED) parts.push(`${counts.HALTED} angehalten`);
  if (counts.PAUSED) parts.push(`${counts.PAUSED} pausiert`);
  return parts.length ? parts.join(' · ') : 'Keine offenen Automatikläufe';
}

function LoadTable({ title, rows, testId }: { title: string; rows: AutomationLoadGroup[]; testId: string }) {
  return (
    <div className="bg-white border-1 surface-border border-round p-3 flex-1" data-testid={testId}>
      <div className="text-xs font-bold text-500 mb-2">{title}</div>
      {rows.length === 0 ? (
        <div className="text-xs text-600">Keine offenen Läufe.</div>
      ) : (
        <div className="flex flex-column gap-1">
          {rows.map((row) => (
            <div key={row.key || '-'} className="flex justify-content-between gap-2 text-sm">
              <span className="font-semibold text-900">{row.label}</span>
              <span className="text-600 text-xs">
                {row.total} offen
                {row.RUNNING ? ` · ${row.RUNNING} läuft` : ''}
                {row.WAITING ? ` · ${row.WAITING} wartet` : ''}
                {row.HALTED ? ` · ${row.HALTED} hält an` : ''}
                {row.PAUSED ? ` · ${row.PAUSED} pausiert` : ''}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function queueLabel(entry: AutomationQueueEntry): string {
  return entry.task_label || entry.title;
}

export function AutomationOverviewPanel({ projects }: { projects: Project[] }) {
  const navigate = useNavigate();
  const notify = useNotify();
  const [data, setData] = useState<AutomationOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<string>('');
  const [state, setState] = useState('OPEN');
  const [kind, setKind] = useState('');
  const [scope, setScope] = useState(savedScope);
  const requestId = useRef(0);
  const [triggeredBy, setTriggeredBy] = useState('');
  const [offset, setOffset] = useState(0);

  const load = useCallback(async () => {
    const id = ++requestId.current;
    setLoading(true);
    try {
      const res = await api.getAutomationOverview({
        state, kind, ...scope, triggered_by: triggeredBy.trim(), limit: PAGE_SIZE, offset,
      });
      if (id === requestId.current) setData(res);
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Übersicht der Automatikläufe konnte nicht geladen werden.');
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, [state, kind, scope, triggeredBy, offset, notify]);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => {
      requestId.current++;
      window.clearInterval(timer);
    };
  }, [load]);

  const act = async (row: AutomationOverviewItem, action: string) => {
    setBusy(`${row.id}:${action}`);
    try {
      await api.actFromAutomationOverview(row.kind, row.id, action, row.halt_ref);
      await load();
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Aktion fehlgeschlagen.');
      await load();
    } finally {
      setBusy('');
    }
  };

  const confirmAct = (row: AutomationOverviewItem, action: string) => {
    if (action !== 'cancel') {
      void act(row, action);
      return;
    }
    confirmDialog({
      header: 'Automatiklauf abbrechen?',
      message: `${row.kind_label}: ${row.target_label} – der Lauf wird beendet. Ein laufender KI-Lauf bleibt, wie er ist.`,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Abbrechen',
      rejectLabel: 'Zurück',
      acceptClassName: 'p-button-danger',
      accept: () => void act(row, action),
    });
  };

  const cancelQueued = (entry: AutomationQueueEntry) => {
    confirmDialog({
      header: 'Wartenden KI-Lauf abbrechen?',
      message: `${queueLabel(entry)} wird aus der Warteschlange genommen.`,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Abbrechen',
      rejectLabel: 'Zurück',
      acceptClassName: 'p-button-danger',
      accept: async () => {
        setBusy(`queue:${entry.id}`);
        try {
          await api.cancelQueuedExecution(entry.id);
          await load();
        } catch (err) {
          notify.error(err instanceof Error ? err.message : 'Abbrechen fehlgeschlagen.');
        } finally {
          setBusy('');
        }
      },
    });
  };

  const repair = async (id: string, action: () => Promise<unknown>) => {
    setBusy(id);
    try {
      await action();
      await load();
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Aktion fehlgeschlagen.');
    } finally {
      setBusy('');
    }
  };

  const restart = (entry: AutomationQueueEntry) => {
    confirmDialog({
      header: 'Auf anderem Worker neu beginnen?',
      message: `${queueLabel(entry)} beginnt auf dem letzten gepushten Stand. Lokale Änderungen bleiben im alten Worktree.`,
      acceptLabel: 'Neu beginnen',
      rejectLabel: 'Zurück',
      accept: () => void repair(entry.id, () => api.restartOnWorker(entry.id)),
    });
  };

  const askRetired = (id: number, header: string, acceptLabel: string, call: typeof api.cleanupRetiredWorktree) => {
    const send = async (confirmation?: string) => {
      const answer = await (confirmation ? call(id, confirmation) : call(id));
      if (answer?.message) notify.info(answer.message);
      return answer;
    };
    void repair(`cleanup:${id}`, async () => {
      const { question, confirmation } = await send();
      if (!question || !confirmation) return;
      confirmDialog({
        header, message: question, icon: 'pi pi-exclamation-triangle', acceptLabel, rejectLabel: 'Zurück',
        acceptClassName: 'p-button-danger',
        accept: () => void repair(`cleanup:${id}`, () => send(confirmation)),
      });
    });
  };

  const queue = data?.queue;
  const canAct = Boolean(data?.can_act);
  const nearLimit = (queue?.waiting ?? []).filter((w) => w.near_limit);

  return (
    <div className="automation-overview flex flex-column gap-3">
      <ConfirmDialog />
      <div className="flex flex-wrap align-items-center justify-content-between gap-2">
        <div>
          <div className="text-lg font-bold text-900">{data ? countSummary(data.counts) : 'Lade Automatikläufe…'}</div>
          <div className="text-xs text-600">
            Aktualisiert sich alle {POLL_MS / 1000} s
            {canAct ? '' : ' · Pausieren, Fortsetzen und Abbrechen nur mit der Rolle ADMIN'}
          </div>
        </div>
        <Button type="button" size="small" outlined severity="secondary" icon="pi pi-refresh" loading={loading}
          onClick={() => void load()} tooltip="Aktualisieren" aria-label="Aktualisieren" />
      </div>

      <div className="flex flex-wrap gap-2">
        <Dropdown value={state} options={STATE_OPTIONS} optionValue="value" optionLabel="label"
          onChange={(e) => { setState(e.value); setOffset(0); }} aria-label="Zustand" className="w-full md:w-16rem" />
        <Dropdown value={kind} options={KIND_OPTIONS} optionValue="value" optionLabel="label"
          onChange={(e) => { setKind(e.value); setOffset(0); }} aria-label="Art" className="w-full md:w-12rem" />
        <AutomationScopeFilters projects={projects} scope={scope} showClosed={state === 'ALL' || state === 'DONE'}
          onChange={(next) => { setScope(next); setOffset(0); }} />
        <IconField iconPosition="left" className="w-full md:w-14rem">
          <InputIcon className="pi pi-user" />
          <InputText value={triggeredBy} placeholder="Gestartet von, z. B. dana" aria-label="Gestartet von"
            onChange={(e) => { setTriggeredBy(e.target.value); setOffset(0); }} className="w-full" />
        </IconField>
      </div>

      {data?.workers?.length ? <AutomationWorkerCards workers={data.workers} /> : null}
      <div className="flex flex-column md:flex-row gap-2">
        <LoadTable title="LAST JE WORKER-PROFIL" rows={data?.load.by_profile ?? []} testId="load-by-profile" />
        <LoadTable title="LAST JE BENUTZER" rows={data?.load.by_user ?? []} testId="load-by-user" />
      </div>

      <HiddenRuns count={data?.hidden} />
      <DataTable
        value={data?.items ?? []}
        dataKey="id"
        lazy
        paginator
        rows={PAGE_SIZE}
        first={offset}
        totalRecords={data?.total ?? 0}
        onPage={(e: DataTablePageEvent) => setOffset(e.first)}
        size="small"
        stripedRows
        responsiveLayout="stack"
        breakpoint="575.98px"
        emptyMessage="Keine Automatikläufe für diesen Filter."
        rowClassName={(row: AutomationOverviewItem) => (row.stale ? 'bg-red-50' : '')}
      >
        <Column header="Art" body={(r: AutomationOverviewItem) => (
          <div className="flex flex-column">
            <span className="font-semibold">{r.kind_label}</span>
            {r.parent_label && <span className="text-xs text-600">Teil von {r.parent_label}</span>}
          </div>
        )} />
        <Column header="Projekt" body={(r: AutomationOverviewItem) => r.project_name || 'Ohne Projekt'} />
        <Column header="Task / Konzept / Release" body={(r: AutomationOverviewItem) => (
          <div className="flex flex-column">
            <span>{r.target_label}</span>
            {r.kind !== 'TASK' && r.current_task_label && (
              <span className="text-xs text-600">aktuell: {r.current_task_label}</span>
            )}
          </div>
        )} />
        <Column header="Zustand" body={(r: AutomationOverviewItem) => (
          <div className="flex flex-wrap gap-1 align-items-center">
            <Tag value={r.display_label} severity={STATE_SEVERITY[r.display_state]} />
            {r.stale && <Tag value="hängt" severity="danger" icon="pi pi-exclamation-triangle" />}
            {r.pause_requested && r.state === 'ACTIVE' && <Tag value="hält nach dem Task an" severity="secondary" />}
          </div>
        )} />
        <Column header="Aktueller Schritt" body={(r: AutomationOverviewItem) => (
          <div className="flex flex-column">
            <span>{r.step_label || '–'}</span>
            {r.halt_reason && <span className="text-xs text-600">{r.halt_reason}</span>}
          </div>
        )} />
        <Column header="Gestartet von" body={(r: AutomationOverviewItem) => r.triggered_by || 'unbekannt'} />
        <Column header="Seit" body={(r: AutomationOverviewItem) => formatDateTime(r.created_at)} />
        <Column header="Letzter Heartbeat" body={(r: AutomationOverviewItem) => (r.heartbeat_at ? formatDateTime(r.heartbeat_at) : '–')} />
        <Column header="Worker-Profil" field="profile_name" />
        <Column header="KI-Lauf" body={(r: AutomationOverviewItem) => (
          r.execution_run_id
            ? <span className="text-xs">{r.execution_run_phase === 'WARTET' ? 'wartet in der Warteschlange' : r.worker_name ? `läuft auf Worker ${r.worker_name}` : 'aktiv'}</span>
            : <span className="text-xs text-500">–</span>
        )} />
        <Column header="" body={(r: AutomationOverviewItem) => (
          <div className="flex flex-wrap gap-1 justify-content-end">
            {canAct && r.actions.map((a) => (
              <Button key={a.id} type="button" size="small" text
                severity={a.id === 'cancel' ? 'danger' : 'secondary'}
                label={a.label} loading={busy === `${r.id}:${a.id}`} disabled={Boolean(busy)}
                onClick={() => confirmAct(r, a.id)} />
            ))}
            <Button type="button" size="small" outlined severity="secondary" label="Öffnen" onClick={() => navigate(r.route)} />
          </div>
        )} />
      </DataTable>

      <div className="bg-white border-1 surface-border border-round p-3 flex flex-column gap-2">
        <div className="text-xs font-bold text-500">GEMEINSAME WARTESCHLANGE</div>
        <div className="text-xs text-600">
          Die Höchstwartezeit von {queue?.max_wait_minutes ?? 180} Min. gilt für reguläre Warteschlangeneinträge.
           Die Position zeigt die Ankunftsreihenfolge. Ein späterer Lauf kann früher starten, wenn für ihn ein passender Worker frei ist.
        </div>
        {!data?.workers?.length && <div data-testid="queue-holder" className="text-sm">
          {queue?.holder ? (
            <span>
              <strong>Sperre hält:</strong> {queueLabel(queue.holder)}
              {queue.holder.project_name && ` (${queue.holder.project_name})`}
              {` · ${queue.holder.profile_name || queue.holder.model_name}`}
              {queue.holder.started_at && ` · seit ${formatDateTime(queue.holder.started_at)}`}
              {queue.holder.triggered_by && ` · ${queue.holder.triggered_by}`}
            </span>
          ) : (
            <span className="text-600">Gerade hält kein Lauf die Sperre.</span>
          )}
        </div>}
        <HiddenRuns count={queue?.hidden} />
        {nearLimit.length > 0 && (
          <Message severity="warn"
            text={`${nearLimit.length} wartende(r) Lauf/Läufe nähert sich der Höchstwartezeit von ${queue?.max_wait_minutes} Min.`} />
        )}
        <div data-testid="queue-waiting" className="flex flex-column gap-1">
          {!queue?.hidden && !queue?.waiting.length && <span className="text-xs text-600">Niemand wartet.</span>}
          {(queue?.waiting ?? []).map((w) => (
            <div key={w.id} className={`flex flex-wrap align-items-center justify-content-between gap-2 text-sm p-1 border-round ${w.near_limit ? 'bg-yellow-50' : ''}`}>
              <span>
                <strong>#{w.position}</strong> {queueLabel(w)}
                {w.task_label && w.title ? <span className="text-600"> – {w.title}</span> : null}
                <span className="text-600 text-xs">
                  {` · wartet ${w.wait_minutes} Min. · ${w.worker_name ? `Worker ${w.worker_name}` : 'nächster passender Worker'}`}
                  {w.project_name && ` · ${w.project_name}`}
                  {w.triggered_by && ` · ${w.triggered_by}`}
                  {w.automation_run_id && ' · Automatiklauf'}
                </span>
                {w.wait_reason && <span className="block text-xs text-600">{w.wait_reason}</span>}
                {w.summary && <span className="block text-xs text-600">{w.summary}</span>}
              </span>
              {data?.can_repair && w.can_restart && (
                <Button type="button" size="small" text label="Auf anderem Worker neu beginnen"
                  loading={busy === w.id} disabled={Boolean(busy)} onClick={() => restart(w)} />
              )}
              {canAct && (
                <Button type="button" size="small" text severity="danger" label="Aus Warteschlange nehmen"
                  loading={busy === `queue:${w.id}`} disabled={Boolean(busy)} onClick={() => cancelQueued(w)} />
              )}
            </div>
          ))}
          {data?.can_repair && queue?.retired?.map((old) => (
            <div key={old.id} className="flex flex-wrap align-items-center justify-content-between gap-2 text-sm p-1">
              <span>{old.task_label} · Alter Worktree auf {old.worker_name}</span>
              <div className="flex flex-wrap gap-1">
                <Button type="button" size="small" text severity="danger" label="Alten Worktree verwerfen"
                  loading={busy === `cleanup:${old.id}`} disabled={Boolean(busy)}
                  onClick={() => askRetired(old.id, 'Alten Worktree verwerfen?', 'Verwerfen', api.cleanupRetiredWorktree)} />
                {canAct && (
                  <Button type="button" size="small" text severity="secondary" label="Auftrag streichen"
                    disabled={Boolean(busy)}
                    onClick={() => askRetired(old.id, 'Auftrag streichen?', 'Streichen', api.forgetRetiredWorktree)} />
                )}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
