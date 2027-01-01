import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { ContainerStageStatus } from '../types';

const apiMock = vi.hoisted(() => ({
  getContainerStage: vi.fn(), updateContainerStage: vi.fn(), setContainerSecrets: vi.fn(), deleteContainerSecrets: vi.fn(),
  checkContainerStage: vi.fn(), rollbackContainerStage: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({
    currentUser: { id: 1, username: 'admin-test', display_name: 'Admin', role: 'ADMIN', avatar_color: '#0d9488' },
    users: [],
    setCurrentUser: vi.fn(),
    refreshUsers: vi.fn(),
  }),
}));

import { ContainerStagePanel, parseEnvLines } from './ContainerStagePanel';

const status = (patch: Partial<ContainerStageStatus> = {}): ContainerStageStatus => ({
  stage_id: 'st-1', deploy_kind: 'container', role: 'TEST', target_url: 'http://192.0.2.183:8090/',
  runtime: 'docker', ssh_host: '192.0.2.183', ssh_port: 22, ssh_user: 'runner', ssh_host_key: '', image_repository: '',
  platform: 'linux/amd64', container_name: 'jakarta-test', network: 'tw-test', host_port: 8090, container_port: 8080,
  health_path: '/api/health', db_health_path: '/api/health/db', env_vars: { APP_MODE: 'test' }, db_jdbc_url: '', db_user: '',
  migrate_command: '', smoke_routes: ['/'], health_timeout_seconds: 180, secrets_key_configured: true, private_key_set: false,
  db_password_set: true, db_wallet_set: false, db_wallet_filename: '', secret_env_keys: ['API_SECRET'], secrets_updated_at: null,
  current_image_ref: '', previous_image_ref: '', health_status: '', health_checked_at: null,
  db_migration_user: '', db_expected_service: '', db_schema: '', db_required_privileges: [], db_tool_image: '',
  db_migration_password_set: false, db_check_missing: '', db_required_privileges_effective: ['CREATE SESSION', 'CREATE TABLE'],
  db_schema_version: '', registry_base_url: '', registry_username: '', registry_token_set: false, smoke_user: '', smoke_password_set: false,
  registry_effective: 'http://192.0.2.221:3030', publish_localhost_only: false, smoke_rollback: true,
  missing: ['Hostschlüssel', 'SSH-Schlüssel'], ready: false, jobs: [], ...patch,
});

const renderPanel = () => render(<PrimeReactProvider><ContainerStagePanel stageId="st-1" /></PrimeReactProvider>);

describe('ContainerStagePanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getContainerStage.mockResolvedValue(status());
  });

  it('speichert Laufzeit, Port und Umgebung', async () => {
    apiMock.updateContainerStage.mockResolvedValue(status());
    renderPanel();
    const port = await screen.findByLabelText('Host-Port');
    fireEvent.change(port, { target: { value: '8095' } });
    fireEvent.change(screen.getByLabelText(/Umgebungsvariablen/), { target: { value: 'APP_MODE=test\nLOG_LEVEL=INFO' } });
    fireEvent.click(screen.getByRole('button', { name: 'Container-Angaben speichern' }));
    await waitFor(() => expect(apiMock.updateContainerStage).toHaveBeenCalledTimes(1));
    expect(apiMock.updateContainerStage.mock.calls[0][1]).toMatchObject({
      runtime: 'docker', host_port: 8095, env_vars: { APP_MODE: 'test', LOG_LEVEL: 'INFO' }, smoke_routes: ['/'],
    });
  });

  it('zeigt Secrets nur als gesetzt und fehlende Angaben', async () => {
    renderPanel();
    expect(await screen.findByText('DB-Passwort ✓')).toBeTruthy();
    expect(screen.getByText('API_SECRET')).toBeTruthy();
    expect(screen.getByTestId('container-missing').textContent).toContain('Hostschlüssel');
    expect((screen.getByRole('button', { name: 'Verbindung prüfen' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('zeigt Schritte und Diagnose eines fehlgeschlagenen Laufs', async () => {
    apiMock.getContainerStage.mockResolvedValue(status({
      ready: true, missing: [], current_image_ref: 'reg/x@sha256:' + '1'.repeat(64), health_status: 'UP',
      jobs: [{
        id: 'j1', stage_id: 'st-1', kind: 'DEPLOY', status: 'FAILED', commit_sha: 'c'.repeat(40), image_ref: 'reg/x@sha256:' + '2'.repeat(64),
        running_digest: '', health_status: 'DOWN', smoke_status: 'SKIPPED', failed_step: 'health', diagnosis: {},
        message: 'Health-Check fehlgeschlagen', restored_previous: true, release_id: null, triggered_by: '',
        created_at: '2026-12-12T10:00:00Z', finished_at: '2026-12-12T10:02:00Z',
        steps: [{ step: 'health', label: 'Health-Check', status: 'FAILED', message: 'HTTP 503', log: 'Fehler beim Deploy', started_at: 'a', finished_at: 'b' }],
      }],
    }));
    renderPanel();
    expect(await screen.findByText('Health-Check: FAILED')).toBeTruthy();
    expect(screen.getByText('vorheriger Stand wiederhergestellt')).toBeTruthy();
    expect(screen.getByText('Fehler beim Deploy')).toBeTruthy();
    expect(screen.getByTestId('container-current-digest').textContent).toContain('sha256:1111');
  });

  it('zeigt Flyway-Sollwerte, Migrationspasswort und Schema-Version (TW-207)', async () => {
    apiMock.getContainerStage.mockResolvedValue(status({
      migrate_command: '/opt/flyway/flyway migrate', db_schema_version: '3',
      db_check_missing: 'Für die DB-Vorprüfung fehlt: erwartetes Schema.',
      jobs: [{
        id: 'j2', stage_id: 'st-1', kind: 'DEPLOY', status: 'FAILED', commit_sha: 'c'.repeat(40), image_ref: 'reg/x@sha256:' + '2'.repeat(64),
        running_digest: '', health_status: '', smoke_status: 'SKIPPED', failed_step: 'flyway', diagnosis: {},
        message: 'Flyway-Migration fehlgeschlagen', restored_previous: false, release_id: 'r1', triggered_by: '',
        migration_status: 'FAILED', schema_version: '3',
        created_at: '2026-12-12T10:00:00Z', finished_at: '2026-12-12T10:02:00Z', steps: [],
      }],
    }));
    apiMock.updateContainerStage.mockResolvedValue(status({ migrate_command: '/opt/flyway/flyway migrate' }));
    apiMock.setContainerSecrets.mockResolvedValue(status());
    renderPanel();
    expect(await screen.findByText('Migration fehlgeschlagen · Schema v3')).toBeTruthy();
    expect(screen.getByText('Für die DB-Vorprüfung fehlt: erwartetes Schema.')).toBeTruthy();
    expect(screen.getByText('Migrationspasswort –')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Erwartetes Schema'), { target: { value: 'PILOT' } });
    fireEvent.change(screen.getByLabelText(/Benötigte Rechte/), { target: { value: 'CREATE SESSION\nCREATE TABLE' } });
    fireEvent.click(screen.getByRole('button', { name: 'Container-Angaben speichern' }));
    await waitFor(() => expect(apiMock.updateContainerStage).toHaveBeenCalledTimes(1));
    expect(apiMock.updateContainerStage.mock.calls[0][1]).toMatchObject({
      db_schema: 'PILOT', db_required_privileges: ['CREATE SESSION', 'CREATE TABLE'],
    });
    fireEvent.change(screen.getByLabelText('Passwort des Migrationsbenutzers'), { target: { value: 'geheim' } });
    fireEvent.click(screen.getByRole('button', { name: 'Secrets speichern' }));
    await waitFor(() => expect(apiMock.setContainerSecrets).toHaveBeenCalledTimes(1));
    expect(apiMock.setContainerSecrets.mock.calls[0][1]).toMatchObject({ migrationPassword: 'geheim' });
  });

  it('speichert den Smoke-Zugang und leert danach die Felder (TW-278)', async () => {
    apiMock.setContainerSecrets.mockResolvedValue(status({ smoke_user: 'smoke', smoke_password_set: true }));
    renderPanel();
    expect(await screen.findByText('Smoke-Zugang –')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Smoke-Benutzer'), { target: { value: ' smoke ' } });
    fireEvent.change(screen.getByLabelText('Smoke-Passwort'), { target: { value: 'geheim' } });
    fireEvent.click(screen.getByRole('button', { name: 'Secrets speichern' }));
    await waitFor(() => expect(apiMock.setContainerSecrets).toHaveBeenCalledTimes(1));
    expect(apiMock.setContainerSecrets.mock.calls[0][1]).toMatchObject({ smokeUser: 'smoke', smokePassword: 'geheim' });
    expect(await screen.findByText('Smoke-Zugang smoke ✓')).toBeTruthy();
    expect((screen.getByLabelText('Smoke-Passwort') as HTMLInputElement).value).toBe('');
  });

  it('entfernt nur den Smoke-Zugang (TW-278)', async () => {
    apiMock.getContainerStage.mockResolvedValue(status({ smoke_user: 'smoke', smoke_password_set: true }));
    apiMock.setContainerSecrets.mockResolvedValue(status());
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: 'Smoke-Zugang entfernen' }));
    await waitFor(() => expect(apiMock.setContainerSecrets).toHaveBeenCalledWith('st-1', { smokeClear: true }));
    expect(await screen.findByText('Smoke-Zugang –')).toBeTruthy();
    expect(apiMock.deleteContainerSecrets).not.toHaveBeenCalled();
  });

  it('speichert Bindung an 127.0.0.1 und Registry je Stage samt Token (TW-269)', async () => {
    apiMock.updateContainerStage.mockResolvedValue(status({ registry_base_url: 'https://fra.ocir.io', publish_localhost_only: true }));
    apiMock.setContainerSecrets.mockResolvedValue(status({ registry_base_url: 'https://fra.ocir.io', registry_token_set: true }));
    renderPanel();
    expect((await screen.findByTestId('container-registry-effective')).textContent).toContain('192.0.2.221:3030');
    fireEvent.click(screen.getByLabelText(/nur auf 127.0.0.1/));
    fireEvent.change(screen.getByLabelText(/Registry-Basis der Stage/), { target: { value: 'https://fra.ocir.io' } });
    fireEvent.change(await screen.findByLabelText(/Registry-Benutzer/), { target: { value: 'ns/twdeploy' } });
    fireEvent.click(screen.getByRole('button', { name: 'Container-Angaben speichern' }));
    await waitFor(() => expect(apiMock.updateContainerStage).toHaveBeenCalledTimes(1));
    expect(apiMock.updateContainerStage.mock.calls[0][1]).toMatchObject({
      publish_localhost_only: true, registry_base_url: 'https://fra.ocir.io', registry_username: 'ns/twdeploy',
    });
    fireEvent.change(await screen.findByLabelText(/Registry-Token der Stage/), { target: { value: 'tok' } });
    fireEvent.click(screen.getByRole('button', { name: 'Secrets speichern' }));
    await waitFor(() => expect(apiMock.setContainerSecrets).toHaveBeenCalledTimes(1));
    expect(apiMock.setContainerSecrets.mock.calls[0][1]).toMatchObject({ registryToken: 'tok' });
    expect(await screen.findByText('Registry-Token ✓')).toBeTruthy();
  });

  it('zeigt den Wallet-Hinweis für TNS-Alias in der Flyway-Vorprüfung (TW-269)', async () => {
    apiMock.getContainerStage.mockResolvedValue(status({
      migrate_command: '/opt/flyway/flyway migrate', db_jdbc_url: 'jdbc:oracle:thin:@pilot_low?TNS_ADMIN=/opt/tw-wallet',
      db_check_missing: 'Für die DB-Vorprüfung fehlt: Wallet zum TNS-Alias pilot_low.',
    }));
    renderPanel();
    expect(await screen.findByText(/Wallet der Stage read-only unter \/opt\/tw-wallet/)).toBeTruthy();
    expect(screen.getByTestId('container-db-missing').textContent).toContain('Wallet zum TNS-Alias pilot_low');
  });

  it('schaltet den Rücksprung nach rotem Smoke-Test ab und zeigt die Rückmeldung ohne Task (TW-275)', async () => {
    apiMock.updateContainerStage.mockResolvedValue(status({ smoke_rollback: false }));
    apiMock.getContainerStage.mockResolvedValue(status({
      jobs: [{
        id: 'j2', stage_id: 'st-1', kind: 'DEPLOY', status: 'FAILED', commit_sha: 'd'.repeat(40), image_ref: 'reg/x@sha256:' + '2'.repeat(64),
        running_digest: 'sha256:' + '2'.repeat(64), health_status: 'UP', smoke_status: 'FAILED', failed_step: 'smoke',
        diagnosis: { reported_to: [], feedback_target: 'release', feedback_note: 'Container-Stage: Smoke-Test rot' },
        message: 'Smoke-Test nicht grün', restored_previous: true, release_id: 'r1', triggered_by: '',
        created_at: '2026-12-12T10:00:00Z', finished_at: '2026-12-12T10:02:00Z', steps: [],
      }],
    }));
    renderPanel();
    expect((await screen.findByTestId('container-feedback-note')).textContent).toContain('Smoke-Test rot');
    const box = screen.getByLabelText(/Nach rotem Smoke-Test/);
    fireEvent.click(box);
    fireEvent.click(screen.getByRole('button', { name: 'Container-Angaben speichern' }));
    await waitFor(() => expect(apiMock.updateContainerStage).toHaveBeenCalledTimes(1));
    expect(apiMock.updateContainerStage.mock.calls[0][1]).toMatchObject({ smoke_rollback: false });
  });

  it('lehnt ungültige Umgebungszeilen ab', () => {
    expect(parseEnvLines('A=1\n# Kommentar\nB=x=y')).toEqual({ A: '1', B: 'x=y' });
    expect(() => parseEnvLines('kaputt')).toThrow();
  });
});
