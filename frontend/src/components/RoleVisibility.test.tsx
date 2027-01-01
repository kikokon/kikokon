/**
 * TW-567 (Befund S3): Die Oberfläche blendet Aktionen aus, die die aktuelle Rolle nicht darf.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import type { TeamUser, AuthStatus, ReleaseGate, ContainerStageStatus, ApexStageStatus, ProjectStage } from '../types';

const mockState = vi.hoisted(() => ({
  currentUser: {
    id: 3,
    username: 'dev-test',
    display_name: 'Dev Test',
    role: 'DEVELOPER',
    avatar_color: '#16a34a',
  } as TeamUser,
}));

const apiMock = vi.hoisted(() => ({
  getReleaseGate: vi.fn(),
  getAuthStatus: vi.fn(),
  listApiTokens: vi.fn(),
  listAccounts: vi.fn(),
  getApexStage: vi.fn(),
  getContainerStage: vi.fn(),
  getSystemLogs: vi.fn(),
  getMainBuildStatus: vi.fn(),
  getTasks: vi.fn(),
  getProjects: vi.fn(),
  getPromptLogs: vi.fn(),
  getPulseSummary: vi.fn(),
  getPipelineStatus: vi.fn(),
  getBuildRuns: vi.fn(),
  getDashboardOverview: vi.fn(),
}));

vi.mock('../context/UserContext', () => ({
  useUser: () => ({
    currentUser: mockState.currentUser,
    users: [mockState.currentUser],
    setCurrentUser: vi.fn(),
    refreshUsers: vi.fn(),
  }),
}));

vi.mock('../context/ToastContext', () => ({
  useNotify: () => ({
    success: vi.fn(),
    error: vi.fn(),
    warn: vi.fn(),
    info: vi.fn(),
  }),
}));

vi.mock('../api/client', () => ({
  api: apiMock,
}));

import { ReleaseGatePanel } from './ReleaseGatePanel';
import { ReleaseRollbackPanel } from './ReleaseRollbackPanel';
import { WriteProtectionSettings } from './WriteProtectionSettings';
import { StageDeployKindDialog } from './StageDeployKindDialog';
import { ContainerStagePanel } from './ContainerStagePanel';
import { EapBuildFields } from './EapBuildFields';
import { LogsPage } from '../pages/LogsPage';
import { DashboardPage } from '../pages/DashboardPage';
import { canManageWorkerCommands } from '../utils/permissions';

const setRole = (role: TeamUser['role']) => {
  mockState.currentUser = {
    id: 10,
    username: `${role.toLowerCase()}-test`,
    display_name: role,
    role,
    avatar_color: '#0d9488',
  };
};

const SAMPLE_GATE: ReleaseGate = {
  release_id: 'rel-1',
  target_branch: 'main',
  is_active: true,
  inactive_reason: '',
  merge_allowed: true,
  merge_block_reason: '',
  mergeable_count: 1,
  tasks: [
    {
      task_id: 't-1',
      task_key: 'TW-1',
      title: 'Feature',
      status: 'APPROVED',
      open: true,
      pr_number: 5,
      pr_url: 'http://forgejo.example.org/org/repo/pulls/5',
      pr_state: 'needs_approval',
      pr_state_label: 'Freigabe nötig',
      approval_head_sha: 'a'.repeat(40),
      message: '',
    },
  ],
  stages: [
    {
      stage_id: 'st-test',
      name: 'worker-teststage',
      role: 'TEST',
      stage_type: 'staging',
      current_release_version: '',
      allowed: true,
      reason: '',
      note: '',
    },
    {
      stage_id: 'st-prod',
      name: 'prod-pi',
      role: 'PROD',
      stage_type: 'production',
      current_release_version: '',
      allowed: true,
      reason: '',
      note: '',
    },
  ],
};

const SAMPLE_APEX_STAGE: ProjectStage = {
  id: 'st-apex',
  name: 'apex-test',
  stage_type: 'staging',
  role: 'TEST',
  deploy_kind: 'apex',
  is_active: true,
  is_current: false,
  order: 1,
  docker_image: '',
  portainer_webhook_url: '',
  target_url: 'http://apex.example.org',
  current_release_version: '',
  deployed_image: '',
};

const SAMPLE_APEX_STATUS: ApexStageStatus = {
  stage_id: 'st-apex',
  deploy_kind: 'apex',
  secrets_key_configured: true,
  password_set: true,
  wallet_set: true,
  wallet_password_set: true,
  wallet_filename: 'wallet.zip',
  wallet_aliases: ['apextest_low'],
  without_wallet: false,
  credentials_updated_at: null,
  missing: [],
  ready: true,
  test_user: 'TESTER',
  test_password_set: true,
  smoke_ready: true,
  jobs: {},
};

const SAMPLE_CONTAINER_STATUS: ContainerStageStatus = {
  stage_id: 'st-ct',
  deploy_kind: 'container',
  role: 'TEST',
  target_url: 'http://app.example.org',
  runtime: 'docker',
  ssh_host: '192.0.2.10',
  ssh_port: 22,
  ssh_user: 'deploy',
  ssh_host_key: 'ssh-ed25519 AAAA',
  image_repository: 'org/app',
  platform: 'linux/amd64',
  container_name: 'app',
  network: 'app-net',
  host_port: 8080,
  container_port: 8080,
  health_path: '/health',
  db_health_path: '',
  env_vars: {},
  db_jdbc_url: '',
  db_user: '',
  migrate_command: '',
  smoke_routes: ['/'],
  health_timeout_seconds: 180,
  secrets_key_configured: true,
  private_key_set: true,
  db_password_set: true,
  db_migration_password_set: false,
  db_wallet_set: false,
  db_wallet_filename: '',
  secret_env_keys: [],
  secrets_updated_at: null,
  current_image_ref: '',
  previous_image_ref: 'org/app@sha256:1234',
  health_status: '',
  health_checked_at: null,
  db_migration_user: '',
  db_expected_service: '',
  db_schema: '',
  db_required_privileges: [],
  db_tool_image: '',
  db_check_missing: '',
  db_required_privileges_effective: [],
  db_schema_version: '',
  registry_base_url: '',
  registry_username: '',
  registry_token_set: false,
  registry_effective: '',
  smoke_user: '',
  smoke_password_set: false,
  publish_localhost_only: false,
  smoke_rollback: true,
  missing: [],
  ready: true,
  jobs: [],
};

describe('Rollenbasierte Aktions-Sichtbarkeit (TW-567 / S3)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getReleaseGate.mockResolvedValue(SAMPLE_GATE);
    apiMock.getMainBuildStatus.mockResolvedValue({
      latest_main_build: null,
      latest_main_failed: false,
      staging_commit_sha: '',
      staging_commit_sha7: '',
      main_head_sha: '',
      main_head_sha7: '',
      staging_diverges: false,
      can_restart_main_build: false,
      restart_in_flight: false,
      last_dispatch_run_url: '',
      forgejo_error: '',
    });
    apiMock.listApiTokens.mockResolvedValue([
      { id: 't1', name: 'Worker-Token', role: 'DEVELOPER', created_at: '2026-12-01T10:00:00Z', created_by: 'admin' },
    ]);
    apiMock.listAccounts.mockResolvedValue([]);
    apiMock.getApexStage.mockResolvedValue(SAMPLE_APEX_STATUS);
    apiMock.getContainerStage.mockResolvedValue(SAMPLE_CONTAINER_STATUS);
    apiMock.getSystemLogs.mockResolvedValue({ file_path: '/data/logs/kikokon.log', total_lines: 1, lines: ['[INFO] ok'] });
    apiMock.getTasks.mockResolvedValue([]);
    apiMock.getProjects.mockResolvedValue([]);
    apiMock.getPromptLogs.mockResolvedValue([]);
    apiMock.getPulseSummary.mockResolvedValue(null);
    apiMock.getPipelineStatus.mockResolvedValue(null);
    apiMock.getBuildRuns.mockResolvedValue([]);
    apiMock.getDashboardOverview.mockResolvedValue({
      automation: { items: [], total: 0, error: '' },
      ai_runs: { items: [], total: 0, error: '' },
      queue: { items: [], total: 0, error: '' },
      releases: { items: [], total: 0, error: '' },
      card_limit: 10,
      generated_at: '2026-12-24T10:00:00Z',
    });
  });

  it('blendet Merge-, Deploy- und Promote-Aktionen im ReleaseGatePanel für DEVELOPER aus und zeigt sie für PRODUCT_OWNER', async () => {
    setRole('DEVELOPER');
    const { unmount } = render(
      <PrimeReactProvider>
        <ReleaseGatePanel
          projectId="proj-1"
          release={{ id: 'rel-1', version: '1.0.0', updated_at: '2026-12-01', tasks_merged: 0, tasks_total: 1 }}
          onFeedback={vi.fn()}
          onChanged={vi.fn()}
        />
      </PrimeReactProvider>,
    );

    expect(await screen.findByText(/TW-1/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Merge freigeben/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Auf worker-teststage ausrollen/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Nach prod-pi promoten/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Diesen PR-Stand freigeben/i })).not.toBeInTheDocument();
    unmount();

    setRole('PRODUCT_OWNER');
    render(
      <PrimeReactProvider>
        <ReleaseGatePanel
          projectId="proj-1"
          release={{ id: 'rel-1', version: '1.0.0', updated_at: '2026-12-01', tasks_merged: 0, tasks_total: 1 }}
          onFeedback={vi.fn()}
          onChanged={vi.fn()}
        />
      </PrimeReactProvider>,
    );

    expect(await screen.findByRole('button', { name: /Merge freigeben/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Auf worker-teststage ausrollen/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Nach prod-pi promoten/i })).toBeInTheDocument();
  });

  it('blendet Token-Verwaltung und Schreibschutz-Schalter für Nicht-ADMIN-Rollen aus', async () => {
    const devAuth: AuthStatus = {
      write_protection: true,
      forced_off: false,
      password_set: true,
      authenticated: true,
      username: 'po-test',
      role: 'PRODUCT_OWNER',
      via: 'session',
    };
    apiMock.getAuthStatus.mockResolvedValue(devAuth);

    render(
      <PrimeReactProvider>
        <WriteProtectionSettings />
      </PrimeReactProvider>,
    );

    expect(await screen.findByText('angemeldet als po-test')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Schreibschutz ausschalten' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Token erzeugen' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Worker-Token widerrufen' })).not.toBeInTheDocument();
  });

  it('blendet APEX-Zugangsdaten-Schreibaktionen für PRODUCT_OWNER/DEVELOPER aus und zeigt sie nur für ADMIN', async () => {
    setRole('PRODUCT_OWNER');
    const { unmount } = render(
      <PrimeReactProvider>
        <StageDeployKindDialog
          stage={SAMPLE_APEX_STAGE}
          onClose={vi.fn()}
          onSave={vi.fn()}
          onSaved={vi.fn()}
        />
      </PrimeReactProvider>,
    );

    expect(await screen.findByText(/Zugangsdaten \(verschlüsselt\)/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Zugangsdaten speichern' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Zugangsdaten löschen' })).not.toBeInTheDocument();
    unmount();

    setRole('ADMIN');
    render(
      <PrimeReactProvider>
        <StageDeployKindDialog
          stage={SAMPLE_APEX_STAGE}
          onClose={vi.fn()}
          onSave={vi.fn()}
          onSaved={vi.fn()}
        />
      </PrimeReactProvider>,
    );

    expect(await screen.findByRole('button', { name: 'Zugangsdaten speichern' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Zugangsdaten löschen' })).toBeInTheDocument();
  });

  it('blendet Container-Konfiguration/Secrets für Nicht-ADMIN und Rollback für DEVELOPER aus', async () => {
    setRole('DEVELOPER');
    const { unmount } = render(
      <PrimeReactProvider>
        <ContainerStagePanel stageId="st-ct" />
      </PrimeReactProvider>,
    );

    expect(await screen.findByText(/Secrets \(verschlüsselt\)/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Container-Angaben speichern' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Secrets speichern' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Secrets löschen' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Vorherigen Stand wiederherstellen' })).not.toBeInTheDocument();
    unmount();

    setRole('PRODUCT_OWNER');
    const poRender = render(
      <PrimeReactProvider>
        <ContainerStagePanel stageId="st-ct" />
      </PrimeReactProvider>,
    );
    expect(await screen.findByRole('button', { name: 'Vorherigen Stand wiederherstellen' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Secrets speichern' })).not.toBeInTheDocument();
    poRender.unmount();

    setRole('ADMIN');
    render(
      <PrimeReactProvider>
        <ContainerStagePanel stageId="st-ct" />
      </PrimeReactProvider>,
    );
    expect(await screen.findByRole('button', { name: 'Container-Angaben speichern' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Secrets speichern' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Secrets löschen' })).toBeInTheDocument();
  });

  it('blendet Release-Rollback für DEVELOPER aus und zeigt ihn für PRODUCT_OWNER', () => {
    setRole('DEVELOPER');
    const { unmount } = render(
      <PrimeReactProvider>
        <ReleaseRollbackPanel
          projectId="proj-1"
          release={{ id: 'rel-1', version: '1.0.0', status: 'DEPLOYED_PROD' }}
          onFeedback={vi.fn()}
          onChanged={vi.fn()}
        />
      </PrimeReactProvider>,
    );
    expect(screen.queryByRole('button', { name: /Zurück auf dieses Release/i })).not.toBeInTheDocument();
    unmount();

    setRole('PRODUCT_OWNER');
    render(
      <PrimeReactProvider>
        <ReleaseRollbackPanel
          projectId="proj-1"
          release={{ id: 'rel-1', version: '1.0.0', status: 'DEPLOYED_PROD' }}
          onFeedback={vi.fn()}
          onChanged={vi.fn()}
        />
      </PrimeReactProvider>,
    );
    expect(screen.getByRole('button', { name: /Zurück auf dieses Release/i })).toBeInTheDocument();
  });

  it('blendet System-Logs leeren für Nicht-ADMIN aus und zeigt es für ADMIN', async () => {
    setRole('PRODUCT_OWNER');
    const { unmount } = render(
      <MemoryRouter>
        <PrimeReactProvider>
          <LogsPage />
        </PrimeReactProvider>
      </MemoryRouter>,
    );
    expect(await screen.findByText('System-Logs')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Leeren' })).not.toBeInTheDocument();
    unmount();

    setRole('ADMIN');
    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <LogsPage />
        </PrimeReactProvider>
      </MemoryRouter>,
    );
    expect(await screen.findByRole('button', { name: 'Leeren' })).toBeInTheDocument();
  });

  it('blendet den Pi-Deploy-Knopf im Dashboard für DEVELOPER aus und zeigt ihn für PRODUCT_OWNER', async () => {
    setRole('DEVELOPER');
    const { unmount } = render(
      <MemoryRouter>
        <PrimeReactProvider>
          <DashboardPage />
        </PrimeReactProvider>
      </MemoryRouter>,
    );
    expect(await screen.findByText('Übersicht')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Stack auf Pi aktualisieren/i })).not.toBeInTheDocument();
    unmount();

    setRole('PRODUCT_OWNER');
    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <DashboardPage />
        </PrimeReactProvider>
      </MemoryRouter>,
    );
    expect(await screen.findByRole('button', { name: /Stack auf Pi aktualisieren/i })).toBeInTheDocument();
  });

  it('sperrt Worker-Prüfbefehlsfelder (APEXlang-Ordner, Build-Profil) für Nicht-ADMIN und gibt sie für ADMIN frei (TW-568)', async () => {
    expect(canManageWorkerCommands('ADMIN')).toBe(true);
    for (const role of ['DEVELOPER', 'ARCHITECT', 'PRODUCT_OWNER', 'OPERATOR', 'SECURITY']) {
      expect(canManageWorkerCommands(role)).toBe(false);
    }

    setRole('PRODUCT_OWNER');
    const { unmount } = render(
      <PrimeReactProvider>
        <StageDeployKindDialog stage={SAMPLE_APEX_STAGE} onClose={vi.fn()} onSave={vi.fn()} onSaved={vi.fn()} />
      </PrimeReactProvider>,
    );
    expect(await screen.findByLabelText('APEXlang-Ordner im Repo')).toBeDisabled();
    unmount();

    setRole('ADMIN');
    const { unmount: unmountAdmin } = render(
      <PrimeReactProvider>
        <StageDeployKindDialog stage={SAMPLE_APEX_STAGE} onClose={vi.fn()} onSave={vi.fn()} onSaved={vi.fn()} />
      </PrimeReactProvider>,
    );
    expect(await screen.findByLabelText('APEXlang-Ordner im Repo')).toBeEnabled();
    unmountAdmin();

    const { unmount: unmountDisabledEap } = render(
      <PrimeReactProvider>
        <EapBuildFields value={{ tool: 'gradle', java: 17, server: 'eap', version: '8.0' }} onChange={vi.fn()} disabled />
      </PrimeReactProvider>,
    );
    expect(screen.getByLabelText('Build-Profil')).toBeDisabled();
    expect(screen.getByText(/Nur Administratoren \(ADMIN\) dürfen das Build-Profil ändern/)).toBeInTheDocument();
    unmountDisabledEap();

    render(
      <PrimeReactProvider>
        <EapBuildFields value={{ tool: 'gradle', java: 17, server: 'eap', version: '8.0' }} onChange={vi.fn()} disabled={false} />
      </PrimeReactProvider>,
    );
    expect(screen.getByLabelText('Build-Profil')).toBeEnabled();
  });
});
