import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Dropdown } from 'primereact/dropdown';
import { Message } from 'primereact/message';
import { ProgressBar } from 'primereact/progressbar';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { AutomationRunPanel } from './AutomationRunPanel';
import { ProfileQuotaHint } from './QuotaInfo';
import {
  extractParallelRunsError,
  ParallelAutomationDialog,
  ParallelAutomationNotice,
} from './ParallelAutomationWarning';
import type {
  ParallelAutomationRun,
  ReleaseAutomationMergeRule,
  ReleaseAutomationStatus,
  ReleaseAutomationTaskState,
  Task,
} from '../types';
import { withBase } from '../utils/basePath';

const POLL_MS = 8000;
// Wert der Laufgrenze beim Fortsetzen, der nichts ändert
const KEEP_TARGET = '__keep__';
// Halte des Task-Laufs: Rückfrage oder Merge-Entscheidung fällt am Task
const CHILD_DECISION_HALTS = ['QUESTION', 'MERGE', 'CONFLICT', 'QUOTA'];
const HISTORY_SHOWN = 8;

const RUN_STATE = {
  ACTIVE: { label: 'läuft', severity: 'info' },
  HALTED: { label: 'hält an', severity: 'warning' },
  DONE: { label: 'abgeschlossen', severity: 'success' },
  CANCELLED: { label: 'abgebrochen', severity: 'secondary' },
} as const;

const TASK_STATE: Record<ReleaseAutomationTaskState, { label: string; severity: 'success' | 'info' | 'secondary' | 'warning' }> = {
  done: { label: 'erledigt', severity: 'success' },
  build: { label: 'wartet auf CI', severity: 'warning' },
  current: { label: 'in Arbeit', severity: 'info' },
  next: { label: 'als nächster', severity: 'info' },
  queued: { label: 'danach', severity: 'secondary' },
  waiting: { label: 'wartet', severity: 'secondary' },
  skipped: { label: 'übersprungen', severity: 'secondary' },
};

const MERGE_RULES: Array<{ label: string; value: ReleaseAutomationMergeRule }> = [
  { label: 'Manuelle Prüfung (Halt vor „PR mergen“)', value: 'MANUAL' },
  { label: 'Automatisch nach grüner CI', value: 'AUTO_AFTER_CI' },
];

const ONLY_PROFILE_LABEL = 'Nur dieses Profil (auch für die Überschneidungsprüfung, kein Ausweichen bei Kontingentpause)';

interface Props {
  releaseId: string;
  /** Der Lauf hat Tasks verändert (Status, Folgetasks): Releaseplan neu laden. */
  onChanged?: () => void;
}

/**
 * Release-Automatiklauf im Releaseplan (TW-349): Start mit Profil, Merge-Regel und Zieltask,
 * Fortschritt und Haltegründe, Anhalten und Fortsetzen. Der Zustand kommt immer vom Server.
 * Test- und Prod-Bereitstellung bleiben eigene PO-Aktionen außerhalb des Laufs.
 */
export function ReleaseAutomationPanel({ releaseId, onChanged }: Props) {
  const notify = useNotify();
  const [status, setStatus] = useState<ReleaseAutomationStatus | null>(null);
  const [busy, setBusy] = useState(false);
  // Start
  const [profileId, setProfileId] = useState('');
  const [onlyProfile, setOnlyProfile] = useState(false);
  const [mergeRule, setMergeRule] = useState<ReleaseAutomationMergeRule>('MANUAL');
  const [targetTaskId, setTargetTaskId] = useState('');
  // Fortsetzen; null = unverändert
  const [resumeProfileId, setResumeProfileId] = useState<string | null>(null);
  const [resumeOnlyProfile, setResumeOnlyProfile] = useState<boolean | null>(null);
  const [resumeTarget, setResumeTarget] = useState(KEEP_TARGET);
  const [pendingParallelRuns, setPendingParallelRuns] = useState<ParallelAutomationRun[]>([]);

  const load = useCallback(
    async (reportErrors = false) => {
      try {
        setStatus(await api.getReleaseAutomation(releaseId));
      } catch (err: any) {
        if (reportErrors) notify.error(err?.message || 'Der Release-Automatiklauf konnte nicht geladen werden.');
      }
    },
    [releaseId, notify],
  );

  useEffect(() => {
    setStatus(null);
    void load(true);
  }, [load]);

  const run = status?.run ?? null;
  const runOpen = run?.state === 'ACTIVE' || run?.state === 'HALTED';
  const autoMergeEnabled =
    (status?.auto_merge_enabled ?? true) &&
    (status?.available_merge_rules ? status.available_merge_rules.includes('AUTO_AFTER_CI') : true);
  const effectiveMergeRule: ReleaseAutomationMergeRule = autoMergeEnabled ? mergeRule : 'MANUAL';

  useEffect(() => {
    if (!autoMergeEnabled) setMergeRule('MANUAL');
  }, [autoMergeEnabled]);

  useEffect(() => {
    if (!runOpen) return undefined;
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [runOpen, load]);

  // Taskwechsel oder Haltwechsel verändern Tasks im Release: Plan neu laden lassen
  const stamp = run ? `${run.id}/${run.state}/${run.current_task_id ?? ''}/${run.progress?.done ?? 0}/${status?.tasks.length ?? 0}` : '';
  const lastStamp = useRef('');
  const changed = useRef(onChanged);
  changed.current = onChanged;
  useEffect(() => {
    if (lastStamp.current && stamp && lastStamp.current !== stamp) changed.current?.();
    lastStamp.current = stamp;
  }, [stamp]);

  const profileOptions = useMemo(
    () => [
      { label: `Route „Umsetzung“${status?.default_profile.name ? ` (${status.default_profile.name})` : ''}`, value: '' },
      ...(status?.available_profiles ?? []).map((p) => ({ label: p.name, value: p.id })),
    ],
    [status?.available_profiles, status?.default_profile.name],
  );

  // Beim Fortsetzen bleibt das bisherige Profil wählbar, auch wenn es inzwischen nicht mehr geeignet ist
  const resumeProfileOptions = useMemo(() => {
    const current = run?.profile_id ?? '';
    if (!current || profileOptions.some((o) => o.value === current)) return profileOptions;
    return [...profileOptions, { label: `${run?.profile_name || current} (deaktiviert)`, value: current }];
  }, [profileOptions, run?.profile_id, run?.profile_name]);

  const profileName = (id: string) => resumeProfileOptions.find((o) => o.value === id)?.label ?? id;

  const openTasks = useMemo(
    () => (status?.tasks ?? []).filter((t) => t.state !== 'done' && t.state !== 'skipped' && t.state !== 'build'),
    [status?.tasks],
  );
  const targetOptions = useMemo(
    () => [
      { label: 'Ganzes Release', value: '' },
      ...openTasks.map((t) => ({ label: `Bis ${t.task_key ? `${t.task_key} · ` : ''}${t.title}`, value: t.task_id })),
    ],
    [openTasks],
  );
  const currentTargetLabel = run?.target_task_id || run?.target_task_key
    ? `bis ${run.target_task_key || run.target_task_title}`
    : 'ganzes Release';
  const resumeTargetOptions = useMemo(
    () => [{ label: `Unverändert (${currentTargetLabel})`, value: KEEP_TARGET }, ...targetOptions],
    [currentTargetLabel, targetOptions],
  );

  const resumeProfile = resumeProfileId ?? run?.profile_id ?? '';
  const resumeOnly = Boolean(resumeProfile) && (resumeOnlyProfile ?? run?.only_profile ?? false);
  const profileChanged = Boolean(run) && (resumeProfile !== run?.profile_id || resumeOnly !== run?.only_profile);

  const resetResume = () => {
    setResumeProfileId(null);
    setResumeOnlyProfile(null);
    setResumeTarget(KEEP_TARGET);
  };

  const start = async (confirmParallel = false) => {
    const knownParallel = status?.parallel_runs ?? [];
    if (!confirmParallel && knownParallel.length > 0) {
      setPendingParallelRuns(knownParallel);
      return;
    }
    setBusy(true);
    try {
      setStatus(
        await api.startReleaseAutomation(releaseId, {
          profile_id: profileId,
          only_profile: Boolean(profileId) && onlyProfile,
          merge_rule: effectiveMergeRule,
          target_task_id: targetTaskId || null,
          ...(confirmParallel ? { confirm_parallel: true } : {}),
        }),
      );
      setPendingParallelRuns([]);
      resetResume();
      notify.success(
        effectiveMergeRule === 'MANUAL'
          ? 'Release-Automatiklauf gestartet. Er hält vor jedem „PR mergen“ an.'
          : 'Release-Automatiklauf gestartet. Freigegebene PRs mit grüner CI werden automatisch gemergt.',
      );
    } catch (err: any) {
      const conflictRuns = extractParallelRunsError(err);
      if (conflictRuns) {
        setPendingParallelRuns(conflictRuns);
        return;
      }
      notify.error(err?.message || 'Release-Automatiklauf konnte nicht gestartet werden.');
      void load();
    } finally {
      setBusy(false);
    }
  };

  const pause = async () => {
    if (!run) return;
    setBusy(true);
    try {
      setStatus(await api.pauseReleaseAutomation(run.id));
      notify.info('Der Lauf hält nach dem laufenden Task an.');
    } catch (err: any) {
      notify.error(err?.message || 'Anhalten fehlgeschlagen.');
      void load();
    } finally {
      setBusy(false);
    }
  };

  const act = async (action: string) => {
    if (!run) return;
    setBusy(true);
    try {
      const options: { profile_id?: string; only_profile?: boolean; target_task_id?: string; halt_ref?: string } = {};
      if (run.halt_ref) options.halt_ref = run.halt_ref;
      if (action !== 'cancel' && profileChanged) Object.assign(options, { profile_id: resumeProfile, only_profile: resumeOnly });
      if (action === 'resume' && resumeTarget !== KEEP_TARGET) options.target_task_id = resumeTarget;
      setStatus(await api.actOnReleaseAutomation(run.id, action, options));
      if (options.profile_id !== undefined) notify.success(`Worker-Profil gewechselt auf ${profileName(resumeProfile)}.`);
      resetResume();
    } catch (err: any) {
      notify.error(err?.message || 'Aktion fehlgeschlagen.');
      void load();
    } finally {
      setBusy(false);
    }
  };

  if (!status) {
    return (
      <div className="surface-card p-3 border-round border-1 surface-border text-sm text-600" data-testid="release-automation">
        Release-Automatiklauf lädt…
      </div>
    );
  }

  const progress = run?.progress ?? {};
  const total = progress.total ?? 0;
  const done = progress.done ?? 0;
  const gate = run?.build_gate ?? null;
  const childDecision = Boolean(run?.state === 'HALTED' && run.current_task_id && CHILD_DECISION_HALTS.includes(run.halt_code));
  const followupNotes = (run?.history ?? []).filter((h) => h.kind === 'FOLLOWUP');
  const history = (run?.history ?? []).slice(-HISTORY_SHOWN).reverse();

  return (
    <div className="surface-card p-3 border-round border-1 surface-border flex flex-column gap-2 text-sm" data-testid="release-automation">
      <div className="flex flex-wrap align-items-center justify-content-between gap-2">
        <span className="font-bold">Release-Automatiklauf</span>
        {run && <Tag value={RUN_STATE[run.state].label} severity={RUN_STATE[run.state].severity} />}
      </div>

      {run && runOpen && (
        <>
          <ParallelAutomationNotice runs={status.parallel_runs ?? []} />
          <div className="text-600 flex flex-column gap-1">
            <span>
              Worker-Profil: {run.profile_name || profileName(run.profile_id)}
              {run.only_profile ? ' (nur dieses Profil)' : ''} · Merge: {MERGE_RULES.find((m) => m.value === run.merge_rule)?.label ?? run.merge_rule} ·
              Laufgrenze: {currentTargetLabel}
            </span>
          </div>
          {run.merge_rule === 'AUTO_AFTER_CI' && !autoMergeEnabled && (
            <Message
              severity="info"
              text="Automatischer Merge ist in den Systemeinstellungen deaktiviert. Dieser Lauf wird wie „Manuelle Prüfung“ behandelt und hält vor „PR mergen“ an."
            />
          )}
          {run.target_problem && <Message severity="warn" text={run.target_problem} />}

          <div data-testid="release-automation-progress" className="flex flex-column gap-1">
            <span>
              {done} von {total} Tasks erledigt
              {run.skipped_task_ids.length > 0 ? ` · ${run.skipped_task_ids.length} übersprungen` : ''}
            </span>
            <ProgressBar value={total ? Math.round((done / total) * 100) : 0} showValue={false} style={{ height: '0.4rem' }} />
          </div>

          {run.current_task_id && (
            <div className="flex flex-wrap align-items-center gap-2" data-testid="release-automation-current">
              <span className="text-600">Aktueller Task:</span>
              <a className="tw-touch-target inline-flex align-items-center text-primary" href={withBase(`/tasks?task=${run.current_task_id}`)} aria-label={`Task ${run.current_task_key || run.current_task_title} öffnen`}>
                {run.current_task_key ? `${run.current_task_key} · ` : ''}
                {run.current_task_title}
              </a>
              {run.state === 'ACTIVE' && run.current_step_label && <span className="text-600">({run.current_step_label})</span>}
            </div>
          )}

          {gate && (
            <div className="p-2 border-round surface-100" data-testid="release-automation-build-gate" role="status" style={{ overflowWrap: 'anywhere' }}>
              <i className="pi pi-spin pi-spinner mr-2" aria-hidden="true" />
              Wartet auf den grünen Build von {gate.target_branch || 'Zielbranch'}
              {gate.merge_commit ? ` mit Merge-Commit ${gate.merge_commit.slice(0, 7)}` : ''}
              {gate.task_key ? ` (${gate.task_key}${gate.pr_number ? `, PR #${gate.pr_number}` : ''})` : ''}.
              {gate.reason && <div className="text-600 mt-1">{gate.reason}</div>}
            </div>
          )}

          {run.pause_requested && run.state === 'ACTIVE' && (
            <Message severity="info" text="Anhalten gewünscht: Der Lauf hält nach dem laufenden Task an." />
          )}

          {run.state === 'ACTIVE' && run.wait_reason && <Message severity="info" className="justify-content-start" text={run.wait_reason} />}

          {run.state === 'HALTED' && (
            <div className="p-2 border-round bg-orange-50 border-1 border-orange-200" role="status">
              <div className="font-semibold mb-1">Halt</div>
              <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{run.halt_reason}</div>
              {childDecision && (
                <small className="text-600 block mt-1">
                  Die Entscheidung fällt am Task (Rückfragen auch im Posteingang). Danach geht der Release-Lauf von selbst weiter.
                </small>
              )}
            </div>
          )}

          {childDecision && run.current_task_id && (
            <AutomationRunPanel
              task={{ id: run.current_task_id, status: (status.tasks.find((t) => t.task_id === run.current_task_id)?.status ?? 'IN_PROGRESS') as Task['status'] }}
              onTaskChanged={() => void load()}
              hideParallelNotice
            />
          )}

          {run.state === 'HALTED' && (
            <div className="flex flex-column gap-2">
              <div className="flex flex-column gap-1" data-testid="release-automation-field-resume-profile">
                <label htmlFor="release-automation-resume-profile" className="font-semibold">
                  Worker-Profil beim Fortsetzen
                </label>
                <Dropdown
                  inputId="release-automation-resume-profile"
                  value={resumeProfile}
                  options={resumeProfileOptions}
                  optionValue="value"
                  onChange={(e) => setResumeProfileId(e.value ?? '')}
                />
                <ProfileQuotaHint profileId={resumeProfile} />
              </div>
              {resumeProfile && (
                <div className="flex align-items-center gap-2">
                  <Checkbox inputId="release-automation-resume-only-profile" checked={resumeOnly} onChange={(e) => setResumeOnlyProfile(Boolean(e.checked))} />
                  <label htmlFor="release-automation-resume-only-profile">{ONLY_PROFILE_LABEL}</label>
                </div>
              )}
              {run.halt_actions.some((a) => a.id === 'resume') && (
                <div className="flex flex-column gap-1" data-testid="release-automation-field-resume-target">
                  <label htmlFor="release-automation-resume-target" className="font-semibold">
                    Laufgrenze beim Fortsetzen
                  </label>
                  <Dropdown
                    inputId="release-automation-resume-target"
                    value={resumeTarget}
                    options={resumeTargetOptions}
                    optionValue="value"
                    onChange={(e) => setResumeTarget(e.value ?? KEEP_TARGET)}
                  />
                </div>
              )}
              {profileChanged && (
                <small className="text-600">Gilt ab dem nächsten Task, den der Lauf startet. Der Wechsel wird im Verlauf vermerkt.</small>
              )}
            </div>
          )}

          <div className="flex flex-wrap gap-2">
            {run.state === 'HALTED' &&
              run.halt_actions
                .filter((a) => a.id !== 'cancel')
                .map((a) => (
                  <Button key={a.id} type="button" size="small" outlined label={a.label} disabled={busy} onClick={() => void act(a.id)} />
                ))}
            {run.state === 'ACTIVE' && !run.pause_requested && (
              <Button
                type="button"
                size="small"
                outlined
                icon="pi pi-pause"
                label="Nach diesem Task anhalten"
                tooltip="Der laufende Task läuft bis zum Merge und grünen Build zu Ende; der nächste startet nicht."
                tooltipOptions={{ position: 'top' }}
                disabled={busy}
                onClick={() => void pause()}
              />
            )}
            <Button
              type="button"
              size="small"
              text
              severity="secondary"
              label="Automatiklauf abbrechen"
              tooltip="Beendet nur den Release-Lauf. Ein laufender Task-Lauf bleibt, wie er ist."
              tooltipOptions={{ position: 'top' }}
              disabled={busy}
              onClick={() => void act('cancel')}
            />
          </div>
        </>
      )}

      {!runOpen && (
        <div className="flex flex-column gap-2">
          {!status.can_start && status.block_reason && <Message severity="warn" text={status.block_reason} />}
          <div className="flex flex-column gap-1" data-testid="release-automation-field-profile">
            <label htmlFor="release-automation-profile" className="font-semibold">
              Worker-Profil
            </label>
            <Dropdown inputId="release-automation-profile" value={profileId} options={profileOptions} optionValue="value" onChange={(e) => setProfileId(e.value ?? '')} />
            <ProfileQuotaHint profileId={profileId} />
          </div>
          {profileId && (
            <div className="flex align-items-center gap-2">
              <Checkbox inputId="release-automation-only-profile" checked={onlyProfile} onChange={(e) => setOnlyProfile(Boolean(e.checked))} />
              <label htmlFor="release-automation-only-profile">{ONLY_PROFILE_LABEL}</label>
            </div>
          )}
          <div className="flex flex-column gap-1" data-testid="release-automation-field-merge-rule">
            <label htmlFor="release-automation-merge-rule" className="font-semibold">
              Merge-Regel
            </label>
            {autoMergeEnabled ? (
              <Dropdown
                inputId="release-automation-merge-rule"
                value={mergeRule}
                options={MERGE_RULES}
                optionValue="value"
                onChange={(e) => setMergeRule(e.value ?? 'MANUAL')}
              />
            ) : (
              <>
                <div id="release-automation-merge-rule" className="p-2 border-round surface-100 text-700">
                  Manuelle Prüfung (Halt vor „PR mergen“)
                </div>
                <small className="text-600" data-testid="release-automation-auto-merge-disabled">
                  Die Option „Automatisch nach grüner CI“ fehlt, weil „Automatischen Merge im Release-Lauf erlauben“ in den
                  Systemeinstellungen deaktiviert ist.
                </small>
              </>
            )}
          </div>
          <div className="flex flex-column gap-1" data-testid="release-automation-field-target">
            <label htmlFor="release-automation-target" className="font-semibold">
              Laufgrenze (Zieltask)
            </label>
            <Dropdown inputId="release-automation-target" value={targetTaskId} options={targetOptions} optionValue="value" onChange={(e) => setTargetTaskId(e.value ?? '')} />
          </div>
          <div className="flex justify-content-end">
            <Button
              type="button"
              size="small"
              icon="pi pi-play"
              label="Automatiklauf starten"
              disabled={busy || !status.can_start}
              loading={busy}
              onClick={() => void start()}
            />
          </div>
        </div>
      )}

      {status.tasks.length > 0 && (
        <section>
          <div className="font-semibold mb-1">Reihenfolge</div>
          <ol className="m-0 pl-0 flex flex-column gap-1" style={{ listStyle: 'none' }} aria-label="Reihenfolge im Release-Lauf">
            {status.tasks.map((t) => (
              <li key={t.task_id} className="flex flex-wrap align-items-center gap-2 p-1 border-round surface-50">
                <span className="font-mono text-xs text-600" style={{ minWidth: '2rem' }}>
                  {typeof t.release_position === 'number' ? `#${t.release_position}` : '–'}
                </span>
                <span className={t.state === 'done' ? 'line-through text-500' : ''}>
                  {t.task_key ? `${t.task_key} · ` : ''}
                  {t.title}
                </span>
                <Tag value={TASK_STATE[t.state]?.label ?? t.state} severity={TASK_STATE[t.state]?.severity ?? 'secondary'} />
                {t.followup && <Tag value="Folgetask" severity="warning" />}
                {t.state !== 'done' && t.waiting_for.length > 0 && (
                  <span className="text-xs text-orange-700">wartet auf {t.waiting_for.join(', ')}</span>
                )}
              </li>
            ))}
          </ol>
        </section>
      )}

      {followupNotes.length > 0 && (
        <section data-testid="release-automation-followups">
          <div className="font-semibold mb-1">Neu entstandene Folgetasks</div>
          <ul className="m-0 pl-3">
            {followupNotes.map((h) => (
              <li key={`${h.at}-${h.note}`}>{h.note}</li>
            ))}
          </ul>
        </section>
      )}

      {history.length > 0 && (
        <details>
          <summary className="cursor-pointer text-600">Verlauf</summary>
          <ul className="m-0 pl-3 mt-1 text-600">
            {history.map((h) => (
              <li key={`${h.at}-${h.kind}-${h.note}`}>
                {new Date(h.at).toLocaleString('de-DE')}: {h.note}
              </li>
            ))}
          </ul>
        </details>
      )}

      <small className="text-600">Test-Bereitstellung und Prod-Promotion bleiben eigene PO-Aktionen; der Lauf löst sie nie aus.</small>
      <ParallelAutomationDialog
        runs={pendingParallelRuns}
        busy={busy}
        onCancel={() => setPendingParallelRuns([])}
        onConfirm={() => void start(true)}
      />
    </div>
  );
}
