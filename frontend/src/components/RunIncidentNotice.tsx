import { useEffect, useEffectEvent, useState } from 'react';
import { Link } from 'react-router-dom';
import { Button } from 'primereact/button';
import { Dropdown } from 'primereact/dropdown';
import { Paginator } from 'primereact/paginator';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { AgentExecutionRun, IncidentListItem, IncidentRun, RunIncident } from '../types';

interface NoticeProps {
  run: IncidentRun;
  /** Lauf nach Bestätigung oder Folgetask (aktueller Stand vom Server). */
  onChanged?: (run: AgentExecutionRun) => void;
}

function incidentText(incident: RunIncident): string {
  return incident.what || incident.command || 'Zwischenfall';
}

/** Gleiche Zwischenfälle (z. B. derselbe gesperrte Befehl in jedem Testlauf) einmal mit Anzahl. */
function groupIncidents(incidents: RunIncident[]): { incident: RunIncident; count: number }[] {
  const groups = new Map<string, { incident: RunIncident; count: number }>();
  for (const incident of incidents) {
    const { source, severity, what, command, affected, assessment } = incident;
    const key = JSON.stringify([source, severity ?? 'schwer', what, command, affected, assessment]);
    const group = groups.get(key);
    if (group) group.count += 1;
    else groups.set(key, { incident, count: 1 });
  }
  return [...groups.values()];
}

/**
 * Zwischenfall eines KI-Laufs (TW-507): deutliche Warnung mit Befehl, Betroffenem und Einschätzung,
 * „Folgetask anlegen“ (vorausgefüllt, vor dem Anlegen editierbar) und „Als gesehen bestätigen“.
 */
export function RunIncidentNotice({ run, onChanged }: NoticeProps) {
  const notify = useNotify();
  const [busy, setBusy] = useState(false);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [isCheck, setIsCheck] = useState(false);
  const incidents = run.incidents ?? [];
  if (incidents.length === 0) return null;
  const open = Boolean(run.has_open_incidents);
  const severe = open && incidents.some((incident) => incident.severity !== 'leicht');

  const reload = async () => {
    try {
      onChanged?.(await api.getExecutionRun(run.id));
    } catch {
      /* Anzeige bleibt; beim nächsten Laden aktuell */
    }
  };

  const acknowledge = async () => {
    setBusy(true);
    try {
      onChanged?.(await api.acknowledgeRunIncidents(run.id));
      notify.success('Zwischenfall als gesehen bestätigt.');
    } catch (err: any) {
      notify.error(err?.message || 'Der Zwischenfall konnte nicht bestätigt werden.');
    } finally {
      setBusy(false);
    }
  };

  const openFollowup = () => {
    setTitle(run.incident_followup?.title ?? '');
    setDescription(run.incident_followup?.description ?? '');
    setIsCheck(false);
    setDialogOpen(true);
  };

  const createFollowup = async () => {
    setBusy(true);
    try {
      const created = await api.createIncidentFollowup(run.id, {
        title: title.trim(), description, task_kind: isCheck ? 'PRUEFUNG' : 'UMSETZUNG',
      });
      notify.success(`Folgetask ${created.task_key || created.title} angelegt (To Do, nicht gestartet).`);
      setDialogOpen(false);
      await reload();
    } catch (err: any) {
      notify.error(err?.message || 'Der Folgetask konnte nicht angelegt werden.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className={
        severe
          ? 'p-2 border-round bg-red-50 border-1 border-red-300 text-red-900 text-xs min-w-0'
          : 'p-2 border-round surface-50 border-1 surface-border text-700 text-xs min-w-0'
      }
      style={{ overflowWrap: 'anywhere' }}
      role={severe ? 'alert' : 'status'}
      data-testid="run-incident"
      data-open={open ? 'true' : 'false'}
    >
      <div className="font-semibold mb-1 flex flex-wrap align-items-center gap-1" style={{ overflowWrap: 'anywhere' }}>
        <span className="inline-flex align-items-center gap-1">
          <i className={`pi pi-shield ${severe ? 'text-red-600' : 'text-500'}`} aria-hidden="true" />
          Zwischenfall im KI-Lauf ({open ? 'offen' : 'gesehen'})
        </span>
        <span className="font-normal text-600" style={{ overflowWrap: 'anywhere' }}>
          · {run.title} · {new Date(run.created_at).toLocaleString('de-DE')}
        </span>
      </div>
      <ul className="m-0 pl-3 flex flex-column gap-1">
        {groupIncidents(incidents).map(({ incident, count }, index) => (
          <li key={index} className="min-w-0" style={{ overflowWrap: 'anywhere' }}>
            <strong className="mr-2">{incident.severity ?? 'schwer'}</strong>
            <span className={open ? 'font-semibold' : undefined} style={{ overflowWrap: 'anywhere' }}>
              {incident.source === 'guard' ? 'Vom Schutzgeländer gesperrt: ' : ''}
              {incidentText(incident)}
            </span>
            {count > 1 && <span className="ml-1">({count}-mal)</span>}
            {incident.command && (
              <div style={{ overflowWrap: 'anywhere' }}>
                Befehl: <code className="text-xs" style={{ overflowWrap: 'anywhere' }}>{incident.command}</code>
              </div>
            )}
            {incident.affected && <div style={{ overflowWrap: 'anywhere' }}>Betroffen: {incident.affected}</div>}
            {incident.assessment && <div style={{ overflowWrap: 'anywhere' }}>Einschätzung: {incident.assessment}</div>}
            {incident.proof === 'sandbox' && (
              <div>Am Protokoll des Laufs belegt: Die Tests scheiterten nur an der Sandbox. Maßgeblich ist die CI.</div>
            )}
          </li>
        ))}
      </ul>
      {!open && run.incidents_acknowledged_at && (
        <div className="mt-1 text-600">
          Bestätigt{run.incidents_acknowledged_by ? ` von ${run.incidents_acknowledged_by}` : ''} am{' '}
          {new Date(run.incidents_acknowledged_at).toLocaleString('de-DE')}.
        </div>
      )}
      <div className="flex flex-wrap align-items-center gap-2 mt-2">
        {run.incident_followup_task_id ? (
          <span className="text-600">
            <i className="pi pi-link mr-1" aria-hidden="true" />
            Folgetask {run.incident_followup_task_key || ''} angelegt
          </span>
        ) : (
          run.incident_followup && (
            <Button type="button" size="small" outlined icon="pi pi-plus" label="Folgetask anlegen" disabled={busy} onClick={openFollowup} />
          )
        )}
        {open && (
          <Button
            type="button"
            size="small"
            severity="danger"
            icon="pi pi-eye"
            label="Als gesehen bestätigen"
            disabled={busy}
            onClick={() => void acknowledge()}
          />
        )}
      </div>
      <Dialog
        header="Folgetask zum Zwischenfall anlegen"
        visible={dialogOpen}
        onHide={() => setDialogOpen(false)}
        style={{ width: '640px', maxWidth: '95vw' }}
        modal
        footer={
          <div className="flex justify-content-end gap-2">
            <Button type="button" label="Abbrechen" className="p-button-text" onClick={() => setDialogOpen(false)} />
            <Button
              type="button"
              label="Folgetask anlegen"
              icon="pi pi-check"
              disabled={busy || title.trim().length < 3}
              loading={busy}
              onClick={() => void createFollowup()}
            />
          </div>
        }
      >
        <div className="flex flex-column gap-2 p-fluid">
          <label htmlFor="incident-followup-title" className="font-semibold text-sm">Titel</label>
          <InputText id="incident-followup-title" value={title} onChange={(e) => setTitle(e.target.value)} />
          <label className="flex align-items-center gap-2">
            <input type="checkbox" checked={isCheck} onChange={(e) => setIsCheck(e.target.checked)} />
            Prüfaufgabe (nur lesen, Bericht)
          </label>
          <label htmlFor="incident-followup-description" className="font-semibold text-sm">Beschreibung</label>
          <InputTextarea
            id="incident-followup-description"
            value={description}
            rows={10}
            onChange={(e) => setDescription(e.target.value)}
          />
          <small className="text-600">Der Folgetask entsteht im Status „To Do“ und wird nicht automatisch gestartet.</small>
        </div>
      </Dialog>
    </div>
  );
}

interface TaskProps {
  taskId?: string;
  /** Nur Zwischenfälle dieses Projekts. */
  projectId?: string;
  /** Mit „Alle“ statt „Nur offene“ beginnen. */
  showAll?: boolean;
  /** Neu laden, wenn sich am Task etwas geändert hat (z. B. Automatiklauf). */
  refreshKey?: string | number;
  /** Ein Zwischenfall wurde bestätigt (z. B. Automatiklauf neu laden). */
  onAcknowledged?: () => void;
}

const PAGE_SIZE = 25;

/** Gemeinsame Anzeige im Task-Dialog und in der Zwischenfallliste. */
export function TaskIncidentNotices({ taskId, projectId, showAll = false, refreshKey, onAcknowledged }: TaskProps) {
  const notify = useNotify();
  const showError = useEffectEvent((message: string) => notify.error(message));
  const [runs, setRuns] = useState<IncidentListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [openOnly, setOpenOnly] = useState(!taskId && !showAll);
  const [release, setRelease] = useState<string>();
  const [task, setTask] = useState<string>();
  const [releases, setReleases] = useState<{ id: string; label: string }[]>([]);
  const [tasks, setTasks] = useState<{ id: string; label: string }[]>([]);
  const [selection, setSelection] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (taskId) return;
    Promise.all([api.getTaskReleaseOptions(), api.getIncidentTasks(projectId)])
      .then(([releaseOptions, taskOptions]) => {
        setReleases(releaseOptions);
        setTasks(taskOptions);
      })
      .catch(() => showError('Filter konnten nicht geladen werden.'));
  }, [taskId, projectId]);

  useEffect(() => {
    let active = true;
    setSelection([]);
    api.getIncidents({ task_id: taskId ?? task, release_id: release, project_id: projectId, open_only: openOnly, offset, limit: PAGE_SIZE })
      .then(({ items, total }) => {
        if (!active) return;
        if (offset > 0 && offset >= total) {
          setOffset(Math.max(0, Math.floor((total - 1) / PAGE_SIZE) * PAGE_SIZE));
          return;
        }
        setRuns(items);
        setTotal(total);
      })
      .catch(() => {
        if (active) showError('Zwischenfälle konnten nicht geladen werden.');
      });
    return () => { active = false; };
  }, [taskId, projectId, task, release, openOnly, offset, revision, refreshKey]);

  const acknowledgeSelected = async () => {
    setBusy(true);
    try {
      const { acknowledged } = await api.acknowledgeIncidents(selection);
      notify.success(`${acknowledged} Läufe als gesehen bestätigt.`);
    } catch {
      notify.error('Die Auswahl konnte nicht vollständig bestätigt werden.');
    } finally {
      setRevision((value) => value + 1);
      setBusy(false);
    }
  };

  if (taskId && runs.length === 0) return null;
  return (
    <div className="flex flex-column gap-2 mb-2" data-testid="task-incidents">
      {!taskId && (
        <div className="flex flex-wrap gap-2 align-items-center">
          <Dropdown aria-label="Status" value={openOnly} options={[
            { label: 'Nur offene', value: true }, { label: 'Alle', value: false },
          ]} onChange={(e) => { setOpenOnly(e.value); setOffset(0); }} />
          <Dropdown aria-label="Release" placeholder="Alle Releases" value={release} options={releases}
            optionLabel="label" optionValue="id" filter showClear
            onChange={(e) => { setRelease(e.value); setOffset(0); }} />
          <Dropdown aria-label="Task" placeholder="Alle Tasks" value={task} options={tasks}
            optionLabel="label" optionValue="id" filter showClear
            onChange={(e) => { setTask(e.value); setOffset(0); }} />
          <Button label="Auswahl als gesehen bestätigen" icon="pi pi-check" loading={busy}
            disabled={!selection.length} onClick={acknowledgeSelected} />
        </div>
      )}
      {!taskId && !runs.length && <p>Keine Zwischenfälle gefunden.</p>}
      {runs.map((run) => (
        <div key={run.id} className="flex flex-column gap-1">
          {!taskId && (
            <div className="flex flex-wrap align-items-center gap-2 text-sm" style={{ overflowWrap: 'anywhere' }}>
              {run.has_open_incidents && (
                <input type="checkbox" aria-label={`Lauf ${run.id} auswählen`} disabled={busy}
                  checked={selection.includes(run.id)}
                  onChange={(e) => setSelection(e.target.checked
                    ? [...selection, run.id] : selection.filter((id) => id !== run.id))} />
              )}
              {run.task_id && <Link to={`/tasks?task=${run.task_id}`} className="tw-touch-target inline-flex align-items-center">{run.task_key} {run.task_title}</Link>}
              <span className="text-600">Lauf {run.id}</span>
            </div>
          )}
          <RunIncidentNotice run={run} onChanged={(next) => {
            setRuns((prev) => prev.map((r) => (r.id === next.id ? { ...r, ...next } : r)));
            if (!next.has_open_incidents) {
              onAcknowledged?.();
              if (openOnly) setRevision((value) => value + 1);
              setSelection((ids) => ids.filter((id) => id !== next.id));
            }
          }} />
        </div>
      ))}
      {total > PAGE_SIZE && (
        <Paginator first={offset} rows={PAGE_SIZE} totalRecords={total} onPageChange={(e) => setOffset(e.first)} />
      )}
    </div>
  );
}
