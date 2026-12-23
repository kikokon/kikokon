import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import { useUser } from '../context/UserContext';
import type { PublicFieldsState, PublicItemKind, PublicTextSuggestion, RoadmapFinding } from '../types';

interface Props {
  kind: PublicItemKind;
  id: string;
}

/** So oft fragt die Seite nach, solange die KI am Vorschlag arbeitet */
const SUGGESTION_POLL_MS = 4000;
const SUMMARY_MAX = 600;

function isState(value: unknown): value is PublicFieldsState {
  const v = value as PublicFieldsState | null;
  return !!v && typeof v.enabled === 'boolean' && !!v.suggestion && typeof v.suggestion.status === 'string';
}

export function findingText(f: RoadmapFinding): string {
  const where = f.line ? `Zeile ${f.line}, Spalte ${f.column}` : `Spalte ${f.column}`;
  return `${where}${f.source ? ` (${f.source})` : ''}: ${f.reason} „${f.match}“`;
}

/**
 * Öffentliche Roadmap (TW-479) an Task oder Release. Erscheint nur, wenn die Anwendung dafür freigegeben ist.
 * Die KI schlägt nur vor; freigeben (öffentlich setzen) dürfen PO und ADMIN.
 */
export function PublicRoadmapPanel({ kind, id }: Props) {
  const { currentUser } = useUser();
  const canEdit = currentUser.role === 'PRODUCT_OWNER' || currentUser.role === 'ADMIN';
  const [state, setState] = useState<PublicFieldsState | null>(null);
  const [isPublic, setIsPublic] = useState(false);
  const [title, setTitle] = useState('');
  const [summary, setSummary] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const targetRef = useRef(`${kind}:${id}`);
  targetRef.current = `${kind}:${id}`;

  const applyState = useCallback((next: PublicFieldsState) => {
    setState(next);
    setIsPublic(next.is_public);
    setTitle(next.public_title);
    setSummary(next.public_summary);
  }, []);

  useEffect(() => {
    const forTarget = `${kind}:${id}`;
    setState(null);
    setError('');
    setSaved(false);
    // Über ein Promise, damit auch ein fehlender Endpunkt nur still ausfällt
    Promise.resolve().then(() => api.getPublicFields(kind, id)).then(
      (next) => {
        if (isState(next) && targetRef.current === forTarget) applyState(next);
      },
      () => undefined
    );
  }, [kind, id, applyState]);

  const setSuggestion = (suggestion: PublicTextSuggestion) =>
    setState((prev) => (prev ? { ...prev, suggestion } : prev));

  const running = state?.suggestion?.status === 'RUNNING';
  useEffect(() => {
    if (!running) return undefined;
    const forTarget = `${kind}:${id}`;
    const timer = window.setInterval(() => {
      api.getPublicFields(kind, id).then(
        (next) => {
          if (isState(next) && targetRef.current === forTarget) setSuggestion(next.suggestion);
        },
        () => undefined
      );
    }, SUGGESTION_POLL_MS);
    return () => window.clearInterval(timer);
  }, [running, kind, id]);

  if (!state || !state.enabled) return null;
  const suggestion = state.suggestion;

  const run = async (call: () => Promise<void>) => {
    setBusy(true);
    setError('');
    setSaved(false);
    try {
      await call();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const save = () =>
    run(async () => {
      applyState(await api.savePublicFields(kind, id, { is_public: isPublic, public_title: title, public_summary: summary }));
      setSaved(true);
    });
  const startSuggestion = () => run(async () => setSuggestion(await api.startPublicTextSuggestion(kind, id)));
  const discardSuggestion = () => run(async () => setSuggestion(await api.discardPublicTextSuggestion(kind, id)));
  const takeOver = () => {
    if (suggestion.title) setTitle(suggestion.title);
    setSummary(suggestion.summary);
    setSaved(false);
  };

  const prefix = `public-${kind}-${id}`;
  return (
    <div className="surface-50 border-1 surface-border border-round p-3 flex flex-column gap-2" data-testid="public-roadmap-panel">
      <div className="flex align-items-center justify-content-between gap-2 flex-wrap">
        <div className="font-bold text-xs text-600 uppercase">Öffentliche Roadmap ({state.application_name})</div>
        {canEdit && (
          <Button
            type="button"
            label="Öffentlichen Text vorschlagen"
            icon="pi pi-sparkles"
            size="small"
            severity="secondary"
            outlined
            loading={running}
            disabled={busy || running}
            onClick={() => void startSuggestion()}
          />
        )}
      </div>
      <small className="text-600">
        Nur Titel und Kurztext erscheinen in der ROADMAP.md, ohne Task-Nummern oder Links. Ohne freigegebenen Text erscheint der Eintrag nicht.
      </small>

      {suggestion.status === 'RUNNING' && <Message severity="info" text="Die KI formuliert einen Vorschlag …" />}
      {suggestion.status === 'FAILED' && <Message severity="warn" text={suggestion.error || 'Der Vorschlag ist fehlgeschlagen.'} />}
      {suggestion.status === 'DONE' && (
        <div className="border-1 surface-border border-round p-2 flex flex-column gap-1" data-testid="public-suggestion">
          <div className="text-sm">
            <strong>Vorschlag:</strong> {suggestion.title && <em>{suggestion.title}: </em>}
            {suggestion.summary}
          </div>
          {suggestion.findings.map((f) => (
            <Message key={`${f.line}:${f.column}:${f.match}`} severity="warn" text={findingText(f)} />
          ))}
          {canEdit && (
            <div className="flex gap-2">
              <Button type="button" label="Übernehmen" icon="pi pi-check" size="small" text onClick={takeOver} disabled={busy} />
              <Button type="button" label="Verwerfen" icon="pi pi-times" size="small" text severity="secondary" onClick={() => void discardSuggestion()} disabled={busy} />
            </div>
          )}
        </div>
      )}

      <label htmlFor={`${prefix}-title`} className="text-sm font-semibold">Öffentlicher Titel</label>
      <InputText
        id={`${prefix}-title`}
        value={title}
        onChange={(e) => setTitle(e.target.value)}
        maxLength={200}
        disabled={!canEdit}
        placeholder="z. B. Schnellere Suche im Board"
      />
      <label htmlFor={`${prefix}-summary`} className="text-sm font-semibold">Öffentliche Kurzbeschreibung (1–3 Sätze)</label>
      <InputTextarea
        id={`${prefix}-summary`}
        value={summary}
        onChange={(e) => setSummary(e.target.value)}
        rows={3}
        maxLength={SUMMARY_MAX}
        autoResize
        disabled={!canEdit}
        placeholder="z. B. Die Suche findet Einträge jetzt auch über Schlagwörter."
      />
      <div className="flex align-items-center justify-content-between gap-2 flex-wrap">
        <div className="flex align-items-center gap-2">
          <Checkbox
            inputId={`${prefix}-public`}
            checked={isPublic}
            onChange={(e) => setIsPublic(!!e.checked)}
            disabled={!canEdit}
          />
          <label htmlFor={`${prefix}-public`} className="text-sm">Öffentlich (Text geprüft und freigegeben)</label>
        </div>
        {canEdit && (
          <Button type="button" label="Öffentlichen Text speichern" icon="pi pi-save" size="small" onClick={() => void save()} loading={busy} />
        )}
      </div>
      {error && <Message severity="error" text={error} />}
      {saved && <Message severity="success" text="Gespeichert." />}
    </div>
  );
}
