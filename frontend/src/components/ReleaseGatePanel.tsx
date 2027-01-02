import { useCallback, useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Dialog } from 'primereact/dialog';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { MainBuildStatusPanel } from './MainBuildStatusPanel';
import { MaintenancePromoteHint, promoteIsRisky } from './Maintenance';
import { PromoteNumberCheck } from './PromoteNumberCheck';
import { useMaintenance } from '../context/MaintenanceContext';
import { useActiveProject } from '../context/ProjectContext';
import { useUser } from '../context/UserContext';
import type { ProjectRelease, ReleaseGate, ReleaseGateStage, ReleasePrState } from '../types';
import { looksLikeRestart, outcomeIcon, waitUntilBack } from '../utils/deployFeedback';
import { mergeFeedback } from '../utils/mergeFeedback';
import { canDeployOrPromote, canMergeRelease } from '../utils/permissions';
import { lacksVersionNumber, promoteCheckKey, wasOnProd } from '../utils/releaseVersion';

interface Props {
  projectId: string;
  release: Pick<ProjectRelease, 'id' | 'version' | 'deployed_prod_at' | 'updated_at' | 'tasks_merged' | 'tasks_total'> & Partial<Pick<ProjectRelease, 'status'>>;
  /** Ergebnis einer Aktion für die Meldungszeile des Release-Planers. */
  onFeedback: (message: string) => void;
  /** Nach Merge oder Deploy: Releases neu laden. */
  onChanged: () => void | Promise<void>;
}

const PR_SEVERITY: Record<ReleasePrState, 'success' | 'info' | 'warning' | 'danger' | 'secondary'> = {
  merged: 'success',
  approved: 'info',
  needs_approval: 'warning',
  conflict: 'danger',
  closed: 'danger',
  unknown: 'secondary',
  none: 'secondary',
};

type Pending = { kind: 'merge' } | { kind: 'deploy'; stage: ReleaseGateStage };

/**
 * Merge-Freigabe und Promote im Release-Planer: zeigt die Lage der Pull-Requests, bietet
 * „Merge freigeben“ nur beim aktiven Release an und Promote nur auf erlaubte Stages.
 * Gesperrte Aktionen nennen ihren Grund.
 */
export function ReleaseGatePanel({ projectId, release, onFeedback, onChanged }: Props) {
  const { currentUser } = useUser();
  const canApprovePr = canMergeRelease(currentUser.role);
  const canMerge = canMergeRelease(currentUser.role);
  const canDeploy = canDeployOrPromote(currentUser.role);
  const { projects } = useActiveProject();
  const { status: maintenance } = useMaintenance();
  // Nur der Promote von KIKokon selbst startet den Server neu.
  const restartsSelf = projects.some((project) => project.id === projectId && project.is_self);
  const [gate, setGate] = useState<ReleaseGate | null>(null);
  const [loadError, setLoadError] = useState('');
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [markTasksDone, setMarkTasksDone] = useState(false);
  const [closeTasksOnProd, setCloseTasksOnProd] = useState(true);
  const [pending, setPending] = useState<Pending | null>(null);
  const [withoutVersion, setWithoutVersion] = useState(false);
  const [versionChecked, setVersionChecked] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setGate(await api.getReleaseGate(projectId, release.id));
      setLoadError('');
    } catch (err: unknown) {
      setLoadError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [projectId, release.id]);

  useEffect(() => {
    setGate(null);
    void load();
  }, [load, release.updated_at, release.tasks_merged, release.tasks_total]);

  const approvePr = async (taskId: string, prNumber: number, headSha: string, base: string) => {
    setBusy(true);
    try {
      const result = await api.approveLinkedTaskPr(taskId, {
        release_id: release.id,
        pr_number: prNumber,
        head_sha: headSha,
        base,
      }, currentUser);
      onFeedback(result.message);
    } catch (err: unknown) {
      onFeedback(`PR-Freigabe fehlgeschlagen: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
      void load();
    }
  };

  const merge = async () => {
    setBusy(true);
    try {
      const res = await api.mergeRelease(projectId, release.id);
      onFeedback(mergeFeedback(res, gate?.tasks ?? []));
      await onChanged();
    } catch (err: unknown) {
      onFeedback(`Merge-Freigabe fehlgeschlagen: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
      void load();
    }
  };

  /** Nach dem Prod-Promote startet das Backend mit dem neuen Stand neu; danach den Ausgang am Release ablesen. */
  const awaitRestart = async (stage: ReleaseGateStage) => {
    onFeedback(`⏳ ${stage.name} startet mit dem neuen Stand neu. Die Seite fragt nach, bis er wieder antwortet …`);
    let next: ReleaseGate | null = null;
    const back = await waitUntilBack(async () => {
      next = await api.getReleaseGate(projectId, release.id);
    });
    if (!back || !next) {
      onFeedback(`❌ ${stage.name} antwortet seit vier Minuten nicht. Bitte Health und Container auf dem Pi prüfen.`);
      return;
    }
    const gateNow: ReleaseGate = next;
    setGate(gateNow);
    const now = gateNow.stages.find((s) => s.stage_id === stage.stage_id);
    onFeedback(
      now?.current_release_version === release.version
        ? `✅ Release ${release.version} läuft auf ${stage.name}. Die Antwort ging beim Neustart verloren; der Stand ist vermerkt.`
        : `⚠️ ${stage.name} antwortet wieder, aber Release ${release.version} ist dort nicht als ausgerollt vermerkt. Bitte die Stage-Übersicht prüfen.`,
    );
    await onChanged();
  };

  const deploy = async (stage: ReleaseGateStage, closeTasks = false, unnumbered = false) => {
    setBusy(true);
    try {
      const shouldMarkDone = stage.role === 'PROD' || (markTasksDone && stage.can_mark_tasks_done !== false);
      const res = stage.role === 'PROD'
        ? await api.deployReleaseToStage(projectId, release.id, stage.stage_id, shouldMarkDone, { closeTasks, ...(unnumbered && { withoutVersion: true }) })
        : await api.deployReleaseToStage(projectId, release.id, stage.stage_id, shouldMarkDone);
      onFeedback(`${outcomeIcon(res)} ${res.message}`);
      await onChanged();
    } catch (err: unknown) {
      if (stage.role === 'PROD' && looksLikeRestart(err)) await awaitRestart(stage);
      else onFeedback(`Deploy-Fehler: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
      void load();
    }
  };

  const refreshBackmerge = async () => {
    setBusy(true);
    try {
      await api.refreshReleaseBackmerge(projectId, release.id);
    } catch (err: unknown) {
      onFeedback(`Rückführung: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
      void load();
    }
  };

  const confirm = () => {
    const action = pending;
    setPending(null);
    if (action?.kind === 'merge') void merge();
    if (action?.kind === 'deploy') void deploy(action.stage, closeTasksOnProd, needsNumber && withoutVersion);
  };

  // Einmal ausgerollte Releases gehen wie bisher erneut auf Prod, auch ohne Nummer.
  const needsNumber = lacksVersionNumber(release.version) && !wasOnProd(release);

  const testStages = gate ? gate.stages.filter((s) => s.role === 'TEST') : [];
  const allowedTestStages = testStages.filter((s) => s.allowed);
  const relevantTestStages = allowedTestStages.length > 0 ? allowedTestStages : testStages;
  const markDoneDisabled = relevantTestStages.length > 0 && relevantTestStages.every((s) => s.can_mark_tasks_done === false);
  const markDoneDisabledReason = markDoneDisabled
    ? (relevantTestStages.find((s) => s.mark_tasks_done_reason)?.mark_tasks_done_reason || 'Auf dieser Stage ohne Nachweis nicht möglich.')
    : '';

  return (
    <div className="surface-50 p-3 border-round border-1 surface-border flex flex-column gap-3" data-testid="release-gate">
      <div className="flex align-items-center justify-content-between gap-2">
        <span className="font-bold text-sm">Merge-Freigabe und Promote</span>
        <Button type="button" icon="pi pi-refresh" size="small" text aria-label="Lage neu laden" loading={loading} onClick={() => void load()} />
      </div>

      {loadError && <span className="text-xs text-red-700">Lage nicht abrufbar: {loadError}</span>}
      {!gate && !loadError && <span className="text-xs text-500">Lädt…</span>}

      {gate && (
        <>
          <section className="flex flex-column gap-2">
            <div className="font-semibold text-xs text-700">Pull-Requests ({gate.target_branch})</div>
            {gate.tasks.length === 0 ? (
              <span className="text-xs text-500">Dem Release sind noch keine Tasks zugeordnet.</span>
            ) : (
              <ul className="list-none p-0 m-0 flex flex-column gap-1" aria-label="Pull-Requests des Release">
                {gate.tasks.map((t) => {
                  const { pr_number, approval_head_sha } = t;
                  return (
                    <li key={t.task_id} className="flex flex-wrap align-items-center gap-2 text-xs">
                      <Tag value={t.pr_state_label} severity={PR_SEVERITY[t.pr_state]} className="text-xs" />
                      <span className="font-medium">
                        {t.task_key ? `${t.task_key} · ` : ''}
                        {t.title}
                      </span>
                      {t.pr_url && t.pr_number && (
                        <a href={t.pr_url} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-primary">
                          PR #{t.pr_number}
                        </a>
                      )}
                      {canApprovePr && pr_number && approval_head_sha && (
                        <Button
                          type="button"
                          size="small"
                          text
                          label="Diesen PR-Stand freigeben"
                          title={`Commit ${approval_head_sha} → ${gate.target_branch}`}
                          disabled={busy || loading}
                          onClick={() => void approvePr(t.task_id, pr_number, approval_head_sha, gate.target_branch)}
                        />
                      )}
                      {t.message && <span className="text-600 w-full">{t.message}</span>}
                    </li>
                  );
                })}
              </ul>
            )}
            {gate.is_active ? (
              <div className="flex flex-wrap align-items-center gap-2">
                {canMerge && (
                  <Button
                    type="button"
                    size="small"
                    icon="pi pi-check-circle"
                    label={gate.mergeable_count > 0 ? `Merge freigeben (${gate.mergeable_count})` : 'Merge freigeben'}
                    disabled={busy || !gate.merge_allowed}
                    onClick={() => setPending({ kind: 'merge' })}
                  />
                )}
                {!gate.merge_allowed && gate.merge_block_reason && (
                  <span className="text-xs text-600" data-testid="merge-block-reason">
                    <i className="pi pi-lock mr-1" />
                    {gate.merge_block_reason}
                  </span>
                )}
              </div>
            ) : (
              <span className="text-xs text-600" data-testid="merge-inactive">
                <i className="pi pi-info-circle mr-1" />
                Merge freigeben gibt es nur beim aktiven Release. {gate.inactive_reason}
              </span>
            )}
          </section>

          {gate.backmerge?.state && (
            <section className="flex flex-column gap-1 text-xs" data-testid="release-backmerge">
              <div className="font-semibold text-700">Rückführung nach main</div>
              <div className="flex flex-wrap align-items-center gap-2">
                <Tag
                  value={gate.backmerge.state === 'MERGED' ? 'gemergt' : gate.backmerge.state === 'ERROR' ? 'nicht angelegt' : gate.backmerge.conflict ? 'Konflikt' : 'offen'}
                  severity={gate.backmerge.state === 'MERGED' ? 'success' : gate.backmerge.state === 'ERROR' || gate.backmerge.conflict ? 'danger' : 'warning'}
                  className="text-xs"
                />
                {gate.backmerge.url && gate.backmerge.number && (
                  <a href={gate.backmerge.url} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-primary">
                    PR #{gate.backmerge.number}
                  </a>
                )}
                {canMerge && gate.backmerge.state !== 'MERGED' && (
                  <Button
                    type="button"
                    size="small"
                    text
                    icon="pi pi-refresh"
                    label={gate.backmerge.state === 'ERROR' ? 'Erneut anlegen' : 'Stand prüfen'}
                    disabled={busy}
                    onClick={() => void refreshBackmerge()}
                  />
                )}
              </div>
              {gate.backmerge.message && <span className="text-600">{gate.backmerge.message}</span>}
              {gate.backmerge.state !== 'MERGED' && (
                <span className="text-600">Solange die Rückführung offen ist, sind Releases von main für Prod gesperrt. Gemergt wird der Pull-Request von dir.</span>
              )}
            </section>
          )}

          <section className="flex flex-column gap-2">
            <div className="font-semibold text-xs text-700">Ausrollen</div>
            {gate.target_branch === 'main' && (
              <MainBuildStatusPanel projectId={projectId} onFeedback={onFeedback} />
            )}
            {gate.stages.length === 0 ? (
              <span className="text-xs text-500">Keine Stages konfiguriert. Lege zuerst eine Stage (z. B. test / prod) am Projekt an.</span>
            ) : (
              <ul className="list-none p-0 m-0 flex flex-column gap-2" aria-label="Stages">
                {gate.stages.map((s) => (
                  <li key={s.stage_id} className="flex flex-column gap-1 text-xs" data-testid={`gate-stage-${s.stage_id}`}>
                    <div className="flex flex-wrap align-items-center gap-2">
                      <Tag value={s.role === 'PROD' ? 'Prod' : 'Test'} severity={s.role === 'PROD' ? 'danger' : 'info'} className="text-xs" />
                      <span className="font-medium">{s.name}</span>
                      {s.current_release_version && <span className="text-600">aktuell: {s.current_release_version}</span>}
                      {canDeploy && s.allowed && (
                        <Button
                          type="button"
                          size="small"
                          outlined={s.role !== 'PROD'}
                          severity={s.role === 'PROD' ? 'success' : undefined}
                          icon="pi pi-rocket"
                          label={s.role === 'PROD' ? `Nach ${s.name} promoten` : `Auf ${s.name} ausrollen`}
                          disabled={busy}
                          onClick={() => {
                            if (s.role !== 'PROD') { void deploy(s); return; }
                            setWithoutVersion(false);
                            setPending({ kind: 'deploy', stage: s });
                          }}
                        />
                      )}
                    </div>
                    {!s.allowed && (
                      <span className="text-orange-800">
                        <i className="pi pi-lock mr-1" />
                        {s.reason}
                      </span>
                    )}
                    {s.note && <span className="text-600">{s.note}</span>}
                    {!markDoneDisabled && s.role === 'TEST' && s.allowed && s.can_mark_tasks_done === false && s.mark_tasks_done_reason && (
                      <span className="text-500">Tasks auf DONE: {s.mark_tasks_done_reason}</span>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {canDeploy && (
              <div className="flex flex-column gap-1">
                <label
                  htmlFor="release-gate-mark-done"
                  className={`flex align-items-center gap-2 text-xs ${markDoneDisabled ? 'text-500 cursor-not-allowed' : 'cursor-pointer'}`}
                >
                  <Checkbox
                    inputId="release-gate-mark-done"
                    checked={markDoneDisabled ? false : markTasksDone}
                    disabled={busy || markDoneDisabled}
                    onChange={(e) => setMarkTasksDone(Boolean(e.checked))}
                  />
                  <span>Beim Testdeploy freigegebene Tasks auf DONE setzen (bei Prod immer)</span>
                </label>
                {markDoneDisabled && markDoneDisabledReason && (
                  <span className="text-xs text-500 ml-4" data-testid="mark-done-disabled-reason">
                    {markDoneDisabledReason}
                  </span>
                )}
              </div>
            )}
          </section>
        </>
      )}

      <Dialog
        header={
          pending?.kind === 'merge'
            ? 'Merge freigeben'
            : pending?.kind === 'deploy'
              ? `Nach ${pending.stage.name} promoten`
              : 'Nach Prod promoten'
        }
        visible={Boolean(pending)}
        style={{ width: pending?.kind === 'deploy' && needsNumber ? '640px' : '460px', maxWidth: '94vw' }}
        modal
        onHide={() => setPending(null)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button type="button" text severity="secondary" label="Abbrechen" onClick={() => setPending(null)} />
            <Button
              type="button"
              label={pending?.kind === 'merge' ? 'Jetzt mergen' : restartsSelf && promoteIsRisky(maintenance) ? 'Trotzdem promoten' : 'Jetzt promoten'}
              disabled={pending?.kind === 'deploy' && (needsNumber ? !withoutVersion : !lacksVersionNumber(release.version) && versionChecked !== promoteCheckKey(release, pending.stage.stage_id))}
              onClick={confirm}
            />
          </div>
        }
      >
        {pending?.kind === 'merge' && gate && (
          <p className="m-0 text-sm">
            {gate.mergeable_count} approbierte(r) Pull-Request(s) von Release {release.version} werden nach {gate.target_branch} gemergt. Jeder wird
            dabei noch einmal geprüft (Konflikt, CI, Reihenfolge); was nicht passt, wird übersprungen und genannt.
          </p>
        )}
        {pending?.kind === 'deploy' && (
          <div className="flex flex-column gap-3">
            <p className="m-0 text-sm">
              Release {release.version} wird auf „{pending.stage.name}“ ausgerollt.{' '}
              {pending.stage.note || 'Der Image-Stand wird gegen den bestätigten Test geprüft.'}
            </p>
            {(needsNumber || !lacksVersionNumber(release.version)) && (
              <PromoteNumberCheck
                owner={{ kind: 'project', id: projectId }}
                release={release}
                stageId={pending.stage.stage_id}
                onChecked={setVersionChecked}
                withoutVersion={withoutVersion}
                onWithoutVersion={setWithoutVersion}
                onAssigned={onChanged}
              />
            )}
            {restartsSelf && <MaintenancePromoteHint version={release.version} />}
            <label htmlFor="release-gate-close-tasks" className="flex align-items-center gap-2 text-sm cursor-pointer">
              <Checkbox
                inputId="release-gate-close-tasks"
                checked={closeTasksOnProd}
                disabled={busy}
                onChange={(e) => setCloseTasksOnProd(Boolean(e.checked))}
              />
              <span>Tasks im Release auf Geschlossen setzen</span>
            </label>
          </div>
        )}
      </Dialog>
    </div>
  );
}
