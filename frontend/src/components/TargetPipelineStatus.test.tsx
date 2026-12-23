import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { PipelineStatus } from '../types';

const apiMock = vi.hoisted(() => ({ getPipelineStatus: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));

import { TargetPipelineStatus } from './TargetPipelineStatus';

const STATUS: PipelineStatus = {
  latest_build: {
    id: 'b1',
    commit_sha: '1234567890ab',
    commit_message: 'feat: Login',
    branch: 'main',
    workflow_name: 'CI',
    status: 'SUCCESS',
    deployed_to_pi: false,
    image_tag: '',
    duration_seconds: 42,
    task_count: 1,
    created_at: '2026-12-18T10:00:00Z',
    updated_at: '2026-12-18T10:00:00Z',
  },
  total_builds: 10,
  success_rate_percent: 40,
  current_commit_sha: '1234567890ab',
  is_deployed: false,
};

const renderStatus = (props: Parameters<typeof TargetPipelineStatus>[0]) =>
  render(
    <PrimeReactProvider>
      <TargetPipelineStatus {...props} />
    </PrimeReactProvider>,
  );

describe('TargetPipelineStatus (TW-384)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('lädt den Status der Anwendung und zeigt letzten Build und Erfolgsquote', async () => {
    apiMock.getPipelineStatus.mockResolvedValue(STATUS);
    renderStatus({ applicationId: 'app-1' });

    expect(apiMock.getPipelineStatus).toHaveBeenCalledWith({ applicationId: 'app-1', projectId: undefined });
    const box = screen.getByTestId('pipeline-status-app-1');
    await waitFor(() => expect(box.textContent).toContain('Letzter Build: Erfolgreich'));
    expect(box.textContent).toContain('1234567');
    expect(box.textContent).toContain('Erfolgsquote 40% (10 Builds)');
  });

  it('zeigt ohne Builds keinen Erfolgswert und meldet Ladefehler still im Block', async () => {
    apiMock.getPipelineStatus.mockResolvedValueOnce({ ...STATUS, latest_build: null, total_builds: 0, success_rate_percent: 100 });
    const { unmount } = renderStatus({ projectId: 'proj-1' });
    const box = screen.getByTestId('pipeline-status-proj-1');
    await waitFor(() => expect(box.textContent).toContain('Noch keine Builds'));
    expect(box.textContent).not.toContain('Erfolgsquote');
    unmount();

    apiMock.getPipelineStatus.mockRejectedValueOnce(new Error('404'));
    renderStatus({ projectId: 'proj-2' });
    expect(await screen.findByText('Status nicht verfügbar')).toBeTruthy();
  });

  it('rendert ohne Ziel nichts und fragt nicht den globalen Status ab', () => {
    const { container } = renderStatus({});
    expect(container.textContent).toBe('');
    expect(apiMock.getPipelineStatus).not.toHaveBeenCalled();
  });
});
