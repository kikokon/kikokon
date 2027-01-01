import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import type { ReleaseGateTarget } from '../context/ReleaseGateContext';
import type { ProjectRelease, ProjectReleaseIn, TargetDateKind } from '../types';

type ReleaseScope = { taskId?: string } & (
  | { applicationId: string; projectId?: string | null }
  | { applicationId?: undefined; projectId: string; primaryApplicationId?: string }
);

async function resolveScope(target: ReleaseGateTarget): Promise<ReleaseScope> {
  const task = target.taskId ? await api.getTask(target.taskId) : await target.findTask?.();
  const projectId = target.draft?.project_id === undefined ? task?.project_id : target.draft.project_id;
  const applicationId = target.draft?.application_id === undefined ? task?.application_id : target.draft.application_id;
  if (applicationId) return { applicationId, projectId, taskId: task?.id };
  if (!projectId) throw new Error('Dem Task ist weder ein Projekt noch eine Ziel-Anwendung zugeordnet.');
  const project = await api.getProject(projectId);
  const primaryApplicationId = project.applications?.find((application) => application.is_primary)?.id;
  return { projectId, primaryApplicationId, taskId: task?.id };
}

function listReleases(scope: ReleaseScope) {
  if (scope.applicationId !== undefined) return api.getApplicationReleases(scope.applicationId);
  return api.getProjectReleases(scope.projectId);
}

function canAssign(scope: ReleaseScope, release: ProjectRelease) {
  return (release.status === 'PLANNED' || release.status === 'READY') &&
    (scope.applicationId !== undefined || !release.application_id || release.application_id === scope.primaryApplicationId);
}

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

export function ReleaseRequiredDialog({ target, onCancel, onContinue }: {
  target: ReleaseGateTarget;
  onCancel: () => void;
  onContinue: (releaseId: string) => void;
}) {
  const [scope, setScope] = useState<ReleaseScope>();
  const [releases, setReleases] = useState<ProjectRelease[]>([]);
  const [releaseId, setReleaseId] = useState('');
  const [version, setVersion] = useState('');
  const [goal, setGoal] = useState('');
  const [date, setDate] = useState('');
  const [dateKind, setDateKind] = useState<TargetDateKind>('SOFT');
  const [created, setCreated] = useState<ProjectRelease>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const locked = useRef(false);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      try {
        const nextScope = await resolveScope(target);
        const available = await listReleases(nextScope);
        if (!cancelled) {
          setScope(nextScope);
          setReleases(available);
        }
      } catch (cause) {
        if (!cancelled) setError(`Release-Zuordnung nicht möglich. ${errorMessage(cause)}`);
      }
    }
    void load();
    return () => { cancelled = true; };
  }, [target]);

  async function submit(choice: 'assign' | 'create') {
    if (!scope || locked.current) return;
    locked.current = true;
    setBusy(true);
    setError('');
    try {
      let selectedId = created?.id ?? releaseId;
      if (choice === 'create' && !created) {
        const trimmedVersion = version.trim();
        const trimmedGoal = goal.trim();
        if (!trimmedVersion || !trimmedGoal || !date) return;
        // A prior POST may have succeeded even if its response was lost.
        const available = await listReleases(scope);
        setReleases(available);
        const duplicate = available.find((release) => release.version === trimmedVersion);
        if (duplicate) {
          const assignable = canAssign(scope, duplicate);
          if (assignable) setReleaseId(duplicate.id);
          setError(assignable
            ? 'Diese Version ist bereits vorhanden. Du kannst das offene Release oben zuordnen.'
            : 'Diese Version ist bereits vergeben. Wähle eine andere Version.');
          return;
        }
        const payload: ProjectReleaseIn = {
          version: trimmedVersion,
          title: trimmedGoal,
          goal: trimmedGoal,
          target_date: date,
          target_date_kind: dateKind,
          target_branch: 'main',
        };
        const release = scope.applicationId !== undefined
          ? await api.createApplicationRelease(scope.applicationId, { ...payload, release_kind: 'FEATURE' })
          : await api.createProjectRelease(scope.projectId, payload);
        setCreated(release);
        selectedId = release.id;
      }
      if (!selectedId) return;
      if (target.assignBeforeRetry && scope.taskId) {
        const task = await api.updateTask(scope.taskId, { release_id: selectedId });
        if (task.release_id !== selectedId) throw new Error('Die Zuordnung wurde nicht gespeichert.');
      }
      onContinue(selectedId);
    } catch (cause) {
      setError(`Release konnte nicht zugeordnet oder angelegt werden. ${errorMessage(cause)}`);
    } finally {
      locked.current = false;
      setBusy(false);
    }
  }

  const openReleases = scope ? releases.filter((release) => canAssign(scope, release)) : [];
  const planningQuery = new URLSearchParams();
  if (scope?.projectId) planningQuery.set('project', scope.projectId);
  if (scope?.taskId) planningQuery.set('releasePlanTask', scope.taskId);
  if (scope?.applicationId) planningQuery.set('releasePlanApplication', scope.applicationId);

  return (
    <Dialog header="Release erforderlich" visible modal draggable={false} onHide={onCancel}
      closable={!busy} closeOnEscape={!busy} style={{ width: 'min(38rem, 95vw)' }}>
      <div className="flex flex-column gap-3">
        <p className="m-0">Für diese Aktion braucht der Task ein geplantes oder bereites Release.</p>
        {error && <Message severity="error" text={error} />}
        {!scope && !error && <p role="status">Release-Kontext wird geladen …</p>}
        {scope && !created && <>
          <div className="flex flex-column gap-2">
            <label htmlFor="gate-release">Offenes Release</label>
            <Dropdown appendTo="self" inputId="gate-release" value={releaseId} onChange={(e) => setReleaseId(e.value)}
              options={openReleases.map((release) => ({ label: `${release.version} · ${release.title}`, value: release.id }))}
              optionValue="value" disabled={busy || openReleases.length === 0}
              placeholder={openReleases.length ? 'Release auswählen' : 'Keine offenen Releases vorhanden'} />
            <Button label="Zuordnen und fortfahren" type="button" disabled={busy || !releaseId}
              onClick={() => void submit('assign')} />
          </div>
          <form className="flex flex-column gap-2 border-top-1 surface-border pt-3"
            onSubmit={(event) => { event.preventDefault(); void submit('create'); }}>
            <h3 className="text-base m-0">Release schnell anlegen</h3>
            <label htmlFor="gate-version">Version</label>
            <InputText id="gate-version" required value={version} disabled={busy} maxLength={50} onChange={(e) => setVersion(e.target.value)} />
            <label htmlFor="gate-goal">Ziel</label>
            <InputText id="gate-goal" required value={goal} disabled={busy} maxLength={200} onChange={(e) => setGoal(e.target.value)} />
            <label htmlFor="gate-date">Zieltermin</label>
            <InputText id="gate-date" type="date" required value={date} disabled={busy} onChange={(e) => setDate(e.target.value)} />
            <label htmlFor="gate-date-kind">Terminart</label>
            <Dropdown appendTo="self" inputId="gate-date-kind" value={dateKind} onChange={(e) => setDateKind(e.value)}
              options={[{ label: 'Weich', value: 'SOFT' }, { label: 'Fix', value: 'FIXED' }]} disabled={busy} />
            <p className="m-0 text-sm">Ziel-Branch <code>main</code></p>
            <Button label="Anlegen und fortfahren" type="submit" disabled={busy || !version.trim() || !goal.trim() || !date} />
          </form>
        </>}
        {created && <Button label="Zuordnung erneut versuchen" type="button" disabled={busy}
          onClick={() => void submit('assign')} />}
        {scope?.taskId && !busy && (
          <Link to={`/projects?${planningQuery}`} className="tw-touch-target inline-flex align-items-center" onClick={onCancel}>Planungssitzung starten</Link>
        )}
        {scope && !scope.taskId && <p className="m-0 text-sm">Für die Planungsvorauswahl muss der Task zuerst gespeichert werden.</p>}
        <Button label="Abbrechen" text type="button" disabled={busy} onClick={onCancel} />
      </div>
    </Dialog>
  );
}
