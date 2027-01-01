import { useCallback, useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { MicButton } from './MicButton';
import type { GroomingSession, GroomingSuggestion } from '../types';
import { MarkdownViewer } from './MarkdownViewer';

const POLL_MS = 4000;

interface Props {
  projectId: string;
  projectName: string;
  /** Ein Vorschlag wurde übernommen: Tasks neu laden. */
  onTasksChanged: () => void | Promise<void>;
}

const stripBlock = (content: string) => content.replace(/```grooming\s*[\s\S]*?```/gi, '').trim();

const STATE_TAG: Record<GroomingSuggestion['state'], { label: string; severity: 'info' | 'success' | 'secondary' | 'danger' }> = {
  OPEN: { label: 'offen', severity: 'info' },
  APPLIED: { label: 'übernommen', severity: 'success' },
  REJECTED: { label: 'abgelehnt', severity: 'secondary' },
  FAILED: { label: 'passt nicht mehr', severity: 'danger' },
};

const RELATION_LABEL = { BLOCKS: 'blockiert', RELATES_TO: 'hängt zusammen mit', DUPLICATES: 'dupliziert' } as const;
const FIELD_LABEL = { title: 'Titel', description: 'Beschreibung', priority: 'Priorität' } as const;

function taskLabel(s: GroomingSuggestion, key?: string) {
  if (!key) return '';
  const title = s.titles?.[key];
  return title ? `${key} „${title}“` : key;
}

/** Was der Vorschlag ändert, in einem Satz und ohne Kürzel. */
export function describeSuggestion(s: GroomingSuggestion): string {
  switch (s.kind) {
    case 'MERGE':
      return `${(s.merge ?? []).map((k) => taskLabel(s, k)).join(', ')} in ${taskLabel(s, s.keep)} zusammenlegen. Die Beschreibung wandert mit, die zusammengelegten Tasks werden verworfen (nicht gelöscht).`;
    case 'CLOSE':
      return `${taskLabel(s, s.task)} verwerfen (Status „Verworfen“, lässt sich zurücknehmen).`;
    case 'UPDATE':
      return `${taskLabel(s, s.task)} schärfen: ${Object.keys(s.changes ?? {})
        .map((f) => FIELD_LABEL[f as keyof typeof FIELD_LABEL])
        .join(', ')} ändern.`;
    case 'LINK':
      return `${taskLabel(s, s.source)} ${s.relation ? RELATION_LABEL[s.relation] : ''} ${taskLabel(s, s.target)}.`;
    case 'THREAD':
      return `${(s.tasks ?? []).map((k) => taskLabel(s, k)).join(', ')} dem Thread ${s.thread}${s.thread_title ? ` „${s.thread_title}“` : ''} zuordnen.`;
    default:
      return '';
  }
}

/**
 * Backlog-Grooming: Die KI schlägt Änderungen am offenen Backlog vor, der PO entscheidet jeden
 * Vorschlag einzeln. Ohne Klick auf „Übernehmen“ ändert sich nichts.
 */
export function BacklogGroomingPanel({ projectId, projectName, onTasksChanged }: Props) {
  const notify = useNotify();
  const [session, setSession] = useState<GroomingSession | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState('');
  const [note, setNote] = useState('');
  const [error, setError] = useState('');

  const fail = (err: unknown, fallback: string) => setError(err instanceof Error ? err.message : fallback);

  // Die jüngste offene Sitzung des Projekts wieder aufnehmen
  useEffect(() => {
    let cancelled = false;
    setLoaded(false);
    setSession(null);
    setError('');
    api
      .listGroomingSessions(projectId)
      .then(async (list) => {
        const open = list.find((s) => s.status === 'OPEN');
        const full = open ? await api.getGroomingSession(open.id) : null;
        if (!cancelled) setSession(full);
      })
      .catch((err) => !cancelled && fail(err, 'Grooming-Sitzungen konnten nicht geladen werden.'))
      .finally(() => !cancelled && setLoaded(true));
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  const sessionId = session?.id;
  const running = session?.job?.status === 'RUNNING';
  const reload = useCallback(async () => {
    if (!sessionId) return;
    try {
      setSession(await api.getGroomingSession(sessionId));
    } catch {
      // nächster Versuch beim nächsten Takt
    }
  }, [sessionId]);

  useEffect(() => {
    if (!running) return undefined;
    const timer = window.setInterval(() => void reload(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [running, reload]);

  const run = async (key: string, action: () => Promise<GroomingSession>, fallback: string) => {
    setBusy(key);
    setError('');
    try {
      const next = await action();
      setSession(next);
      return next;
    } catch (err) {
      fail(err, fallback);
      return null;
    } finally {
      setBusy('');
    }
  };

  const start = () =>
    void run('start', () => api.createGroomingSession({ project_id: projectId, note: note.trim() }), 'Die Sitzung konnte nicht gestartet werden.').then(
      (next) => next && setNote(''),
    );

  const send = () =>
    session &&
    void run('send', () => api.postGroomingMessage(session.id, note.trim()), 'Die Nachricht konnte nicht gesendet werden.').then(
      (next) => next && setNote(''),
    );

  const decide = async (s: GroomingSuggestion, action: 'apply' | 'reject') => {
    if (!session) return;
    const next = await run(`${action}:${s.id}`, () => api.decideGroomingSuggestion(session.id, s.id, action), 'Der Vorschlag konnte nicht entschieden werden.');
    if (!next) return;
    if (action === 'apply') {
      if (next.error) notify.warn(next.error);
      else notify.success(next.suggestions?.find((x) => x.id === s.id)?.result || 'Vorschlag übernommen.');
      await onTasksChanged();
    }
  };

  const close = () =>
    session && void run('close', () => api.closeGroomingSession(session.id), 'Die Sitzung konnte nicht abgeschlossen werden.').then((next) => next && setSession(null));

  if (!loaded) return <div className="text-sm text-600">Lade…</div>;

  const suggestions = session?.suggestions ?? [];
  const open = suggestions.filter((s) => s.state === 'OPEN' || s.state === 'FAILED');
  const decided = suggestions.filter((s) => s.state === 'APPLIED' || s.state === 'REJECTED');
  const lastAnswer = [...(session?.messages ?? [])].reverse().find((m) => m.role === 'ASSISTANT');
  const systemNotes = (session?.messages ?? []).filter((m) => m.role === 'SYSTEM');

  return (
    <div className="flex flex-column gap-3 text-sm" data-testid="grooming-panel">
      {error && <Message severity="error" text={error} className="w-full justify-content-start" />}

      {!session ? (
        <>
          <p className="m-0 line-height-3">
            Die KI sieht den offenen Backlog von <strong>{projectName}</strong> durch (Status „Bereit“, „Schärfung“ und
            „Blockiert“) und schlägt vor, was sich zusammenlegen, verwerfen, schärfen, verknüpfen oder einem Thread
            zuordnen lässt. Sie ändert nichts. Jeden Vorschlag übernehmen oder lehnen Sie einzeln ab. Gelöscht wird nie
            etwas: verworfene Tasks bekommen den Status „Verworfen“.
          </p>
          <label htmlFor="grooming-note" className="font-semibold">Hinweis an die KI (optional)</label>
          <InputTextarea
            id="grooming-note"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            rows={2}
            autoResize
            placeholder="z. B. Achte vor allem auf doppelte Tasks rund um das Board"
          />
          <div>
            <MicButton value={note} onChange={setNote} />
          </div>
          <div>
            <Button type="button" icon="pi pi-sparkles" label="Grooming starten" loading={busy === 'start'} onClick={start} />
          </div>
        </>
      ) : (
        <>
          <div className="flex flex-wrap align-items-center gap-2">
            <Tag value={`${session.task_count} Tasks im Blick`} severity="info" />
            <Tag value={`${open.length} offen`} severity={open.length ? 'warning' : 'secondary'} />
            <Tag value={`${session.applied_suggestions} übernommen`} severity="success" />
            {running && (
              <span className="flex align-items-center gap-1 text-600">
                <i className="pi pi-spin pi-spinner" aria-hidden="true" /> Die KI sieht den Backlog durch…
              </span>
            )}
          </div>

          {session.job?.status === 'FAILED' && (
            <Message severity="warn" className="w-full justify-content-start" text={`Die letzte KI-Runde ist fehlgeschlagen: ${session.job.error || 'ohne Meldung'}`} />
          )}
          {systemNotes.slice(-2).map((m, i) => (
            <Message key={`${m.at}-${i}`} severity="info" className="w-full justify-content-start" text={m.content} />
          ))}

          {lastAnswer && stripBlock(lastAnswer.content) && (
            <div className="p-2 border-1 surface-border border-round surface-50">
              <div className="text-xs text-600 mb-1">Einschätzung der KI{lastAnswer.author ? ` (${lastAnswer.author})` : ''}</div>
              <MarkdownViewer content={stripBlock(lastAnswer.content)} maxHeight="220px" />
            </div>
          )}

          {open.length === 0 && !running && (
            <span className="text-600">
              {suggestions.length === 0 ? 'Noch keine Vorschläge.' : 'Alle Vorschläge sind entschieden.'}
            </span>
          )}

          <ul className="list-none p-0 m-0 flex flex-column gap-2" aria-label="Offene Vorschläge">
            {open.map((s) => (
              <li key={s.id} className="p-2 border-1 surface-border border-round bg-white flex flex-column gap-2" data-testid={`suggestion-${s.kind}`}>
                <div className="flex flex-wrap align-items-center gap-2">
                  <Tag value={s.kind_label} severity={s.kind === 'CLOSE' || s.kind === 'MERGE' ? 'warning' : 'info'} />
                  {s.state === 'FAILED' && <Tag value={STATE_TAG.FAILED.label} severity="danger" />}
                  <span className="font-semibold">{describeSuggestion(s)}</span>
                </div>
                <div className="text-700">Begründung: {s.rationale}</div>
                {s.kind === 'UPDATE' && s.changes && (
                  <div className="flex flex-column gap-1">
                    {Object.entries(s.changes).map(([field, value]) => (
                      <div key={field} className="text-xs">
                        <span className="font-semibold">{FIELD_LABEL[field as keyof typeof FIELD_LABEL]}:</span>{' '}
                        <span className="text-500 line-through">{String(s.before?.[field as keyof typeof FIELD_LABEL] ?? '').slice(0, 200) || '(leer)'}</span>{' '}
                        <i className="pi pi-arrow-right text-xs" aria-hidden="true" />{' '}
                        <span style={{ whiteSpace: 'pre-wrap' }}>{String(value).slice(0, 1200)}</span>
                      </div>
                    ))}
                  </div>
                )}
                {s.state === 'FAILED' && s.result && <Message severity="warn" className="w-full justify-content-start" text={s.result} />}
                <div className="flex gap-2">
                  <Button
                    type="button"
                    size="small"
                    icon="pi pi-check"
                    label={s.state === 'FAILED' ? 'Erneut versuchen' : 'Übernehmen'}
                    loading={busy === `apply:${s.id}`}
                    disabled={Boolean(busy) || session.status !== 'OPEN'}
                    onClick={() => void decide(s, 'apply')}
                  />
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="secondary"
                    icon="pi pi-times"
                    label="Ablehnen"
                    loading={busy === `reject:${s.id}`}
                    disabled={Boolean(busy) || session.status !== 'OPEN'}
                    onClick={() => void decide(s, 'reject')}
                  />
                </div>
              </li>
            ))}
          </ul>

          {decided.length > 0 && (
            <details>
              <summary className="cursor-pointer text-600">Entschieden ({decided.length})</summary>
              <ul className="list-none p-0 mt-2 flex flex-column gap-1">
                {decided.map((s) => (
                  <li key={s.id} className="flex flex-wrap align-items-center gap-2 text-xs">
                    <Tag value={STATE_TAG[s.state].label} severity={STATE_TAG[s.state].severity} />
                    <span>{s.kind_label}: {s.state === 'APPLIED' ? s.result : describeSuggestion(s)}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}

          <div className="flex flex-column gap-2 border-top-1 surface-border pt-2">
            <label htmlFor="grooming-followup" className="font-semibold">Weitere Runde: Hinweis an die KI (optional)</label>
            <InputTextarea
              id="grooming-followup"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              rows={2}
              autoResize
              placeholder="z. B. Schau dir noch die Tasks zum Service Desk an"
              disabled={running}
            />
            <div>
              <MicButton value={note} onChange={setNote} disabled={running} />
            </div>
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                size="small"
                outlined
                icon="pi pi-refresh"
                label="Weitere Vorschläge holen"
                tooltip="Noch offene Vorschläge werden durch die neuen ersetzt. Entschiedene bleiben stehen."
                tooltipOptions={{ position: 'top' }}
                loading={busy === 'send'}
                disabled={running || Boolean(busy)}
                onClick={() => void send()}
              />
              <Button
                type="button"
                size="small"
                text
                severity="secondary"
                label="Sitzung abschließen"
                disabled={running || Boolean(busy)}
                onClick={() => void close()}
              />
            </div>
          </div>
        </>
      )}
    </div>
  );
}
