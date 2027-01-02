import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { MaintenanceStatus, ReleaseGate } from '../types';

const apiMock = vi.hoisted(() => ({
  getMaintenance: vi.fn(),
  beginMaintenance: vi.fn(),
  endMaintenance: vi.fn(),
  getReleaseGate: vi.fn(),
  getReleaseSemverPreview: vi.fn(),
  deployReleaseToStage: vi.fn(),
}));
const user = vi.hoisted(() => ({ role: 'PRODUCT_OWNER' }));
const project = vi.hoisted(() => ({ is_self: true }));
vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/UserContext', () => ({ useUser: () => ({ currentUser: { username: 'po-test', role: user.role } }) }));
vi.mock('../context/ProjectContext', () => ({ useActiveProject: () => ({ projects: [{ id: 'p1', is_self: project.is_self }] }) }));

import { MaintenanceProvider } from '../context/MaintenanceContext';
import { MaintenanceBanner, MaintenanceButton } from './Maintenance';
import { ReleaseGatePanel } from './ReleaseGatePanel';

const OFF: MaintenanceStatus = {
  active: false, reason: '', actor: '', source: '', started_at: null, ready: false, running: [], workers: [],
  waiting: 0, suggest_end: false, promote_state: '', overdue: false,
};
const ON: MaintenanceStatus = {
  ...OFF, active: true, reason: 'Neue Version', actor: 'po-test', source: 'APP',
  started_at: new Date(Date.now() - 3900_000).toISOString(),
  running: [{ label: 'Umsetzung TW-1', worker: 'A' }],
  workers: [
    { name: 'A', state: 'WAITING', text: 'Antwort steht noch aus.' },
    { name: 'B', state: 'UNREACHABLE', text: 'Nicht erreichbar.' },
  ],
  waiting: 2,
};
const READY: MaintenanceStatus = { ...ON, running: [], workers: [{ name: 'A', state: 'READY', text: '' }], ready: true };
const GATE = {
  release_id: 'r1', is_active: true, inactive_reason: '', target_branch: 'release/1', merge_allowed: false, merge_block_reason: '',
  mergeable_count: 0, tasks: [],
  stages: [{ stage_id: 's1', name: 'prod', role: 'PROD', stage_type: 'production', current_release_version: '', allowed: true, reason: '', note: '' }],
} as unknown as ReleaseGate;

async function show(status: MaintenanceStatus, children: React.ReactNode) {
  apiMock.getMaintenance.mockResolvedValue(status);
  await act(async () => {
    render(<PrimeReactProvider><MaintenanceProvider>{children}</MaintenanceProvider></PrimeReactProvider>);
  });
}

describe('Wartung (TW-826)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    user.role = 'PRODUCT_OWNER';
    project.is_self = true;
  });

  it('zeigt ohne Wartung keinen Hinweis', async () => {
    await show(OFF, <MaintenanceBanner />);
    expect(screen.queryByTestId('maintenance-banner')).not.toBeInTheDocument();
  });

  it('nennt Grund, Person, Dauer und worauf noch gewartet wird', async () => {
    await show(ON, <MaintenanceBanner />);
    const banner = screen.getByTestId('maintenance-banner');
    for (const text of ['Neue Version', 'po-test', 'seit 1 Std. 5 Min.', 'Umsetzung TW-1 (A)', 'B: Nicht erreichbar.', '2 in der Warteschlange']) {
      expect(banner).toHaveTextContent(text);
    }
    expect(banner).not.toHaveTextContent('Bereit');
  });

  it('meldet bereit, zu lange Dauer und den Vorschlag zum Beenden', async () => {
    await show({ ...READY, overdue: true }, <MaintenanceBanner />);
    expect(screen.getByTestId('maintenance-banner')).toHaveTextContent('Bereit für den Promote');
    expect(screen.getByTestId('maintenance-banner')).toHaveTextContent('läuft schon lange');
  });

  it('schlägt nach einem fehlgeschlagenen Promote kein Ende vor', async () => {
    await show({ ...READY, promote_state: 'FAILED' }, <MaintenanceBanner />);
    expect(screen.getByTestId('maintenance-banner')).toHaveTextContent('fehlgeschlagen');
    expect(screen.getByTestId('maintenance-banner')).not.toHaveTextContent('kann beendet werden');
  });

  it('beendet nach erfolgreichem Promote mit einem Klick', async () => {
    apiMock.endMaintenance.mockResolvedValue(OFF);
    await show({ ...READY, suggest_end: true }, <MaintenanceBanner />);
    fireEvent.click(screen.getByRole('button', { name: 'Wartung beenden' }));
    await waitFor(() => expect(apiMock.endMaintenance).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByTestId('maintenance-banner')).not.toBeInTheDocument());
  });

  it('fragt sonst vor dem Beenden nach', async () => {
    apiMock.endMaintenance.mockResolvedValue(OFF);
    await show(READY, <MaintenanceBanner />);
    fireEvent.click(screen.getByRole('button', { name: 'Wartung beenden' }));
    expect(apiMock.endMaintenance).not.toHaveBeenCalled();
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Wartung beenden' }));
    await waitFor(() => expect(apiMock.endMaintenance).toHaveBeenCalledTimes(1));
  });

  it.each(['DEVELOPER', 'ARCHITECT'])('bietet %s keinen Schalter an', async (role) => {
    user.role = role;
    await show(ON, <><MaintenanceBanner /><MaintenanceButton /></>);
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('schaltet mit Grund ein', async () => {
    apiMock.beginMaintenance.mockResolvedValue(ON);
    await show(OFF, <><MaintenanceBanner /><MaintenanceButton /></>);
    fireEvent.click(screen.getByRole('button', { name: 'Wartung einschalten' }));
    expect(await screen.findByRole('button', { name: 'Einschalten' })).toBeDisabled();
    fireEvent.change(await screen.findByLabelText('Grund'), { target: { value: 'Neue Version' } });
    fireEvent.click(screen.getByRole('button', { name: 'Einschalten' }));
    await waitFor(() => expect(apiMock.beginMaintenance).toHaveBeenCalledWith('Neue Version'));
    expect(await screen.findByTestId('maintenance-banner')).toBeInTheDocument();
  });

  const openPromote = async (status: MaintenanceStatus) => {
    apiMock.getReleaseGate.mockResolvedValue(GATE);
    apiMock.getReleaseSemverPreview.mockResolvedValue({ code_version: '1.0.0' });
    await show(status, (
      <ReleaseGatePanel projectId="p1" release={{ id: 'r1', version: 'v1.0.0', updated_at: '', tasks_merged: 0, tasks_total: 0 }} onFeedback={vi.fn()} onChanged={vi.fn()} />
    ));
    fireEvent.click(await screen.findByRole('button', { name: 'Nach prod promoten' }));
    return within(await screen.findByRole('dialog'));
  };

  it('warnt im Promote-Dialog und wartet nach dem Einschalten, bis alles steht', async () => {
    apiMock.beginMaintenance.mockResolvedValue(ON);
    const dialog = await openPromote({ ...OFF, running: ON.running });
    expect(apiMock.getMaintenance).toHaveBeenLastCalledWith(true);
    expect(dialog.getByText(/Es läuft noch: Umsetzung TW-1 \(A\)/)).toBeInTheDocument();
    expect(dialog.getByRole('button', { name: 'Trotzdem promoten' })).toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: 'Wartung einschalten und warten, bis alles steht' }));
    await waitFor(() => expect(apiMock.beginMaintenance).toHaveBeenCalledWith('Promote von Release v1.0.0'));
    expect(await dialog.findByText(/KIKokon wartet/)).toBeInTheDocument();
    expect(dialog.getByRole('button', { name: 'Trotzdem promoten' })).toBeInTheDocument();
    expect(apiMock.deployReleaseToStage).not.toHaveBeenCalled();
  });

  it('gibt den Promote ohne Warnung frei, sobald alles steht', async () => {
    const dialog = await openPromote(READY);
    expect(dialog.getByText(/Bereit für den Promote/)).toBeInTheDocument();
    expect(dialog.getByRole('button', { name: 'Jetzt promoten' })).toBeInTheDocument();
  });

  it('bietet die Wartung beim Promote anderer Projekte nicht an', async () => {
    project.is_self = false;
    const dialog = await openPromote({ ...OFF, running: ON.running });
    expect(dialog.queryByText(/Es läuft noch/)).not.toBeInTheDocument();
    expect(dialog.getByRole('button', { name: 'Jetzt promoten' })).toBeInTheDocument();
  });
});
