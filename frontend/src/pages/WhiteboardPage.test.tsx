import React, { useImperativeHandle } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import { ApiError } from '../api/client';
import type { Whiteboard } from '../types';
import type { WhiteboardEditorHandle } from '../components/WhiteboardEditor';
import type { SelectionItem, WhiteboardScene } from '../utils/whiteboard';

const BOARD: Whiteboard = {
  id: 'b-1',
  project_id: 'proj-1',
  release_id: 'rel-1',
  release_version: '1.4.0',
  thread_id: 'th-1',
  thread_title: 'Board',
  title: 'Ablauf Bestellung',
  version: 3,
  size_bytes: 2048,
  element_count: 2,
  created_by: 'morgan',
  updated_by: 'anna',
  created_at: '2026-12-08T10:00:00Z',
  updated_at: '2026-12-08T11:00:00Z',
};
const SCENE: WhiteboardScene = { elements: [{ id: 'box', type: 'rectangle' }], appState: {}, files: {} };

const editor = vi.hoisted(() => ({
  selection: [] as SelectionItem[],
  setLinks: vi.fn(),
  markSaved: vi.fn(),
  setDirty: (_dirty: boolean) => {},
  mounts: 0,
}));
const apiMock = vi.hoisted(() => ({
  listWhiteboards: vi.fn(),
  getWhiteboardScene: vi.fn(),
  saveWhiteboardScene: vi.fn(),
  createWhiteboard: vi.fn(),
  updateWhiteboard: vi.fn(),
  deleteWhiteboard: vi.fn(),
  getProjectReleases: vi.fn(),
  getThreads: vi.fn(),
  getTasks: vi.fn(),
  createTask: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ error: vi.fn(), warn: vi.fn(), info: vi.fn(), success: vi.fn() }));

vi.mock('../api/client', async (original) => ({ ...(await original<typeof import('../api/client')>()), api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({ projects: [{ id: 'proj-1', name: 'KIKokon' }], activeProjectId: 'proj-1' }),
}));
// Die echte Zeichenfläche braucht ein Canvas; hier steht ein Stellvertreter mit derselben Schnittstelle.
vi.mock('../components/WhiteboardEditor', () => ({
  default: ({ scene, onDirtyChange, ref }: { scene: WhiteboardScene; onDirtyChange: (d: boolean) => void; ref?: React.Ref<WhiteboardEditorHandle> }) => {
    editor.setDirty = onDirtyChange;
    React.useEffect(() => {
      editor.mounts += 1;
    }, []);
    useImperativeHandle(ref, () => ({
      getScene: () => scene,
      getSelection: () => editor.selection,
      setLinks: editor.setLinks,
      markSaved: () => {
        editor.markSaved();
        onDirtyChange(false);
      },
    }));
    return <div data-testid="editor">{scene.elements.length} Elemente</div>;
  },
}));

import { WhiteboardPage } from './WhiteboardPage';
import { setBasePath } from '../utils/basePath.testutil';

function renderPage(path = '/whiteboards?board=b-1') {
  return render(
    <PrimeReactProvider>
      <MemoryRouter initialEntries={[path]}>
        <WhiteboardPage />
      </MemoryRouter>
    </PrimeReactProvider>,
  );
}

async function openBoard() {
  renderPage();
  await screen.findByTestId('editor');
}

describe('WhiteboardPage (/whiteboards)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    editor.selection = [];
    editor.mounts = 0;
    apiMock.listWhiteboards.mockResolvedValue([BOARD]);
    apiMock.getWhiteboardScene.mockResolvedValue({ id: 'b-1', version: 3, scene: SCENE });
    apiMock.saveWhiteboardScene.mockResolvedValue({ ...BOARD, version: 4, updated_by: 'morgan' });
    apiMock.getProjectReleases.mockResolvedValue([{ id: 'rel-1', version: '1.4.0', title: 'Winter' }]);
    apiMock.getThreads.mockResolvedValue([{ id: 'th-1', title: 'Board' }]);
    apiMock.getTasks.mockResolvedValue([{ id: 't-1', task_key: 'TW-12', title: 'Filter im Board' }]);
  });

  // Muss der erste Test sein, der ein Board öffnet: Die Zeichenfläche wird je Datei nur einmal geladen.
  it('lädt die Schriften der Zeichenfläche aus dem Unterpfad (TW-846)', async () => {
    setBasePath('/org.example.kikokon-t');
    try {
      await openBoard();
      expect((window as { EXCALIDRAW_ASSET_PATH?: string }).EXCALIDRAW_ASSET_PATH).toBe('/org.example.kikokon-t/excalidraw-assets/');
    } finally {
      setBasePath('');
    }
  });

  it('erklärt ohne geöffnetes Whiteboard, wofür die Seite da ist, und lädt keine Zeichenfläche', async () => {
    renderPage('/whiteboards');
    expect(await screen.findByText(/freie Zeichenfläche für die Runde am Bildschirm/)).toBeInTheDocument();
    expect(screen.queryByTestId('editor')).not.toBeInTheDocument();
    expect(apiMock.listWhiteboards).toHaveBeenCalledWith('proj-1');
    expect(apiMock.getWhiteboardScene).not.toHaveBeenCalled();
  });

  it('öffnet ein Whiteboard aus der Adresse und zeigt, wohin es gehört und wer zuletzt gespeichert hat', async () => {
    await openBoard();
    expect(screen.getByText(/KIKokon · Release 1\.4\.0 · Board · zuletzt gespeichert .* von anna/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Gespeichert' })).toBeDisabled();
  });

  it('speichert ausdrücklich mit der geladenen Version', async () => {
    await openBoard();
    editor.setDirty(true);
    const button = await screen.findByRole('button', { name: 'Speichern' });
    expect(screen.getByText(/ungespeicherte Änderungen/)).toBeInTheDocument();
    fireEvent.click(button);
    await waitFor(() => expect(apiMock.saveWhiteboardScene).toHaveBeenCalledWith('b-1', SCENE, 3));
    await waitFor(() => expect(editor.markSaved).toHaveBeenCalled());
    expect(await screen.findByRole('button', { name: 'Gespeichert' })).toBeDisabled();
    expect(notifyMock.success).toHaveBeenCalledWith(expect.stringContaining('Gespeichert'));
  });

  it('überschreibt bei einem Konflikt nichts von selbst, sondern lässt wählen', async () => {
    apiMock.saveWhiteboardScene.mockRejectedValueOnce(new ApiError(409, 'Dieses Whiteboard wurde inzwischen von anna gespeichert.', 'whiteboard_conflict'));
    await openBoard();
    editor.setDirty(true);
    fireEvent.click(await screen.findByRole('button', { name: 'Speichern' }));
    expect(await screen.findByText(/inzwischen von anna gespeichert/)).toBeInTheDocument();
    expect(notifyMock.error).not.toHaveBeenCalled();

    apiMock.getWhiteboardScene.mockResolvedValueOnce({ id: 'b-1', version: 7, scene: SCENE });
    fireEvent.click(screen.getByRole('button', { name: 'Mit meinem Stand überschreiben' }));
    await waitFor(() => expect(apiMock.saveWhiteboardScene).toHaveBeenLastCalledWith('b-1', SCENE, 7));
    await waitFor(() => expect(screen.queryByText(/inzwischen von anna gespeichert/)).not.toBeInTheDocument());
  });

  it('lädt bei einem Konflikt auf Wunsch den Stand vom Server und baut die Fläche neu auf', async () => {
    apiMock.saveWhiteboardScene.mockRejectedValueOnce(new ApiError(409, 'Konflikt mit anna.', 'whiteboard_conflict'));
    await openBoard();
    editor.setDirty(true);
    fireEvent.click(await screen.findByRole('button', { name: 'Speichern' }));
    fireEvent.click(await screen.findByRole('button', { name: /Stand vom Server laden/ }));
    await waitFor(() => expect(editor.mounts).toBe(2));
    expect(screen.queryByText('Konflikt mit anna.')).not.toBeInTheDocument();
  });

  it('verknüpft die Auswahl mit einem Task und verlangt vorher eine Auswahl', async () => {
    await openBoard();
    fireEvent.click(screen.getByRole('button', { name: 'Auswahl mit Task verknüpfen' }));
    expect(notifyMock.info).toHaveBeenCalledWith(expect.stringContaining('zuerst in der Zeichnung'));
    expect(apiMock.getTasks).not.toHaveBeenCalled();

    editor.selection = [{ id: 'box', text: 'Filter', link: '/tasks?task=t-1' }];
    fireEvent.click(screen.getByRole('button', { name: 'Auswahl mit Task verknüpfen' }));
    expect(await screen.findByText(/1 Element ausgewählt: „Filter“/)).toBeInTheDocument();
    await waitFor(() => expect(apiMock.getTasks).toHaveBeenCalledWith({ project_id: 'proj-1', limit: 1000 }));
    // Die bestehende Verknüpfung ist vorausgewählt
    fireEvent.click(await screen.findByRole('button', { name: 'Verknüpfen' }));
    expect(editor.setLinks).toHaveBeenCalledWith({ box: '/tasks?task=t-1' });
  });

  it('entfernt eine Verknüpfung', async () => {
    await openBoard();
    editor.selection = [{ id: 'box', text: '', link: '/tasks?task=t-1' }];
    fireEvent.click(screen.getByRole('button', { name: 'Auswahl mit Task verknüpfen' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Verknüpfung entfernen' }));
    expect(editor.setLinks).toHaveBeenCalledWith({ box: '' });
  });

  it('legt aus beschrifteten Elementen Tasks an, verknüpft sie und speichert', async () => {
    apiMock.createTask.mockImplementation(async (data: { title: string }) => ({ id: `neu-${data.title}`, title: data.title }));
    await openBoard();
    editor.selection = [
      { id: 'a', text: 'Export bauen', link: '' },
      { id: 'b', text: '', link: '' },
      { id: 'c', text: 'Schon da', link: '/tasks?task=t-1' },
      { id: 'd', text: 'Filter', link: '' },
    ];
    fireEvent.click(screen.getByRole('button', { name: 'Aus Auswahl Tasks anlegen' }));
    fireEvent.click(await screen.findByRole('button', { name: '2 Tasks anlegen' }));
    await waitFor(() => expect(apiMock.createTask).toHaveBeenCalledTimes(2));
    expect(apiMock.createTask).toHaveBeenCalledWith(
      expect.objectContaining({ title: 'Export bauen', project_id: 'proj-1', thread_id: 'th-1' }),
    );
    await waitFor(() =>
      expect(editor.setLinks).toHaveBeenCalledWith({ a: '/tasks?task=neu-Export%20bauen', d: '/tasks?task=neu-Filter' }),
    );
    await waitFor(() => expect(apiMock.saveWhiteboardScene).toHaveBeenCalled());
    await waitFor(() => expect(notifyMock.success).toHaveBeenCalledWith(expect.stringContaining('2 Tasks angelegt')));
  });

  it('sagt es, wenn die Auswahl nichts hergibt, woraus ein Task werden könnte', async () => {
    await openBoard();
    editor.selection = [{ id: 'c', text: 'Schon da', link: '/tasks?task=t-1' }];
    fireEvent.click(screen.getByRole('button', { name: 'Aus Auswahl Tasks anlegen' }));
    expect(notifyMock.info).toHaveBeenCalledWith(expect.stringContaining('kein Element mit Text'));
    expect(screen.queryByRole('button', { name: /^\d+ Tasks? anlegen$/ })).not.toBeInTheDocument();
  });

  it('legt ein neues Whiteboard an – der Titel ist Pflicht, das Feld startet leer', async () => {
    apiMock.createWhiteboard.mockResolvedValue({ ...BOARD, id: 'b-2', title: 'Runde' });
    renderPage('/whiteboards');
    fireEvent.click(await screen.findByRole('button', { name: 'Neues Whiteboard' }));
    const title = await screen.findByLabelText('Titel');
    expect(title).toHaveValue('');
    expect(screen.getByRole('button', { name: 'Anlegen' })).toBeDisabled();
    fireEvent.change(title, { target: { value: '  Runde ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Anlegen' }));
    await waitFor(() =>
      expect(apiMock.createWhiteboard).toHaveBeenCalledWith({ project_id: 'proj-1', title: 'Runde', release_id: null, thread_id: null }),
    );
    await waitFor(() => expect(apiMock.getWhiteboardScene).toHaveBeenCalledWith('b-2'));
  });

  it('fragt vor dem Verlassen einer ungespeicherten Zeichnung nach', async () => {
    await openBoard();
    editor.setDirty(true);
    await screen.findByRole('button', { name: 'Speichern' });
    fireEvent.click(screen.getByRole('button', { name: 'Neues Whiteboard' }));
    expect(await screen.findByText(/noch nicht gespeichert\. Ohne Speichern gehen sie verloren/)).toBeInTheDocument();
    expect(screen.queryByLabelText('Titel')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Verwerfen' }));
    expect(await screen.findByLabelText('Titel')).toBeInTheDocument();
  });

  it('löscht erst nach Rückfrage', async () => {
    apiMock.deleteWhiteboard.mockResolvedValue({ success: true });
    await openBoard();
    fireEvent.click(screen.getByRole('button', { name: 'Whiteboard löschen' }));
    expect(apiMock.deleteWhiteboard).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: 'Löschen' }));
    await waitFor(() => expect(apiMock.deleteWhiteboard).toHaveBeenCalledWith('b-1'));
    await waitFor(() => expect(screen.queryByTestId('editor')).not.toBeInTheDocument());
  });

  it('meldet ein verschwundenes Whiteboard und bleibt bedienbar', async () => {
    apiMock.listWhiteboards.mockResolvedValue([]);
    renderPage('/whiteboards?board=weg');
    await waitFor(() => expect(notifyMock.error).toHaveBeenCalledWith('Dieses Whiteboard gibt es nicht mehr.'));
    expect(screen.queryByTestId('editor')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Neues Whiteboard' })).toBeEnabled();
  });
});
