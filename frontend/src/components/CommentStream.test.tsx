import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';

const apiMock = vi.hoisted(() => ({
  getComments: vi.fn(),
  getTeamUsers: vi.fn(),
  getMentionAgents: vi.fn(),
  postComment: vi.fn(),
  updateComment: vi.fn(),
  retryCommentAi: vi.fn(),
  getApplications: vi.fn(),
  getProjects: vi.fn(),
  updateTask: vi.fn(),
  createTask: vi.fn(),
  createTaskLink: vi.fn(),
}));

const notifyMock = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
  warn: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({
    currentUser: { id: 1, username: 'morgan', display_name: 'Morgan', role: 'PRODUCT_OWNER', avatar_color: '#6142C4' },
    users: [],
  }),
}));

import { CommentStream, extractCommentActions, isAiFailureComment } from './CommentStream';

describe('CommentStream Retry & 1-Klick-Aktionen', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getTeamUsers.mockResolvedValue([]);
    apiMock.getMentionAgents.mockResolvedValue([{ handle: 'antigravity', label: 'Antigravity CLI', icon: 'pi pi-bolt' }]);
    apiMock.getApplications.mockResolvedValue([
      { id: 'app-inventar', name: 'infra-inventar', git_url: 'http://192.0.2.221:3030/team/infra-inventar.git' },
    ]);
    apiMock.getProjects.mockResolvedValue([{ id: 'proj-tw', name: 'KIKokon' }]);
    apiMock.retryCommentAi.mockResolvedValue({ success: true, source_comment_id: 'c-user', mentions: ['antigravity'] });
    apiMock.updateTask.mockResolvedValue({ id: 'task-147' });
    apiMock.createTask.mockResolvedValue({ id: 'task-152', task_key: 'TW-152', title: 'Folgetask' });
    apiMock.createTaskLink.mockResolvedValue({});
  });

  it('TW-561: der Aktualisieren-Knopf im Kopf hat einen zugänglichen Namen', async () => {
    apiMock.getComments.mockResolvedValue([]);
    render(
      <PrimeReactProvider>
        <CommentStream taskId="task-147" currentProjectId="proj-ger" />
      </PrimeReactProvider>
    );
    expect(await screen.findByRole('button', { name: 'Kommentare aktualisieren' })).toHaveClass('p-button-icon-only');
  });

  it('TW-563: Erwähnungs-Chips nutzen die mobile 44-px-Trefferfläche', async () => {
    apiMock.getComments.mockResolvedValue([]);
    apiMock.getTeamUsers.mockResolvedValue([{ username: 'morgan', display_name: 'Morgan' }]);
    render(
      <PrimeReactProvider>
        <CommentStream taskId="task-147" currentProjectId="proj-ger" />
      </PrimeReactProvider>
    );
    expect(await screen.findByRole('button', { name: '@morgan' })).toHaveClass('tw-touch-target');
    expect(await screen.findByRole('button', { name: /@antigravity/ })).toHaveClass('tw-touch-target');
  });

  it('erkennt fehlgeschlagene KI-Kommentare und parst ```actions JSON-Blöcke', () => {
    expect(
      isAiFailureComment({
        id: '1',
        author_name: 'Antigravity CLI',
        is_ai_agent: true,
        agent_name: 'Antigravity CLI',
        content: '⚠️ **Antigravity CLI konnte nicht antworten:** Timeout',
        mentioned_usernames: [],
        created_at: '2026-12-06T08:00:00Z',
      })
    ).toBe(true);

    const actions = extractCommentActions(
      'Vorschlag:\n```actions\n[{"type":"set_task_application","label":"Auf infra-inventar setzen","application_name":"infra-inventar"}]\n```'
    );
    expect(actions).toHaveLength(1);
    expect(actions[0].type).toBe('set_task_application');
    expect(actions[0].application_name).toBe('infra-inventar');
  });

  it('bietet bei fehlgeschlagener KI-Antwort „Erneut versuchen“ an und führt 1-Klick-Aktionen aus', async () => {
    apiMock.getComments.mockResolvedValue([
      {
        id: 'c-fail',
        author_name: 'Ollama Local AI (Worker Fallback)',
        is_ai_agent: true,
        agent_name: 'Ollama Local AI (Worker Fallback)',
        content: '[SIMULIERTER FALLBACK - Ollama offline: Verbindung fehlgeschlagen]',
        mentioned_usernames: ['morgan'],
        created_at: '2026-12-06T08:10:00Z',
      },
      {
        id: 'c-actions',
        author_name: 'Antigravity CLI (Worker)',
        is_ai_agent: true,
        agent_name: 'Antigravity CLI (Worker)',
        content:
          'Hier sind die Aktionen:\n```actions\n[\n' +
          '  {"type":"set_task_application","label":"Ziel-Anwendung auf infra-inventar setzen","application_name":"infra-inventar"},\n' +
          '  {"type":"create_task","label":"Folgetask anlegen","title":"Ziel-Anwendung wählbar machen","project_name":"KIKokon","priority":"MEDIUM","task_kind":"PRUEFUNG"},\n' +
          '  {"type":"update_task_status","label":"Diesen Task auf Verworfen setzen","status":"WONT_DO"}\n' +
          ']\n```',
        mentioned_usernames: ['morgan'],
        created_at: '2026-12-06T08:12:00Z',
      },
    ]);

    render(
      <PrimeReactProvider>
        <CommentStream taskId="task-147" currentProjectId="proj-ger" />
      </PrimeReactProvider>
    );

    const retryBtn = await screen.findByRole('button', { name: 'Erneut versuchen' });
    fireEvent.click(retryBtn);
    await waitFor(() => {
      expect(apiMock.retryCommentAi).toHaveBeenCalledWith('c-fail');
    });

    fireEvent.click(screen.getByRole('button', { name: 'Ziel-Anwendung auf infra-inventar setzen' }));
    await waitFor(() => {
      expect(apiMock.updateTask).toHaveBeenCalledWith('task-147', { application_id: 'app-inventar' });
    });

    fireEvent.click(screen.getByRole('button', { name: 'Folgetask anlegen' }));
    await waitFor(() => {
      expect(apiMock.createTask).toHaveBeenCalledWith({
        title: 'Ziel-Anwendung wählbar machen',
        task_kind: 'PRUEFUNG',
        description: '',
        priority: 'MEDIUM',
        status: 'TODO',
        project_id: 'proj-tw',
        application_id: null,
      });
      expect(apiMock.createTaskLink).toHaveBeenCalledWith('task-147', 'task-152', 'RELATES_TO');
    });

    fireEvent.click(screen.getByRole('button', { name: 'Diesen Task auf Verworfen setzen' }));
    await waitFor(() => {
      expect(apiMock.updateTask).toHaveBeenCalledWith('task-147', { status: 'WONT_DO' });
    });
  });
});

describe('CommentStream Art des Kommentars', () => {
  const base = { is_ai_agent: false, agent_name: '', mentioned_usernames: [], created_at: '2026-12-07T08:00:00Z' };

  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getTeamUsers.mockResolvedValue([]);
    apiMock.getMentionAgents.mockResolvedValue([]);
    apiMock.getComments.mockResolvedValue([
      { ...base, id: 'c-hint', author_name: 'Morgan', content: 'Feld umbenennen', kind: 'HINWEIS' },
      { ...base, id: 'c-order', author_name: 'Morgan', content: 'Zuerst die Migration', kind: 'ANWEISUNG' },
      { ...base, id: 'c-pre', author_name: 'Claude Code CLI', is_ai_agent: true, content: 'Befund: nur lesen', kind: 'VORPRUEFUNG' },
    ]);
    apiMock.postComment.mockResolvedValue({ id: 'c-new' });
  });

  /** Wählt einen Eintrag im geöffneten Dropdown (die Liste hängt außerhalb der Komponente am body). */
  const pick = async (label: string) => {
    const panel = await waitFor(() => {
      const found = document.querySelector('.p-dropdown-panel');
      if (!found) throw new Error('Dropdown ist nicht offen');
      return found as HTMLElement;
    });
    fireEvent.click(within(panel).getByText(label));
  };

  const renderStream = () =>
    render(
      <PrimeReactProvider>
        <CommentStream taskId="task-1" />
      </PrimeReactProvider>
    );

  it('kennzeichnet Anweisung und Vorprüfung, einen Hinweis nicht', async () => {
    renderStream();
    expect((await screen.findByTestId('comment-kind-c-order')).textContent).toBe('Anweisung');
    expect(screen.getByTestId('comment-kind-c-pre').textContent).toContain('kein Auftrag');
    expect(screen.queryByTestId('comment-kind-c-hint')).toBeNull();
  });

  it('sendet ohne Auswahl keine Art und mit Auswahl die gewählte', async () => {
    const { container } = renderStream();
    await screen.findByTestId('comment-kind-c-order');
    const textarea = container.querySelector('form textarea') as HTMLTextAreaElement;

    const sendBtn = screen.getByRole('button', { name: 'Senden' });
    fireEvent.change(textarea, { target: { value: 'Erster Kommentar' } });
    fireEvent.click(sendBtn);
    await waitFor(() => expect(apiMock.postComment).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(textarea.value).toBe(''));
    expect(apiMock.postComment.mock.calls[0][0]).not.toHaveProperty('kind');

    fireEvent.click(screen.getByTestId('comment-kind').querySelector('.p-dropdown-trigger') as Element);
    await pick('Anweisung');
    fireEvent.change(textarea, { target: { value: 'Das ist ein Auftrag' } });
    await waitFor(() => expect(sendBtn).toBeEnabled());
    fireEvent.click(sendBtn);
    await waitFor(() => expect(apiMock.postComment).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(textarea.value).toBe(''));
    expect(apiMock.postComment.mock.calls[1][0].kind).toBe('ANWEISUNG');
  });

  it('ändert die Art beim Bearbeiten', async () => {
    apiMock.updateComment.mockResolvedValue({ ...base, id: 'c-hint', author_name: 'Morgan', content: 'Feld umbenennen', kind: 'VORPRUEFUNG' });
    const { container } = renderStream();
    await screen.findByTestId('comment-kind-c-order');
    fireEvent.click(container.querySelectorAll('button .pi-pencil')[0].closest('button') as Element);
    fireEvent.click(screen.getByTestId('comment-edit-kind').querySelector('.p-dropdown-trigger') as Element);
    await pick('Vorprüfung');
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
    await waitFor(() => expect(apiMock.updateComment).toHaveBeenCalledWith('c-hint', 'Feld umbenennen', 'VORPRUEFUNG'));
    expect((await screen.findByTestId('comment-kind-c-hint')).textContent).toContain('Vorprüfung');
  });

  it('bietet in einem Thread ohne Task keine Art an', async () => {
    apiMock.getComments.mockResolvedValue([]);
    render(
      <PrimeReactProvider>
        <CommentStream threadId="thread-1" />
      </PrimeReactProvider>
    );
    await waitFor(() => expect(apiMock.getComments).toHaveBeenCalled());
    expect(screen.queryByTestId('comment-kind')).toBeNull();
  });
});
