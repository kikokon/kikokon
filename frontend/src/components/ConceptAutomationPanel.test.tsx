import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import type { ConceptAutomationPreview, ConceptAutomationRun } from '../types';

const apiMock = vi.hoisted(() => ({
  getConceptAutomation: vi.fn(),
  startConceptAutomation: vi.fn(),
  actOnConceptAutomation: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/SettingsContext', () => ({
  useSettings: () => ({ settings: { ai_worker_profiles: [{ id: 'worker-opus', name: 'Claude Opus', kind: 'CLI', enabled: true }] } }),
}));

import { ConceptAutomationPanel } from './ConceptAutomationPanel';

const PREVIEW: ConceptAutomationPreview = {
  thread_id: 'th-1',
  thread_key: 'TH-30',
  title: 'Konzept',
  can_start: true,
  block_reason: '',
  default_profile: { id: 'worker-opus', name: 'Claude Opus' },
  releases: [{ id: 'r1', version: '2.0', title: 'Release', status: 'PLANNED', target_branch: 'main', task_count: 2 }],
  tasks: [
    { task_id: 't1', task_key: 'TW-1', title: 'Endpunkt', thread_key: 'TH-31', plan_step: 1, plan_key: 'A1', status: 'TODO', task_kind: 'UMSETZUNG', release_version: '2.0', waiting_for: [], state: 'next', note: '' },
    { task_id: 't2', task_key: 'TW-2', title: 'Maske', thread_key: 'TH-32', plan_step: 2, plan_key: 'B1', status: 'TODO', task_kind: 'UMSETZUNG', release_version: '', waiting_for: ['TW-1'], state: 'attention', note: 'Bitte dem Task einen Release zuordnen.' },
  ],
  open_count: 2,
  checkpoints: ['Nach jedem Task: Halt vor „PR mergen“.', 'Test-Bereitstellung und Prod-Promotion löst der Lauf nie aus.'],
  warnings: ['TW-2: Bitte dem Task einen Release zuordnen.'],
  run: null,
};

function makeRun(overrides: Partial<ConceptAutomationRun> = {}): ConceptAutomationRun {
  return {
    id: 'crun-1',
    thread_id: 'th-1',
    state: 'ACTIVE',
    profile_id: '',
    only_profile: false,
    current_task_id: 't1',
    current_task_key: 'TW-1',
    current_task_title: 'Endpunkt',
    current_step_label: 'Umsetzung',
    halt_code: '',
    halt_reason: '',
    halt_actions: [],
    skipped_task_ids: [],
    history: [],
    triggered_by: 'morgan',
    created_at: '2026-12-07T22:00:00Z',
    updated_at: '2026-12-07T22:00:00Z',
    ...overrides,
  };
}

const renderPanel = () =>
  render(
    <MemoryRouter>
      <PrimeReactProvider>
        <ConceptAutomationPanel threadId="th-1" />
      </PrimeReactProvider>
    </MemoryRouter>,
  );

describe('ConceptAutomationPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('zeigt beim Vorbereiten Reihenfolge, Ziel-Release, Profil und Freigabepunkte und startet erst auf Klick', async () => {
    apiMock.getConceptAutomation.mockResolvedValue(PREVIEW);
    apiMock.startConceptAutomation.mockResolvedValue({ ...PREVIEW, can_start: false, run: makeRun() });
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Automatiklauf vorbereiten' }));
    const order = await screen.findByRole('list', { name: 'Reihenfolge der Tasks' });
    expect(order.children).toHaveLength(2);
    expect(screen.getByText('als nächster')).toBeInTheDocument();
    expect(screen.getByText('hält hier an')).toBeInTheDocument();
    expect(screen.getByText(/2\.0 · Release \(2 Tasks, Zielbranch main\)/)).toBeInTheDocument();
    expect(screen.getByText('Nach jedem Task: Halt vor „PR mergen“.')).toBeInTheDocument();
    expect(screen.getByText('TW-2: Bitte dem Task einen Release zuordnen.')).toBeInTheDocument();
    expect(apiMock.startConceptAutomation).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Automatiklauf starten' }));
    await waitFor(() => expect(apiMock.startConceptAutomation).toHaveBeenCalledWith('th-1', { profile_id: '', only_profile: false }));
    expect(await screen.findByText('läuft')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /TW-1 · Endpunkt/ })).toBeInTheDocument();
  });

  it('sperrt den Start mit Begründung', async () => {
    apiMock.getConceptAutomation.mockResolvedValue({ ...PREVIEW, can_start: false, block_reason: 'Alle Tasks dieses Konzepts sind bereits erledigt.' });
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Automatiklauf vorbereiten' }));
    expect(await screen.findByText('Alle Tasks dieses Konzepts sind bereits erledigt.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Automatiklauf starten' })).toBeDisabled();
  });

  it('zeigt einen Halt am Task mit Grund und überspringt den Task auf Wunsch', async () => {
    const halted = makeRun({
      state: 'HALTED',
      halt_code: 'TASK',
      halt_reason: 'TW-1: PR #12 ist freigegeben. Jetzt entscheidet der PO: „PR mergen“.',
      halt_actions: [
        { id: 'resume', label: 'Erneut prüfen und fortsetzen' },
        { id: 'skip_task', label: 'Diesen Task überspringen' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
    });
    apiMock.getConceptAutomation.mockResolvedValue({ ...PREVIEW, can_start: false, run: halted });
    apiMock.actOnConceptAutomation.mockResolvedValue({ ...PREVIEW, can_start: false, run: makeRun({ current_task_id: 't2', current_task_key: 'TW-2', current_task_title: 'Maske' }) });
    renderPanel();

    expect(await screen.findByText(/PR #12 ist freigegeben/)).toBeInTheDocument();
    expect(screen.getByText(/Die Entscheidung fällt am Task/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Automatiklauf vorbereiten' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Diesen Task überspringen' }));

    await waitFor(() => expect(apiMock.actOnConceptAutomation).toHaveBeenCalledWith('crun-1', 'skip_task', undefined));
    expect(await screen.findByRole('button', { name: /TW-2 · Maske/ })).toBeInTheDocument();
  });

  it('wechselt beim Fortsetzen das Worker-Profil, auch weg von einem deaktivierten', async () => {
    const halted = makeRun({
      state: 'HALTED',
      profile_id: 'worker-codex',
      only_profile: true,
      halt_code: 'TASK_START',
      halt_reason: 'TW-1: Worker-Profil „Codex CLI“ ist deaktiviert.',
      halt_actions: [
        { id: 'resume', label: 'Erneut prüfen und fortsetzen' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
    });
    apiMock.getConceptAutomation.mockResolvedValue({ ...PREVIEW, can_start: false, run: halted });
    apiMock.actOnConceptAutomation.mockResolvedValue({ ...PREVIEW, can_start: false, run: makeRun({ profile_id: 'worker-opus' }) });
    renderPanel();

    expect(await screen.findByText('worker-codex (deaktiviert)', { selector: 'span' })).toBeInTheDocument();
    fireEvent.click(screen.getByText('worker-codex (deaktiviert)', { selector: 'span' }));
    fireEvent.click(await screen.findByRole('option', { name: 'Claude Opus' }));
    expect(screen.getByText(/Gilt ab dem nächsten Task/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Erneut prüfen und fortsetzen' }));

    await waitFor(() =>
      expect(apiMock.actOnConceptAutomation).toHaveBeenCalledWith('crun-1', 'resume', { profile_id: 'worker-opus', only_profile: true }),
    );
    expect(notifyMock.success).toHaveBeenCalledWith('Worker-Profil gewechselt auf Claude Opus.');
    expect(await screen.findByTestId('concept-automation-profile-info')).toHaveTextContent('Worker-Profil: Claude Opus');
  });

  it('warnt vor dem Start eines Konzept-Automatiklaufs bei parallelem Lauf und zeigt danach den Hinweis', async () => {
    const otherRun = {
      kind: 'RELEASE' as const,
      kind_label: 'Release',
      id: 'rrun-1',
      state: 'ACTIVE' as const,
      state_label: 'läuft',
      label: 'Release DRAFT-34 – JSF Umstellung',
      release_id: 'r0',
      release_version: 'DRAFT-34',
      release_title: 'JSF Umstellung',
      current_task_id: 't236',
      current_task_key: 'TW-236',
      current_task_title: 'EAP Basis',
      project_id: 'p1',
      project_name: 'JSF/EAP',
      application_id: 'a1',
      application_name: 'JSF-App',
      route: '/projects?project=p1&release=r0',
    };
    apiMock.getConceptAutomation.mockResolvedValue({ ...PREVIEW, parallel_runs: [otherRun] });
    apiMock.startConceptAutomation.mockResolvedValue({
      ...PREVIEW,
      can_start: false,
      run: makeRun(),
      parallel_runs: [otherRun],
    });
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Automatiklauf vorbereiten' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Automatiklauf starten' }));
    expect(apiMock.startConceptAutomation).not.toHaveBeenCalled();

    fireEvent.click(await screen.findByRole('button', { name: 'Trotzdem starten' }));
    await waitFor(() =>
      expect(apiMock.startConceptAutomation).toHaveBeenCalledWith('th-1', {
        profile_id: '',
        only_profile: false,
        confirm_parallel: true,
      }),
    );

    const notice = await screen.findByTestId('parallel-automation-notice');
    expect(notice).toHaveTextContent('Weiterer Automatiklauf aktiv:');
    expect(notice).toHaveTextContent('Release DRAFT-34');
  });
});
