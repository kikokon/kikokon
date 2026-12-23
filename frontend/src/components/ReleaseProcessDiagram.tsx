import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import type { DiagramSuggestion, ProjectRelease, Task } from '../types';
import { DIAGRAM_LEGEND, buildReleaseDiagram, nodeMetaForTasks } from '../utils/releaseDiagram';
import { MermaidDiagram } from './MermaidDiagram';

interface Props {
  release: Pick<ProjectRelease, 'id' | 'version' | 'title' | 'process_diagram'>;
  /** Tasks aus Projekt und Ziel-Anwendung; die des Releases erkennt die Komponente an `release_id`. */
  tasks: Task[];
  /** Speichert den Diagrammtext am Release; leer = zurück zur automatischen Fassung. */
  /** `false` heißt: nicht gespeichert (ein Vorschlag der KI bleibt dann stehen). */
  onSave: (code: string) => Promise<boolean | void>;
  onOpenTask?: (task: Pick<Task, 'id' | 'task_key'>) => void;
  busy?: boolean;
  /** Mit Projekt oder Anwendung: Knopf „Von der KI vorschlagen lassen“ (der Lauf hängt am jeweiligen Release) */
  projectId?: string;
  applicationId?: string;
}

/** So oft fragt die Seite nach, solange die KI am Vorschlag arbeitet */
const SUGGESTION_POLL_MS = 4000;

/**
 * Prozessdiagramm am Release (TW-111): automatisch aus den Tasks und ihren Abhängigkeiten, oder als eigener
 * Text mit zusätzlichen Schritten und Verzweigungen. Knoten wie `TW12` zeigen den Status des Tasks und öffnen ihn.
 */
export function ReleaseProcessDiagram({ release, tasks, onSave, onOpenTask, busy, projectId, applicationId }: Props) {
  const releaseTasks = useMemo(() => tasks.filter((t) => t.release_id === release.id), [tasks, release.id]);
  const automatic = useMemo(() => buildReleaseDiagram(releaseTasks, tasks), [releaseTasks, tasks]);
  const stored = (release.process_diagram || '').trim();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(stored || automatic);
  const resetKey = `${release.id}:${stored}`;
  const prevResetKey = useRef(resetKey);

  useEffect(() => {
    if (prevResetKey.current === resetKey) return;
    prevResetKey.current = resetKey;
    setEditing(false);
    setDraft(stored || automatic);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- beim Wechsel des Releases oder nach dem Speichern
  }, [resetKey]);

  const ownerId = applicationId ?? projectId;
  const targetKey = `${applicationId ? 'app' : 'proj'}:${ownerId ?? ''}:${release.id}`;
  const [suggestion, setSuggestion] = useState<DiagramSuggestion | null>(null);
  const [suggestionBusy, setSuggestionBusy] = useState(false);
  const [suggestionError, setSuggestionError] = useState('');
  const targetRef = useRef(targetKey);
  targetRef.current = targetKey;

  const loadSuggestion = useCallback(async () => {
    if (!ownerId) return;
    const forTarget = targetKey;
    const getSuggestion = applicationId ? api.getApplicationReleaseDiagramSuggestion : api.getReleaseDiagramSuggestion;
    try {
      const next = await getSuggestion(ownerId, release.id);
      if (targetRef.current === forTarget) setSuggestion(next);
    } catch {
      // Die Abfrage läuft weiter; ein einzelner Aussetzer ist kein Grund für eine Meldung
    }
  }, [ownerId, applicationId, release.id, targetKey]);

  useEffect(() => {
    setSuggestion(null);
    setSuggestionError('');
    void loadSuggestion();
  }, [loadSuggestion]);

  const suggestionRunning = suggestion?.status === 'RUNNING';
  useEffect(() => {
    if (!suggestionRunning) return undefined;
    const timer = window.setInterval(() => void loadSuggestion(), SUGGESTION_POLL_MS);
    return () => window.clearInterval(timer);
  }, [suggestionRunning, loadSuggestion]);

  const suggestionAction = async (action: () => Promise<DiagramSuggestion>) => {
    setSuggestionBusy(true);
    setSuggestionError('');
    try {
      setSuggestion(await action());
    } catch (err) {
      setSuggestionError((err as { detail?: string; message?: string })?.detail || (err as Error)?.message || 'Das hat nicht geklappt.');
    } finally {
      setSuggestionBusy(false);
    }
  };
  const startSuggestion = () => ownerId && suggestionAction(() =>
    (applicationId ? api.startApplicationReleaseDiagramSuggestion : api.startReleaseDiagramSuggestion)(ownerId, release.id)
  );
  const discardSuggestion = () => ownerId && suggestionAction(() =>
    (applicationId ? api.discardApplicationReleaseDiagramSuggestion : api.discardReleaseDiagramSuggestion)(ownerId, release.id)
  );
  const acceptSuggestion = async () => {
    if (!ownerId || !suggestion?.code) return;
    const saved = await onSave(suggestion.code);
    // Nur aufräumen, wenn das Diagramm wirklich gespeichert ist – sonst wäre der Vorschlag verloren
    if (saved !== false) await discardSuggestion();
  };

  const shown = editing ? draft : stored || automatic;
  const proposal = !editing && suggestion?.status === 'DONE' ? suggestion : null;
  const proposalNodes = useMemo(
    () => (proposal ? nodeMetaForTasks(proposal.code, tasks, onOpenTask) : {}),
    [proposal, tasks, onOpenTask],
  );
  const nodes = useMemo(() => nodeMetaForTasks(shown, tasks, onOpenTask), [shown, tasks, onOpenTask]);

  return (
    <div className="surface-50 border-1 surface-border border-round p-3 flex flex-column gap-2" data-testid="release-process-diagram">
      <div className="flex flex-wrap align-items-center justify-content-between gap-2">
        <div className="font-bold text-xs text-600 uppercase">Prozessdiagramm</div>
        <div className="flex flex-wrap gap-2">
          {!editing && ownerId && (
            <Button
              type="button"
              size="small"
              outlined
              icon="pi pi-sparkles"
              label={suggestionRunning ? 'KI arbeitet am Vorschlag …' : 'Von der KI vorschlagen lassen'}
              loading={suggestionRunning || suggestionBusy}
              disabled={suggestionRunning || suggestionBusy || busy}
              onClick={() => void startSuggestion()}
            />
          )}
          {!editing && (
            <Button type="button" size="small" outlined icon="pi pi-pencil" label="Als Text bearbeiten" onClick={() => {
              setDraft(stored || automatic);
              setEditing(true);
            }} />
          )}
          {!editing && stored && (
            <Button
              type="button"
              size="small"
              text
              severity="secondary"
              icon="pi pi-undo"
              label="Zurück zur automatischen Fassung"
              disabled={busy}
              onClick={() => void onSave('')}
            />
          )}
        </div>
      </div>
      <small className="text-600">
        {stored
          ? 'Eigene Fassung. Knoten mit einer Task-Nummer (z. B. TW12 für TW-12) zeigen den Status des Tasks und öffnen ihn beim Klick.'
          : 'Automatisch aus den Tasks dieses Releases und ihren Abhängigkeiten. Ein Pfeil heißt: Der linke Task muss vor dem rechten fertig sein.'}
      </small>

      {suggestionError && <Message severity="error" className="w-full justify-content-start" text={suggestionError} />}
      {!editing && suggestionRunning && (
        <Message
          severity="info"
          className="w-full justify-content-start"
          text={`Die KI entwirft ein Diagramm aus ${suggestion?.task_count || 'den'} Tasks dieses Releases${suggestion?.phase === 'WARTET' ? ' (wartet in der Warteschlange)' : ''}. Der Lauf steht unter „KI-Läufe“; dieses Fenster darf geschlossen werden, der Vorschlag wartet hier.`}
        />
      )}
      {!editing && suggestion?.status === 'FAILED' && (
        <div className="flex flex-column gap-2">
          <Message severity="warn" className="w-full justify-content-start" text={`Kein Vorschlag: ${suggestion.error}`} />
          <div className="flex gap-2">
            <Button type="button" size="small" outlined icon="pi pi-refresh" label="Erneut versuchen" disabled={suggestionBusy} onClick={() => void startSuggestion()} />
            <Button type="button" size="small" text label="Meldung schließen" disabled={suggestionBusy} onClick={() => void discardSuggestion()} />
          </div>
        </div>
      )}

      {proposal ? (
        <div className="grid m-0" data-testid="diagram-suggestion">
          <div className="col-12 lg:col-6 pl-0">
            <div className="font-semibold text-xs mb-1">Aktueller Stand</div>
            <MermaidDiagram code={shown} nodes={nodes} ariaLabel={`Prozessdiagramm des Releases ${release.version || release.title}`} />
          </div>
          <div className="col-12 lg:col-6 pr-0">
            <div className="font-semibold text-xs mb-1">
              Vorschlag der KI{proposal.model ? ` (${proposal.model})` : ''} – noch nicht übernommen
            </div>
            <div className="border-2 border-dashed border-primary border-round p-1">
              <MermaidDiagram code={proposal.code} nodes={proposalNodes} ariaLabel="Vorschlag der KI für das Prozessdiagramm" />
            </div>
            {proposal.explanation && <p className="text-xs text-700 mt-2 mb-0">{proposal.explanation}</p>}
            <div className="flex flex-wrap gap-2 mt-2">
              <Button
                type="button"
                size="small"
                icon="pi pi-check"
                label="Vorschlag übernehmen"
                loading={busy || suggestionBusy}
                disabled={busy || suggestionBusy}
                onClick={() => void acceptSuggestion()}
              />
              <Button
                type="button"
                size="small"
                outlined
                icon="pi pi-pencil"
                label="Als Text weiterbearbeiten"
                disabled={busy || suggestionBusy}
                onClick={() => {
                  setDraft(proposal.code);
                  setEditing(true);
                }}
              />
              <Button type="button" size="small" text severity="secondary" label="Verwerfen" disabled={busy || suggestionBusy} onClick={() => void discardSuggestion()} />
            </div>
          </div>
        </div>
      ) : (
        <MermaidDiagram code={shown} nodes={nodes} ariaLabel={`Prozessdiagramm des Releases ${release.version || release.title}`} />
      )}

      <div className="flex flex-wrap gap-2 text-xs" aria-label="Legende">
        {DIAGRAM_LEGEND.map((entry) => (
          <span key={entry.label} className="flex align-items-center gap-1">
            <span style={{ width: '0.9rem', height: '0.9rem', background: entry.fill, border: `2px solid ${entry.stroke}`, borderRadius: 3 }} />
            {entry.label}
          </span>
        ))}
      </div>

      {editing && (
        <>
          <label htmlFor="release-diagram-code" className="font-semibold text-xs">Diagrammtext (Mermaid)</label>
          <InputTextarea
            id="release-diagram-code"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            rows={10}
            className="w-full font-mono text-xs"
            placeholder={'flowchart LR\n  TW12["Datenmodell"] --> TW13["Filter"]\n  TW13 --> ABNAHME{"Abnahme durch den Kunden?"}'}
          />
          <Message
            severity="info"
            className="w-full justify-content-start"
            text='Eigene Schritte und Verzweigungen frei ergänzen, z. B. START(["Antrag geht ein"]) --> TW12. Für einen Task die Knoten-ID TWnn verwenden, ohne Bindestrich. Die Vorschau oben zeigt den Stand beim Tippen.'
          />
          <div className="flex gap-2">
            <Button type="button" size="small" icon="pi pi-check" label="Diagramm speichern" loading={busy} disabled={!draft.trim() || draft.length > 20000} onClick={() => void onSave(draft.trim())} />
            <Button
              type="button"
              size="small"
              text
              label="Abbrechen"
              onClick={() => {
                setEditing(false);
                setDraft(stored || automatic);
              }}
            />
          </div>
        </>
      )}
    </div>
  );
}
