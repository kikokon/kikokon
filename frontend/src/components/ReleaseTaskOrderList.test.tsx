import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { ProjectRelease, Task } from '../types';

const apiMock = vi.hoisted(() => ({
  saveReleaseOrder: vi.fn(),
  saveApplicationReleaseOrder: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));

vi.mock('../api/client', async () => {
  const actual = await vi.importActual<typeof import('../api/client')>('../api/client');
  return { ApiError: actual.ApiError, api: apiMock };
});
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));

import { ApiError } from '../api/client';
import { ReleaseTaskOrderList } from './ReleaseTaskOrderList';

const summary = (id: string, key: string, status: string, position: number, conflicts: string[] = []) => ({
  id, title: `Titel ${key}`, status, category: 'BACKEND_API', forgejo_pr_merged: false,
  task_key: key, release_position: position, order_conflicts: conflicts,
});

const RELEASE = {
  id: 'r1', project_id: 'p1', version: '1.2.0', title: 'R', status: 'PLANNED',
  tasks: [
    summary('t1', 'TW-1', 'REVIEW', 1),
    summary('t2', 'TW-2', 'TODO', 2, ['Wartet auf TW-3, das im Release erst an Position 3 folgt.']),
    summary('t3', 'TW-3', 'IN_PROGRESS', 3),
  ],
  tasks_total: 3, tasks_merged: 0, tasks_done: 0, order_version: 'v1', order_warnings: [],
} as unknown as ProjectRelease;

const LOOKUP = new Map<string, Task>([
  ['t1', { id: 't1', thread_key: 'TH-1' } as Task],
  ['t3', { id: 't3', thread_key: 'TH-2' } as Task],
]);

const renderList = (props: Partial<React.ComponentProps<typeof ReleaseTaskOrderList>> = {}) => {
  const onSaved = vi.fn();
  render(
    <PrimeReactProvider>
      <ReleaseTaskOrderList release={RELEASE} ownerId="p1" taskLookup={LOOKUP} onSaved={onSaved} {...props} />
    </PrimeReactProvider>
  );
  return { onSaved };
};

const rowKeys = () =>
  screen.getAllByTestId('release-order-row').map((row) => within(row).getByTestId('release-order-key').textContent);

describe('ReleaseTaskOrderList (TW-340)', () => {
  beforeEach(() => vi.resetAllMocks());

  it('zeigt Position, Thread, Status und Abhängigkeitskonflikt am betroffenen Task', () => {
    renderList();
    const rows = screen.getAllByTestId('release-order-row');
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).getByText('1.')).toBeInTheDocument();
    expect(within(rows[0]).getByText('TH-1')).toBeInTheDocument();
    expect(within(rows[2]).getByText('3.')).toBeInTheDocument();
    expect(within(rows[1]).getByText(/Wartet auf TW-3/)).toBeInTheDocument();
    expect(within(rows[0]).queryByText(/Wartet auf/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reihenfolge speichern' })).toBeDisabled();
  });

  it('verschiebt per Schaltfläche über Thread- und Statusgrenzen und speichert mit order_version', async () => {
    const saved = { ...RELEASE, order_version: 'v2', tasks: [RELEASE.tasks[2], RELEASE.tasks[0], RELEASE.tasks[1]] };
    apiMock.saveReleaseOrder.mockResolvedValue(saved);
    const { onSaved } = renderList();

    fireEvent.click(screen.getByRole('button', { name: 'TW-3 nach oben' }));
    fireEvent.click(screen.getByRole('button', { name: 'TW-3 nach oben' }));
    expect(rowKeys()).toEqual(['TW-3', 'TW-1', 'TW-2']);
    expect(screen.getByRole('button', { name: 'TW-3 nach oben' })).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: 'Reihenfolge speichern' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
    expect(apiMock.saveReleaseOrder).toHaveBeenCalledWith('p1', 'r1', { task_ids: ['t3', 't1', 't2'], order_version: 'v1' });
    expect(notifyMock.success).toHaveBeenCalled();
  });

  it('verschiebt per Drag-and-drop und kann verworfen werden', () => {
    renderList();
    const rows = screen.getAllByTestId('release-order-row');
    fireEvent.dragStart(rows[0]);
    fireEvent.dragOver(rows[2]);
    fireEvent.drop(rows[2]);
    expect(rowKeys()).toEqual(['TW-2', 'TW-3', 'TW-1']);

    fireEvent.click(screen.getByRole('button', { name: 'Verwerfen' }));
    expect(rowKeys()).toEqual(['TW-1', 'TW-2', 'TW-3']);
  });

  it('nutzt im Anwendungskontext die Anwendungs-API', async () => {
    apiMock.saveApplicationReleaseOrder.mockResolvedValue(RELEASE);
    renderList({ ownerId: 'a1', isApplication: true });
    fireEvent.click(screen.getByRole('button', { name: 'TW-1 nach unten' }));
    fireEvent.click(screen.getByRole('button', { name: 'Reihenfolge speichern' }));
    await waitFor(() =>
      expect(apiMock.saveApplicationReleaseOrder).toHaveBeenCalledWith('a1', 'r1', { task_ids: ['t2', 't1', 't3'], order_version: 'v1' })
    );
    expect(apiMock.saveReleaseOrder).not.toHaveBeenCalled();
  });

  it('meldet einen veralteten Stand verständlich und behält die lokale Reihenfolge', async () => {
    apiMock.saveReleaseOrder.mockRejectedValue(new ApiError(409, 'Die Release-Reihenfolge wurde inzwischen geändert.'));
    const onReload = vi.fn();
    const { onSaved } = renderList({ onReload });
    fireEvent.click(screen.getByRole('button', { name: 'TW-1 nach unten' }));
    fireEvent.click(screen.getByRole('button', { name: 'Reihenfolge speichern' }));

    expect(await screen.findByText(/inzwischen von jemand anderem geändert/)).toBeInTheDocument();
    expect(rowKeys()).toEqual(['TW-2', 'TW-1', 'TW-3']);
    expect(onSaved).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Neu laden' }));
    expect(onReload).toHaveBeenCalled();
  });

  it('zeigt die Servermeldung bei ungültiger Liste', async () => {
    apiMock.saveReleaseOrder.mockRejectedValue(new ApiError(400, 'Die Reihenfolge muss jeden Task genau einmal enthalten. Fehlend: TW-9.'));
    renderList();
    fireEvent.click(screen.getByRole('button', { name: 'TW-1 nach unten' }));
    fireEvent.click(screen.getByRole('button', { name: 'Reihenfolge speichern' }));
    expect(await screen.findByText(/Fehlend: TW-9/)).toBeInTheDocument();
    expect(screen.getByText(/Reihenfolge nicht gespeichert/)).toBeInTheDocument();
  });
});
