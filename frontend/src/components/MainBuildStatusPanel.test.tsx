import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { MainBuildStatus, StageVersion, TeamUser } from '../types';

const apiMock = vi.hoisted(() => ({
  getMainBuildStatus: vi.fn(),
  getStagingVersion: vi.fn(),
  restartMainBuild: vi.fn(),
}));

const mockCurrentUser = vi.hoisted(() => ({
  value: {
    id: 1,
    username: 'morgan',
    display_name: 'Morgan (Product Owner)',
    role: 'PRODUCT_OWNER',
    avatar_color: '#0d9488',
  } as TeamUser,
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({ currentUser: mockCurrentUser.value }),
}));

import { MainBuildStatusPanel } from './MainBuildStatusPanel';

const PO_USER: TeamUser = {
  id: 1,
  username: 'morgan',
  display_name: 'Morgan (Product Owner)',
  role: 'PRODUCT_OWNER',
  avatar_color: '#0d9488',
};

const DEV_USER: TeamUser = {
  id: 4,
  username: 'lead_dev',
  display_name: 'Lead Dev',
  role: 'DEVELOPER',
  avatar_color: '#16a34a',
};

const RED_DIVERGING_STATUS: MainBuildStatus = {
  latest_main_build: {
    id: 'b-2',
    commit_sha: '356de04' + 'b'.repeat(33),
    commit_message: 'Forgejo Worker-Build fehlgeschlagen (frontend-tests)',
    branch: 'main',
    workflow_name: 'Forgejo Actions (Staging)',
    status: 'FAILURE',
    deployed_to_pi: false,
    image_tag: '',
    failed_job: 'frontend-tests',
    run_url: 'http://forgejo.test/team/kikokon/actions/runs/545',
    duration_seconds: 0,
    task_count: 0,
    created_at: '2026-12-20T14:00:00Z',
    updated_at: '2026-12-20T14:05:00Z',
  },
  latest_main_failed: true,
  staging_commit_sha: '111aaaa' + '1'.repeat(33),
  staging_commit_sha7: '111aaaa',
  main_head_sha: '356de04' + 'b'.repeat(33),
  main_head_sha7: '356de04',
  staging_diverges: true,
  can_restart_main_build: true,
  restart_in_flight: false,
  last_dispatch_run_url: '',
  forgejo_error: '',
};

const GREEN_SYNCED_STATUS: MainBuildStatus = {
  latest_main_build: {
    ...RED_DIVERGING_STATUS.latest_main_build!,
    status: 'SUCCESS',
    failed_job: '',
  },
  latest_main_failed: false,
  staging_commit_sha: '356de04' + 'b'.repeat(33),
  staging_commit_sha7: '356de04',
  main_head_sha: '356de04' + 'b'.repeat(33),
  main_head_sha7: '356de04',
  staging_diverges: false,
  can_restart_main_build: false,
  restart_in_flight: false,
  last_dispatch_run_url: '',
  forgejo_error: '',
};

function renderPanel(user: TeamUser = PO_USER, onFeedback = vi.fn()) {
  mockCurrentUser.value = user;
  render(
    <PrimeReactProvider>
      <MainBuildStatusPanel projectId="proj-1" onFeedback={onFeedback} />
    </PrimeReactProvider>,
  );
  return { onFeedback };
}

describe('MainBuildStatusPanel (TW-402)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getStagingVersion.mockRejectedValue(new Error('nicht verfügbar'));
  });

  it('zeigt Stand-Anzeige, Abweichungshinweis, Fehler-Job und Lauf-Link bei rotem main-Lauf', async () => {
    apiMock.getMainBuildStatus.mockResolvedValue(RED_DIVERGING_STATUS);

    renderPanel(PO_USER);

    expect(await screen.findByTestId('main-build-status')).toBeInTheDocument();
    expect(screen.getByText(/111aaaa/)).toBeInTheDocument();
    expect(screen.getAllByText(/356de04/).length).toBeGreaterThan(0);
    expect(await screen.findByTestId('staging-divergence-warning')).toBeInTheDocument();
    expect(screen.getByText(/frontend-tests/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /CI-Lauf öffnen/ })).toHaveAttribute(
      'href',
      'http://forgejo.test/team/kikokon/actions/runs/545',
    );
    expect(screen.getByRole('button', { name: 'main-Build neu starten' })).toBeEnabled();
  });

  it('blendet Knopf und Abweichungshinweis aus, wenn der letzte main-Lauf grün und synchron ist', async () => {
    apiMock.getMainBuildStatus.mockResolvedValue(GREEN_SYNCED_STATUS);

    renderPanel(PO_USER);

    expect(await screen.findByTestId('main-build-status')).toBeInTheDocument();
    expect(screen.queryByTestId('staging-divergence-warning')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'main-Build neu starten' })).not.toBeInTheDocument();
  });

  it('blendet den Knopf für DEVELOPER auch bei rotem main-Lauf aus', async () => {
    apiMock.getMainBuildStatus.mockResolvedValue({
      ...RED_DIVERGING_STATUS,
      can_restart_main_build: false,
    });

    renderPanel(DEV_USER);

    expect(await screen.findByTestId('main-build-status')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'main-Build neu starten' })).not.toBeInTheDocument();
  });

  it('startet main-Build erst nach Bestätigung, verhindert Doppelklick und zeigt den Lauf-Link', async () => {
    apiMock.getMainBuildStatus.mockResolvedValue(RED_DIVERGING_STATUS);
    apiMock.restartMainBuild.mockResolvedValue({
      success: true,
      message: 'main-Build auf Forgejo neu gestartet.',
      run_url: 'http://forgejo.test/team/kikokon/actions/runs/546',
      dispatched_at: '2026-12-20T14:20:00Z',
    });

    const { onFeedback } = renderPanel(PO_USER);

    const triggerBtn = await screen.findByRole('button', { name: 'main-Build neu starten' });
    fireEvent.click(triggerBtn);
    expect(apiMock.restartMainBuild).not.toHaveBeenCalled();

    const confirmBtn = await screen.findByRole('button', { name: 'Jetzt neu starten' });
    fireEvent.click(confirmBtn);

    await waitFor(() =>
      expect(apiMock.restartMainBuild).toHaveBeenCalledWith({ projectId: 'proj-1', applicationId: undefined }),
    );
    expect(apiMock.restartMainBuild).toHaveBeenCalledTimes(1);
    expect(onFeedback).toHaveBeenCalledWith(expect.stringContaining('main-Build auf Forgejo neu gestartet.'));

    const dispatchLink = await screen.findByRole('link', { name: /Neuen Lauf öffnen/ });
    expect(dispatchLink).toHaveAttribute('href', 'http://forgejo.test/team/kikokon/actions/runs/546');
    expect(screen.getByRole('button', { name: 'main-Build neu starten' })).toBeDisabled();
  });

  const VERSION: StageVersion = {
    staging_commit_sha: RED_DIVERGING_STATUS.staging_commit_sha,
    base_version: 'DRAFT-36', base_on_prod: true, exact: false, change_count: 19, change_unit: 'PR',
    releases: [{ version: 'DRAFT-24', title: 'Portal', contained: 3, total: 8 }],
    build_state: 'RUNNING',
  };

  it('ordnet :staging zur Version ein und meldet einen laufenden Build neutral', async () => {
    apiMock.getMainBuildStatus.mockResolvedValue({ ...RED_DIVERGING_STATUS, latest_main_failed: false });
    apiMock.getStagingVersion.mockResolvedValue(VERSION);
    renderPanel(PO_USER);
    const box = await screen.findByTestId('staging-version');
    expect(box).toHaveTextContent('nach DRAFT-36 (auf Prod), 19 Änderungen weiter');
    expect(box).toHaveTextContent('enthält Tasks aus: DRAFT-24 (3 von 8)');
    expect(screen.getByTestId('staging-build-running')).toHaveTextContent('Neuer Build läuft');
    expect(screen.queryByTestId('staging-divergence-warning')).toBeNull();
  });

  it('nennt bei genauem Release-Stand nur die Version und warnt ohne laufenden Build', async () => {
    apiMock.getMainBuildStatus.mockResolvedValue(RED_DIVERGING_STATUS);
    apiMock.getStagingVersion.mockResolvedValue({ ...VERSION, exact: true, change_count: 0, releases: [], build_state: 'NONE' });
    renderPanel(PO_USER);
    expect((await screen.findByTestId('staging-version')).textContent).toBe('Version DRAFT-36 (auf Prod)');
    expect(screen.getByTestId('staging-divergence-warning')).toBeInTheDocument();
  });

  it('zeigt eine nicht aktualisierte Teststage mit Lauf-Link und einen wartenden Runner', async () => {
    apiMock.getMainBuildStatus.mockResolvedValue(GREEN_SYNCED_STATUS);
    apiMock.getStagingVersion.mockResolvedValue({
      ...VERSION, staging_commit_sha: GREEN_SYNCED_STATUS.staging_commit_sha, build_state: '',
      runner_waiting: 'Wartet auf einen Runner: „Image-Bau“ (seit 31.12. 14:05 Uhr).',
      stage_update_failed: true, stage_update_url: 'https://forgejo.example.org/team/kikokon/actions/runs/7/jobs/0',
    });
    renderPanel(PO_USER);
    expect(await screen.findByText('Teststage nicht aktualisiert')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /CI-Lauf öffnen/ })).toHaveAttribute('href', 'https://forgejo.example.org/team/kikokon/actions/runs/7/jobs/0');
    expect(screen.getByText(/Wartet auf einen Runner: „Image-Bau“/)).toBeInTheDocument();
  });

  it('nennt den wartenden Runner schon vor dem ersten fertigen Image', async () => {
    apiMock.getMainBuildStatus.mockResolvedValue({ ...GREEN_SYNCED_STATUS, latest_main_build: null, staging_commit_sha: '', staging_commit_sha7: '' });
    apiMock.getStagingVersion.mockResolvedValue({
      staging_commit_sha: '', releases: [], build_state: '', runner_waiting: 'Wartet auf einen Runner: „Image-Bau“ (seit 31.12. 14:05 Uhr).',
    });
    renderPanel(PO_USER);
    expect(await screen.findByText(/Wartet auf einen Runner: „Image-Bau“/)).toBeInTheDocument();
  });

  it('zeigt keine Einordnung, die zu einem anderen Commit gehört', async () => {
    apiMock.getMainBuildStatus.mockResolvedValue(RED_DIVERGING_STATUS);
    apiMock.getStagingVersion.mockResolvedValue({ ...VERSION, staging_commit_sha: 'f'.repeat(40) });
    renderPanel(PO_USER);
    expect(await screen.findByTestId('staging-divergence-warning')).toBeInTheDocument();
    expect(screen.queryByTestId('staging-version')).toBeNull();
  });
});
