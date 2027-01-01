import { useMemo, useState } from 'react';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import type { ProjectRelease, Task, UrgentChangePreview, UrgentTaskRow } from '../types';

interface Props {
  projectId?: string;
  applicationId?: string;
  release: Pick<ProjectRelease, 'id' | 'version' | 'status'>;
  /** Zuordnungskandidaten des Releases; zur Wahl stehen die noch nicht abgeschlossenen. */
  tasks: Task[];
  onFeedback: (message: string) => void;
  onChanged: () => void | Promise<void>;
}

const FINISHED = new Set(['DONE', 'CLOSED', 'WONT_DO']);

const TaskList = ({ label, rows, empty }: { label: string; rows: UrgentTaskRow[]; empty: string }) => (
  <div className="text-xs">
    <span className="font-semibold">{label}:</span>{' '}
    {rows.length === 0 ? <span className="text-500">{empty}</span> : rows.map((t) => t.task_key || t.title).join(', ')}
  </div>
);

/**
 * Dringende Änderung am Release (TW-124): Ein Task soll vor dem Rest ausgeliefert werden.
 * Die Vorschau zeigt Vorziehen und Schnitt samt Empfehlung; geändert wird erst nach Bestätigung.
 */
export function UrgentChangePanel({ projectId, applicationId, release, tasks, onFeedback, onChanged }: Props) {
  const [taskId, setTaskId] = useState('');
  const [preview, setPreview] = useState<UrgentChangePreview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [version, setVersion] = useState('');
  const [pending, setPending] = useState<'ADVANCE' | 'CUT' | null>(null);

  const options = useMemo(
    () =>
      tasks
        .filter((t) => !FINISHED.has(t.status) && !t.forgejo_pr_merged)
        .map((t) => ({ label: `${t.task_key ? `${t.task_key} · ` : ''}${t.title}`, value: t.id })),
    [tasks],
  );

  const ownerId = applicationId ?? projectId;
  if (!ownerId || (release.status !== 'PLANNED' && release.status !== 'READY')) return null;

  const load = async () => {
    setBusy(true);
    setError('');
    try {
      const previewChange = applicationId ? api.previewApplicationUrgentChange : api.previewUrgentChange;
      setPreview(await previewChange(ownerId, release.id, taskId));
    } catch (err: unknown) {
      setPreview(null);
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const apply = async () => {
    const action = pending;
    setPending(null);
    if (!action || !preview) return;
    setBusy(true);
    setError('');
    try {
      const applyChange = applicationId ? api.applyApplicationUrgentChange : api.applyUrgentChange;
      const res = await applyChange(ownerId, release.id, { task_id: taskId, action, version: version.trim() });
      onFeedback(
        action === 'ADVANCE'
          ? `Vorgezogen: Release ${res.new_version} steht jetzt vor ${release.version}.`
          : `Schnitt ausgeführt: ${release.version} behält das Gemergte plus den dringenden Task, der Rest liegt in ${res.new_version}.`,
      );
      setPreview(null);
      setTaskId('');
      setVersion('');
      await onChanged();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const option = (action: 'ADVANCE' | 'CUT', title: string, note: string, lists: React.ReactNode, toSync: UrgentTaskRow[]) => (
    <div className="surface-card border-1 surface-border border-round p-2 flex flex-column gap-1" data-testid={`urgent-${action}`}>
      <div className="flex align-items-center gap-2">
        <span className="font-semibold text-sm">{title}</span>
        {preview?.recommendation === action && <Tag value="empfohlen" severity="success" className="text-xs" />}
      </div>
      <span className="text-xs text-600">{note}</span>
      {lists}
      <TaskList label="Danach mit main abgleichen" rows={toSync} empty="nichts" />
      <div>
        <Button type="button" size="small" outlined={preview?.recommendation !== action} label={`${title} …`} disabled={busy} onClick={() => setPending(action)} />
      </div>
    </div>
  );

  return (
    <div className="surface-50 p-3 border-round border-1 surface-border flex flex-column gap-2" data-testid="urgent-change">
      <span className="font-bold text-sm">Dringende Änderung</span>
      <span className="text-xs text-600">
        Ein Task muss vor dem Rest von {release.version} raus? Die Vorschau zeigt, was Vorziehen oder ein Schnitt bewirken. Geändert wird erst
        nach deiner Bestätigung.
      </span>
      <div className="flex flex-wrap gap-2 align-items-center">
        <Dropdown
          value={taskId}
          options={options}
          onChange={(e) => {
            setTaskId(e.value ?? '');
            setPreview(null);
          }}
          placeholder="Dringenden Task wählen"
          filter
          aria-label="Dringender Task"
          className="flex-1"
          style={{ minWidth: '14rem' }}
        />
        <Button type="button" size="small" icon="pi pi-eye" label="Vorschau" disabled={busy || !taskId} loading={busy} onClick={() => void load()} />
      </div>
      {error && <Message severity="error" text={error} />}

      {preview && (
        <>
          <div className="p-2 border-round bg-blue-50 border-1 border-blue-200 text-xs" role="status">
            <span className="font-semibold">Empfehlung: {preview.recommendation === 'CUT' ? 'Schnitt' : 'Vorziehen'}.</span> {preview.reason}
          </div>
          {option(
            'ADVANCE',
            'Vorziehen',
            preview.advance.note,
            <>
              <TaskList label="Geht ins neue Release" rows={preview.advance.moving} empty="–" />
              <TaskList label={`Wartet in ${preview.release_version}`} rows={preview.advance.waiting} empty="nichts" />
            </>,
            preview.advance.to_sync,
          )}
          {option(
            'CUT',
            'Schnitt',
            preview.cut.note,
            <>
              <TaskList label={`Bleibt in ${preview.release_version} (A1)`} rows={preview.cut.a1} empty="–" />
              <TaskList label="Wandert ins neue Release (A2)" rows={preview.cut.a2} empty="nichts" />
            </>,
            preview.cut.to_sync,
          )}
          {preview.shifted_releases.length > 0 && (
            <span className="text-xs text-600">
              Rückt eine Stelle nach hinten: {preview.shifted_releases.map((r) => r.version).join(', ')}
            </span>
          )}
        </>
      )}

      <Dialog
        header={pending === 'CUT' ? 'Schnitt bestätigen' : 'Vorziehen bestätigen'}
        visible={Boolean(pending)}
        style={{ width: '480px', maxWidth: '94vw' }}
        modal
        onHide={() => setPending(null)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button type="button" text severity="secondary" label="Abbrechen" onClick={() => setPending(null)} />
            <Button type="button" label={pending === 'CUT' ? 'Jetzt schneiden' : 'Jetzt vorziehen'} onClick={() => void apply()} />
          </div>
        }
      >
        <div className="flex flex-column gap-2 text-sm">
          <p className="m-0">
            {pending === 'CUT'
              ? `${release.version} behält das schon Gemergte plus den dringenden Task. Der Rest wandert in ein neues Release direkt dahinter. Die Änderungsberichte werden neu erstellt.`
              : `Der dringende Task bekommt ein eigenes Release vor ${release.version}. Die Pull-Requests von ${release.version} warten, bis es ausgerollt ist.`}
          </p>
          <label htmlFor="urgent-version" className="font-semibold">
            Version des neuen Release (leer = Entwurfs-Version)
          </label>
          <InputText id="urgent-version" value={version} maxLength={50} onChange={(e) => setVersion(e.target.value)} />
        </div>
      </Dialog>
    </div>
  );
}
