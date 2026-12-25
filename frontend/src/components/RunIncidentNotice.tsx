import { useCallback, useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { AgentExecutionRun, RunIncident } from '../types';

interface NoticeProps {
  run: AgentExecutionRun;
  /** Lauf nach Bestätigung oder Folgetask (aktueller Stand vom Server). */
  onChanged?: (run: AgentExecutionRun) => void;
}

function incidentText(incident: RunIncident): string {
  return incident.what || incident.command || 'Zwischenfall';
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
  const incidents = run.incidents ?? [];
  if (incidents.length === 0) return null;
  const open = Boolean(run.has_open_incidents);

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
    setDialogOpen(true);
  };

  const createFollowup = async () => {
    setBusy(true);
    try {
      const created = await api.createIncidentFollowup(run.id, { title: title.trim(), description });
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
        open
          ? 'p-2 border-round bg-red-50 border-1 border-red-300 text-red-900 text-xs'
          : 'p-2 border-round surface-50 border-1 surface-border text-700 text-xs'
      }
      role={open ? 'alert' : 'status'}
      data-testid="run-incident"
      data-open={open ? 'true' : 'false'}
    >
      <div className="font-semibold mb-1 flex align-items-center gap-1">
        <i className={`pi pi-shield ${open ? 'text-red-600' : 'text-500'}`} aria-hidden="true" />
        {open ? 'Zwischenfall im KI-Lauf' : 'Zwischenfall im KI-Lauf (gesehen)'}
        <span className="font-normal text-600">· {run.title}</span>
      </div>
      <ul className="m-0 pl-3 flex flex-column gap-1">
        {incidents.map((incident, index) => (
          <li key={index}>
            <span className={open ? 'font-semibold' : undefined}>
              {incident.source === 'guard' ? 'Vom Schutzgeländer gesperrt: ' : ''}
              {incidentText(incident)}
            </span>
            {incident.command && (
              <div>
                Befehl: <code className="text-xs">{incident.command}</code>
              </div>
            )}
            {incident.affected && <div>Betroffen: {incident.affected}</div>}
            {incident.assessment && <div>Einschätzung: {incident.assessment}</div>}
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
  taskId: string;
  /** Neu laden, wenn sich am Task etwas geändert hat (z. B. Automatiklauf). */
  refreshKey?: string | number;
  /** Ein Zwischenfall wurde bestätigt (z. B. Automatiklauf neu laden). */
  onAcknowledged?: () => void;
}

/** Unbestätigte Zwischenfälle aller KI-Läufe eines Tasks (Warnung oben im Task-Dialog). */
export function TaskIncidentNotices({ taskId, refreshKey, onAcknowledged }: TaskProps) {
  const [runs, setRuns] = useState<AgentExecutionRun[]>([]);

  const load = useCallback(() => {
    api
      .getExecutionRuns({ task_id: taskId, open_incidents: true })
      .then(setRuns)
      .catch(() => setRuns([]));
  }, [taskId]);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  if (runs.length === 0) return null;
  return (
    <div className="flex flex-column gap-2 mb-2" data-testid="task-incidents">
      {runs.map((run) => (
        <RunIncidentNotice
          key={run.id}
          run={run}
          onChanged={(next) => {
            setRuns((prev) => prev.map((r) => (r.id === next.id ? next : r)));
            if (!next.has_open_incidents) onAcknowledged?.();
          }}
        />
      ))}
    </div>
  );
}
