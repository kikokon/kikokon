import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { ProjectStage } from '../types';

const apiMock = vi.hoisted(() => ({
  getApexStage: vi.fn(), setApexCredentials: vi.fn(), deleteApexCredentials: vi.fn(), pingApexStage: vi.fn(), getApexJob: vi.fn(),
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

import { StageDeployKindDialog } from './StageDeployKindDialog';

const stage: ProjectStage = {
  id: 'st-1', name: 'apextest', stage_type: 'staging', role: 'TEST', deployed_image: '', target_url: '',
  docker_image: '', portainer_webhook_url: '', is_active: true, is_current: false, order: 1,
  deploy_kind: 'apex', apex_tns_alias: '', apex_db_user: 'ADMIN', apex_workspace: '', apex_app_id: 100,
  apex_parsing_schema: '', apex_source_dir: 'apex',
};

const status = (patch = {}) => ({
  stage_id: 'st-1', deploy_kind: 'apex', secrets_key_configured: true, password_set: false, wallet_set: false,
  wallet_password_set: false, wallet_filename: '', wallet_aliases: [], credentials_updated_at: null,
  missing: ['TNS-Alias', 'DB-Passwort', 'Wallet'], ready: false, ...patch,
});

const renderDialog = (onSave = vi.fn().mockResolvedValue({}), onSaved = vi.fn(), dialogStage = stage) =>
  render(
    <PrimeReactProvider>
      <StageDeployKindDialog stage={dialogStage} onClose={vi.fn()} onSave={onSave} onSaved={onSaved} />
    </PrimeReactProvider>,
  );

describe('StageDeployKindDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getApexStage.mockResolvedValue(status());
  });

  it('speichert die APEX-Angaben über den übergebenen Endpunkt', async () => {
    const onSave = vi.fn().mockResolvedValue({});
    renderDialog(onSave);
    fireEvent.change(screen.getByLabelText('Workspace'), { target: { value: ' KUNDEN ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave.mock.calls[0][1]).toMatchObject({
      name: 'apextest', deploy_kind: 'apex', apex_workspace: 'KUNDEN', apex_app_id: 100, apex_db_user: 'ADMIN',
    });
  });

  it('lädt Passwort und Wallet hoch und zeigt danach nur „gesetzt“', async () => {
    apiMock.setApexCredentials.mockResolvedValue(
      status({ password_set: true, wallet_set: true, wallet_filename: 'Wallet_apextest.zip', wallet_aliases: ['apextest_high', 'apextest_low'] }),
    );
    renderDialog();
    await waitFor(() => expect(apiMock.getApexStage).toHaveBeenCalledWith('st-1'));
    fireEvent.change(screen.getByLabelText('DB-Passwort'), { target: { value: 'geheim' } });
    const file = new File(['zip'], 'Wallet_apextest.zip', { type: 'application/zip' });
    fireEvent.change(screen.getByLabelText(/Wallet-ZIP/), { target: { files: [file] } });
    fireEvent.click(screen.getByRole('button', { name: 'Zugangsdaten speichern' }));
    await waitFor(() => expect(apiMock.setApexCredentials).toHaveBeenCalledWith('st-1', { dbPassword: 'geheim', walletPassword: '', wallet: file, testUser: '', testPassword: '' }));
    await waitFor(() => expect(screen.getByText('Wallet_apextest.zip ✓')).toBeInTheDocument());
    expect((screen.getByLabelText('DB-Passwort') as HTMLInputElement).value).toBe('');
  });

  it('testet die Verbindung im Hintergrund und fragt den Auftrag ab, bis er fertig ist', async () => {
    apiMock.getApexStage.mockResolvedValue(status({ password_set: true, wallet_set: true, missing: [] , ready: true }));
    const job = { id: 'job-1', stage_id: 'st-1', kind: 'PING', status: 'RUNNING', commit_sha: '', message: '', output: '',
      result: {}, triggered_by: '', created_at: '2026-12-09T17:00:00Z', finished_at: null };
    apiMock.pingApexStage.mockResolvedValue(job);
    apiMock.getApexJob.mockResolvedValue({ ...job, status: 'DONE', message: 'Verbunden: DB 23.26, APEX 26.2.1' });
    renderDialog();
    const btn = await screen.findByRole('button', { name: 'Verbindung testen' });
    await waitFor(() => expect(btn).toBeEnabled());
    fireEvent.click(btn);
    await waitFor(() => expect(apiMock.pingApexStage).toHaveBeenCalledWith('st-1'));
    await waitFor(() => expect(apiMock.getApexJob).toHaveBeenCalledWith('job-1'), { timeout: 5000 });
    await waitFor(() => expect(notifyMock.success).toHaveBeenCalledWith('Verbunden: DB 23.26, APEX 26.2.1', 'Verbindung'));
  });

  it('warnt, wenn im Backend der Schlüssel fehlt', async () => {
    apiMock.getApexStage.mockResolvedValue(status({ secrets_key_configured: false }));
    renderDialog();
    expect(await screen.findByText(/KIKOKON_SECRETS_KEY/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Zugangsdaten speichern' })).toBeDisabled();
  });

  it('deaktiviert bei inaktiver Stage nur schreibende APEX-Aufträge und zeigt den Grund', async () => {
    apiMock.getApexStage.mockResolvedValue(status({ missing: [], ready: true, smoke_ready: true }));
    renderDialog(undefined, undefined, { ...stage, is_active: false });

    await waitFor(() => expect(screen.getByRole('button', { name: 'Verbindung testen' })).toBeEnabled());
    expect(screen.getByRole('button', { name: 'Smoke-Test' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Stand aus Test-DB holen' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'DB-Skripte einspielen' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Schema vorbereiten' })).toBeDisabled();
    expect(screen.getByText('Die Stage ist inaktiv. Bitte zuerst aktivieren.')).toBeInTheDocument();
  });

  it('erlaubt schreibende APEX-Aufträge bei aktiver und bereiter Stage', async () => {
    apiMock.getApexStage.mockResolvedValue(status({ missing: [], ready: true }));
    renderDialog();

    await waitFor(() => expect(screen.getByRole('button', { name: 'DB-Skripte einspielen' })).toBeEnabled());
    expect(screen.getByRole('button', { name: 'Schema vorbereiten' })).toBeEnabled();
    expect(screen.queryByText('Die Stage ist inaktiv. Bitte zuerst aktivieren.')).not.toBeInTheDocument();
  });
});
