import { useCallback, useEffect, useMemo, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputNumber } from 'primereact/inputnumber';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { MicButton } from './MicButton';
import type { PlanningProposal, PlanningProposalRelease, PlanningSession, Task } from '../types';
import { parseQuestionsBlock, stripQuestionsBlock } from '../utils/conceptPlan';
import { evaluateTql, parseTql } from '../utils/tql';
import { MarkdownViewer } from './MarkdownViewer';

const POLL_MS = 4000;
const NONE = '__none__';

interface Props {
  projectId: string;
  /** Tasks des Projekts, für die Auswertung der TQL-Abfrage im Browser. */
  tasks: Task[];
  /** Einstieg aus dem Gate-Dialog: Dieser Task soll geplant werden. */
  preselectedTask?: Pick<Task, 'id' | 'task_key' | 'title'>;
  /** Nach der Bestätigung: Releases neu laden. */
  onConfirmed: () => void | Promise<void>;
}

const stripProposalBlock = (content: string) => content.replace(/```vorschlag\s*[\s\S]*?```/gi, '').trim();

const releaseLabel = (r: PlanningProposalRelease, index: number) => r.version || r.title || `Release ${index + 1}`;

/**
 * Planungssitzung im Release-Plan: Auswahl, Gespräch mit der KI, bearbeitbare Vorschau des Vorschlags
 * und Bestätigung. Vor der Bestätigung entsteht kein Release und keine Zuordnung.
 */
export function PlanningSessionPanel({ projectId, tasks, preselectedTask, onConfirmed }: Props) {
  const [session, setSession] = useState<PlanningSession | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [statuses, setStatuses] = useState<string[]>(['TODO', 'REFINEMENT']);
  const [tql, setTql] = useState('');
  const [text, setText] = useState('');
  const [draft, setDraft] = useState<PlanningProposal | null>(null);
  const [dirty, setDirty] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);

  const fail = (err: unknown, fallback: string) => setError(err instanceof Error ? err.message : fallback);

  const apply = useCallback((next: PlanningSession | null, keepDraft = false) => {
    setSession(next);
    if (!keepDraft) {
      setDraft(next?.proposal?.releases?.length ? next.proposal : null);
      setDirty(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoaded(false);
    api
      .listPlanningSessions(projectId, 'OPEN')
      .then(async (open) => {
        if (cancelled) return;
        apply(open.length ? await api.getPlanningSession(projectId, open[0].id) : null);
      })
      .catch((err) => !cancelled && fail(err, 'Planungssitzung konnte nicht geladen werden.'))
      .finally(() => !cancelled && setLoaded(true));
    return () => {
      cancelled = true;
    };
  }, [projectId, apply]);

  const running = session?.job?.status === 'RUNNING';
  useEffect(() => {
    if (!session || !running) return undefined;
    const timer = window.setInterval(() => {
      api
        .getPlanningSession(projectId, session.id)
        // Solange der PO die Vorschau bearbeitet, bleibt seine Fassung stehen
        .then((fresh) => apply(fresh, dirty && fresh.job?.status === 'RUNNING'))
        .catch(() => undefined);
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [session, running, projectId, apply, dirty]);

  const tqlResult = useMemo(() => {
    const query = tql.trim();
    if (!query) return null;
    const parsed = parseTql(query);
    if (!parsed.ok) return { error: parsed.error, ids: [] as string[] };
    return { error: '', ids: tasks.filter((t) => evaluateTql(parsed.ast, t)).map((t) => t.id) };
  }, [tql, tasks]);

  const run = async (action: () => Promise<PlanningSession | null>, fallback: string, keepDraft = false) => {
    setBusy(true);
    setError('');
    try {
      apply(await action(), keepDraft);
      return true;
    } catch (err) {
      fail(err, fallback);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const start = (onlyTask = false) =>
    run(async () => {
      const body = onlyTask && preselectedTask
        ? { tql_query: `Task ${preselectedTask.task_key || preselectedTask.title} (aus dem Gate-Dialog)`, task_ids: [preselectedTask.id] }
        : tqlResult
          ? { tql_query: tql.trim(), task_ids: tqlResult.ids }
          : { statuses };
      const created = await api.createPlanningSession(projectId, body);
      // Die erste Runde startet gleich: Die KI sieht sich die Auswahl an
      return api.sendPlanningMessage(projectId, created.id, '').then(() => api.getPlanningSession(projectId, created.id));
    }, 'Sitzung konnte nicht angelegt werden.');

  const send = async (content: string) => {
    if (!session || !content.trim()) return;
    const ok = await run(
      () => api.sendPlanningMessage(projectId, session.id, content.trim()).then(() => api.getPlanningSession(projectId, session.id)),
      'Nachricht konnte nicht gesendet werden.',
      dirty,
    );
    if (ok) setText('');
  };

  const edit = (change: (next: PlanningProposal) => void) => {
    setDraft((prev) => {
      const next: PlanningProposal = JSON.parse(JSON.stringify(prev ?? { releases: [] }));
      change(next);
      return next;
    });
    setDirty(true);
  };

  const moveTask = (taskKey: string, target: number | typeof NONE) =>
    edit((next) => {
      (next.releases ?? []).forEach((r) => {
        r.task_keys = r.task_keys.filter((k) => k !== taskKey);
      });
      next.unassigned = (next.unassigned ?? []).filter((u) => u.task_key !== taskKey);
      if (target === NONE) next.unassigned.push({ task_key: taskKey, reason: 'Vom PO nicht eingeplant' });
      else next.releases?.[target]?.task_keys.push(taskKey);
    });

  const saveDraft = () =>
    session && draft
      ? run(() => api.savePlanningProposal(projectId, session.id, draft), 'Vorschlag konnte nicht gespeichert werden.')
      : Promise.resolve(false);

  const confirm = async () => {
    setConfirmOpen(false);
    if (!session) return;
    if (dirty && !(await saveDraft())) return;
    const ok = await run(() => api.confirmPlanningSession(projectId, session.id), 'Bestätigung fehlgeschlagen.');
    if (ok) await onConfirmed();
  };

  const titles = useMemo(() => {
    const map = new Map<string, string>();
    (session?.context?.tasks ?? []).forEach((t) => map.set(t.task_key, t.title));
    return map;
  }, [session]);

  if (!loaded) return <span className="text-sm text-500">Lädt…</span>;

  // ---- Keine offene Sitzung: Auswahl -------------------------------------------------------
  if (!session || session.status === 'CANCELLED') {
    const canStart = tqlResult ? !tqlResult.error && tqlResult.ids.length > 0 : statuses.length > 0;
    return (
      <div className="flex flex-column gap-3 text-sm" data-testid="planning-start">
        {error && <Message severity="error" text={error} />}
        {session?.status === 'CANCELLED' && <Message severity="info" text="Die letzte Sitzung wurde abgebrochen. Es wurde nichts angelegt." />}
        <p className="m-0 text-600">
          Die KI sieht sich die ausgewählten Tasks an, fragt nach Zielen und Rahmenbedingungen und schlägt Releases vor.
          Angelegt wird erst, wenn du den Vorschlag bestätigst.
        </p>
        <div className="flex flex-wrap align-items-center gap-3">
          <span className="font-semibold">Auswahl nach Status:</span>
          {[['TODO', 'To Do'], ['REFINEMENT', 'Schärfung']].map(([value, label]) => (
            <label key={value} className="flex align-items-center gap-2 cursor-pointer">
              <Checkbox
                inputId={`planning-status-${value}`}
                checked={statuses.includes(value)}
                disabled={Boolean(tql.trim())}
                onChange={(e) => setStatuses((prev) => (e.checked ? [...prev, value] : prev.filter((s) => s !== value)))}
              />
              <span>{label}</span>
            </label>
          ))}
        </div>
        <div className="flex flex-column gap-1">
          <label htmlFor="planning-tql" className="font-semibold">
            oder TQL-Abfrage
          </label>
          <InputText id="planning-tql" value={tql} onChange={(e) => setTql(e.target.value)} placeholder='z. B. status = TODO AND priority = HIGH' />
          {tqlResult && (
            <small className={tqlResult.error ? 'text-red-700' : 'text-600'} data-testid="planning-tql-result">
              {tqlResult.error || `${tqlResult.ids.length} Task(s) gefunden`}
            </small>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button type="button" icon="pi pi-comments" label="Planungssitzung starten" disabled={busy || !canStart} loading={busy} onClick={() => void start()} />
          {preselectedTask && (
            <Button
              type="button"
              outlined
              label={`Nur ${preselectedTask.task_key || 'diesen Task'} planen`}
              disabled={busy}
              onClick={() => void start(true)}
            />
          )}
        </div>
      </div>
    );
  }

  // ---- Bestätigt ---------------------------------------------------------------------------
  if (session.status === 'CONFIRMED') {
    return (
      <div className="flex flex-column gap-2 text-sm" data-testid="planning-confirmed">
        <Message severity="success" text={session.messages[session.messages.length - 1]?.content || 'Planung bestätigt.'} />
        <ul className="m-0 pl-3">
          {(session.proposal.result ?? []).map((r) => (
            <li key={r.release_id}>
              {r.version} ({r.created ? 'neu angelegt' : 'bestehend'}): {r.task_keys.join(', ')}
            </li>
          ))}
        </ul>
        <div>
          <Button type="button" outlined size="small" label="Neue Planungssitzung" onClick={() => apply(null)} />
        </div>
      </div>
    );
  }

  // ---- Offene Sitzung: Gespräch und Vorschau -----------------------------------------------
  const releases = draft?.releases ?? [];
  const assigned = new Set(releases.flatMap((r) => r.task_keys));
  const openKeys = (session.context?.tasks ?? []).map((t) => t.task_key).filter((k) => !assigned.has(k));
  const targetOptions = [
    ...releases.map((r, i) => ({ label: releaseLabel(r, i), value: i as number | typeof NONE })),
    { label: 'nicht einplanen', value: NONE as number | typeof NONE },
  ];
  const lastAssistant = [...session.messages].reverse().find((m) => m.role === 'ASSISTANT');
  const questions = !running && lastAssistant ? parseQuestionsBlock(lastAssistant.content) : [];

  return (
    <div className="grid" data-testid="planning-session">
      <div className="col-12 md:col-5 flex flex-column gap-2">
        <div className="flex align-items-center justify-content-between gap-2">
          <span className="font-bold text-sm">Gespräch ({session.task_count} Tasks)</span>
          <Button
            type="button"
            size="small"
            text
            severity="secondary"
            label="Sitzung abbrechen"
            disabled={busy}
            onClick={() => void run(() => api.cancelPlanningSession(projectId, session.id), 'Abbrechen fehlgeschlagen.')}
          />
        </div>
        {error && <Message severity="error" text={error} />}
        {session.job?.status === 'FAILED' && session.job.error && <Message severity="warn" text={session.job.error} />}
        <div className="flex flex-column gap-2 surface-50 border-round p-2" style={{ maxHeight: '360px', overflowY: 'auto' }} aria-label="Verlauf der Planungssitzung">
          {session.messages.map((m, i) => (
            <div key={i} className={`p-2 border-round text-sm ${m.role === 'USER' ? 'bg-primary-50' : m.role === 'SYSTEM' ? 'text-600 text-xs' : 'bg-white border-1 surface-border'}`}>
              {m.role !== 'SYSTEM' && <div className="text-xs text-500 mb-1">{m.role === 'USER' ? m.author || 'PO' : 'KI'}</div>}
              {m.role === 'ASSISTANT' ? <MarkdownViewer content={stripProposalBlock(stripQuestionsBlock(m.content))} /> : m.content}
            </div>
          ))}
          {running && (
            <div className="text-sm text-600" role="status">
              <i className="pi pi-spin pi-spinner mr-2" />
              Die KI arbeitet…
            </div>
          )}
        </div>
        {questions.map((q) => (
          <div key={q.question} className="flex flex-column gap-1 text-sm">
            <span className="font-semibold">{q.question}</span>
            <div className="flex flex-wrap gap-2">
              {q.options.map((o) => (
                <Button key={o} type="button" size="small" outlined label={o} disabled={busy} onClick={() => void send(`${q.question} ${o}`)} />
              ))}
            </div>
          </div>
        ))}
        <div className="flex flex-column gap-2">
          <InputTextarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            rows={2}
            autoResize
            placeholder="Antwort oder Vorgabe, z. B. „Der Export muss bis 20.12. live sein (fix).“"
            aria-label="Nachricht an die KI"
            disabled={busy || running}
          />
          <MicButton value={text} onChange={setText} disabled={busy || running} />
          <Button type="button" size="small" icon="pi pi-send" label="Senden" disabled={busy || running || !text.trim()} onClick={() => void send(text)} />
        </div>
      </div>

      <div className="col-12 md:col-7 flex flex-column gap-2">
        <div className="flex flex-wrap align-items-center justify-content-between gap-2">
          <span className="font-bold text-sm">Vorschau des Vorschlags</span>
          {dirty && <Tag value="geändert, noch nicht gespeichert" severity="warning" className="text-xs" />}
        </div>
        {releases.length === 0 ? (
          <span className="text-sm text-500">Noch kein Vorschlag. Beantworte die Fragen der KI oder bitte sie um einen Vorschlag.</span>
        ) : (
          <>
            {releases.map((r, index) => (
              <div key={index} className="surface-card border-1 surface-border border-round p-2 flex flex-column gap-2 text-sm" data-testid={`planning-release-${index}`}>
                <div className="flex flex-wrap gap-2 align-items-center">
                  <InputNumber
                    value={r.order}
                    onValueChange={(e) => edit((n) => { n.releases![index].order = e.value ?? r.order; })}
                    min={1}
                    max={10000}
                    aria-label="Reihenfolge"
                    inputStyle={{ width: '3.5rem' }}
                  />
                  <InputText value={r.version} onChange={(e) => edit((n) => { n.releases![index].version = e.target.value; })} placeholder="Version" aria-label="Version" style={{ width: '7rem' }} />
                  <InputText value={r.title} onChange={(e) => edit((n) => { n.releases![index].title = e.target.value; })} placeholder="Titel" aria-label="Titel" className="flex-1" />
                  {r.existing_release_id && <Tag value="bestehendes Release" severity="info" className="text-xs" />}
                </div>
                <InputText value={r.goal} onChange={(e) => edit((n) => { n.releases![index].goal = e.target.value; })} placeholder="Ziel in einem Satz" aria-label="Ziel" />
                <div className="flex flex-wrap gap-2 align-items-center">
                  <InputText
                    type="date"
                    value={r.target_date ?? ''}
                    onChange={(e) => edit((n) => { n.releases![index].target_date = e.target.value || null; })}
                    aria-label="Zieltermin"
                  />
                  <Dropdown
                    value={r.target_date_kind}
                    options={[{ label: 'weich', value: 'SOFT' }, { label: 'fix', value: 'FIXED' }]}
                    onChange={(e) => edit((n) => { n.releases![index].target_date_kind = e.value; })}
                    aria-label="Terminart"
                  />
                  {r.target_stage && <span className="text-600">Ziel-Stage: {r.target_stage}</span>}
                </div>
                <div className="text-600">
                  <span className="font-semibold">Begründung:</span> {r.rationale}
                </div>
                <ul className="list-none p-0 m-0 flex flex-column gap-1">
                  {r.task_keys.map((key) => (
                    <li key={key} className="flex flex-wrap align-items-center gap-2">
                      <span className="flex-1">
                        {key} · {titles.get(key) ?? ''}
                      </span>
                      <Dropdown
                        value={index}
                        options={targetOptions}
                        onChange={(e) => moveTask(key, e.value)}
                        aria-label={`${key} verschieben`}
                        className="text-xs"
                      />
                    </li>
                  ))}
                </ul>
              </div>
            ))}
            {openKeys.length > 0 && (
              <div className="surface-50 border-round p-2 text-sm flex flex-column gap-1" data-testid="planning-unassigned">
                <span className="font-semibold">Nicht eingeplant</span>
                {openKeys.map((key) => (
                  <div key={key} className="flex flex-wrap align-items-center gap-2">
                    <span className="flex-1">
                      {key} · {titles.get(key) ?? ''}
                    </span>
                    <Dropdown value={NONE} options={targetOptions} onChange={(e) => moveTask(key, e.value)} aria-label={`${key} einplanen`} className="text-xs" />
                  </div>
                ))}
              </div>
            )}
            {draft?.notes && <div className="text-sm text-600">Hinweise der KI: {draft.notes}</div>}
            <div className="flex flex-wrap gap-2">
              <Button type="button" size="small" outlined icon="pi pi-save" label="Änderungen speichern" disabled={busy || !dirty} onClick={() => void saveDraft()} />
              <Button type="button" size="small" icon="pi pi-check" severity="success" label="Bestätigen" disabled={busy || running} onClick={() => setConfirmOpen(true)} />
            </div>
          </>
        )}
      </div>

      <Dialog
        header="Planung bestätigen"
        visible={confirmOpen}
        style={{ width: '480px', maxWidth: '94vw' }}
        modal
        onHide={() => setConfirmOpen(false)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button type="button" text severity="secondary" label="Zurück" onClick={() => setConfirmOpen(false)} />
            <Button type="button" label="Jetzt anlegen" onClick={() => void confirm()} />
          </div>
        }
      >
        <p className="m-0 text-sm">
          {releases.filter((r) => !r.existing_release_id).length} Release(s) werden angelegt und {assigned.size} Task(s) zugeordnet – alles
          zusammen oder gar nicht. Erst damit entsteht etwas im Projekt.
        </p>
      </Dialog>
    </div>
  );
}
