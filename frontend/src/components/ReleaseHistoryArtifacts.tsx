import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { ProjectRelease, ReleaseHistoryArtifacts as ArtifactsResponse } from '../types';
import { MarkdownViewer } from './MarkdownViewer';
import { MermaidDiagram } from './MermaidDiagram';

interface Props {
  release: ProjectRelease;
  /** Projekt bzw. Anwendung des Releases; ohne beides nur lesend (kein Bearbeiten, keine KI). */
  projectId?: string;
  applicationId?: string;
  onReleaseUpdated?: (release: ProjectRelease) => void;
}

/** So oft fragt die Ansicht nach, solange die KI arbeitet */
const POLL_MS = 4000;

const formatDateTime = (value?: string | null): string => {
  if (!value) return '';
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString('de-DE');
};

/** Zwischenablage; im Heimnetz (http, kein sicherer Kontext) fehlt `navigator.clipboard`, dann der alte Weg. */
async function copyText(text: string): Promise<void> {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  const ok = document.execCommand('copy');
  document.body.removeChild(area);
  if (!ok) throw new Error('Die Zwischenablage ist in diesem Browser nicht verfügbar.');
}

const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err));

/**
 * TW-418: Enduser-Änderungsbericht und Prozessdiagramm eines Releases in der Historie –
 * ansehen, kopieren, Bericht bearbeiten, fehlende Artefakte per KI nacherzeugen.
 */
export function ReleaseHistoryArtifacts({ release, projectId, applicationId, onReleaseUpdated }: Props) {
  const notify = useNotify();
  const ownerId = applicationId ?? projectId;
  const report = release.release_notes_user || '';
  const diagram = (release.history_diagram || '').trim();
  const missing = !report.trim() || !diagram;

  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(report);
  const [saving, setSaving] = useState(false);
  const [running, setRunning] = useState(release.history_generation_status === 'RUNNING');
  const [starting, setStarting] = useState(false);
  const [genError, setGenError] = useState('');
  const releaseRef = useRef(release.id);
  releaseRef.current = release.id;

  useEffect(() => {
    setEditing(false);
    setDraft(release.release_notes_user || '');
    setGenError('');
    setRunning(release.history_generation_status === 'RUNNING');
    // eslint-disable-next-line react-hooks/exhaustive-deps -- nur beim Wechsel des Releases zurücksetzen
  }, [release.id]);

  const handleResult = useCallback(
    (res: ArtifactsResponse, forId: string) => {
      if (releaseRef.current !== forId) return;
      const status = res.state.status;
      setRunning(status === 'RUNNING');
      if (status === 'DONE') {
        onReleaseUpdated?.(res.release);
        const kept = res.state.kept ?? [];
        notify.success(
          kept.length ? `Erzeugt. Unverändert geblieben: ${kept.join(', ')}.` : 'Bericht und Diagramm wurden erzeugt und gespeichert.',
          'KI-Erzeugung',
        );
      } else if (status === 'FAILED') {
        setGenError(res.state.error || 'Die KI-Erzeugung ist fehlgeschlagen.');
        onReleaseUpdated?.(res.release);
      }
    },
    [notify, onReleaseUpdated],
  );

  useEffect(() => {
    if (!running || !ownerId) return undefined;
    const forId = release.id;
    const load = applicationId ? api.getApplicationReleaseHistoryArtifacts : api.getReleaseHistoryArtifacts;
    const timer = window.setInterval(() => {
      load(ownerId, forId)
        .then((res) => handleResult(res, forId))
        .catch(() => {
          // Einzelner Aussetzer (z. B. Neustart): weiter nachfragen
        });
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [running, ownerId, applicationId, release.id, handleResult]);

  const generate = async (overwrite: boolean) => {
    if (!ownerId) return;
    const forId = release.id;
    setStarting(true);
    setGenError('');
    try {
      const start = applicationId ? api.generateApplicationReleaseHistoryArtifacts : api.generateReleaseHistoryArtifacts;
      const res = await start(ownerId, forId, overwrite);
      handleResult(res, forId);
    } catch (err: unknown) {
      setGenError(errorText(err));
    } finally {
      setStarting(false);
    }
  };

  const confirmOverwrite = () =>
    confirmDialog({
      group: 'tw418-artifacts',
      header: 'Bericht und Diagramm ersetzen?',
      message: 'Die KI erzeugt beides neu und ersetzt die gespeicherte Fassung, auch einen bearbeiteten Bericht.',
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Ersetzen',
      rejectLabel: 'Abbrechen',
      acceptClassName: 'p-button-danger',
      accept: () => void generate(true),
    });

  const copy = async (text: string, what: string) => {
    try {
      await copyText(text);
      notify.success(`${what} in die Zwischenablage kopiert.`, 'Kopiert');
    } catch (err: unknown) {
      notify.error(errorText(err), 'Kopieren fehlgeschlagen');
    }
  };

  const saveReport = async () => {
    if (!ownerId) return;
    setSaving(true);
    try {
      const update = applicationId ? api.updateApplicationRelease : api.updateProjectRelease;
      const updated = await update(ownerId, release.id, { release_notes_user: draft });
      onReleaseUpdated?.(updated);
      setEditing(false);
      notify.success('Änderungsbericht gespeichert.', 'Gespeichert');
    } catch (err: unknown) {
      notify.error(errorText(err), 'Speichern fehlgeschlagen');
    } finally {
      setSaving(false);
    }
  };

  const busy = running || starting;

  return (
    <div className="flex flex-column gap-3" data-testid="history-artifacts">
      <ConfirmDialog group="tw418-artifacts" />

      {missing && (
        <Message
          severity="info"
          className="w-full justify-content-start"
          content={
            <div className="flex flex-wrap align-items-center gap-2 w-full">
              <span className="text-sm">
                {!report.trim() && !diagram
                  ? 'Für dieses Release fehlen noch Änderungsbericht und Prozessdiagramm.'
                  : !report.trim()
                    ? 'Für dieses Release fehlt noch der Änderungsbericht.'
                    : 'Für dieses Release fehlt noch das Prozessdiagramm.'}
                {ownerId ? ' Die KI kann sie aus den enthaltenen Tasks erzeugen; Vorhandenes bleibt dabei erhalten.' : ''}
              </span>
              {ownerId && !genError && (
                <Button type="button" label="Per KI erzeugen" icon="pi pi-sparkles" size="small"
                  loading={busy} disabled={busy} onClick={() => void generate(false)} />
              )}
            </div>
          }
        />
      )}

      {running && (
        <span className="text-sm text-700" role="status">
          <i className="pi pi-spin pi-spinner mr-2" />Die KI erzeugt Bericht und Diagramm im Hintergrund. Das Ergebnis
          erscheint hier automatisch; man kann die Ansicht auch schließen.
        </span>
      )}

      {genError && (
        <Message
          severity="error"
          className="w-full justify-content-start"
          content={
            <div className="flex flex-wrap align-items-center gap-2 w-full">
              <span className="text-sm">KI-Erzeugung fehlgeschlagen: {genError}</span>
              <Button type="button" label="Erneut versuchen" icon="pi pi-refresh" size="small" outlined
                disabled={busy} onClick={() => void generate(!missing)} />
            </div>
          }
        />
      )}

      <section className="flex flex-column gap-2" aria-label="Enduser-Änderungsbericht">
        <div className="flex flex-wrap align-items-center justify-content-between gap-2">
          <span className="font-bold text-sm">Enduser-Änderungsbericht</span>
          <div className="flex flex-wrap gap-2">
            {report.trim() && !editing && (
              <Button type="button" label="Bericht kopieren" icon="pi pi-copy" size="small" outlined
                onClick={() => void copy(report, 'Bericht')} />
            )}
            {ownerId && !editing && (
              <Button type="button" label="Bericht bearbeiten" icon="pi pi-pencil" size="small" outlined disabled={busy}
                onClick={() => { setDraft(report); setEditing(true); }} />
            )}
          </div>
        </div>
        {editing ? (
          <div className="flex flex-column gap-2">
            <InputTextarea aria-label="Enduser-Änderungsbericht (Markdown)" value={draft} rows={12} autoResize
              className="w-full font-mono text-sm" onChange={(e) => setDraft(e.target.value)} />
            <div className="flex gap-2">
              <Button type="button" label="Bericht speichern" icon="pi pi-save" size="small" loading={saving}
                onClick={() => void saveReport()} />
              <Button type="button" label="Abbrechen" size="small" text disabled={saving}
                onClick={() => { setEditing(false); setDraft(report); }} />
            </div>
          </div>
        ) : report.trim() ? (
          <div className="surface-50 border-round border-1 surface-border p-2">
            <MarkdownViewer content={report} />
          </div>
        ) : (
          <span className="text-sm text-500">Kein Änderungsbericht hinterlegt.</span>
        )}
        {release.release_notes_updated_by && (
          <span className="text-xs text-600">
            Zuletzt geändert von {release.release_notes_updated_by}
            {release.release_notes_updated_at ? ` am ${formatDateTime(release.release_notes_updated_at)}` : ''}
          </span>
        )}
      </section>

      <section className="flex flex-column gap-2" aria-label="Prozessdiagramm">
        <div className="flex flex-wrap align-items-center justify-content-between gap-2">
          <span className="font-bold text-sm">Prozessdiagramm</span>
          {diagram && (
            <Button type="button" label="Quelltext kopieren" icon="pi pi-copy" size="small" outlined
              onClick={() => void copy(diagram, 'Diagramm-Quelltext')} />
          )}
        </div>
        {diagram ? (
          <>
            {/* Grafik mit Zoom, Großansicht und Speichern als PNG/SVG; schlägt sie fehl, bleibt der Quelltext */}
            <MermaidDiagram code={diagram} ariaLabel={`Prozessdiagramm des Releases ${release.version}`} />
            <details>
              <summary className="text-sm cursor-pointer">Quelltext (Mermaid)</summary>
              <pre className="surface-50 border-round border-1 surface-border p-2 text-xs font-mono overflow-auto m-0 mt-2"
                data-testid="diagram-source">{diagram}</pre>
            </details>
          </>
        ) : (
          <span className="text-sm text-500">Kein Prozessdiagramm gespeichert.</span>
        )}
      </section>

      {ownerId && !missing && (
        <div>
          <Button type="button" label="Neu per KI erzeugen" icon="pi pi-sparkles" size="small" text
            loading={busy} disabled={busy} onClick={confirmOverwrite} />
        </div>
      )}
    </div>
  );
}
