import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useSettings } from '../context/SettingsContext';
import { useNotify } from '../context/ToastContext';
import { ProfileQuotaHint } from './QuotaInfo';
import {
  extractParallelRunsError,
  ParallelAutomationDialog,
  ParallelAutomationNotice,
} from './ParallelAutomationWarning';
import type { ConceptAutomationPreview, ConceptAutomationTask, ParallelAutomationRun } from '../types';

const POLL_MS = 8000;

const TASK_STATE: Record<ConceptAutomationTask['state'], { label: string; severity: 'success' | 'info' | 'secondary' | 'warning' | 'danger' }> = {
  done: { label: 'erledigt', severity: 'success' },
  next: { label: 'als nächster', severity: 'info' },
  queued: { label: 'danach', severity: 'secondary' },
  waiting: { label: 'wartet', severity: 'secondary' },
  attention: { label: 'hält hier an', severity: 'warning' },
  skipped: { label: 'übersprungen', severity: 'secondary' },
};

const RUN_STATE = {
  ACTIVE: { label: 'läuft', severity: 'info' },
  HALTED: { label: 'hält an', severity: 'warning' },
  DONE: { label: 'abgeschlossen', severity: 'success' },
  CANCELLED: { label: 'abgebrochen', severity: 'secondary' },
} as const;

/**
 * Automatiklauf fürs Konzept: „Automatiklauf vorbereiten“ zeigt Reihenfolge, Ziel-Release,
 * Worker-Profil und Freigabepunkte. Der Lauf arbeitet Task für Task und hält vor jedem „PR mergen“.
 */
export function ConceptAutomationPanel({ threadId }: { threadId: string }) {
  const notify = useNotify();
  const navigate = useNavigate();
  const { settings } = useSettings();
  const [preview, setPreview] = useState<ConceptAutomationPreview | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [profileId, setProfileId] = useState('');
  const [onlyProfile, setOnlyProfile] = useState(false);
  const [busy, setBusy] = useState(false);
  // Profil für das Fortsetzen eines Halts; null = unverändert (Profil des Laufs)
  const [resumeProfileId, setResumeProfileId] = useState<string | null>(null);
  const [resumeOnlyProfile, setResumeOnlyProfile] = useState<boolean | null>(null);
  const [pendingParallelRuns, setPendingParallelRuns] = useState<ParallelAutomationRun[]>([]);

  const load = useCallback(async () => {
    try {
      const next = await api.getConceptAutomation(threadId);
      setPreview(next);
      return next;
    } catch {
      return null; // ohne Vorschau bleibt nur der Knopf; der Fehler erscheint beim Öffnen
    }
  }, [threadId]);

  useEffect(() => {
    setPreview(null);
    void load();
  }, [load]);

  const run = preview?.run ?? null;
  const runOpen = run?.state === 'ACTIVE' || run?.state === 'HALTED';

  useEffect(() => {
    if (!runOpen) return undefined;
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [runOpen, load]);

  const profileOptions = useMemo(
    () => [
      {
        label: `Route „Umsetzung“${preview?.default_profile.name ? ` (${preview.default_profile.name})` : ''}`,
        value: '',
      },
      ...(settings.ai_worker_profiles ?? [])
        .filter((p) => p.kind === 'CLI' && p.enabled)
        .map((p) => ({ label: p.name, value: p.id })),
    ],
    [settings.ai_worker_profiles, preview?.default_profile.name],
  );

  const profileName = (id: string) =>
    id ? (settings.ai_worker_profiles ?? []).find((p) => p.id === id)?.name ?? id : profileOptions[0].label;

  // Beim Fortsetzen: das bisherige Profil bleibt wählbar, auch wenn es inzwischen deaktiviert ist
  const resumeProfileOptions = useMemo(() => {
    const current = run?.profile_id ?? '';
    if (!current || profileOptions.some((o) => o.value === current)) return profileOptions;
    const name = (settings.ai_worker_profiles ?? []).find((p) => p.id === current)?.name ?? current;
    return [...profileOptions, { label: `${name} (deaktiviert)`, value: current }];
  }, [profileOptions, run?.profile_id, settings.ai_worker_profiles]);

  const resumeProfile = resumeProfileId ?? run?.profile_id ?? '';
  const resumeOnly = Boolean(resumeProfile) && (resumeOnlyProfile ?? run?.only_profile ?? false);
  const profileChanged = Boolean(run) && (resumeProfile !== run?.profile_id || resumeOnly !== run?.only_profile);

  const openDialog = async () => {
    setDialogOpen(true);
    if (!(await load())) notify.error('Die Vorbereitung des Automatiklaufs konnte nicht geladen werden.');
  };

  const start = async (confirmParallel = false) => {
    const knownParallel = preview?.parallel_runs ?? [];
    if (!confirmParallel && knownParallel.length > 0) {
      setPendingParallelRuns(knownParallel);
      return;
    }
    setBusy(true);
    try {
      setPreview(
        await api.startConceptAutomation(threadId, {
          profile_id: profileId,
          only_profile: Boolean(profileId) && onlyProfile,
          ...(confirmParallel ? { confirm_parallel: true } : {}),
        }),
      );
      setPendingParallelRuns([]);
      setDialogOpen(false);
      notify.success('Automatiklauf gestartet. Er hält vor jedem „PR mergen“ an.');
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
      const profile = action !== 'cancel' && profileChanged ? { profile_id: resumeProfile, only_profile: resumeOnly } : undefined;
      setPreview(await api.actOnConceptAutomation(run.id, action, profile));
      if (profile) notify.success(`Worker-Profil gewechselt auf ${profileName(resumeProfile)}.`);
      setResumeProfileId(null);
      setResumeOnlyProfile(null);
    } catch (err: any) {
      notify.error(err.message || 'Aktion fehlgeschlagen.');
      void load();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="p-2 border-round border-1 surface-border flex flex-column gap-2 text-sm" data-testid="concept-automation">
      <div className="flex flex-wrap align-items-center justify-content-between gap-2">
        <span className="font-semibold">Automatiklauf</span>
        <div className="flex align-items-center gap-2">
          {run && <Tag value={RUN_STATE[run.state].label} severity={RUN_STATE[run.state].severity} />}
          {!runOpen && (
            <Button type="button" size="small" outlined icon="pi pi-forward" label="Automatiklauf vorbereiten" onClick={() => void openDialog()} />
          )}
        </div>
      </div>

      {run && runOpen && (
        <>
          <ParallelAutomationNotice runs={preview?.parallel_runs ?? []} />
          {run.current_task_id && (
            <div className="flex flex-wrap align-items-center gap-2">
              <span className="text-600">Aktueller Task:</span>
              <button type="button" className="p-link text-primary text-left" onClick={() => navigate(`/tasks?task=${run.current_task_id}`)}>
                {run.current_task_key ? `${run.current_task_key} · ` : ''}
                {run.current_task_title}
              </button>
              {run.state === 'ACTIVE' && run.current_step_label && <span className="text-600">({run.current_step_label})</span>}
            </div>
          )}
          {run.state === 'ACTIVE' && run.wait_reason && <Message severity="info" className="justify-content-start" text={run.wait_reason} />}

          {run.state === 'HALTED' && (
            <div className="p-2 border-round bg-orange-50 border-1 border-orange-200" role="status">
              <div className="font-semibold mb-1">Halt</div>
              <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{run.halt_reason}</div>
              {run.halt_code === 'TASK' && (
                <small className="text-600 block mt-1">
                  Die Entscheidung fällt am Task (Bereich „Automatiklauf“ im Task-Dialog). Danach geht es hier von selbst weiter.
                </small>
              )}
            </div>
          )}
          {run.state === 'ACTIVE' && (
            <div className="text-600" data-testid="concept-automation-profile-info">
              Worker-Profil: {profileName(run.profile_id)}
              {run.only_profile ? ' (nur dieses Profil)' : ''}
            </div>
          )}
          {run.state === 'HALTED' && (
            <div className="flex flex-column gap-2">
              <label htmlFor="concept-automation-resume-profile" className="font-semibold">
                Worker-Profil beim Fortsetzen
              </label>
              <Dropdown
                inputId="concept-automation-resume-profile"
                value={resumeProfile}
                options={resumeProfileOptions}
                optionValue="value"
                onChange={(e) => setResumeProfileId(e.value ?? '')}
              />
              <ProfileQuotaHint profileId={resumeProfile} />
              {resumeProfile && (
                <div className="flex align-items-center gap-2">
                  <Checkbox
                    inputId="concept-automation-resume-only-profile"
                    checked={resumeOnly}
                    onChange={(e) => setResumeOnlyProfile(Boolean(e.checked))}
                  />
                  <label htmlFor="concept-automation-resume-only-profile">
                    Nur dieses Profil (auch für die Überschneidungsprüfung, kein Ausweichen bei Kontingentpause)
                  </label>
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
            <Button
              type="button"
              size="small"
              text
              severity="secondary"
              label="Automatiklauf abbrechen"
              tooltip="Beendet nur den Lauf fürs Konzept. Der Lauf des aktuellen Tasks bleibt, wie er ist."
              tooltipOptions={{ position: 'top' }}
              disabled={busy}
              onClick={() => void act('cancel')}
            />
          </div>
        </>
      )}

      <Dialog
        header="Automatiklauf vorbereiten"
        visible={dialogOpen}
        style={{ width: '760px', maxWidth: '96vw' }}
        modal
        onHide={() => setDialogOpen(false)}
        footer={
          <div className="flex flex-wrap justify-content-end gap-2">
            <Button type="button" text severity="secondary" label="Schließen" onClick={() => setDialogOpen(false)} />
            <Button
              type="button"
              icon="pi pi-play"
              label="Automatiklauf starten"
              disabled={busy || !preview?.can_start}
              loading={busy}
              onClick={() => void start()}
            />
          </div>
        }
      >
        {!preview ? (
          <span className="text-600">Lädt…</span>
        ) : (
          <div className="flex flex-column gap-3 text-sm">
            {!preview.can_start && preview.block_reason && <Message severity="warn" text={preview.block_reason} />}

            <section>
              <div className="font-semibold mb-1">Reihenfolge ({preview.open_count} offen)</div>
              <ol className="m-0 pl-0 flex flex-column gap-1" style={{ listStyle: 'none' }} aria-label="Reihenfolge der Tasks">
                {preview.tasks.map((t) => (
                  <li key={t.task_id} className="flex flex-wrap align-items-center gap-2 p-1 border-round surface-50">
                    <span className="font-mono text-xs text-600" style={{ minWidth: '2.5rem' }}>
                      {typeof t.plan_step === 'number' ? `#${t.plan_step}` : '–'}
                    </span>
                    <span className={t.state === 'done' ? 'line-through text-500' : ''}>
                      {t.task_key ? `${t.task_key} · ` : ''}
                      {t.title}
                    </span>
                    <Tag value={TASK_STATE[t.state].label} severity={TASK_STATE[t.state].severity} />
                    {t.release_version && <span className="text-xs text-600">Release {t.release_version}</span>}
                    {t.task_kind === 'PRUEFUNG' && <span className="text-xs text-600">Prüfaufgabe (ohne PR)</span>}
                    {t.state !== 'done' && t.waiting_for.length > 0 && (
                      <span className="text-xs text-orange-700">wartet auf {t.waiting_for.join(', ')}</span>
                    )}
                    {t.note && <span className="text-xs text-orange-700 w-full">{t.note}</span>}
                  </li>
                ))}
              </ol>
            </section>

            <section>
              <div className="font-semibold mb-1">Ziel-Release</div>
              {preview.releases.length === 0 ? (
                <span className="text-600">Den offenen Tasks ist kein Release zugeordnet. Der Lauf hält am ersten Task ohne Release.</span>
              ) : (
                <ul className="m-0 pl-3">
                  {preview.releases.map((r) => (
                    <li key={r.id}>
                      {r.version} · {r.title} ({r.task_count} Task{r.task_count === 1 ? '' : 's'}, Zielbranch {r.target_branch})
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <section className="flex flex-column gap-2">
              <label htmlFor="concept-automation-profile" className="font-semibold">
                Worker-Profil
              </label>
              <Dropdown inputId="concept-automation-profile" value={profileId} options={profileOptions} optionValue="value" onChange={(e) => setProfileId(e.value ?? '')} />
              <ProfileQuotaHint profileId={profileId} />
              {profileId && (
                <div className="flex align-items-center gap-2">
                  <Checkbox inputId="concept-automation-only-profile" checked={onlyProfile} onChange={(e) => setOnlyProfile(Boolean(e.checked))} />
                  <label htmlFor="concept-automation-only-profile">
                    Nur dieses Profil (auch für die Überschneidungsprüfung, kein Ausweichen bei Kontingentpause)
                  </label>
                </div>
              )}
            </section>

            <section>
              <div className="font-semibold mb-1">Freigabepunkte</div>
              <ul className="m-0 pl-3">
                {preview.checkpoints.map((c) => (
                  <li key={c}>{c}</li>
                ))}
              </ul>
            </section>

            {preview.warnings.length > 0 && (
              <section>
                <div className="font-semibold mb-1">Hier hält der Lauf voraussichtlich an</div>
                <ul className="m-0 pl-3 text-orange-700">
                  {preview.warnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              </section>
            )}
          </div>
        )}
      </Dialog>

      <ParallelAutomationDialog
        runs={pendingParallelRuns}
        busy={busy}
        onCancel={() => setPendingParallelRuns([])}
        onConfirm={() => void start(true)}
      />
    </div>
  );
}
