import { useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { InputTextarea } from 'primereact/inputtextarea';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { VerifyEvidence } from '../types';

const POLL_MS = 5000;

interface Props {
  taskId: string;
  evidence: VerifyEvidence;
  /** Der Stand hat sich geändert (Prüflauf fertig): Pull-Request neu laden. */
  onChanged: () => void;
  /** Bewusster Merge ohne Nachweis, mit Begründung. Nur angeboten, wenn das Backend die Ausnahme erlaubt. */
  onMergeWithoutEvidence?: (reason: string) => void;
  busy?: boolean;
}

const STATE_TAG: Record<VerifyEvidence['state'], { label: string; severity: 'success' | 'info' | 'danger' | 'warning' }> = {
  not_needed: { label: 'nicht nötig', severity: 'info' },
  passed: { label: 'Prüflauf grün', severity: 'success' },
  running: { label: 'Prüflauf läuft', severity: 'info' },
  failed: { label: 'Prüflauf rot', severity: 'danger' },
  missing: { label: 'Prüflauf fehlt', severity: 'warning' },
  no_commands: { label: 'keine Prüfbefehle', severity: 'warning' },
};

/**
 * Nachweis vor dem Merge bei Repos ohne CI: Der Worker führt die effektiven Prüfbefehle
 * im Worktree aus. Ohne grünen Prüflauf hält der Merge an.
 */
export function VerifyEvidencePanel({ taskId, evidence, onChanged, onMergeWithoutEvidence, busy }: Props) {
  const notify = useNotify();
  const [current, setCurrent] = useState(evidence);
  const [starting, setStarting] = useState(false);
  const [showOverride, setShowOverride] = useState(false);
  const [reason, setReason] = useState('');
  const changed = useRef(onChanged);
  changed.current = onChanged;

  useEffect(() => {
    setCurrent(evidence);
  }, [evidence]);

  const running = current.state === 'running';
  useEffect(() => {
    if (!running) return undefined;
    const timer = window.setInterval(() => {
      api
        .getTaskVerify(taskId)
        .then((next) => {
          setCurrent(next);
          if (next.state !== 'running') changed.current();
        })
        .catch(() => undefined);
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [running, taskId]);

  const start = async () => {
    setStarting(true);
    try {
      setCurrent(await api.startTaskVerify(taskId));
    } catch (err: any) {
      notify.error(err.message || 'Der Prüflauf konnte nicht gestartet werden.');
    } finally {
      setStarting(false);
    }
  };

  if (current.state === 'not_needed') return null;
  const tag = STATE_TAG[current.state];
  const blocked = current.required && current.state !== 'passed';
  const override = current.allow_override ? onMergeWithoutEvidence : undefined;

  return (
    <div
      className={`p-2 border-round border-1 flex flex-column gap-2 text-sm ${blocked ? 'bg-orange-50 border-orange-200' : 'surface-50 surface-border'}`}
      data-testid="verify-evidence"
    >
      <div className="flex flex-wrap align-items-center gap-2">
        <strong>Prüfnachweis ohne CI</strong>
        <Tag value={tag.label} severity={tag.severity} />
        {running && <i className="pi pi-spin pi-spinner" aria-hidden="true" />}
      </div>
      <div style={{ overflowWrap: 'anywhere' }}>{current.message}</div>
      {current.verification_context && (
        <div className="text-xs text-700" style={{ overflowWrap: 'anywhere' }}>
          {current.verification_context.application && <div>Zielanwendung: {current.verification_context.application}</div>}
          <div>Repository: {current.verification_context.repo || 'nicht konfiguriert'}</div>
          {current.verification_context.worktree && <div>Worktree: {current.verification_context.worktree}</div>}
          <div>Build-Profil: {current.verification_context.profile || 'nicht ermittelt'}</div>
        </div>
      )}
      {current.commands.length > 0 && (
        <div className="text-xs text-700" style={{ overflowWrap: 'anywhere' }}>
          Prüfbefehle: {current.commands.map((c) => `„${c}“`).join(', ')}
        </div>
      )}
      {current.run?.output && (
        <details>
          <summary className="cursor-pointer text-xs">Ausgabe des Prüflaufs</summary>
          <pre className="text-xs m-0 mt-1 p-2 surface-100 border-round overflow-auto" style={{ maxHeight: '16rem', whiteSpace: 'pre-wrap' }}>
            {current.run.output}
          </pre>
        </details>
      )}
      <div className="flex flex-wrap align-items-center gap-2">
        {current.can_start && (
          <Button
            type="button"
            size="small"
            icon="pi pi-play"
            label={current.state === 'failed' ? 'Prüflauf erneut starten' : 'Prüflauf starten'}
            loading={starting}
            disabled={busy}
            onClick={() => void start()}
          />
        )}
        {blocked && !running && override && !showOverride && (
          <Button
            type="button"
            size="small"
            severity="warning"
            outlined
            icon="pi pi-unlock"
            label="Bewusst ohne Nachweis mergen…"
            disabled={busy}
            onClick={() => setShowOverride(true)}
          />
        )}
      </div>
      {blocked && showOverride && override && (
        <div className="flex flex-column gap-2">
          <label htmlFor="no-evidence-reason" className="text-xs font-semibold">
            Begründung für den Merge ohne Prüfnachweis (mindestens 10 Zeichen, wird am Task protokolliert)
          </label>
          <InputTextarea
            id="no-evidence-reason"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            rows={2}
            autoResize
            placeholder="z. B. Nur Dokumentation geändert"
          />
          <div className="flex gap-2">
            <Button
              type="button"
              size="small"
              severity="warning"
              icon="pi pi-check"
              label="Ohne Nachweis mergen"
              disabled={busy || reason.trim().length < 10}
              onClick={() => override(reason.trim())}
            />
            <Button type="button" size="small" text label="Abbrechen" onClick={() => setShowOverride(false)} />
          </div>
        </div>
      )}
    </div>
  );
}
