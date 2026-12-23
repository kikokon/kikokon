import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { BacklogGroomingPanel, describeSuggestion } from './BacklogGroomingPanel';
import { api } from '../api/client';
import type { GroomingSession, GroomingSuggestion } from '../types';

const notify = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notify }));
vi.mock('./MarkdownViewer', () => ({ MarkdownViewer: ({ content }: { content: string }) => <div>{content}</div> }));
vi.mock('../api/client', () => ({
  api: {
    listGroomingSessions: vi.fn(),
    getGroomingSession: vi.fn(),
    createGroomingSession: vi.fn(),
    postGroomingMessage: vi.fn(),
    decideGroomingSuggestion: vi.fn(),
    closeGroomingSession: vi.fn(),
  },
}));

const merge: GroomingSuggestion = {
  id: 's1', kind: 'MERGE', kind_label: 'Zusammenlegen', state: 'OPEN', rationale: 'Derselbe Filter.',
  task_keys: ['TW-1', 'TW-2'], titles: { 'TW-1': 'Filter im Board', 'TW-2': 'Board filtern' }, result: '',
  keep: 'TW-1', merge: ['TW-2'],
};
const update: GroomingSuggestion = {
  id: 's2', kind: 'UPDATE', kind_label: 'Schärfen', state: 'OPEN', rationale: 'Titel war unklar.',
  task_keys: ['TW-4'], titles: { 'TW-4': 'tabelle' }, result: '', task: 'TW-4',
  changes: { title: 'Tabellenansicht für Tasks' }, before: { title: 'tabelle' },
};

const session = (over: Partial<GroomingSession> = {}): GroomingSession => ({
  id: 'g1', project_id: 'p1', application_id: null, status: 'OPEN', task_count: 12, open_suggestions: 2,
  applied_suggestions: 0, job: { status: 'DONE' }, created_by: 'morgan', created_at: '', updated_at: '',
  messages: [{ role: 'ASSISTANT', content: 'Ich sehe eine Dublette.\n\n```grooming\n{"suggestions": []}\n```', author: 'sonnet' }],
  suggestions: [merge, update],
  ...over,
});

const mount = (onTasksChanged = vi.fn()) =>
  render(<BacklogGroomingPanel projectId="p1" projectName="Threadweaver" onTasksChanged={onTasksChanged} />);

describe('BacklogGroomingPanel (TW-165)', () => {
  beforeEach(() => vi.clearAllMocks());

  it('erklärt vor dem Start, dass nur vorgeschlagen wird, und startet mit dem Hinweis', async () => {
    vi.mocked(api.listGroomingSessions).mockResolvedValue([]);
    vi.mocked(api.createGroomingSession).mockResolvedValue(session({ job: { status: 'RUNNING' }, suggestions: [], messages: [] }));
    mount();
    expect(await screen.findByText(/Gelöscht wird nie/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Hinweis an die KI/), { target: { value: ' Nur Dubletten ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Grooming starten' }));
    await waitFor(() => expect(api.createGroomingSession).toHaveBeenCalledWith({ project_id: 'p1', note: 'Nur Dubletten' }));
    expect(await screen.findByText(/Die KI sieht den Backlog durch/)).toBeInTheDocument();
  });

  it('zeigt die Vorschläge in Worten mit Begründung und Vorher/Nachher, ohne den JSON-Block', async () => {
    vi.mocked(api.listGroomingSessions).mockResolvedValue([session()]);
    vi.mocked(api.getGroomingSession).mockResolvedValue(session());
    mount();
    expect(await screen.findByText(/TW-2 „Board filtern“ in TW-1 „Filter im Board“ zusammenlegen/)).toBeInTheDocument();
    expect(screen.getByText('Begründung: Derselbe Filter.')).toBeInTheDocument();
    expect(screen.getByText('Tabellenansicht für Tasks')).toBeInTheDocument();
    expect(screen.getByText('tabelle')).toHaveClass('line-through');
    expect(screen.getByText('Ich sehe eine Dublette.')).toBeInTheDocument();
    expect(screen.queryByText(/```grooming/)).not.toBeInTheDocument();
  });

  it('übernimmt genau einen Vorschlag, meldet das Ergebnis und lädt die Tasks neu', async () => {
    vi.mocked(api.listGroomingSessions).mockResolvedValue([session()]);
    vi.mocked(api.getGroomingSession).mockResolvedValue(session());
    vi.mocked(api.decideGroomingSuggestion).mockResolvedValue(
      session({ applied_suggestions: 1, suggestions: [{ ...merge, state: 'APPLIED', result: 'TW-2 in TW-1 zusammengelegt.' }, update] }),
    );
    const onTasksChanged = vi.fn();
    mount(onTasksChanged);
    const item = await screen.findByTestId('suggestion-MERGE');
    fireEvent.click(item.querySelector('button') as HTMLButtonElement);
    await waitFor(() => expect(api.decideGroomingSuggestion).toHaveBeenCalledWith('g1', 's1', 'apply'));
    await waitFor(() => expect(notify.success).toHaveBeenCalledWith('TW-2 in TW-1 zusammengelegt.'));
    expect(onTasksChanged).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('suggestion-MERGE')).not.toBeInTheDocument();
    expect(screen.getByTestId('suggestion-UPDATE')).toBeInTheDocument();
    expect(screen.getByText('Entschieden (1)')).toBeInTheDocument();
  });

  it('zeigt am Vorschlag, warum er nicht mehr passt, und lehnt ohne Nachladen ab', async () => {
    vi.mocked(api.listGroomingSessions).mockResolvedValue([session()]);
    vi.mocked(api.getGroomingSession).mockResolvedValue(session());
    const reason = 'TW-2 (In Bearbeitung) ist nicht mehr im offenen Backlog und wird deshalb nicht zusammengelegt.';
    vi.mocked(api.decideGroomingSuggestion).mockResolvedValueOnce(
      session({ error: reason, suggestions: [{ ...merge, state: 'FAILED', result: reason }, update] }),
    );
    const onTasksChanged = vi.fn();
    mount(onTasksChanged);
    fireEvent.click((await screen.findByTestId('suggestion-MERGE')).querySelector('button') as HTMLButtonElement);
    await waitFor(() => expect(notify.warn).toHaveBeenCalledWith(reason));
    expect(screen.getByText('passt nicht mehr')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Erneut versuchen' })).toBeInTheDocument();

    vi.mocked(api.decideGroomingSuggestion).mockResolvedValueOnce(
      session({ suggestions: [{ ...merge, state: 'REJECTED', result: 'Abgelehnt.' }, update] }),
    );
    onTasksChanged.mockClear();
    const buttons = screen.getByTestId('suggestion-MERGE').querySelectorAll('button');
    fireEvent.click(buttons[1]);
    await waitFor(() => expect(api.decideGroomingSuggestion).toHaveBeenLastCalledWith('g1', 's1', 'reject'));
    await waitFor(() => expect(screen.queryByTestId('suggestion-MERGE')).not.toBeInTheDocument());
    expect(onTasksChanged).not.toHaveBeenCalled();
  });

  it('beschreibt jede Art von Vorschlag ohne Kürzel', () => {
    expect(describeSuggestion({ ...merge, kind: 'CLOSE', task: 'TW-3', titles: { 'TW-3': 'Alter Export' } })).toBe(
      'TW-3 „Alter Export“ verwerfen (Status „Verworfen“, lässt sich zurücknehmen).',
    );
    expect(describeSuggestion({ ...merge, kind: 'LINK', source: 'TW-1', target: 'TW-2', relation: 'BLOCKS' })).toBe(
      'TW-1 „Filter im Board“ blockiert TW-2 „Board filtern“.',
    );
    expect(describeSuggestion({ ...merge, kind: 'THREAD', tasks: ['TW-1'], thread: 'TH-3', thread_title: 'Board' })).toBe(
      'TW-1 „Filter im Board“ dem Thread TH-3 „Board“ zuordnen.',
    );
    expect(describeSuggestion(update)).toBe('TW-4 „tabelle“ schärfen: Titel ändern.');
  });
});
