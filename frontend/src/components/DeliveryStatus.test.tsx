import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { TaskDelivery } from '../types';

const apiMock = vi.hoisted(() => ({ getTaskDelivery: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));

import { DeliveryStatus } from './DeliveryStatus';

const DELIVERY: TaskDelivery = {
  task_id: 't1',
  release_version: '1.5.0',
  merged: { state: 'CONFIRMED', label: 'gemergt', detail: 'PR #12 ist gemergt.' },
  test: { state: 'CONFIRMED', label: 'auf Test bestätigt', detail: 'Release 1.5.0 auf Stage „worker-teststage“ ausgerollt.', stage: 'worker-teststage' },
  prod: { state: 'NONE', label: 'nicht auf Prod', detail: 'Kein Deployment-Nachweis auf einer Prod-Stage.' },
  note: 'Der Task ist abgeschlossen. Das ist kein Nachweis, dass er auf Prod läuft.',
};

const renderStatus = (props: Parameters<typeof DeliveryStatus>[0]) =>
  render(
    <PrimeReactProvider>
      <DeliveryStatus {...props} />
    </PrimeReactProvider>,
  );

describe('DeliveryStatus (6.4)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('zeigt Merge, Test und Prod getrennt und warnt, dass „geschlossen“ kein Prod-Nachweis ist', async () => {
    apiMock.getTaskDelivery.mockResolvedValue(DELIVERY);
    renderStatus({ taskId: 't1' });

    expect(await screen.findByTestId('delivery-merge')).toHaveAttribute('data-state', 'CONFIRMED');
    expect(screen.getByTestId('delivery-test')).toHaveTextContent('auf Test bestätigt');
    const prod = screen.getByTestId('delivery-prod');
    expect(prod).toHaveAttribute('data-state', 'NONE');
    expect(prod).toHaveTextContent('nicht auf Prod');
    expect(screen.getByText(/kein Nachweis, dass er auf Prod läuft/)).toBeInTheDocument();
    expect(screen.getByText('Release 1.5.0')).toBeInTheDocument();
    expect(apiMock.getTaskDelivery).toHaveBeenCalledWith('t1');
  });

  it('nutzt mitgegebene Daten ohne eigenen Abruf und lädt bei neuem Status neu', async () => {
    renderStatus({ delivery: { ...DELIVERY, prod: { state: 'UNVERIFIED', label: 'auf Prod ausgerollt, nicht bestätigt', detail: '' }, note: '' } });
    expect(screen.getByTestId('delivery-prod')).toHaveAttribute('data-state', 'UNVERIFIED');
    expect(apiMock.getTaskDelivery).not.toHaveBeenCalled();

    apiMock.getTaskDelivery.mockResolvedValue(DELIVERY);
    const { rerender } = renderStatus({ taskId: 't2', refreshKey: 'REVIEW' });
    await waitFor(() => expect(apiMock.getTaskDelivery).toHaveBeenCalledTimes(1));
    rerender(
      <PrimeReactProvider>
        <DeliveryStatus taskId="t2" refreshKey="CLOSED" />
      </PrimeReactProvider>,
    );
    await waitFor(() => expect(apiMock.getTaskDelivery).toHaveBeenCalledTimes(2));
  });

  it('zeigt nichts, wenn die Auslieferung nicht abrufbar ist', async () => {
    apiMock.getTaskDelivery.mockRejectedValue(new Error('offline'));
    renderStatus({ taskId: 't1' });
    await waitFor(() => expect(apiMock.getTaskDelivery).toHaveBeenCalled());
    expect(screen.queryByTestId('delivery-status')).not.toBeInTheDocument();
  });

  it('zeigt STALE orange mit Tooltip-Detail und ungemergte Tasks als NONE mit Detail', () => {
    renderStatus({
      delivery: {
        task_id: 't3',
        release_version: 'DRAFT-25',
        merged: { state: 'CONFIRMED', label: 'gemergt', detail: 'PR #99 ist gemergt.' },
        test: {
          state: 'STALE',
          label: 'Test: nach dem letzten Deploy gemergt – erneut ausrollen',
          detail: 'Release DRAFT-25 wurde zuletzt auf „worker-teststage“ ausgerollt, aber dieser Task war noch nicht enthalten.',
          stage: 'worker-teststage',
        },
        prod: {
          state: 'NONE',
          label: 'Prod: nicht dabei (noch nicht gemergt)',
          detail: 'Task war beim letzten Prod-Deploy noch nicht gemergt.',
        },
        note: '',
      },
    });

    const testTag = screen.getByTestId('delivery-test');
    expect(testTag).toHaveAttribute('data-state', 'STALE');
    expect(testTag).toHaveTextContent('nach dem letzten Deploy gemergt – erneut ausrollen');
    expect(testTag).toHaveAttribute('title', expect.stringContaining('noch nicht enthalten'));
    expect(testTag.className).toContain('p-tag-warning');
    expect(testTag.querySelector('.pi-refresh')).not.toBeNull();

    const prodTag = screen.getByTestId('delivery-prod');
    expect(prodTag).toHaveAttribute('data-state', 'NONE');
    expect(prodTag).toHaveTextContent('nicht dabei (noch nicht gemergt)');
    expect(prodTag).toHaveAttribute('title', 'Task war beim letzten Prod-Deploy noch nicht gemergt.');
  });
});
