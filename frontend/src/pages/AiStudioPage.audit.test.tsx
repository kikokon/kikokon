import { beforeEach, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { MemoryRouter } from 'react-router-dom';

const running = {
  run_id: 'run-1', state: 'RUNNING', waiting: false, target_name: 'src/a.py', task_id: 't-9', project_id: 'p-1', files: ['src/a.py'],
  configured: true, auditor: '', verdict: null, verdict_label: '', reason: '', risk_score: null, summary: '', findings: [], raw_response: '',
  context: null,
};
const done = {
  ...running, state: 'DONE', auditor: 'Worker (po-test)', verdict: 'APPROVED', verdict_label: 'APPROVED', risk_score: 1,
  raw_response: 'VERDICT: APPROVED',
  context: { commit: 'a'.repeat(40), files: [{ path: 'src/a.py', bytes: 10, sent_bytes: 10, complete: true, named: true }] },
};
const cut = {
  ...done, verdict: 'NOT_ASSESSABLE', verdict_label: 'Nicht prüfbar', reason: 'Nicht vollständig mitgeschickt: src/a.py.', risk_score: null,
  context: { commit: '', files: [{ path: 'src/a.py', bytes: 90000, sent_bytes: 60000, complete: false, named: true }] },
};

const apiMock = vi.hoisted(() => ({
  getProjects: vi.fn(async () => [
    { id: 'p-1', name: 'Probe', repo_path: '/repos/probe' },
    { id: 'p-2', name: 'Andere', repo_path: '/repos/andere' },
  ]),
  getTasks: vi.fn(async () => [
    { id: 't-1', title: 'Task der Probe', project_id: 'p-1' },
    { id: 't-2', title: 'Task der Anderen', project_id: 'p-2' },
  ]),
  getTask: vi.fn(async (id: string) => ({ id, title: `Titel ${id}`, snippets: [{ title: 's', snippet_type: 'CODE', code_content: `code ${id}` }] })),
  searchPromptLogs: vi.fn(async () => ({ items: [], total: 0, available_models: [], available_purposes: [] })),
  runClaudeAudit: vi.fn(),
  getClaudeAudit: vi.fn(),
  executeWorkerCli: vi.fn(async () => ({ success: true, model: 'po-test', output: 'Ich kann das nicht freigeben.' })),
  postComment: vi.fn(async (_data: Record<string, unknown>) => ({})),
  createTask: vi.fn(async (data: Record<string, unknown>) => ({ id: 't-10', title: data.title })),
}));
vi.mock('../api/client', () => ({
  api: new Proxy(apiMock as Record<string, unknown>, { get: (known, name: string) => known[name] ?? (async () => []) }),
}));
vi.mock('../context/ProjectContext', () => ({ useActiveProject: () => ({ activeProjectId: 'p-1' }) }));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: {} }) }));
vi.mock('../context/UserContext', () => ({ useUser: () => ({ currentUser: { username: 'admin-test', role: 'ADMIN' } }) }));
const notify = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notify }));

import { AiStudioPage } from './AiStudioPage';

const open = () => {
  const view = render(
    <PrimeReactProvider>
      <MemoryRouter initialEntries={['/ai-studio?tab=audit']}><AiStudioPage /></MemoryRouter>
    </PrimeReactProvider>,
  );
  const tab = screen.getByRole('button', { name: 'Audit' });
  if (!screen.queryByText('Audit-Ergebnis der Prüfinstanz')) fireEvent.click(tab);
  return view;
};

const startRepoAudit = async (target: string) => {
  const box = await screen.findByLabelText(/Direkt im Repository prüfen/);
  await waitFor(() => expect(box).toBeEnabled());
  fireEvent.click(box);
  fireEvent.change(screen.getByPlaceholderText(/InboxPage\.tsx/), { target: { value: target } });
  fireEvent.click(screen.getByRole('button', { name: /Audit durchführen/ }));
};

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  apiMock.runClaudeAudit.mockResolvedValue(running);
  apiMock.getClaudeAudit.mockResolvedValue(running);
});

it('schickt die Dateien an den Audit und setzt kein eigenes Urteil', async () => {
  open();
  await startRepoAudit('src/a.py, src/b.py');
  await waitFor(() => expect(apiMock.runClaudeAudit).toHaveBeenCalled());
  expect(apiMock.runClaudeAudit.mock.calls[0][0]).toMatchObject({ files: ['src/a.py', 'src/b.py'], project_id: 'p-1' });
  expect(apiMock.executeWorkerCli).not.toHaveBeenCalled();
  expect(await screen.findByText(/Der Audit läuft/)).toBeInTheDocument();
  expect(screen.queryByText('APPROVED')).not.toBeInTheDocument();
});

it('zeigt den Grund, wenn der Audit nicht startet', async () => {
  apiMock.runClaudeAudit.mockRejectedValue(new Error('„../x.py“ liegt außerhalb des Repos.'));
  open();
  await startRepoAudit('../x.py');
  await waitFor(() => expect(notify.error).toHaveBeenCalledWith('„../x.py“ liegt außerhalb des Repos.'));
  expect(screen.queryByText(/Der Audit läuft/)).not.toBeInTheDocument();
});

it('findet den Audit nach einem Seitenwechsel wieder', async () => {
  const view = open();
  await startRepoAudit('src/a.py');
  await screen.findByText(/Der Audit läuft/);
  view.unmount();
  apiMock.getClaudeAudit.mockResolvedValue(done);
  open();
  expect(await screen.findByText('APPROVED')).toBeInTheDocument();
  expect(apiMock.getClaudeAudit).toHaveBeenCalledWith('run-1');
  expect(screen.getByText(/vollständig, 10 Byte/)).toBeInTheDocument();
});

it('zeigt eine Kürzung und nie Grün, und Kommentar und Folgetask übernehmen das Urteil', async () => {
  window.localStorage.setItem('tw_ai_audit_run', 'run-1');
  apiMock.getClaudeAudit.mockResolvedValue(cut);
  open();
  const tag = await screen.findByText('Nicht prüfbar');
  expect(tag.closest('.p-tag')).not.toHaveClass('p-tag-success');
  expect(screen.getByText(/gekürzt, 60000 von 90000 Byte/)).toBeInTheDocument();
  expect(screen.getByText('nicht angegeben')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Als Kommentar am Task' }));
  await waitFor(() => expect(apiMock.postComment).toHaveBeenCalled());
  const comment = apiMock.postComment.mock.calls[0][0];
  expect(comment.task_id).toBe('t-9');
  expect(comment.content).toContain('Nicht prüfbar, Risiko nicht angegeben');
  expect(comment.content).toContain('Nicht vollständig mitgeschickt: src/a.py.');
  fireEvent.click(await screen.findByRole('button', { name: 'Follow-up-Task anlegen' }));
  await waitFor(() => expect(apiMock.createTask).toHaveBeenCalled());
  expect(apiMock.createTask.mock.calls[0][0].title).toBe('Audit-Befund: src/a.py');
  expect(apiMock.createTask.mock.calls[0][0].description).toContain('Nicht prüfbar');
});

const choose = async (from: string, to: string) => {
  const label = await screen.findByText(from, { selector: '.p-dropdown-label' });
  fireEvent.click(label.closest('.p-dropdown')?.querySelector('.p-dropdown-trigger') as Element);
  fireEvent.click(await screen.findByText(to, { selector: '.p-dropdown-panel *' }));
  await waitFor(() => expect(document.querySelector('.p-dropdown-panel')).toBeNull());
};

const sentAudit = async () => {
  apiMock.runClaudeAudit.mockClear();
  fireEvent.click(screen.getByRole('button', { name: /Audit durchführen/ }));
  await waitFor(() => expect(apiMock.runClaudeAudit).toHaveBeenCalled());
  return apiMock.runClaudeAudit.mock.calls[0][0];
};

it('hält Task und Projekt zusammen', async () => {
  apiMock.runClaudeAudit.mockResolvedValue(done);
  apiMock.getClaudeAudit.mockResolvedValue(done);
  open();
  await waitFor(() => expect(apiMock.getTasks).toHaveBeenCalled());
  await choose('— Manuell eingeben / Repo prüfen —', 'Task der Probe');
  await screen.findByDisplayValue('Titel t-1');
  expect(await sentAudit()).toMatchObject({ task_id: 't-1', project_id: 'p-1' });

  await choose('Probe', 'Andere');
  await waitFor(() => expect(screen.queryByDisplayValue('Titel t-1')).not.toBeInTheDocument());
  fireEvent.change(screen.getByPlaceholderText(/InboxPage\.tsx/), { target: { value: 'src/a.py' } });
  fireEvent.click(screen.getByLabelText(/Direkt im Repository prüfen/));
  const sent = await sentAudit();
  expect(sent).toMatchObject({ project_id: 'p-2', files: ['src/a.py'], code_content: '' });
  expect(sent.task_id).toBeUndefined();

  await choose('— Manuell eingeben / Repo prüfen —', 'Task der Probe');
  await screen.findByDisplayValue('Titel t-1');
  expect(await sentAudit()).toMatchObject({ task_id: 't-1', project_id: 'p-1' });
});

it('übernimmt nach einem Projektwechsel keinen spät geladenen Code des alten Tasks', async () => {
  let answer: (task: unknown) => void = () => undefined;
  apiMock.getTask.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve as typeof answer; }));
  open();
  await waitFor(() => expect(apiMock.getTasks).toHaveBeenCalled());
  await choose('— Manuell eingeben / Repo prüfen —', 'Task der Probe');
  await choose('Probe', 'Andere');
  await act(async () => answer({ id: 't-1', title: 'Titel spät', snippets: [] }));
  expect(screen.queryByDisplayValue('Titel spät')).not.toBeInTheDocument();
});
