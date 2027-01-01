import { beforeEach, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

const mocks = vi.hoisted(() => ({
  createTask: vi.fn(),
  updateTask: vi.fn(),
  uploadAttachment: vi.fn(),
  getTasks: vi.fn(),
  getTaskLinks: vi.fn(),
  notify: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() },
}));
vi.mock('../api/client', () => ({
  api: new Proxy({}, {
    get: (_t, key: string) => {
      if (key in mocks) return mocks[key as keyof typeof mocks];
      if (key === 'getBurndownStats') return () => Promise.resolve(null);
      if (key === 'getIncidents') return () => Promise.resolve({ items: [], total: 0 });
      return () => Promise.resolve([]);
    },
  }),
}));
vi.mock('../context/ProjectContext', () => ({ useActiveProject: () => ({ activeProjectId: null, setActiveProjectId: vi.fn() }) }));
vi.mock('../context/ReleaseGateContext', () => ({ useReleaseGate: () => (_ctx: unknown, run: (id?: string) => unknown) => run() }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => mocks.notify }));
vi.mock('../context/UserContext', () => ({ useUser: () => ({ currentUser: { id: 1, username: 'po', display_name: 'PO', role: 'PRODUCT_OWNER' } }) }));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: {} }) }));
vi.mock('../components/BurndownWidget', () => ({ BurndownWidget: () => null }));
vi.mock('../components/RepoHealthBanner', () => ({ RepoHealthBanner: () => null }));
vi.mock('../components/CommentStream', () => ({ CommentStream: () => null }));
vi.mock('../components/PublicRoadmapPanel', () => ({ PublicRoadmapPanel: () => null }));

import { TaskDialog } from '../components/TaskDialog';
import { TasksPage } from './TasksPage';

const image = (name: string) => new File(['x'], name, { type: 'image/png' });
const saved = {
  id: 't-1', task_key: 'TW-1', title: 'Mit Bildern', description: '', status: 'TODO', ui_phase: '', priority: 'MEDIUM', category: 'GENERAL',
  required_skill: 'none', tags: [], story_points: 1, created_at: '2026-12-31T00:00:00Z', updated_at: '2026-12-31T00:00:00Z',
};
const uploads = () => mocks.uploadAttachment.mock.calls.map(([file, target]) => [file.name, target.task_id]);

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.clearAllMocks();
  mocks.getTasks.mockResolvedValue([]);
  mocks.getTaskLinks.mockResolvedValue([]);
  mocks.createTask.mockResolvedValue(saved);
  mocks.updateTask.mockResolvedValue(saved);
});

function pasteImage() {
  const event = new Event('paste', { bubbles: true, cancelable: true });
  Object.assign(event, { clipboardData: { items: [{ type: 'image/png', getAsFile: () => image('x.png') }] } });
  act(() => { window.dispatchEvent(event); });
}

async function newTaskWithImages() {
  render(<MemoryRouter initialEntries={['/tasks']}><TasksPage /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button', { name: 'Neuer Task' }));
  await waitFor(() => expect(document.querySelector('#title')).not.toBeNull());
  fireEvent.change(document.querySelector('#title') as HTMLInputElement, { target: { value: 'Mit Bildern' } });
  fireEvent.change(document.querySelector('.p-dialog input[type="file"]') as HTMLInputElement, {
    target: { files: [image('eins.png'), image('zwei.png'), image('drei.png')] },
  });
  await screen.findByText('drei.png');
}

it('behält nach einem blockierten Upload die übrigen Bilder und legt den Task nicht doppelt an (TW-848)', async () => {
  await newTaskWithImages();

  mocks.uploadAttachment.mockResolvedValueOnce({}).mockRejectedValueOnce(new Error('Die Anfrage wurde blockiert'));
  fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
  await waitFor(() => expect(mocks.notify.error).toHaveBeenCalledWith(expect.stringMatching(/TW-1 gespeichert.*noch im Dialog.*blockiert/)));
  expect(uploads()).toEqual([['eins.png', 't-1'], ['zwei.png', 't-1']]);
  await waitFor(() => expect(screen.queryByText('eins.png')).toBeNull());
  expect(screen.getByText('zwei.png')).toBeInTheDocument();
  expect(screen.getByText('drei.png')).toBeInTheDocument();

  mocks.uploadAttachment.mockClear().mockResolvedValue({});
  fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
  await waitFor(() => expect(document.querySelector('#title')).toBeNull());
  expect(uploads()).toEqual([['zwei.png', 't-1'], ['drei.png', 't-1']]);
  expect(mocks.createTask).toHaveBeenCalledTimes(1);
  expect(mocks.updateTask).toHaveBeenCalledWith('t-1', expect.objectContaining({ title: 'Mit Bildern' }));
});

it('lässt sich während des Speicherns weder schließen noch ein zweites Mal speichern', async () => {
  await newTaskWithImages();
  let fail: (reason: Error) => void = () => {};
  mocks.uploadAttachment.mockImplementationOnce(() => new Promise((_done, reject) => { fail = reject; }));
  const save = () => screen.getByRole('button', { name: /Speichern/ });
  fireEvent.click(save());
  await waitFor(() => expect(mocks.uploadAttachment).toHaveBeenCalledTimes(1));
  expect(save()).toBeDisabled();
  fireEvent.click(save());
  expect(screen.getByRole('button', { name: 'Abbrechen' })).toBeDisabled();
  fireEvent.click(document.querySelector('.p-dialog-header-close') as HTMLButtonElement);
  await act(async () => { await new Promise((done) => { setTimeout(done, 400); }); }); // Beim Schließen bliebe der Dialog kurz sichtbar
  expect(document.querySelector('#title')).not.toBeNull();
  // Auch keine neuen Eingaben: Nach dem Speichern zeigt der Dialog den gespeicherten Stand
  expect(document.querySelector('.p-dialog-content')).toHaveAttribute('inert');
  pasteImage();
  expect(screen.getByText(/Bilder \(3\)/)).toBeInTheDocument();

  await act(async () => fail(new Error('blockiert')));
  await waitFor(() => expect(save()).toBeEnabled());
  expect(document.querySelector('.p-dialog-content')).not.toHaveAttribute('inert');
  expect(screen.getByText('eins.png')).toBeInTheDocument();
  expect(mocks.createTask).toHaveBeenCalledTimes(1);
  expect(mocks.uploadAttachment).toHaveBeenCalledTimes(1);
});

it('gibt nicht hochgeladene Bilder nie an einen anderen Task weiter', async () => {
  const other = { ...saved, id: 't-2', task_key: 'TW-2', title: 'Anderer Task' };
  mocks.getTasks.mockResolvedValue([saved, other]);
  mocks.getTaskLinks.mockResolvedValue([{
    id: 'l-1', direction: 'OUTGOING', link_type: 'RELATES', relation_label: 'hängt zusammen mit',
    related_task_id: 't-2', related_task_title: 'Anderer Task', related_task_status: 'TODO',
  }]);
  await newTaskWithImages();
  mocks.uploadAttachment.mockRejectedValueOnce(new Error('blockiert'));
  fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
  const jump = await screen.findByTitle('Diesen Task öffnen');
  await waitFor(() => expect(screen.getByRole('button', { name: 'Speichern' })).toBeEnabled());

  fireEvent.click(jump);
  expect(mocks.notify.warn).toHaveBeenCalledWith(expect.stringContaining('Bilder'));
  mocks.uploadAttachment.mockClear().mockResolvedValue({});
  fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
  await waitFor(() => expect(uploads()).toEqual([['eins.png', 't-1'], ['zwei.png', 't-1'], ['drei.png', 't-1']]));
});

it('verwirft nicht hochgeladene Bilder, wenn die Seite einen anderen Task zeigt', async () => {
  const onSave = vi.fn().mockResolvedValue({ taskId: 't-1', unsentFiles: [image('eins.png')] });
  const dialog = (id: string) => <MemoryRouter><TaskDialog visible onHide={vi.fn()} onSave={onSave} task={{ ...saved, id } as any} /></MemoryRouter>;
  const { rerender } = render(dialog('t-1'));
  fireEvent.click(await screen.findByRole('button', { name: 'Speichern' }));
  expect(await screen.findByText('eins.png')).toBeInTheDocument();
  rerender(dialog('t-2'));
  await waitFor(() => expect(screen.queryByText('eins.png')).toBeNull());
});

it('verwirft sie auch, wenn der Task schon vor dem Ende des Speicherns gewechselt hat', async () => {
  let finish: (result: unknown) => void = () => {};
  const onSave = vi.fn().mockImplementationOnce(() => new Promise((done) => { finish = done; })).mockResolvedValue(true);
  const dialog = (id: string) => <MemoryRouter><TaskDialog visible onHide={vi.fn()} onSave={onSave} task={{ ...saved, id } as any} /></MemoryRouter>;
  const { rerender } = render(dialog('t-1'));
  fireEvent.click(await screen.findByRole('button', { name: 'Speichern' }));
  rerender(dialog('t-2'));
  await act(async () => finish({ taskId: 't-1', unsentFiles: [image('eins.png')] }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Speichern' })).toBeEnabled());
  expect(screen.queryByText('eins.png')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
  await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2));
  expect(onSave.mock.calls[1][1]).toEqual([]);
});

it('behält ein Bild an einem vorhandenen Task, „Speichern“ versucht es erneut (TW-863)', async () => {
  const onSave = vi.fn().mockResolvedValue(true);
  const dialog = (id: string) => <MemoryRouter><TaskDialog visible onHide={vi.fn()} onSave={onSave} task={{ ...saved, id } as any} /></MemoryRouter>;
  const { rerender } = render(dialog('t-1'));
  await screen.findByRole('button', { name: 'Speichern' });
  mocks.uploadAttachment.mockResolvedValueOnce({}).mockRejectedValueOnce(new Error('blockiert'));
  const pick = () => fireEvent.change(document.querySelector('.p-dialog input[type="file"]') as HTMLInputElement, {
    target: { files: [image('eins.png'), image('zwei.png')] },
  });
  pick();
  expect(await screen.findByText('zwei.png')).toBeInTheDocument();
  expect(screen.queryByText('eins.png')).toBeNull();
  await waitFor(() => expect(screen.getByRole('button', { name: 'Speichern' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
  await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
  expect(onSave.mock.calls[0][1].map((file: File) => file.name)).toEqual(['zwei.png']);

  // An einem anderen Task haben die Bilder nichts verloren
  mocks.uploadAttachment.mockRejectedValue(new Error('blockiert'));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Speichern' })).toBeEnabled());
  pick();
  await screen.findByText('eins.png');
  rerender(dialog('t-2'));
  await waitFor(() => expect(screen.queryByText('eins.png')).toBeNull());
});

it('sperrt „Speichern“, solange ein Bild noch hochlädt, und behält es nach einem Fehler (TW-863)', async () => {
  const onSave = vi.fn().mockResolvedValue(true);
  const onSelectTask = vi.fn();
  mocks.getTaskLinks.mockResolvedValue([{
    id: 'l-1', direction: 'OUTGOING', link_type: 'RELATES', relation_label: 'hängt zusammen mit',
    related_task_id: 't-2', related_task_title: 'Anderer Task', related_task_status: 'TODO',
  }]);
  mocks.getTasks.mockResolvedValue([saved, { ...saved, id: 't-2', title: 'Anderer Task' }]);
  render(<MemoryRouter><TaskDialog visible onHide={vi.fn()} onSave={onSave} onSelectTask={onSelectTask} task={saved as any} /></MemoryRouter>);
  const jump = await screen.findByTitle('Diesen Task öffnen');
  const save = () => screen.getByRole('button', { name: 'Speichern' });
  const fails: ((reason: Error) => void)[] = [];
  mocks.uploadAttachment.mockImplementation(() => new Promise((_done, reject) => { fails.push(reject); }));

  // Zwei Bilder kurz nacheinander: Erst wenn beide fertig sind, geht es weiter
  pasteImage();
  pasteImage();
  await waitFor(() => expect(save()).toBeDisabled());
  fireEvent.submit(document.querySelector('.p-dialog form') ?? save());
  fireEvent.click(jump);
  expect(onSelectTask).not.toHaveBeenCalled();
  await act(async () => fails[0](new Error('blockiert')));
  expect(save()).toBeDisabled();
  await act(async () => fails[1](new Error('blockiert')));
  await waitFor(() => expect(save()).toBeEnabled());
  expect(onSave).not.toHaveBeenCalled();
  expect(screen.getByText(/Bilder \(2\)/)).toBeInTheDocument();

  // Dasselbe beim erneuten Versuch
  fireEvent.click(screen.getAllByTitle('Erneut hochladen')[0]);
  await waitFor(() => expect(save()).toBeDisabled());
  await act(async () => fails[2](new Error('blockiert')));
  await waitFor(() => expect(save()).toBeEnabled());
  fireEvent.click(save());
  await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
  expect(onSave.mock.calls[0][1]).toHaveLength(2);
});
