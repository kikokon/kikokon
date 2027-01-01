import { useCallback, useEffect, useMemo, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Dropdown } from 'primereact/dropdown';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { ProgressSpinner } from 'primereact/progressspinner';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useSettings } from '../context/SettingsContext';
import { useNotify } from '../context/ToastContext';
import { ProfileQuotaHint } from './QuotaInfo';
import type { OverlapAction, Task, TaskOverlapState } from '../types';

const POLL_MS = 5000;

interface Props {
  task: Pick<Task, 'id' | 'status'>;
  /** Meldet, ob der Task nach der Prüfung starten darf (null = Prüfung lädt noch). */
  onCanStartChange?: (canStart: boolean | null) => void;
  onResolvedWithoutStart: (action?: 'SEQUENTIAL' | 'COMBINE') => void;
  decisionsOnly?: boolean;
}

/**
 * Überschneidungsprüfung vor „In Arbeit“: zeigt die Berührungsfläche des Tasks,
 * Überschneidungen mit laufenden Tasks und die Entscheidungsmöglichkeiten für den PO.
 */
export function OverlapCheckPanel({ task, onCanStartChange, onResolvedWithoutStart, decisionsOnly = false }: Props) {
  const notify = useNotify();
  const { settings } = useSettings();
  const [state, setState] = useState<TaskOverlapState | null>(null);
  const [profileChoice, setProfileChoice] = useState('');
  // null = noch nicht angefasst: Dann gilt die Vorgabe des letzten Laufs.
  const [fixedChoice, setFixedChoice] = useState<boolean | null>(null);
  const [loadError, setLoadError] = useState('');
  const [busy, setBusy] = useState(false);
  const [reason, setReason] = useState('');
  const [reasonFor, setReasonFor] = useState<{ action: 'PARALLEL'; taskId: string } | { action: 'SKIP' } | null>(null);

  const apply = useCallback(
    (next: TaskOverlapState) => {
      setState(next);
      onCanStartChange?.(next.can_start);
    },
    [onCanStartChange],
  );

  const load = useCallback(async () => {
    try {
      apply(await api.getTaskOverlap(task.id));
      setLoadError('');
    } catch (err: any) {
      setLoadError(err.message || 'Überschneidungsprüfung konnte nicht geladen werden.');
      onCanStartChange?.(true); // Prüfung nicht erreichbar: der Server entscheidet beim Verschieben
    }
  }, [apply, onCanStartChange, task.id]);

  useEffect(() => {
    onCanStartChange?.(null);
    void load();
  }, [load, onCanStartChange]);

  // Aktivierte CLI-Profile; Vorauswahl = Route „Überschneidungsanalyse“ (Standard Claude)
  const profileOptions = useMemo(
    () =>
      (settings.ai_worker_profiles ?? [])
        .filter((p) => p.kind === 'CLI' && p.enabled)
        .map((p) => ({ label: p.name, value: p.id })),
    [settings.ai_worker_profiles],
  );
  const routeProfile = settings.ai_worker_routes?.ANALYSIS || 'worker-claude';
  const defaultProfile = profileOptions.some((o) => o.value === routeProfile)
    ? routeProfile
    : profileOptions[0]?.value || '';
  const selectedProfile = profileOptions.some((o) => o.value === profileChoice) ? profileChoice : defaultProfile;

  const running = state?.surface.status === 'RUNNING';
  useEffect(() => {
    if (!running) return undefined;
    const t = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(t);
  }, [running, load]);

  const quotaPause = Boolean(state?.surface.quota_pause);
  const fixedProfile = fixedChoice ?? Boolean(state?.surface.fixed_profile);
  const analyze = async (thenStart = false) => {
    setBusy(true);
    try {
      // Nach einer Kontingentpause läuft der neue Versuch mit demselben Profil.
      const profile = quotaPause && fixedProfile ? state?.surface.profile_id || selectedProfile : selectedProfile;
      apply(await api.analyzeTaskOverlap(task.id, profile || undefined, fixedProfile, thenStart));
      if (thenStart) {
        notify.info(
          'Prüfung läuft. Ohne Konflikt wechselt der Task selbst nach „In Bearbeitung“, sonst bleibt er stehen und nennt den Grund.',
        );
        onResolvedWithoutStart();
        return;
      }
      notify.info('Analyse gestartet. Du kannst den Dialog schließen, das Ergebnis bleibt am Task gespeichert.');
    } catch (err: any) {
      notify.error(err.message || 'Analyse konnte nicht gestartet werden.');
    } finally {
      setBusy(false);
    }
  };

  const decide = async (action: OverlapAction, ids: string[]) => {
    setBusy(true);
    try {
      const next = await api.decideTaskOverlap(task.id, action, ids, action === 'PARALLEL' || action === 'SKIP' ? reason : '');
      apply(next);
      setReasonFor(null);
      setReason('');
      if (action === 'SEQUENTIAL') {
        const keys = next.blockers.map((b) => b.task_key || b.title).join(', ');
        notify.info(
          `Reihenfolge gespeichert: Der Task bleibt in seiner Spalte und wartet auf ${keys || 'die anderen Tasks'}. ` +
            'Sobald diese in main (geschlossen) sind, kannst du ihn nach „In Arbeit“ ziehen.',
        );
        if (next.unresolved_task_ids.length === 0) onResolvedWithoutStart(action);
      } else if (action === 'COMBINE') {
        notify.success('Anforderungen übertragen, dieser Task ist als „Verworfen“ markiert.');
        onResolvedWithoutStart(action);
      }
    } catch (err: any) {
      notify.error(err.message || 'Entscheidung konnte nicht gespeichert werden.');
    } finally {
      setBusy(false);
    }
  };

  if (loadError) {
    return <Message severity="warn" className="w-full mt-3" text={loadError} />;
  }
  if (!state) {
    return (
      <div className="flex align-items-center gap-2 mt-3 text-sm text-600">
        <ProgressSpinner style={{ width: '18px', height: '18px' }} strokeWidth="6" /> Prüfe Überschneidungen…
      </div>
    );
  }
  if (!state.enabled) return null;

  // Analyse und Start in einem Schritt: nur, wenn außer der Analyse nichts im Weg steht
  const canAutoStart = !decisionsOnly && Boolean(state.auto_start) && state.blockers.length === 0 && task.status !== 'IN_PROGRESS';
  const parallelTarget = reasonFor?.action === 'PARALLEL'
    ? state.overlaps.find((o) => o.task_id === reasonFor.taskId)
    : undefined;

  return (
    <div className="mt-3 p-3 border-1 surface-border border-round flex flex-column gap-2">
      <div className="font-semibold text-sm">
        <i className="pi pi-sitemap mr-2" />
        Überschneidung mit anderen Tasks
      </div>

      {state.blockers.length > 0 && (
        <Message
          severity="info"
          className="w-full"
          text={`Wartet auf ${state.blockers.map((b) => b.task_key || b.title).join(', ')} (nacheinander umsetzen). Starten geht, sobald diese freigegeben sind.`}
        />
      )}

      {running && state.surface.info && <Message severity="info" className="w-full" text={state.surface.info} />}

      {!running && state.surface.start_note && (
        <Message
          severity="warn"
          className="w-full"
          data-testid="overlap-start-note"
          text={`Gemerkter Start nicht ausgeführt: ${state.surface.start_note}`}
        />
      )}

      {state.rework?.eligible && task.status !== 'IN_PROGRESS' && state.blockers.length === 0 && (
        <Message
          severity="info"
          className="w-full"
          data-testid="overlap-rework-start"
          text="Nachbesserung: Der Task war schon in Arbeit und startet ohne neue Überschneidungsprüfung. Fasst der Lauf weitere Dateien an, werden diese danach nachgeprüft."
        />
      )}

      {state.rework?.note && (
        <Message
          severity="warn"
          className="w-full"
          data-testid="overlap-rework-note"
          text={`Nachprüfung: ${state.rework.note}`}
        />
      )}

      {running && state.surface.pending_start && (
        <Message
          severity="info"
          className="w-full"
          data-testid="overlap-pending-start"
          text="Start ist gemerkt: Ohne Konflikt wechselt der Task nach der Prüfung selbst nach „In Bearbeitung“."
        />
      )}

      {running && !state.surface.pending_start && canAutoStart && (
        <div>
          <Button
            type="button"
            size="small"
            outlined
            icon="pi pi-play"
            label="Nach der Prüfung selbst starten"
            loading={busy}
            onClick={() => analyze(true)}
          />
        </div>
      )}

      {running && (
        <div className="flex align-items-center gap-2 text-sm text-700">
          <ProgressSpinner style={{ width: '18px', height: '18px' }} strokeWidth="6" />
          Die KI ermittelt gerade, welche Dateien und Methoden der Task ändert. Den Lauf siehst du unter KI-Läufe.
        </div>
      )}

      {!decisionsOnly && state.needs_analysis && !running && (
        <>
          {state.surface.status === 'FAILED' && (
            <Message severity="warn" className="w-full" text={`Letzte Analyse fehlgeschlagen: ${state.surface.error}`} />
          )}
          <div className="text-sm text-700">
            Bevor der Task startet, prüft die KI, welche Stellen im Code er voraussichtlich ändert, und vergleicht das
            mit den laufenden Tasks.
          </div>
          {selectedProfile && <ProfileQuotaHint profileId={selectedProfile} purpose="ANALYSIS" />}
          <div className="flex flex-wrap align-items-center gap-2">
            {profileOptions.length > 0 && (
              <Dropdown
                inputId="overlap-profile"
                aria-label="KI-Modell für die Prüfung"
                value={selectedProfile}
                options={profileOptions}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setProfileChoice(e.value)}
                disabled={busy}
                className="p-inputtext-sm"
                style={{ minWidth: '12rem' }}
              />
            )}
            <Button
              type="button"
              size="small"
              icon="pi pi-search"
              label={quotaPause ? 'Erneut versuchen' : state.surface.status === 'FAILED' ? 'Erneut prüfen (KI)' : 'Überschneidung prüfen (KI)'}
              loading={busy}
              onClick={() => analyze(false)}
            />
            {canAutoStart && (
              <Button
                type="button"
                size="small"
                outlined
                icon="pi pi-play"
                label="Prüfen und danach starten"
                title="Ohne Konflikt wechselt der Task nach der Prüfung selbst nach „In Bearbeitung“."
                loading={busy}
                onClick={() => analyze(true)}
              />
            )}
            <label className="flex align-items-center gap-2 text-sm text-700" htmlFor="overlap-fixed-profile">
              <Checkbox
                inputId="overlap-fixed-profile"
                checked={fixedProfile}
                onChange={(e) => setFixedChoice(Boolean(e.checked))}
                disabled={busy}
              />
              Nur dieses Profil (bei erschöpftem Kontingent nicht ausweichen)
            </label>
            {state.allow_parallel && (
              <Button
                type="button"
                size="small"
                text
                severity="secondary"
                label="Ohne Prüfung starten…"
                onClick={() => {
                  setReason('');
                  setReasonFor({ action: 'SKIP' });
                }}
              />
            )}
          </div>
        </>
      )}

      {state.surface.status === 'DONE' && (
        <div className="text-xs text-600" style={{ overflowWrap: 'anywhere' }}>
          Berührungsfläche:{' '}
          {state.surface.files.length ? state.surface.files.slice(0, 8).join(', ') : 'keine Dateien erkannt'}
          {state.surface.files.length > 8 ? ` (+${state.surface.files.length - 8})` : ''}
        </div>
      )}

      {state.surface.status === 'DONE' &&
        state.overlaps.length === 0 &&
        (state.merged_overlaps || []).length === 0 &&
        state.blockers.length === 0 && (
          <Message severity="success" className="w-full" text="Keine Überschneidung mit laufenden oder kürzlich gemergten Tasks gefunden." />
        )}

      {(state.doc_hints || []).map((hint) => (
        <div key={`doc-${hint.task_id}`} className="p-2 border-round surface-50 text-sm">
          <div className="flex flex-wrap align-items-center gap-2">
            <strong>
              {hint.task_key ? `${hint.task_key} · ` : ''}
              {hint.title}
            </strong>
            <Tag value="nur Doku gemeinsam" severity="info" />
          </div>
          <div className="text-xs text-700 mt-1" style={{ overflowWrap: 'anywhere' }}>
            Kein Hindernis: {hint.files.join(', ')}. Wer später mergt, gleicht diese Datei(en) mit main ab.
          </div>
        </div>
      ))}

      {(state.merged_overlaps || []).length > 0 && (
        <div className="flex flex-column gap-1">
          <Message
            severity="warn"
            className="w-full"
            text={`Seit der Analyse wurden ${(state.merged_overlaps || []).length} Task(s) mit gleicher Berührungsfläche nach main übernommen. Vor dem PR-Merge bitte mit main abgleichen.`}
          />
          {(state.merged_overlaps || []).map((mo) => (
            <div key={`merged-${mo.task_id}`} className="p-2 border-round bg-orange-50 border-1 border-orange-200 text-sm">
              <div className="flex flex-wrap align-items-center gap-2">
                <strong>
                  {mo.task_key ? `${mo.task_key} · ` : ''}
                  {mo.title}
                </strong>
                <Tag value="in main übernommen" severity="warning" />
                {mo.release_version && <Tag value={`Release ${mo.release_version}`} severity="secondary" />}
              </div>
              <div className="text-xs text-700 mt-1" style={{ overflowWrap: 'anywhere' }}>
                Gemeinsame Dateien: {mo.symbols.length ? mo.symbols.join(', ') : mo.files.join(', ')}
              </div>
            </div>
          ))}
        </div>
      )}

      {state.overlaps.map((o) => (
        <div key={o.task_id} role="group" aria-label={o.task_key || o.title} className="p-2 border-round surface-50 text-sm">
          <div className="flex flex-wrap align-items-center gap-2">
            <strong>
              {o.task_key ? `${o.task_key} · ` : ''}
              {o.title}
            </strong>
            <Tag value={o.status} severity="info" />
            {o.release_version && <Tag value={`Release ${o.release_version}`} severity="secondary" />}
            <Tag value={o.source === 'Worktree' ? 'bereits geändert' : 'geplant'} severity="warning" />
            {!state.unresolved_task_ids.includes(o.task_id) && (
              <Tag
                value={state.blockers.some((b) => b.task_id === o.task_id) ? 'nacheinander' : 'bewusst parallel'}
                severity="success"
              />
            )}
          </div>
          <div className="text-xs text-700 mt-1" style={{ overflowWrap: 'anywhere' }}>
            Gemeinsam: {o.symbols.length ? o.symbols.join(', ') : o.files.join(', ')}
          </div>
          {state.unresolved_task_ids.includes(o.task_id) && (
            <div className="flex flex-wrap gap-2 mt-2">
              <Button
                type="button"
                size="small"
                icon="pi pi-sort-numeric-down"
                label="Nacheinander umsetzen"
                disabled={busy}
                onClick={() => void decide('SEQUENTIAL', [o.task_id])}
              />
              <Button
                type="button"
                size="small"
                outlined
                icon="pi pi-clone"
                label="Zusammenlegen"
                disabled={busy}
                onClick={() => void decide('COMBINE', [o.task_id])}
              />
              {state.allow_parallel && (
                <Button
                  type="button"
                  size="small"
                  text
                  severity="warning"
                  label="Bewusst parallel…"
                  disabled={busy}
                  onClick={() => {
                    if (reasonFor?.action !== 'PARALLEL' || reasonFor.taskId !== o.task_id) setReason('');
                    setReasonFor({ action: 'PARALLEL', taskId: o.task_id });
                  }}
                />
              )}
            </div>
          )}
        </div>
      ))}

      {reasonFor && (
        <div className="flex flex-column gap-2">
          <label htmlFor="overlap-reason" className="text-sm font-semibold">
            {reasonFor.action === 'PARALLEL'
              ? `Warum geht das parallel mit ${parallelTarget?.task_key || parallelTarget?.title || reasonFor.taskId}?`
              : 'Warum ohne Prüfung starten?'}
          </label>
          <InputTextarea
            id="overlap-reason"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            rows={2}
            autoResize
            disabled={busy}
            placeholder={
              reasonFor.action === 'PARALLEL'
                ? 'z. B. betrifft andere Methode, mit dem Team abgestimmt'
                : 'z. B. reine Doku-Änderung, Worker nicht erreichbar'
            }
          />
          <div className="flex gap-2">
            <Button
              type="button"
              size="small"
              severity="warning"
              label="Begründung speichern"
              disabled={reason.trim().length < 10}
              loading={busy}
              onClick={() => void decide(reasonFor.action, reasonFor.action === 'PARALLEL' ? [reasonFor.taskId] : [])}
            />
            <Button type="button" size="small" text label="Abbrechen" onClick={() => setReasonFor(null)} />
          </div>
          <div className="text-xs text-600">Die Begründung wird am Task protokolliert.</div>
        </div>
      )}
    </div>
  );
}
