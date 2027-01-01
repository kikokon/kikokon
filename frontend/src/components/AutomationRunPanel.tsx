import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { ConfirmDialog } from 'primereact/confirmdialog';
import { Dropdown } from 'primereact/dropdown';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { AgentQuestionAnswer } from './AgentQuestionAnswer';
import { CiStatusDetails } from './CiStatusDetails';
import { CiLogExcerptView } from './CiLogExcerptView';
import { DeliveryStatus } from './DeliveryStatus';
import { OverlapCheckPanel } from './OverlapCheckPanel';
import { ProfileQuotaHint } from './QuotaInfo';
import {
  extractParallelRunsError,
  ParallelAutomationDialog,
  ParallelAutomationNotice,
} from './ParallelAutomationWarning';
import { ReleaseRequiredDialog } from './ReleaseRequiredDialog';
import { useSettings } from '../context/SettingsContext';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { canMergePullRequest } from '../utils/permissions';
import type { AutomationRun, AutomationRunStep, AutomationTaskState, ParallelAutomationRun, Task } from '../types';

const POLL_MS = 5000;

interface Props {
  task: Pick<Task, 'id' | 'status'>;
  /** Der Lauf hat den Task verändert (Status, Pull-Request): Liste und Dialog neu laden. */
  onTaskChanged?: () => void;
  /** Öffnet die PR-Details mit dem bestehenden Merge-Dialog. */
  onOpenPullRequest?: () => void;
  /** Von außen neu laden (z. B. nachdem ein Zwischenfall am Task bestätigt wurde). */
  refreshKey?: number;
  /** Unterdrückt den Hinweis auf parallele Läufe, wenn ein umgebendes Release-Panel ihn bereits zeigt. */
  hideParallelNotice?: boolean;
}

// Halte, die als deutliche Warnung (rot, role=alert) erscheinen
const ALERT_HALTS = new Set(['MERGE_BLOCKED', 'INCIDENT', 'SECRET_FOUND', 'SECRET_HISTORY', 'PRIVATE_REF_FOUND']);

const STATE_TAG: Record<AutomationRun['state'], { label: string; severity: 'info' | 'warning' | 'success' | 'secondary' }> = {
  ACTIVE: { label: 'läuft', severity: 'info' },
  HALTED: { label: 'hält an', severity: 'warning' },
  DONE: { label: 'abgeschlossen', severity: 'success' },
  CANCELLED: { label: 'abgebrochen', severity: 'secondary' },
};

const STEP_ICON: Record<AutomationRunStep['status'], string> = {
  done: 'pi pi-check-circle text-green-600',
  current: 'pi pi-spin pi-spinner text-blue-600',
  halted: 'pi pi-pause-circle text-orange-600',
  cancelled: 'pi pi-times-circle text-500',
  open: 'pi pi-circle text-400',
};

/**
 * Automatiklauf am Task: startet die Pipeline bis zum Pull-Request und zeigt, wo sie steht.
 * Hält der Lauf an, stehen hier der Grund und die passenden Aktionen. Gemergt wird nie von selbst.
 */
export function AutomationRunPanel({ task, onTaskChanged, onOpenPullRequest, refreshKey, hideParallelNotice }: Props) {
  const notify = useNotify();
  const { settings } = useSettings();
  const { currentUser } = useUser();
  const allowMergePr = canMergePullRequest(currentUser.role);
  const [state, setState] = useState<AutomationTaskState | null>(null);
  const [profileId, setProfileId] = useState('');
  const [onlyProfile, setOnlyProfile] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [releaseDialogOpen, setReleaseDialogOpen] = useState(false);
  const [confirmMerge, setConfirmMerge] = useState(false);
  const [pendingParallelRuns, setPendingParallelRuns] = useState<ParallelAutomationRun[]>([]);

  const profileOptions = useMemo(
    () => [
      { label: 'Route „Umsetzung“ aus den Einstellungen', value: '' },
      ...(settings.ai_worker_profiles ?? [])
        .filter((p) => p.kind === 'CLI' && p.enabled)
        .map((p) => ({ label: p.name, value: p.id })),
    ],
    [settings.ai_worker_profiles],
  );

  const load = useCallback(async () => {
    try {
      setState(await api.getTaskAutomation(task.id));
      setLoadError('');
    } catch (err: any) {
      setLoadError(err.message || 'Automatiklauf konnte nicht geladen werden.');
    }
  }, [task.id]);

  useEffect(() => {
    setState(null);
  }, [task.id]);

  useEffect(() => {
    void load();
  }, [load, task.status, refreshKey]);

  const run = state?.run ?? null;
  const isActive = run?.state === 'ACTIVE';

  useEffect(() => {
    if (!isActive) return undefined;
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [isActive, load]);

  // Schrittwechsel können Status und Pull-Request des Tasks ändern: dann den Task neu laden lassen
  const runStamp = run ? `${run.id}/${run.state}/${run.step}/${run.task_status}` : '';
  const lastStamp = useRef('');
  const notifyChanged = useRef(onTaskChanged);
  notifyChanged.current = onTaskChanged;
  useEffect(() => {
    if (lastStamp.current && runStamp && lastStamp.current !== runStamp) notifyChanged.current?.();
    lastStamp.current = runStamp;
  }, [runStamp]);

  const start = async (confirmParallel = false) => {
    const knownParallel = state?.parallel_runs ?? [];
    if (!confirmParallel && knownParallel.length > 0) {
      setPendingParallelRuns(knownParallel);
      return;
    }
    setBusy(true);
    try {
      const started = await api.startTaskAutomation(task.id, {
        profile_id: profileId,
        only_profile: Boolean(profileId) && onlyProfile,
        ...(confirmParallel ? { confirm_parallel: true } : {}),
      });
      const activeParallel = pendingParallelRuns.length > 0 ? pendingParallelRuns : knownParallel;
      setPendingParallelRuns([]);
      setState({ can_start: false, block_reason: '', run: started, parallel_runs: activeParallel });
      notify.success('Automatiklauf gestartet. Er hält vor „PR mergen“ an.');
    } catch (err: any) {
      const conflictRuns = extractParallelRunsError(err);
      if (conflictRuns) {
        setPendingParallelRuns(conflictRuns);
        return;
      }
      notify.error(err.message || 'Automatiklauf konnte nicht gestartet werden.');
      void load();
    } finally {
      setBusy(false);
    }
  };

  const act = async (action: string) => {
    if (!run) return;
    setBusy(true);
    try {
      const next = await api.actOnAutomationRun(run.id, action, run.halt_ref);
      setState((prev) => ({
        can_start: prev?.can_start ?? false,
        block_reason: prev?.block_reason ?? '',
        run: next,
        parallel_runs: prev?.parallel_runs ?? [],
      }));
      if (next.state === 'HALTED' && next.halt_code === 'MERGE_BLOCKED') {
        notify.error(next.halt_reason || 'Merge gesperrt.');
      }
      if (action !== 'merge' && next.state !== 'ACTIVE') void load();
    } catch (err: any) {
      notify.error(err.message || 'Aktion fehlgeschlagen.');
      void load();
    } finally {
      setBusy(false);
    }
  };

  const open = run && (run.state === 'ACTIVE' || run.state === 'HALTED');
  const hasMergeAction = Boolean(run && run.state === 'HALTED' && run.halt_actions.some((a) => a.id === 'merge'));

  return (
    <div className="mt-2 p-2 border-round border-1 surface-border bg-white flex flex-column gap-2 text-xs" data-testid="automation-panel">
      <div className="flex align-items-center justify-content-between gap-2">
        <span className="font-bold text-700">Automatiklauf</span>
        {run && <Tag value={STATE_TAG[run.state].label} severity={STATE_TAG[run.state].severity} />}
      </div>

      {run?.worker_name && <span>läuft auf Worker {run.worker_name}</span>}
      {loadError && <Message severity="warn" text={loadError} />}

      {open && !hideParallelNotice && <ParallelAutomationNotice runs={state?.parallel_runs ?? []} />}

      {run && (
        <>
          <ol className="list-none p-0 m-0 flex flex-column gap-1" aria-label="Schritte des Automatiklaufs">
            {run.steps.map((s) => (
              <li key={s.id} className="flex align-items-center gap-2" data-status={s.status}>
                <i className={STEP_ICON[s.status]} aria-hidden="true" />
                <span className={s.status === 'open' ? 'text-500' : s.status === 'done' ? 'text-700' : 'font-semibold'}>{s.label}</span>
              </li>
            ))}
          </ol>

          {run.ci_waiting && (
            <div className="p-2 border-round bg-orange-50 border-1 border-orange-200" role="status" style={{ overflowWrap: 'anywhere' }}>
              {run.ci_waiting}
            </div>
          )}
          {run.state === 'ACTIVE' && run.wait_reason && <Message severity="info" className="justify-content-start" text={run.wait_reason} />}

          {run.state === 'HALTED' && (
            <div
              className={
                ALERT_HALTS.has(run.halt_code)
                  ? 'p-2 border-round bg-red-50 border-1 border-red-300 text-red-900'
                  : 'p-2 border-round bg-orange-50 border-1 border-orange-200'
              }
              role={ALERT_HALTS.has(run.halt_code) ? 'alert' : 'status'}
              data-halt-code={run.halt_code || undefined}
            >
              <div className="font-semibold mb-1">
                {run.halt_code === 'MERGE_BLOCKED' && (
                  <i className="pi pi-exclamation-triangle mr-1 text-red-600" aria-hidden="true" />
                )}
                {run.halt_code === 'INCIDENT' && <i className="pi pi-shield mr-1 text-red-600" aria-hidden="true" />}
                {run.halt_code === 'INCIDENT' ? 'Zwischenfall – Halt bis zur Bestätigung' : `Halt: ${run.step_label}`}
              </div>
              {run.halt_code === 'CI_FAILED' && run.ci_failure ? (
                <div className="flex flex-column gap-2 min-w-0">
                  <div style={{ overflowWrap: 'anywhere' }}>{run.halt_reason.split('\n')[0]}</div>
                  <CiStatusDetails details={run.ci_failure} emphasis="failure" />
                </div>
              ) : (run.halt_code === 'SECRET_FOUND' || run.halt_code === 'SECRET_HISTORY') && run.secret_scan ? (
                <div className="flex flex-column gap-2 min-w-0">
                  <div style={{ overflowWrap: 'anywhere' }}>{run.halt_reason.split('\n')[0]}</div>
                  <div className="p-2 border-round bg-white border-1 border-red-200 text-xs min-w-0">
                    <CiLogExcerptView
                      excerpt={{
                        kind: 'secret_scan',
                        job: '',
                        secret_findings: run.secret_scan.findings,
                        audit_findings: [],
                        lines: [],
                        history_only: run.secret_scan.state === 'history',
                        error: '',
                      }}
                    />
                  </div>
                </div>
              ) : run.halt_code === 'PRIVATE_REF_FOUND' && run.public_scan ? (
                <div className="flex flex-column gap-2 min-w-0">
                  <div style={{ overflowWrap: 'anywhere' }}>{run.halt_reason.split('\n')[0]}</div>
                  <div className="p-2 border-round bg-white border-1 border-red-200 text-xs min-w-0">
                    <CiLogExcerptView
                      excerpt={{
                        kind: 'public_scan',
                        job: '',
                        secret_findings: [],
                        public_findings: run.public_scan.findings,
                        audit_findings: [],
                        lines: [],
                        history_only: null,
                        error: '',
                      }}
                    />
                  </div>
                </div>
              ) : (
                <div
                  className={run.halt_code === 'MERGE_BLOCKED' ? 'font-semibold' : undefined}
                  style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}
                >
                  {run.halt_reason}
                </div>
              )}
              {run.question && (
                <div className="mt-2">
                  <AgentQuestionAnswer questionId={run.question.id} options={run.question.options} onAnswered={() => void load()} />
                </div>
              )}
            </div>
          )}

          {run.state === 'HALTED' && run.halt_code === 'OVERLAP_DECISION' && (
            <OverlapCheckPanel
              task={task}
              decisionsOnly
              onResolvedWithoutStart={(action) => {
                if (action === 'COMBINE') void load();
              }}
            />
          )}

          {run.delivery && (run.step === 'MERGE' || run.state === 'DONE') && <DeliveryStatus delivery={run.delivery} />}

          {run.pr_url && (
            <a href={run.pr_url} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-primary">
              Pull-Request{run.pr_number ? ` #${run.pr_number}` : ''} auf Forgejo
            </a>
          )}

          {open && (
            <div className="flex flex-wrap align-items-center gap-2">
              {run.state === 'HALTED' && run.halt_code === 'RELEASE_REQUIRED' && (
                <Button
                  type="button"
                  size="small"
                  icon="pi pi-box"
                  label="Release zuordnen und fortsetzen"
                  disabled={busy}
                  onClick={() => setReleaseDialogOpen(true)}
                />
              )}
              {hasMergeAction && !allowMergePr && (
                <span className="text-600 flex align-items-center gap-1" data-testid="automation-merge-wait-po">
                  <i className="pi pi-info-circle" aria-hidden="true" />
                  wartet auf Product Owner
                </span>
              )}
              {run.state === 'HALTED' &&
                run.halt_actions
                  .filter((a) => a.id !== 'cancel' && (a.id !== 'merge' || allowMergePr))
                  .map((a) => (
                    <Button
                      key={a.id}
                      type="button"
                      size="small"
                      outlined={a.id !== 'merge' && a.id !== 'approve_current_head' && a.id !== 'acknowledge_incident'}
                      severity={a.id === 'merge' ? 'success' : a.id === 'acknowledge_incident' ? 'danger' : 'info'}
                      label={a.label}
                      disabled={busy}
                      onClick={() => a.id === 'merge' ? setConfirmMerge(true) : void act(a.id)}
                    />
                  ))}
              {run.state === 'HALTED' && run.step === 'MERGE' && onOpenPullRequest && (
                <Button
                  type="button"
                  size="small"
                  outlined
                  label="PR-Details öffnen"
                  disabled={busy}
                  onClick={onOpenPullRequest}
                />
              )}
              {run.state === 'HALTED' && run.step === 'MERGE' && allowMergePr && (
                <ConfirmDialog
                  visible={confirmMerge}
                  onHide={() => setConfirmMerge(false)}
                  header="Pull-Request mergen"
                  message={`PR${run.pr_number ? ` #${run.pr_number}` : ''} nach erfolgreicher Merge-Prüfung übernehmen?`}
                  acceptLabel="Jetzt mergen"
                  rejectLabel="Abbrechen"
                  accept={() => void act('merge')}
                />
              )}
              <Button
                type="button"
                size="small"
                text
                severity="secondary"
                label="Automatiklauf abbrechen"
                tooltip="Beendet nur den Automatiklauf. Ein bereits laufender KI-Lauf arbeitet zu Ende; Worktree und Pull-Request bleiben."
                tooltipOptions={{ position: 'top' }}
                disabled={busy}
                onClick={() => void act('cancel')}
              />
            </div>
          )}
        </>
      )}

      {releaseDialogOpen && run && (
        <ReleaseRequiredDialog
          target={{ taskId: task.id, assignBeforeRetry: true }}
          onCancel={() => setReleaseDialogOpen(false)}
          onContinue={() => {
            // Das Release ist am Task gespeichert: der Lauf prüft neu und geht weiter
            setReleaseDialogOpen(false);
            void act('resume');
          }}
        />
      )}

      {state && !open && (
        <>
          <small className="text-600">
            Prüft Release und Überschneidung, setzt um, gibt bei grünem Ergebnis frei (Push und Pull-Request) und wartet
            die CI ab. Er hält vor „PR mergen“ – Mergen, Test-Bereitstellung und Prod bleiben Ihre Entscheidung.
          </small>
          <ProfileQuotaHint profileId={profileId} />
          <div className="flex flex-wrap align-items-center gap-2">
            <Dropdown
              inputId="automation-profile"
              aria-label="Worker-Profil für den Automatiklauf"
              value={profileId}
              options={profileOptions}
              optionValue="value"
              onChange={(e) => setProfileId(e.value ?? '')}
              className="flex-1"
              style={{ minWidth: '12rem' }}
              disabled={busy || !state.can_start}
            />
            <Button
              type="button"
              size="small"
              icon="pi pi-play"
              label={run ? 'Neuen Automatiklauf starten' : 'Automatiklauf starten'}
              disabled={busy || !state.can_start}
              loading={busy}
              onClick={() => void start()}
            />
          </div>
          {profileId && (
            <div className="flex align-items-center gap-2">
              <Checkbox inputId="automation-only-profile" checked={onlyProfile} onChange={(e) => setOnlyProfile(Boolean(e.checked))} />
              <label htmlFor="automation-only-profile">
                Nur dieses Profil (auch für die Überschneidungsprüfung, kein Ausweichen bei Kontingentpause)
              </label>
            </div>
          )}
          {state.kind_hint && <Message severity="warn" className="w-full justify-content-start" text={state.kind_hint} />}
          {!state.can_start && state.block_reason && (
            <small className="text-600 flex align-items-center gap-1" data-testid="automation-block-reason">
              <i className="pi pi-info-circle" />
              {state.block_reason}
            </small>
          )}
        </>
      )}

      <ParallelAutomationDialog
        runs={pendingParallelRuns}
        busy={busy}
        onCancel={() => setPendingParallelRuns([])}
        onConfirm={() => void start(true)}
      />
    </div>
  );
}
