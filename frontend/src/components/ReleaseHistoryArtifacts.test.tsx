import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { ProjectRelease } from '../types';

const apiMock = vi.hoisted(() => ({
  updateProjectRelease: vi.fn(),
  updateApplicationRelease: vi.fn(),
  getReleaseHistoryArtifacts: vi.fn(),
  generateReleaseHistoryArtifacts: vi.fn(),
  getApplicationReleaseHistoryArtifacts: vi.fn(),
  generateApplicationReleaseHistoryArtifacts: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warn: vi.fn(), info: vi.fn() }));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('./MermaidDiagram', () => ({
  MermaidDiagram: ({ code }: { code: string }) => <div data-testid="diagram-graphic">{code}</div>,
}));
vi.mock('primereact/confirmdialog', () => ({
  ConfirmDialog: () => null,
  confirmDialog: (opts: { accept?: () => void }) => opts.accept?.(),
}));

import { ReleaseHistoryArtifacts } from './ReleaseHistoryArtifacts';

const BASE: ProjectRelease = {
  id: 'r1', project_id: 'p1', version: '1.0', title: 'Winter', goal: '', target_date_kind: 'FIXED', constraints: '',
  target_branch: 'main', stage_deployments: [], status: 'DEPLOYED_PROD', git_tag: '', tasks_total: 0, tasks_merged: 0,
  tasks_done: 0, tasks: [], release_notes_user: '', created_at: '2026-12-01T08:00:00Z', updated_at: '2026-12-01T08:00:00Z',
};

const WITH: ProjectRelease = {
  ...BASE,
  release_notes_user: '# Update\n\n- Anmeldung klappt wieder',
  release_notes_updated_by: 'morgan',
  release_notes_updated_at: '2026-12-02T10:00:00Z',
  history_diagram: 'flowchart LR\n  A --> B',
};

const WITHOUT: ProjectRelease = { ...BASE, release_notes_user: '', history_diagram: '' };

const writeText = vi.fn().mockResolvedValue(undefined);

function renderIt(release: ProjectRelease, onUpdated = vi.fn()) {
  render(
    <PrimeReactProvider>
      <ReleaseHistoryArtifacts release={release} projectId="p1" onReleaseUpdated={onUpdated} />
    </PrimeReactProvider>,
  );
  return onUpdated;
}

beforeEach(() => {
  Object.values(apiMock).forEach((fn) => fn.mockReset());
  Object.values(notifyMock).forEach((fn) => fn.mockReset());
  writeText.mockClear();
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('ReleaseHistoryArtifacts (TW-418)', () => {
  it('zeigt Bericht, Diagramm und Quelltext und kopiert beides (AK1, AK3, AK4)', async () => {
    renderIt(WITH);
    expect(screen.getByText('Anmeldung klappt wieder')).toBeInTheDocument();
    expect(screen.getByTestId('diagram-graphic')).toHaveTextContent('A --> B');
    expect(screen.getByTestId('diagram-source')).toHaveTextContent('flowchart LR');
    expect(screen.getByText(/zuletzt geändert von morgan/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Bericht kopieren' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(WITH.release_notes_user));
    expect(notifyMock.success).toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Quelltext kopieren' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(WITH.history_diagram));
  });

  it('bearbeitet und speichert den Bericht (AK5)', async () => {
    const saved = { ...WITH, release_notes_user: 'Neue Fassung', release_notes_updated_by: 'robin' };
    apiMock.updateProjectRelease.mockResolvedValue(saved);
    const onUpdated = renderIt(WITH);
    fireEvent.click(screen.getByRole('button', { name: 'Bericht bearbeiten' }));
    fireEvent.change(screen.getByLabelText('Enduser-Änderungsbericht (Markdown)'), { target: { value: 'Neue Fassung' } });
    fireEvent.click(screen.getByRole('button', { name: 'Bericht speichern' }));
    await waitFor(() => expect(apiMock.updateProjectRelease).toHaveBeenCalledWith('p1', 'r1', { release_notes_user: 'Neue Fassung' }));
    expect(onUpdated).toHaveBeenCalledWith(saved);
  });

  it('zeigt bei fehlenden Artefakten einen Hinweis und erzeugt sie per KI (AK6, AK7)', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const done = { ...WITH, release_notes_user: 'KI-Bericht' };
    apiMock.generateReleaseHistoryArtifacts.mockResolvedValue({ state: { status: 'RUNNING', error: '' }, release: WITHOUT });
    apiMock.getReleaseHistoryArtifacts.mockResolvedValue({ state: { status: 'DONE', error: '' }, release: done });
    const onUpdated = renderIt(WITHOUT);
    expect(screen.getByText(/fehlen noch/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Per KI erzeugen' }));
    await waitFor(() => expect(apiMock.generateReleaseHistoryArtifacts).toHaveBeenCalledWith('p1', 'r1', false));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4500);
    });
    await waitFor(() => expect(onUpdated).toHaveBeenCalledWith(done));
  });

  it('meldet einen Fehler verständlich und erlaubt einen neuen Versuch (AK7)', async () => {
    apiMock.generateReleaseHistoryArtifacts
      .mockRejectedValueOnce(new Error('Worker nicht erreichbar'))
      .mockResolvedValueOnce({ state: { status: 'RUNNING', error: '' }, release: WITHOUT });
    renderIt(WITHOUT);
    fireEvent.click(screen.getByRole('button', { name: 'Per KI erzeugen' }));
    expect(await screen.findByText(/Worker nicht erreichbar/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Erneut versuchen' }));
    await waitFor(() => expect(apiMock.generateReleaseHistoryArtifacts).toHaveBeenCalledTimes(2));
  });

  it('ersetzt vorhandene Artefakte nur nach Bestätigung (AK8)', async () => {
    apiMock.generateReleaseHistoryArtifacts.mockResolvedValue({ state: { status: 'RUNNING', error: '' }, release: WITH });
    renderIt(WITH);
    expect(screen.queryByRole('button', { name: 'Per KI erzeugen' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Neu per KI erzeugen' }));
    await waitFor(() => expect(apiMock.generateReleaseHistoryArtifacts).toHaveBeenCalledWith('p1', 'r1', true));
  });

  it('zeigt den Quelltext auch, wenn die Grafik fehlschlägt (AK10)', () => {
    renderIt({ ...WITH, history_diagram: 'flowchart LR\n  A[ -->' });
    expect(screen.getByTestId('diagram-source')).toHaveTextContent('A[ -->');
    expect(screen.getByRole('button', { name: 'Quelltext kopieren' })).toBeEnabled();
  });
});
