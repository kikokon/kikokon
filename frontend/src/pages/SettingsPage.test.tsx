import { useEffect } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { BrowserRouter, Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import type { OperatingProfileInfo, RoleProfile } from '../types';

const SAMPLE_PROFILES: RoleProfile[] = [
  {
    key: 'ADMIN',
    label: 'Administrator',
    start_route: '/',
    hidden_routes: [],
    extra_nav: [],
    dashboard_tiles: [],
    thread_templates: [],
    updated_at: '2026-12-01T10:00:00Z',
  },
  {
    key: 'ARCHITECT',
    label: 'Architekt',
    start_route: '/',
    hidden_routes: [],
    extra_nav: [],
    dashboard_tiles: [],
    thread_templates: [],
    updated_at: '2026-12-01T10:00:00Z',
  },
  {
    key: 'DEVELOPER',
    label: 'Entwickler',
    start_route: '/',
    hidden_routes: [],
    extra_nav: [],
    dashboard_tiles: [],
    thread_templates: [],
    updated_at: '2026-12-01T10:00:00Z',
  },
  {
    key: 'OPERATOR',
    label: 'Infrastruktur/Betrieb',
    start_route: '/',
    hidden_routes: [],
    extra_nav: [
      {
        to: '/applications',
        label: 'Anwendungen',
        icon: 'pi pi-sitemap',
        group: 'WISSEN & QUALITÄT',
      },
    ],
    dashboard_tiles: [],
    thread_templates: [],
    updated_at: '2026-12-01T10:00:00Z',
  },
  {
    key: 'PRODUCT_OWNER',
    label: 'Product Owner',
    start_route: '/',
    hidden_routes: [],
    extra_nav: [],
    dashboard_tiles: [],
    thread_templates: [],
    updated_at: '2026-12-01T10:00:00Z',
  },
  {
    key: 'SECURITY',
    label: 'Security/Schwachstellen',
    start_route: '/',
    hidden_routes: [],
    extra_nav: [],
    dashboard_tiles: [],
    thread_templates: [],
    updated_at: '2026-12-01T10:00:00Z',
  },
];

const user = vi.hoisted(() => ({ role: 'ADMIN' }));
const apiMock = vi.hoisted(() => ({
  getGitServerStatus: vi.fn(async () => ({ server: 'forgejo', error: '', values: [] })),
  listWorkers: vi.fn(async () => [] as typeof workers),
  orderWorkers: vi.fn(),
  saveWorker: vi.fn(),
  deleteWorker: vi.fn(),
  setWorkerState: vi.fn(),
  getWorkerScaling: vi.fn(),
  setupWorkerRepo: vi.fn(),
  getRoleProfiles: vi.fn(),
  updateRoleProfile: vi.fn(),
  toggleProjectPause: vi.fn(),
  listNotificationChannelTypes: vi.fn(async () => []),
  listNotificationChannels: vi.fn(async () => []),
  getWorkerAdapters: vi.fn(async () => [] as { value: string; label: string }[]),
  getWorkerModels: vi.fn(async (cli: string) => ({ cli, models: [], default: '', supported: false, error: '' })),
  getSuperpowersSkills: vi.fn(async () => [
    { id: 'grill-me', name: 'Grill Me', phase: 'REFINEMENT', token_weight: '', instruction: '' },
    { id: 'test-driven-development', name: 'Test-Driven Development', phase: 'IMPLEMENTATION', token_weight: '', instruction: '' },
    { id: 'systematic-debugging', name: 'Systematic Debugging', phase: 'IMPLEMENTATION', token_weight: '', instruction: '' },
  ]),
}));

const notifyMock = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
  warn: vi.fn(),
}));

const { MOCK_SETTINGS_VALUE, MOCK_PROJECTS_VALUE } = vi.hoisted(() => ({
  MOCK_SETTINGS_VALUE: {
    settings: {
      max_context_tokens: 60000,
      cost_per_1k_tokens_eur: 0.012,
      litellm_default_model: 'claude',
      litellm_audit_model: 'claude',
      prompt_retention_days: 90,
      concept_summary_trigger_chars: 30000,
      concept_recent_messages: 8,
      concept_doc_max_chars: 120000,
      default_budget_sp: 25,
      worker_idle_threshold_minutes: 15,
      ui_polling_seconds: 30,
      worker_host: '192.0.2.183',
      forgejo_base_url: 'http://localhost:3001',
      litellm_base_url: 'http://litellm:4000/v1',
      default_task_category: 'HOME_ASSISTANT',
      default_username: 'Morgan',
      default_training_audience: 'Endanwender & Support',
      log_level: 'WARNING',
      brand_product_name: 'KIKokon',
      brand_primary_color: '#6142C4',
      brand_accent_color: '#E8A33D',
      brand_logo_data_url: '',
      brand_mark_data_url: '',
      updated_at: '2026-12-01T10:00:00Z',
    },
    loading: false,
    saveSettings: vi.fn(),
    resetSettings: vi.fn(),
  },
  MOCK_PROJECTS_VALUE: { projects: [] as { id: string; name: string; git_url: string }[], refreshProjects: vi.fn() },
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({
  useNotify: () => notifyMock,
}));
vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => MOCK_PROJECTS_VALUE,
}));
vi.mock('../context/SettingsContext', () => ({
  useSettings: () => MOCK_SETTINGS_VALUE,
}));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({
    currentUser: { id: 1, username: 'admin-test', display_name: 'Admin', role: user.role, avatar_color: '#0d9488' },
    users: [],
    setCurrentUser: vi.fn(),
    refreshUsers: vi.fn(),
  }),
}));

import { SettingsPage } from './SettingsPage';
import { SettingsFormProvider, useSettingsForm } from '../components/settings/settingsForm';
import { WorkerManagement } from '../components/settings/WorkerManagement';
import { hasUnsavedInput } from '../utils/unsavedInput';

const renderArea = (path: string) =>
  render(
    <PrimeReactProvider>
      <MemoryRouter initialEntries={[`/settings/${path}`]}>
        <SettingsPage />
      </MemoryRouter>
    </PrimeReactProvider>
  );

const openArea = (label: string) => fireEvent.click(screen.getByRole('link', { name: label }));

const workers = ['A', 'B'].map((name, index) => ({
  id: index + 1, position: index + 1, name, address: 'https://example.org',
  max_parallel: 2, repo_root: '', auto_ensure_repo: false, always_on: false, reachable: false as boolean | null,
  operating_state: 'ACTIVE' as 'ACTIVE' | 'DRAINING' | 'OFF', repo_setups: {},
  hold_reasons: [] as { code: string; text: string; blocks_off: boolean }[],
  wol_mac: '', wol_broadcast: null, project_ids: [], access_refusal: '', token_rejected: false,
  token_set: true, token_set_at: '2026-12-01T10:00:00Z',
  agents: [true, false, null].map((installed, n) => (
    { label: ['Claude Code CLI', 'Codex CLI', 'Gemini CLI'][n], installed: index === 0 ? installed : null }
  )),
  capabilities: index === 0 ? ['jobs'] : [], cached_models: { cli: [{ id: 'test', label: `Modell ${name}` }] },
}));

it('speichert die Grenzen für Anmeldeversuche (TW-869)', async () => {
  renderArea('anwendung/sicherheit');
  for (const [label, value] of [
    ['Versuche je Adresse', '20'], ['Versuche je Konto und Adresse', '4'], ['Zeitfenster (Sekunden)', '10'],
  ]) {
    const input = await screen.findByLabelText(label);
    fireEvent.change(input, { target: { value } });
    fireEvent.blur(input);
  }
  fireEvent.click(screen.getByRole('button', { name: /Änderungen speichern/ }));
  await waitFor(() => expect(MOCK_SETTINGS_VALUE.saveSettings).toHaveBeenCalledWith({
    login_address_limit: 20, login_pair_limit: 4, login_window_seconds: 10,
  }));
});

describe('Worker-Verwaltung (TW-628)', () => {
  it('speichert den Schalter je Worker', async () => {
    apiMock.saveWorker.mockResolvedValueOnce({ ...workers[0], auto_ensure_repo: true });
    renderArea('anwendung/worker');
    fireEvent.click(await screen.findByRole('button', { name: 'A bearbeiten' }));
    const toggle = screen.getByLabelText('Fehlende Repos automatisch anlegen');
    expect(toggle).not.toBeChecked();
    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole('button', { name: 'Worker speichern' }));
    expect(apiMock.saveWorker).toHaveBeenCalledWith(1, { auto_ensure_repo: true });
  });

  it('schaltet „Läuft dauerhaft“ ein und blendet dabei die Weckangaben aus (TW-762)', async () => {
    apiMock.saveWorker.mockResolvedValueOnce({ ...workers[0], always_on: true });
    renderArea('anwendung/worker');
    fireEvent.click(await screen.findByRole('button', { name: 'A bearbeiten' }));
    const toggle = screen.getByLabelText('Läuft dauerhaft');
    expect(toggle).not.toBeChecked();
    expect(screen.getByLabelText('Wake-on-LAN MAC-Adresse')).toBeInTheDocument();
    fireEvent.click(toggle);
    expect(screen.queryByLabelText(/Wake-on-LAN/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Worker speichern' }));
    expect(apiMock.saveWorker).toHaveBeenCalledWith(1, { always_on: true });
    expect(await screen.findByText('Läuft dauerhaft · nicht erreichbar')).toBeInTheDocument();
  });

  it('nennt beim abgelehnten Worker den Grund (TW-820)', async () => {
    apiMock.listWorkers.mockReset();
    apiMock.listWorkers.mockResolvedValueOnce([{ ...workers[0], access_refusal: 'Abo angemeldet.' }, workers[1]]);
    renderArea('anwendung/worker');
    expect(await screen.findAllByText('Abo angemeldet.')).toHaveLength(1);
  });

  it('nennt nur beim Worker mit falschem Token den Grund (TW-857)', async () => {
    apiMock.listWorkers.mockReset();
    apiMock.listWorkers.mockResolvedValueOnce([{ ...workers[0], token_rejected: true }, workers[1]]);
    renderArea('anwendung/worker');
    expect(await screen.findAllByText(/Token passt nicht/)).toHaveLength(1);
  });

  it('zeigt je Worker die gemeldeten Agenten (TW-819)', async () => {
    renderArea('anwendung/worker');
    expect(await screen.findByText('Agenten · Claude Code CLI · Nicht installiert: Codex CLI · Unbekannt: Gemini CLI')).toBeInTheDocument();
    expect(screen.getByText('Agenten · unbekannt')).toBeInTheDocument();
  });

  it('leert einen Worker erst nach Bestätigung und kehrt ohne Rückfrage zurück (TW-766)', async () => {
    apiMock.setWorkerState
      .mockResolvedValueOnce({ ...workers[0], operating_state: 'DRAINING' })
      .mockResolvedValueOnce(workers[0]);
    renderArea('anwendung/worker');
    fireEvent.click(await screen.findByRole('button', { name: 'A: Leeren' }));
    expect(apiMock.setWorkerState).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: 'Leeren' }));
    expect(await screen.findByText(/Wird geleert/)).toBeInTheDocument();
    expect(apiMock.setWorkerState).toHaveBeenCalledWith(1, 'DRAINING');
    fireEvent.click(screen.getByRole('button', { name: 'A: Normalbetrieb' }));
    await waitFor(() => expect(apiMock.setWorkerState).toHaveBeenLastCalledWith(1, 'ACTIVE'));
  });

  it('meldet, warum ein Worker noch nicht ausgeschaltet werden kann (TW-766)', async () => {
    apiMock.setWorkerState.mockRejectedValueOnce(new Error('Auf dem Worker läuft noch ein KI-Lauf.'));
    renderArea('anwendung/worker');
    fireEvent.click(await screen.findByRole('button', { name: 'A: Ausschalten' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Ausschalten' }));
    await waitFor(() => expect(notifyMock.error).toHaveBeenCalledWith('Auf dem Worker läuft noch ein KI-Lauf.'));
    expect(screen.getAllByText(/Betrieb · Normalbetrieb/)).toHaveLength(2);
  });

  it('nennt je Worker, warum er noch gebraucht wird (TW-767)', async () => {
    apiMock.listWorkers.mockReset();
    apiMock.listWorkers.mockResolvedValueOnce([{ ...workers[0], hold_reasons: [
      { code: 'RUNNING', text: 'Auf dem Worker läuft noch ein KI-Lauf.', blocks_off: true },
      { code: 'UNKNOWN', text: 'Stand der Worktrees unbekannt: TW-1.', blocks_off: false },
    ] }, workers[1]]);
    renderArea('anwendung/worker');
    const list = await screen.findByRole('list', { name: 'A wird noch gebraucht' });
    expect(within(list).getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      'Auf dem Worker läuft noch ein KI-Lauf.', 'Stand der Worktrees unbekannt: TW-1.',
    ]);
    expect(screen.queryByRole('list', { name: 'B wird noch gebraucht' })).toBeNull();
    expect(screen.getAllByText('Wird gerade nicht gebraucht')).toHaveLength(1);
  });

  it('zeigt vor dem Ausschalten, was auf dem Worker liegen bleibt (TW-767)', async () => {
    apiMock.listWorkers.mockReset();
    apiMock.listWorkers.mockResolvedValueOnce([{ ...workers[0], hold_reasons: [
      { code: 'RUNNING', text: 'Läuft noch.', blocks_off: true },
      { code: 'UNPUBLISHED', text: 'Unveröffentlichte Änderungen im Worktree: TW-1.', blocks_off: false },
    ] }]);
    renderArea('anwendung/worker');
    fireEvent.click(await screen.findByRole('button', { name: 'A: Ausschalten' }));
    const dialog = await screen.findByRole('dialog', { name: 'A: Ausschalten?' });
    expect(dialog).toHaveTextContent('Bleibt auf dem Worker liegen');
    expect(dialog).toHaveTextContent('Unveröffentlichte Änderungen im Worktree: TW-1.');
    expect(dialog).not.toHaveTextContent('Läuft noch.');
  });

  it('bietet die Gültigkeit der Worktree-Prüfung zum Einstellen an (TW-767)', async () => {
    renderArea('anwendung/worker');
    expect(await screen.findByLabelText('Geprüfter Worktree-Stand gilt (Stunden)')).toHaveValue('24');
  });

  it('fragt ohne eingeschaltetes Skalieren nichts ab und prüft die Grenzen (TW-768)', async () => {
    renderArea('anwendung/worker');
    expect(await screen.findByLabelText('Worker automatisch skalieren')).not.toBeChecked();
    expect(apiMock.getWorkerScaling).not.toHaveBeenCalled();
    fireEvent.click(screen.getByLabelText('Worker automatisch skalieren'));
    const set = (label: string, value: string) => {
      const input = screen.getByLabelText(label);
      fireEvent.change(input, { target: { value } });
      fireEvent.blur(input);
    };
    await screen.findByText('B');
    set('Höchstzahl der Worker', '3');
    expect(await screen.findByText(/Eingetragene Worker: 2/)).toBeInTheDocument();
    set('Höchstzahl der Worker', '1');
    set('Mindestzahl der Worker', '2');
    expect(await screen.findByText('Die Mindestzahl darf nicht über der Höchstzahl liegen.')).toBeInTheDocument();
    set('Höchstzahl der Worker', '2');
    fireEvent.click(screen.getByRole('button', { name: /Änderungen speichern/ }));
    await waitFor(() => expect(MOCK_SETTINGS_VALUE.saveSettings).toHaveBeenCalledWith({
      worker_scaling_enabled: true, worker_scaling_min: 2, worker_scaling_max: 2,
    }));
  });

  it('zeigt Werte, Warnungen und Fehler des Skalierens (TW-768)', async () => {
    const settings = MOCK_SETTINGS_VALUE.settings;
    MOCK_SETTINGS_VALUE.settings = { ...settings, worker_scaling_enabled: true } as typeof settings;
    try {
      apiMock.getWorkerScaling.mockResolvedValueOnce({
        error: '', token_set: false, warnings: ['Höchstzahl 1 überschritten.'],
        workers: [{ id: 1, name: 'A', key: 'worker_1', value: 1 }, { id: 2, name: 'B', key: 'worker_2', value: 0 }],
      });
      const view = renderArea('anwendung/worker');
      const list = await screen.findByRole('list', { name: 'Werte für den Cluster' });
      expect(within(list).getAllByRole('listitem').map((item) => item.textContent)).toEqual([
        'A: bleibt an (worker_1 = 1)', 'B: darf aus (worker_2 = 0)',
      ]);
      expect(screen.getByText('Höchstzahl 1 überschritten.')).toBeInTheDocument();
      expect(screen.getByText(/KIKOKON_SCALING_TOKEN/)).toBeInTheDocument();
      view.unmount();
      apiMock.listWorkers.mockResolvedValueOnce(workers);
      apiMock.getWorkerScaling.mockResolvedValueOnce({ error: 'Kein Takt.', token_set: true, warnings: [], workers: [] });
      renderArea('anwendung/worker');
      expect(await screen.findByText(/Kein Wert für den Cluster: Kein Takt\./)).toBeInTheDocument();
      expect(screen.queryByRole('list', { name: 'Werte für den Cluster' })).toBeNull();
    } finally {
      MOCK_SETTINGS_VALUE.settings = settings;
    }
  });

  it('unterscheidet automatisch und von Hand ausgeschaltete Worker (TW-768)', async () => {
    apiMock.listWorkers.mockReset();
    apiMock.listWorkers.mockResolvedValueOnce([
      { ...workers[0], operating_state: 'OFF', state_automatic: true } as typeof workers[number],
      { ...workers[1], operating_state: 'OFF' },
    ]);
    renderArea('anwendung/worker');
    expect(await screen.findByText(/Automatisch aus/)).toBeInTheDocument();
    expect(screen.getByText(/Absichtlich aus/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'A: Ausschalten' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'B: Ausschalten' })).toBeNull();
  });

  it('zeigt bei einem ausgeschalteten Worker keinen Ausfall (TW-766)', async () => {
    apiMock.listWorkers.mockReset();
    apiMock.listWorkers.mockResolvedValueOnce([{ ...workers[0], always_on: true, operating_state: 'OFF' }]);
    renderArea('anwendung/worker');
    expect(await screen.findByText(/Absichtlich aus/)).toBeInTheDocument();
    expect(screen.queryByText(/nicht erreichbar/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'A: Leeren' })).toBeNull();
  });

  it('zeigt die Erreichbarkeit nur bei dauerhaft laufenden Workern (TW-762)', async () => {
    apiMock.listWorkers.mockReset();
    apiMock.listWorkers.mockResolvedValueOnce([
      workers[0],
      { ...workers[1], always_on: true, reachable: true },
      { ...workers[1], id: 3, name: 'C', always_on: true, reachable: null },
    ]);
    renderArea('anwendung/worker');
    expect(await screen.findByText('Läuft dauerhaft · erreichbar')).toBeInTheDocument();
    expect(screen.getByText('Läuft dauerhaft · noch nicht geprüft')).toBeInTheDocument();
    expect(screen.queryByText(/nicht erreichbar/)).toBeNull();
  });

  it('legt das Repo auch bei ausgeschaltetem Schalter manuell an', async () => {
    MOCK_PROJECTS_VALUE.projects = [{ id: 'project-test', name: 'Test', git_url: 'https://example.org/team/demo.git' }];
    apiMock.setupWorkerRepo.mockResolvedValueOnce({ status: 'DONE', message: 'Fertig' });
    renderArea('anwendung/worker');
    fireEvent.click((await screen.findAllByRole('button', { name: 'Repo auf Worker anlegen' }))[0]);
    expect(apiMock.setupWorkerRepo).toHaveBeenCalledWith(1, 'project-test');
    expect(await screen.findByText('Fertig')).toBeTruthy();
  });
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.listWorkers.mockResolvedValueOnce(workers);
  });

  afterEach(() => {
    MOCK_PROJECTS_VALUE.projects = [];
    user.role = 'ADMIN';
    apiMock.listWorkers.mockReset();
  });

  describe('Worker löschen (TW-773)', () => {
    const three = [...workers, { ...workers[1], id: 3, position: 3, name: 'C' }];
    const names = () => screen.getAllByRole('button', { name: /bearbeiten$/ }).map((item) => item.getAttribute('aria-label'));
    const askDelete = async (name: string) => {
      fireEvent.click(await screen.findByRole('button', { name: `${name} löschen` }));
      return screen.findByRole('dialog', { name: `Worker „${name}“ löschen?` });
    };
    const accept = (dialog: HTMLElement) => fireEvent.click(within(dialog).getByRole('button', { name: 'Löschen' }));

    beforeEach(() => {
      apiMock.listWorkers.mockReset();
      apiMock.listWorkers.mockResolvedValueOnce(three);
    });

    it('fragt mit dem Namen des Workers nach und löscht ohne Bestätigung nichts', async () => {
      renderArea('anwendung/worker');
      const dialog = await askDelete('B');
      fireEvent.click(within(dialog).getByRole('button', { name: 'Abbrechen' }));
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
      expect(apiMock.deleteWorker).not.toHaveBeenCalled();
      expect(names()).toHaveLength(3);
    });

    it('zeigt bei einer Ablehnung den Grund beim Worker, und er bleibt in der Liste', async () => {
      const reason = 'An diesen Worker ist noch ein offener Task gebunden.';
      apiMock.deleteWorker.mockRejectedValueOnce(Object.assign(new Error(`API Fehler (409): ${reason}`), { detail: reason }));
      renderArea('anwendung/worker');
      accept(await askDelete('B'));
      expect(await screen.findByText(`„B“ wurde nicht gelöscht: ${reason}`)).toBeInTheDocument();
      expect(names()).toEqual(['A bearbeiten', 'B bearbeiten', 'C bearbeiten']);
      expect(apiMock.orderWorkers).not.toHaveBeenCalled();
    });

    const [a, b, c] = three;
    const at = (position: number, worker: typeof a) => ({ ...worker, position });
    const HINT = /Die Reihenfolge der übrigen Worker hat vielleicht noch eine Lücke/;

    it('entfernt den Worker und schließt die Lücke in der Reihenfolge', async () => {
      apiMock.deleteWorker.mockResolvedValueOnce(undefined);
      apiMock.listWorkers.mockResolvedValueOnce([a, c]);
      apiMock.orderWorkers.mockResolvedValueOnce([a, at(2, c)]);
      renderArea('anwendung/worker');
      accept(await askDelete('B'));
      await waitFor(() => expect(apiMock.orderWorkers).toHaveBeenCalledWith([1, 3]));
      expect(names()).toEqual(['A bearbeiten', 'C bearbeiten']);
      expect(apiMock.deleteWorker).toHaveBeenCalledWith(2);
      expect(notifyMock.success).toHaveBeenCalledWith('Worker „B“ gelöscht.');
      expect(screen.queryByText(HINT)).toBeNull();
    });

    it('nummeriert nicht neu, wenn der letzte Worker wegfällt', async () => {
      apiMock.deleteWorker.mockResolvedValueOnce(undefined);
      apiMock.listWorkers.mockResolvedValueOnce([a, b]);
      renderArea('anwendung/worker');
      accept(await askDelete('C'));
      await waitFor(() => expect(names()).toEqual(['A bearbeiten', 'B bearbeiten']));
      await waitFor(() => expect(screen.getByRole('button', { name: 'A bearbeiten' })).toBeEnabled());
      expect(apiMock.orderWorkers).not.toHaveBeenCalled();
    });

    it('übernimmt die Reihenfolge, die ein anderer ADMIN inzwischen gespeichert hat', async () => {
      apiMock.deleteWorker.mockResolvedValueOnce(undefined);
      apiMock.listWorkers.mockResolvedValueOnce([at(1, c), at(3, a)]);
      apiMock.orderWorkers.mockResolvedValueOnce([at(1, c), at(2, a)]);
      renderArea('anwendung/worker');
      accept(await askDelete('B'));
      await waitFor(() => expect(apiMock.orderWorkers).toHaveBeenCalledWith([3, 1]));
      await waitFor(() => expect(names()).toEqual(['C bearbeiten', 'A bearbeiten']));
      expect(apiMock.orderWorkers).toHaveBeenCalledTimes(1);
    });

    it('lädt nach einem Fehlschlag neu und nummeriert den neuen Stand', async () => {
      const d = { ...b, id: 4, name: 'D' };
      apiMock.deleteWorker.mockResolvedValueOnce(undefined);
      apiMock.listWorkers.mockResolvedValueOnce([b, c]).mockResolvedValueOnce([b, c, at(4, d)]);
      apiMock.orderWorkers
        .mockRejectedValueOnce(new Error('Die Reihenfolge muss jeden Worker genau einmal enthalten.'))
        .mockResolvedValueOnce([at(1, b), at(2, c), at(3, d)]);
      renderArea('anwendung/worker');
      accept(await askDelete('A'));
      await waitFor(() => expect(apiMock.orderWorkers).toHaveBeenCalledTimes(2));
      expect(apiMock.orderWorkers.mock.calls).toEqual([[[2, 3]], [[2, 3, 4]]]);
      await waitFor(() => expect(names()).toEqual(['B bearbeiten', 'C bearbeiten', 'D bearbeiten']));
      expect(screen.queryByText(HINT)).toBeNull();
    });

    it('weist auf die verbleibende Lücke hin und wiederholt das Neunummerieren auf Wunsch', async () => {
      apiMock.deleteWorker.mockResolvedValueOnce(undefined);
      apiMock.listWorkers.mockResolvedValue([b, c]);
      apiMock.orderWorkers.mockRejectedValueOnce(new Error('offline')).mockRejectedValueOnce(new Error('offline'));
      renderArea('anwendung/worker');
      accept(await askDelete('A'));
      expect(await screen.findByText(HINT)).toBeInTheDocument();
      expect(notifyMock.success).toHaveBeenCalledWith('Worker „A“ gelöscht.');
      expect(names()).toEqual(['B bearbeiten', 'C bearbeiten']);
      expect(apiMock.orderWorkers).toHaveBeenCalledTimes(2);

      apiMock.orderWorkers.mockResolvedValueOnce([at(1, b), at(2, c)]);
      fireEvent.click(screen.getByRole('button', { name: 'Reihenfolge erneut speichern' }));
      await waitFor(() => expect(screen.queryByText(HINT)).toBeNull());
      expect(apiMock.orderWorkers).toHaveBeenLastCalledWith([2, 3]);
      expect(apiMock.deleteWorker).toHaveBeenCalledTimes(1);
    });

    it('speichert ohne aktuelle Liste keine Reihenfolge, der Worker bleibt gelöscht', async () => {
      apiMock.deleteWorker.mockResolvedValueOnce(undefined);
      apiMock.listWorkers.mockRejectedValue(new Error('offline'));
      renderArea('anwendung/worker');
      accept(await askDelete('A'));
      expect(await screen.findByText(HINT)).toBeInTheDocument();
      expect(names()).toEqual(['B bearbeiten', 'C bearbeiten']);
      expect(apiMock.orderWorkers).not.toHaveBeenCalled();
    });

    it('lässt ungespeicherte Eingaben bei einem anderen Worker stehen', async () => {
      apiMock.deleteWorker.mockResolvedValueOnce(undefined);
      apiMock.listWorkers.mockResolvedValueOnce([a, c]);
      apiMock.orderWorkers.mockResolvedValueOnce([a, at(2, c)]);
      renderArea('anwendung/worker');
      fireEvent.click(await screen.findByRole('button', { name: 'A bearbeiten' }));
      fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Neuer Name' } });
      expect(screen.getByRole('button', { name: 'A löschen' })).toBeDisabled();
      accept(await askDelete('B'));
      await waitFor(() => expect(apiMock.orderWorkers).toHaveBeenCalledWith([1, 3]));
      expect(names()).toEqual(['A bearbeiten', 'C bearbeiten']);
      expect(screen.getByLabelText('Name')).toHaveValue('Neuer Name');
    });

    it('bietet das Löschen ohne ADMIN nicht an', () => {
      user.role = 'PRODUCT_OWNER';
      renderArea('anwendung/worker');
      expect(screen.queryByRole('button', { name: /löschen$/ })).toBeNull();
    });
  });

  describe('Ladefehler und ungespeicherte Angaben (TW-810)', () => {
    const QUESTION = 'Ungespeicherte Angaben zum Worker';
    const edit = async (label = 'Name', value = 'Neuer Name') => {
      fireEvent.click(await screen.findByRole('button', { name: 'A bearbeiten' }));
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    };
    const answer = async (name: string) =>
      fireEvent.click(within(await screen.findByRole('dialog', { name: QUESTION })).getByRole('button', { name }));
    const area = () => screen.getByRole('heading', { level: 2 }).textContent;
    const renderWithOutside = () => render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/settings/anwendung/worker']}>
          <Link to="/tasks">Nach draußen</Link>
          <Routes>
            <Route path="/settings/*" element={<SettingsPage />} />
            <Route path="*" element={<p>Andere Seite</p>} />
          </Routes>
        </MemoryRouter>
      </PrimeReactProvider>,
    );

    it('lädt die Liste nach einem Fehler auf Knopfdruck erneut', async () => {
      apiMock.listWorkers.mockReset();
      apiMock.listWorkers
        .mockRejectedValueOnce(new Error('offline'))
        .mockRejectedValueOnce(new Error('offline'))
        .mockResolvedValueOnce(workers);
      renderArea('anwendung/worker');
      fireEvent.click(await screen.findByRole('button', { name: 'Erneut laden' }));
      expect(screen.getByText('Worker-Liste konnte nicht geladen werden.')).toBeInTheDocument();
      await waitFor(() => expect(apiMock.listWorkers).toHaveBeenCalledTimes(2));
      await waitFor(() => expect(screen.getByRole('button', { name: 'Erneut laden' })).toBeEnabled());
      fireEvent.click(screen.getByRole('button', { name: 'Erneut laden' }));
      expect(await screen.findByRole('button', { name: 'A bearbeiten' })).toBeInTheDocument();
      expect(screen.queryByText('Worker-Liste konnte nicht geladen werden.')).toBeNull();
      expect(screen.queryByRole('button', { name: 'Erneut laden' })).toBeNull();
    });

    it('fragt beim Wechsel des Bereichs nach und behält die Angaben beim Bleiben', async () => {
      renderArea('anwendung/worker');
      await edit();
      openArea('Verbindungen');
      await answer('Hier bleiben');
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
      expect(area()).toBe('Worker und Vorschauen');
      expect(screen.getByLabelText('Name')).toHaveValue('Neuer Name');
    });

    it('verwirft die Angaben beim Wechsel des Bereichs nur nach Bestätigung', async () => {
      renderArea('anwendung/worker');
      await edit();
      openArea('Verbindungen');
      await answer('Verwerfen und verlassen');
      await waitFor(() => expect(area()).toBe('Verbindungen'));
      openArea('Worker und Vorschauen');
      await waitFor(() => expect(area()).toBe('Worker und Vorschauen'));
      expect(screen.queryByLabelText('Name')).toBeNull();
      expect(screen.getByRole('button', { name: 'A bearbeiten' })).toBeEnabled();
    });

    it('fragt beim Verlassen der Einstellungen und beim Schließen des Tabs nach', async () => {
      renderWithOutside();
      await edit('Repo-Wurzel', '/srv/repos');
      expect(hasUnsavedInput()).toBe(true);
      fireEvent.click(screen.getByRole('link', { name: 'Nach draußen' }));
      await answer('Verwerfen und verlassen');
      expect(await screen.findByText('Andere Seite')).toBeInTheDocument();
      expect(hasUnsavedInput()).toBe(false);
    });

    it('fragt nach dem Verwerfen der Worker-Angaben weiter nach den übrigen Änderungen', async () => {
      renderWithOutside();
      openArea('Verbindungen');
      fireEvent.change(await screen.findByLabelText(/LiteLLM Proxy/), { target: { value: 'https://llm.example.org' } });
      openArea('Worker und Vorschauen');
      await edit();
      fireEvent.click(screen.getByRole('link', { name: /^Verbindungen/ }));
      await answer('Verwerfen und verlassen');
      await waitFor(() => expect(area()).toBe('Verbindungen'));
      expect(screen.getByLabelText(/LiteLLM Proxy/)).toHaveValue('https://llm.example.org');
      fireEvent.click(screen.getByRole('link', { name: 'Nach draußen' }));
      expect(await screen.findByRole('dialog', { name: 'Ungespeicherte Einstellungen' })).toBeInTheDocument();
      expect(screen.queryByText('Andere Seite')).toBeNull();
    });

    it('fragt ohne Änderungen nicht nach, auch wenn eine Eingabe zurückgenommen wurde', async () => {
      renderArea('anwendung/worker');
      await edit();
      fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'A' } });
      openArea('Verbindungen');
      await waitFor(() => expect(area()).toBe('Verbindungen'));
      expect(screen.queryByRole('dialog')).toBeNull();
    });

    it('fragt direkt nach dem Speichern nicht mehr nach', async () => {
      apiMock.saveWorker.mockResolvedValueOnce({ ...workers[0], name: 'Neuer Name' });
      renderArea('anwendung/worker');
      await edit();
      fireEvent.click(screen.getByRole('button', { name: 'Worker speichern' }));
      await screen.findByRole('button', { name: 'Neuer Name bearbeiten' });
      await act(async () => {}); // Reacts Effekte abschließen, ein Mensch klickt nie in diese Lücke
      openArea('Verbindungen');
      await waitFor(() => expect(area()).toBe('Verbindungen'));
      expect(screen.queryByRole('dialog')).toBeNull();
    });

    it('fragt nach „Abbrechen“ nicht mehr nach', async () => {
      renderArea('anwendung/worker');
      await edit();
      fireEvent.click(screen.getByRole('button', { name: 'Abbrechen' }));
      openArea('Verbindungen');
      await waitFor(() => expect(area()).toBe('Verbindungen'));
      expect(screen.queryByRole('dialog')).toBeNull();
    });

    it('fragt bei der Zurück-Taste nach, bleibt auf Wunsch und lässt danach frei navigieren', async () => {
      const path = () => window.location.pathname;
      const goBack = () => act(() => window.history.back());
      window.history.replaceState(null, '', '/settings/anwendung/verbindungen');
      const view = render(<PrimeReactProvider><BrowserRouter><SettingsPage /></BrowserRouter></PrimeReactProvider>);
      try {
        openArea('Worker und Vorschauen');
        await edit();

        goBack();
        await answer('Hier bleiben');
        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        await waitFor(() => expect(path()).toBe('/settings/anwendung/worker'));
        expect(area()).toBe('Worker und Vorschauen');
        expect(screen.getByLabelText('Name')).toHaveValue('Neuer Name');

        goBack();
        await answer('Verwerfen und verlassen');
        await waitFor(() => expect(area()).toBe('Verbindungen'));
        expect(path()).toBe('/settings/anwendung/verbindungen');
        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

        act(() => window.history.forward());
        await waitFor(() => expect(area()).toBe('Worker und Vorschauen'));
        expect(screen.queryByLabelText('Name')).toBeNull();
        openArea('Automatik und Merge');
        await waitFor(() => expect(area()).toBe('Automatik und Merge'));
        goBack();
        await waitFor(() => expect(area()).toBe('Worker und Vorschauen'));
        expect(screen.queryByRole('dialog')).toBeNull();
      } finally {
        view.unmount();
        window.history.replaceState(null, '', '/');
      }
    });

    describe('Token', () => {
      const token = crypto.randomUUID();
      const seen: string[] = [];
      const note = (...values: unknown[]) => {
        seen.push(values.map((value) => (value instanceof Error ? value.message : typeof value === 'string' ? value : JSON.stringify(value))).join(' '));
      };

      beforeEach(() => {
        seen.length = 0;
        vi.spyOn(Storage.prototype, 'setItem').mockImplementation(note);
        vi.spyOn(document, 'cookie', 'set').mockImplementation(note);
        vi.spyOn(window.history, 'pushState').mockImplementation(note);
        vi.spyOn(window.history, 'replaceState').mockImplementation(note);
        for (const level of ['debug', 'log', 'info', 'warn', 'error'] as const) vi.spyOn(console, level).mockImplementation(note);
      });
      afterEach(() => vi.restoreAllMocks());

      it('landet beim Eingeben, bei gescheitertem Speichern und beim Verwerfen weder im Speicher noch in Logs', async () => {
        apiMock.saveWorker.mockRejectedValueOnce(new Error('Adresse nicht erlaubt.'));
        renderArea('anwendung/worker');
        await edit('Token', token);
        fireEvent.click(screen.getByRole('button', { name: 'Worker speichern' }));
        expect(await screen.findByText('Adresse nicht erlaubt.')).toBeInTheDocument();
        expect(screen.getByLabelText('Token')).toHaveValue(token);
        openArea('Verbindungen');
        await answer('Verwerfen und verlassen');
        await waitFor(() => expect(area()).toBe('Verbindungen'));
        expect([...document.querySelectorAll('input')].map((input) => input.value)).not.toContain(token);
        openArea('Worker und Vorschauen');
        fireEvent.click(await screen.findByRole('button', { name: 'A bearbeiten' }));
        expect(screen.getByLabelText('Token')).toHaveValue('');

        // Das Token geht genau einmal hinaus: mit dem Speichern an die API.
        expect(seen.filter((entry) => entry.includes(token))).toEqual([]);
        const calls = Object.entries(apiMock).flatMap(([name, mock]) =>
          (mock.mock.calls as unknown[][]).filter((args) => JSON.stringify(args).includes(token)).map(() => name));
        expect(calls).toEqual(['saveWorker']);
        expect(JSON.stringify(Object.values(notifyMock).map((mock) => mock.mock.calls))).not.toContain(token);
      });

      it('steht nie im gemeinsamen Zustand der Einstellungen', async () => {
        const states: string[] = [];
        const Probe = () => {
          const state = useSettingsForm();
          const { requestWorkers } = state;
          useEffect(() => requestWorkers(), [requestWorkers]);
          states.push(JSON.stringify(state));
          return null;
        };
        render(<PrimeReactProvider><SettingsFormProvider><Probe /><WorkerManagement /></SettingsFormProvider></PrimeReactProvider>);
        await edit('Token', token);
        expect(states.at(-1)).toContain('"workerDirty":true');
        fireEvent.click(screen.getByRole('button', { name: 'Abbrechen' }));
        await waitFor(() => expect(states.at(-1)).toContain('"workerDirty":false'));
        expect(states.filter((state) => state.includes(token))).toEqual([]);
      });
    });
  });

  it('verbirgt die Verwaltung für Nicht-ADMIN und lädt keine Worker', () => {
    user.role = 'PRODUCT_OWNER';
    renderArea('anwendung/worker');
    expect(screen.queryByText('Worker-Verwaltung')).toBeNull();
    expect(apiMock.listWorkers).not.toHaveBeenCalled();
  });

  it('zeigt nur das Setzdatum und ein leeres Tokenfeld sowie die gemeldeten Daten', async () => {
    renderArea('anwendung/worker');
    fireEvent.click(await screen.findByRole('button', { name: 'A bearbeiten' }));
    expect(screen.getByText(/gesetzt am 01\.12\.2026/)).toBeTruthy();
    expect(screen.getByLabelText('Token')).toHaveValue('');
    expect(screen.getByLabelText('Token')).toHaveAttribute('type', 'password');
    expect(screen.getByText(/jobs/)).toBeTruthy();
    expect(screen.getByText(/Modell A/)).toBeTruthy();
  });

  it('sendet die vollständige geänderte Reihenfolge', async () => {
    apiMock.orderWorkers.mockResolvedValueOnce([...workers].reverse());
    renderArea('anwendung/worker');
    fireEvent.click(await screen.findByRole('button', { name: 'B nach oben' }));
    expect(apiMock.orderWorkers).toHaveBeenCalledWith([2, 1]);
  });

  it('fordert nach einer Adressänderung zur erneuten Eingabe auf', async () => {
    renderArea('anwendung/worker');
    fireEvent.click(await screen.findByRole('button', { name: 'A bearbeiten' }));
    fireEvent.change(screen.getByLabelText('Adresse'), { target: { value: 'https://other.example.org' } });
    expect(screen.getByText(/Token neu eingeben/)).toBeTruthy();
  });

  it('speichert Änderungen ohne leeres Token und ohne gemeldete Daten', async () => {
    apiMock.saveWorker.mockResolvedValueOnce({ ...workers[0], name: 'Neu' });
    renderArea('anwendung/worker');
    fireEvent.click(await screen.findByRole('button', { name: 'A bearbeiten' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Neu' } });
    fireEvent.click(screen.getByRole('button', { name: 'Worker speichern' }));
    expect(apiMock.saveWorker).toHaveBeenCalledWith(1, { name: 'Neu' });
    expect(await screen.findByRole('button', { name: 'Neu bearbeiten' })).toBeTruthy();
  });

  it('blendet die alte Adresse aus und bestätigt nur das LiteLLM-Ziel', async () => {
    renderArea('anwendung/verbindungen');
    fireEvent.click(await screen.findByRole('checkbox', { name: /LiteLLM-Zieladresse/ }));
    expect(screen.queryByLabelText(/Worker Host/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Änderungen speichern' }));
    await waitFor(() => expect(MOCK_SETTINGS_VALUE.saveSettings).toHaveBeenCalledWith({
      confirm_credential_targets: true, litellm_base_url: MOCK_SETTINGS_VALUE.settings.litellm_base_url,
    }));
  });

  it('entfernt die alte Adresse und ihre ausstehende Änderung nach dem ersten Worker', async () => {
    apiMock.listWorkers.mockReset().mockResolvedValue([]);
    apiMock.saveWorker.mockResolvedValueOnce(workers[0]);
    renderArea('anwendung/verbindungen');
    fireEvent.change(await screen.findByLabelText(/Worker Host/), { target: { value: 'other.example.org' } });
    openArea('Worker und Vorschauen');
    fireEvent.click(await screen.findByRole('button', { name: 'Worker hinzufügen' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'A' } });
    fireEvent.change(screen.getByLabelText('Adresse'), { target: { value: workers[0].address } });
    const token = crypto.randomUUID();
    fireEvent.change(screen.getByLabelText('Token'), { target: { value: token } });
    fireEvent.click(screen.getByRole('button', { name: 'Worker speichern' }));
    expect(apiMock.saveWorker).toHaveBeenCalledWith(null, expect.objectContaining({ name: 'A', token }));
    await screen.findByRole('button', { name: 'A bearbeiten' });
    openArea('Verbindungen');
    expect(screen.queryByLabelText(/Worker Host/)).toBeNull();
    expect(screen.getByRole('button', { name: 'Änderungen speichern' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Einstellung suchen'), { target: { value: 'Worker Host' } });
    expect(screen.queryByText('Worker Host / IP')).toBeNull();
  });
});

it('speichert den deaktivierten Abschlusslauf nach Zeitüberschreitung', async () => {
  apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
  renderArea('anwendung/automatik');

  const checkbox = screen.getByRole<HTMLInputElement>('checkbox', { name: /Abschlusslauf nach Zeitüberschreitung/ });
  expect(checkbox.checked).toBe(true);
  fireEvent.click(checkbox);
  fireEvent.click(screen.getByRole('button', { name: 'Änderungen speichern' }));

  await waitFor(() => {
    expect(MOCK_SETTINGS_VALUE.saveSettings).toHaveBeenCalledWith(
      expect.objectContaining({ automation_timeout_completion_enabled: false }),
    );
  });
});

it('zeigt und speichert den Standard-Skill für Automatikläufe (TW-511)', async () => {
  apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
  renderArea('anwendung/automatik');

  const field = screen.getByTestId('automation-default-skill');
  await waitFor(() => expect(field.textContent).toContain('Test-Driven Development'));
  fireEvent.click(field.querySelector('.p-dropdown-trigger') as Element);
  const labels = () => Array.from(document.querySelectorAll('.p-dropdown-item')).map((el) => el.textContent?.trim());
  await waitFor(() => expect(labels()).toContain('Kein Skill'));
  expect(labels()).not.toContain('Grill Me');
  const item = Array.from(document.querySelectorAll('.p-dropdown-item')).find((el) => el.textContent?.trim() === 'Kein Skill');
  fireEvent.click(item as Element);
  fireEvent.click(screen.getByRole('button', { name: 'Änderungen speichern' }));

  await waitFor(() => {
    expect(MOCK_SETTINGS_VALUE.saveSettings).toHaveBeenCalledWith(
      expect.objectContaining({ automation_default_skill: 'none' }),
    );
  });
});

it('speichert den deaktivierten automatischen Merge im Release-Lauf', async () => {
  apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
  renderArea('anwendung/automatik');

  const checkbox = screen.getByRole<HTMLInputElement>('checkbox', { name: /Automatischen Merge im Release-Lauf erlauben/ });
  expect(checkbox.checked).toBe(true);
  fireEvent.click(checkbox);
  fireEvent.click(screen.getByRole('button', { name: 'Änderungen speichern' }));

  await waitFor(() => {
    expect(MOCK_SETTINGS_VALUE.saveSettings).toHaveBeenCalledWith(
      expect.objectContaining({ release_auto_merge_enabled: false }),
    );
  });
});

it('zeigt und speichert Grenzen der Vorschau-Plätze', async () => {
  apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
  renderArea('anwendung/worker');

  const staticSlotsInput = screen.getByLabelText('Statische Vorschau-Plätze (max.)') as HTMLInputElement;
  expect(staticSlotsInput.value).toBe('6');
  expect((screen.getByLabelText('Statische Vorschau Stopp ohne Aufruf (Stunden)') as HTMLInputElement).value).toBe('48');
  expect((screen.getByLabelText('Vorschau-Plätze mit Backend (max.)') as HTMLInputElement).value).toBe('1');
  expect((screen.getByLabelText('Vorschau mit Backend Stopp ohne Aufruf (Stunden)') as HTMLInputElement).value).toBe('4');

  fireEvent.input(staticSlotsInput, { target: { value: '8' } });
  fireEvent.blur(staticSlotsInput);
  fireEvent.click(screen.getByRole('button', { name: 'Änderungen speichern' }));

  await waitFor(() => {
    expect(MOCK_SETTINGS_VALUE.saveSettings).toHaveBeenCalledWith(
      expect.objectContaining({ preview_static_max_slots: 8 }),
    );
  });
});

it('speichert Schutzgeländer und erlaubte Container für KI-Läufe', async () => {
  apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
  renderArea('anwendung/worker');

  const checkbox = screen.getByRole<HTMLInputElement>('checkbox', { name: /Schutzgeländer aktiv/ });
  expect(checkbox.checked).toBe(true);
  fireEvent.change(screen.getByLabelText(/Zusätzlich erlaubte Container/), { target: { value: 'testdb-{slug}' } });
  fireEvent.click(checkbox);
  expect(screen.getByLabelText(/Zusätzlich erlaubte Container/)).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Änderungen speichern' }));

  await waitFor(() => {
    expect(MOCK_SETTINGS_VALUE.saveSettings).toHaveBeenCalledWith(
      expect.objectContaining({
        worker_command_guard_enabled: false,
        worker_command_guard_allowed_containers: 'testdb-{slug}',
      }),
    );
  });
});

it('speichert freigegebene Prüfbefehle für Prüfaufgaben', async () => {
  apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
  renderArea('anwendung/worker');

  const textarea = screen.getByLabelText(/Freigegebene Prüfbefehle für Prüfaufgaben/);
  expect(textarea).toHaveValue('npm run audit:ui\nnpm run verify\nmanage.py check\nmanage.py test');
  fireEvent.change(textarea, { target: { value: 'npm run audit:ui\nmanage.py check' } });
  fireEvent.click(screen.getByRole('button', { name: 'Änderungen speichern' }));

  await waitFor(() => {
    expect(MOCK_SETTINGS_VALUE.saveSettings).toHaveBeenCalledWith(
      expect.objectContaining({
        worker_check_allowed_commands: 'npm run audit:ui\nmanage.py check',
      }),
    );
  });
});

describe('SettingsPage Rollenprofile', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
  });

  it('zeigt alle 6 Rollenprofile auf Deutsch an', async () => {
    renderArea('rollen/profile');

    expect(await screen.findByRole('heading', { name: 'Rollenprofile' })).toBeTruthy();
    expect(await screen.findByText('Product Owner')).toBeTruthy();
    expect(screen.getByText('Entwickler')).toBeTruthy();
    expect(screen.getByText('Architekt')).toBeTruthy();
    expect(screen.getByText('Administrator')).toBeTruthy();
    expect(screen.getByText('Infrastruktur/Betrieb')).toBeTruthy();
    expect(screen.getByText('Security/Schwachstellen')).toBeTruthy();
  });

  it('speichert Änderungen ohne extra_nav zu überschreiben', async () => {
    const updatedOps: RoleProfile = {
      ...SAMPLE_PROFILES[3],
      label: 'Betrieb & Infrastruktur',
      hidden_routes: ['/pulse'],
    };
    apiMock.updateRoleProfile.mockResolvedValue(updatedOps);

    renderArea('rollen/profile');

    await screen.findByText('Infrastruktur/Betrieb');
    const editButtons = screen.getAllByRole('button', { name: 'Bearbeiten' });
    fireEvent.click(editButtons[3]);

    const labelInput = await screen.findByLabelText('Bezeichnung');
    fireEvent.change(labelInput, { target: { value: 'Betrieb & Infrastruktur' } });

    const saveBtn = screen.getByRole('button', { name: 'Speichern' });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(apiMock.updateRoleProfile).toHaveBeenCalledWith('OPERATOR', {
        label: 'Betrieb & Infrastruktur',
        start_route: '/',
        hidden_routes: [],
      });
    });

    // Sicherstellen, dass extra_nav im Payload nicht mitgeschickt / ueberschrieben wurde
    const payloadSent = apiMock.updateRoleProfile.mock.calls[0][1];
    expect(payloadSent).not.toHaveProperty('extra_nav');
    expect(notifyMock.success).toHaveBeenCalled();
  });

  const openProfile = async (index: number) => {
    renderArea('rollen/profile');
    await screen.findByText('Infrastruktur/Betrieb');
    fireEvent.click(screen.getAllByRole('button', { name: 'Bearbeiten' })[index]);
    await screen.findByLabelText('Bezeichnung');
  };
  const toggleExtra = async (name: string) => {
    fireEvent.click(document.getElementById('role_profile_extra_nav')!.closest('.p-multiselect')!);
    fireEvent.click(await screen.findByRole('option', { name, hidden: true }));
  };

  it('fügt einer Rolle einen zusätzlichen Menüpunkt hinzu', async () => {
    apiMock.updateRoleProfile.mockResolvedValue(SAMPLE_PROFILES[4]);
    await openProfile(4);
    await toggleExtra('Anwendungen (/applications)');
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
    await waitFor(() => expect(apiMock.updateRoleProfile).toHaveBeenCalledWith('PRODUCT_OWNER', expect.objectContaining({
      extra_nav: [{ to: '/applications', label: 'Anwendungen', icon: 'pi pi-sitemap', group: 'WISSEN & QUALITÄT' }],
    })));
  });

  it('entfernt einen Menüpunkt und behält unbekannte Einträge', async () => {
    const unknown = { to: '/eigene', label: 'Eigene Seite', icon: 'pi pi-star', group: 'EIGENE' };
    const ops = { ...SAMPLE_PROFILES[3], extra_nav: [...SAMPLE_PROFILES[3].extra_nav, unknown] };
    apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES.map((p) => (p.key === 'OPERATOR' ? ops : p)));
    apiMock.updateRoleProfile.mockResolvedValue(ops);
    await openProfile(3);
    expect(screen.getByText('Bleibt außerdem erhalten: Eigene Seite')).toBeInTheDocument();
    await toggleExtra('Anwendungen (/applications)');
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
    await waitFor(() => expect(apiMock.updateRoleProfile).toHaveBeenCalledWith('OPERATOR', expect.objectContaining({
      extra_nav: [unknown],
    })));
  });

  it('zeigt Backend-Fehlermeldungen (400/403) über useNotify() an und lässt Dialog offen', async () => {
    apiMock.updateRoleProfile.mockRejectedValue(
      new Error("API Fehler (403): Systemeinstellungen dürfen nur Administratoren ändern.")
    );

    renderArea('rollen/profile');

    await screen.findByText('Administrator');
    const editButtons = screen.getAllByRole('button', { name: 'Bearbeiten' });
    fireEvent.click(editButtons[0]);

    const saveBtn = await screen.findByRole('button', { name: 'Speichern' });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(notifyMock.error).toHaveBeenCalledWith(
        'API Fehler (403): Systemeinstellungen dürfen nur Administratoren ändern.',
        'Rollenprofil nicht gespeichert'
      );
    });
    // Dialog bleibt bei Fehler offen
    expect(screen.getByText('Rollenprofil bearbeiten: ADMIN')).toBeTruthy();
  });
});

const DEV_OPERATING_PROFILE: OperatingProfileInfo = {
  profile: 'entwicklung',
  profile_label: 'Entwicklung',
  stage: 'test',
  stage_label: 'Test',
  locked_settings: [],
  locked_fields: {},
};

const ORG_OPERATING_PROFILE: OperatingProfileInfo = {
  profile: 'organisation',
  profile_label: 'Organisation',
  stage: 'produktion',
  stage_label: 'Produktion',
  locked_settings: [
    { key: 'DJANGO_DEBUG', label: 'Debug-Modus', value: 'Deaktiviert', reason: 'durch Profil festgelegt', setting_field: null },
    { key: 'STRICT_AUTH', label: 'Pflichtanmeldung', value: 'Aktiv (nur vertrauter Proxy oder API-Token)', reason: 'durch Profil festgelegt', setting_field: 'write_protection' },
    { key: 'AUTO_MERGE_ENABLED', label: 'Automatischer Merge im Release-Lauf', value: 'Deaktiviert (nur manuelle Prüfung)', reason: 'durch Profil festgelegt', setting_field: 'release_auto_merge_enabled' },
    { key: 'CLI_WORKER_ENABLED', label: 'Entfernte CLI-Worker', value: 'Deaktiviert', reason: 'durch Profil festgelegt', setting_field: 'worker_host' },
    { key: 'WOL_ENABLED', label: 'Wake-on-LAN', value: 'Deaktiviert', reason: 'durch Profil festgelegt', setting_field: null },
    { key: 'SECRETS_KEY_FILE_ONLY', label: 'Schlüssel für Zugangsdaten', value: 'Nur aus Schlüsseldatei', reason: 'durch Profil festgelegt', setting_field: null },
  ],
  locked_fields: {
    release_auto_merge_enabled: 'durch Profil festgelegt',
    worker_host: 'durch Profil festgelegt',
    worker_idle_threshold_minutes: 'durch Profil festgelegt',
    ai_worker_profiles: 'durch Profil festgelegt',
    ai_worker_routes: 'durch Profil festgelegt',
    write_protection: 'durch Profil festgelegt',
  },
};

describe('SettingsPage Betriebsprofil & Stufe (TW-425)', () => {
  const originalSettings = { ...MOCK_SETTINGS_VALUE.settings };

  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
    MOCK_SETTINGS_VALUE.settings = { ...originalSettings };
  });

  afterEach(() => {
    MOCK_SETTINGS_VALUE.settings = { ...originalSettings };
  });

  it('verlinkt das konfigurierte Runbook', async () => {
    const url = 'https://example.org/betrieb/runbook';
    MOCK_SETTINGS_VALUE.settings = {
      ...originalSettings,
      runbook_url: url,
    } as typeof MOCK_SETTINGS_VALUE.settings;

    renderArea('anwendung/allgemein');

    expect(await screen.findByRole('link', { name: /Runbook/ })).toHaveAttribute('href', url);
  });

  it('zeigt ohne Runbook-Ziel einen Hinweis statt eines Links', async () => {
    renderArea('anwendung/allgemein');

    expect(await screen.findByText('Für das Runbook ist keine URL konfiguriert.')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Runbook/ })).not.toBeInTheDocument();
  });

  it('zeigt Profil und Stufe im Entwicklungsprofil ohne gesperrte Werte an', async () => {
    MOCK_SETTINGS_VALUE.settings = {
      ...originalSettings,
      operating_profile: DEV_OPERATING_PROFILE,
    } as typeof MOCK_SETTINGS_VALUE.settings;

    renderArea('anwendung/allgemein');

    const card = screen.getByTestId('operating-profile-card');
    expect(within(card).getByText('Entwicklung (entwicklung)')).toBeInTheDocument();
    expect(within(card).getByText('Test (test)')).toBeInTheDocument();
    expect(screen.queryByTestId('profile-locked-settings')).not.toBeInTheDocument();
  });

  it('zeigt im Profil organisation gesperrte Werte mit Hinweis „durch Profil festgelegt“ und verhindert Lockern', async () => {
    MOCK_SETTINGS_VALUE.settings = {
      ...originalSettings,
      release_auto_merge_enabled: false,
      operating_profile: ORG_OPERATING_PROFILE,
    } as typeof MOCK_SETTINGS_VALUE.settings;

    renderArea('anwendung/allgemein');

    const card = screen.getByTestId('operating-profile-card');
    expect(within(card).getByText('Organisation (organisation)')).toBeInTheDocument();
    expect(within(card).getByText('Produktion (produktion)')).toBeInTheDocument();

    const lockedSection = screen.getByTestId('profile-locked-settings');
    expect(within(lockedSection).getByText('Pflichtanmeldung')).toBeInTheDocument();
    expect(within(lockedSection).getByText('Schlüssel für Zugangsdaten')).toBeInTheDocument();
    expect(within(lockedSection).getAllByText('durch Profil festgelegt').length).toBeGreaterThanOrEqual(6);

    // Gesperrte Steuerelemente auf der Einstellungsseite sind deaktiviert
    openArea('Automatik und Merge');
    const autoMergeCheckbox = screen.getByRole<HTMLInputElement>('checkbox', { name: /Automatischen Merge im Release-Lauf erlauben/ });
    expect(autoMergeCheckbox.checked).toBe(false);
    expect(autoMergeCheckbox).toBeDisabled();

    openArea('Verbindungen');
    const workerHostInput = screen.getByLabelText(/Worker Host \/ IP/) as HTMLInputElement;
    expect(workerHostInput).toBeDisabled();

    openArea('Worker und Vorschauen');
    const addCliButton = screen.getByRole('button', { name: 'CLI-Profil hinzufügen' });
    expect(addCliButton).toBeDisabled();

    // Beim Speichern werden gesperrte Felder nicht mitgeschickt
    openArea('KI und Modelle');
    fireEvent.change(screen.getByLabelText('Standard-Modell (LiteLLM)'), { target: { value: 'modell-neu' } });
    fireEvent.click(screen.getByRole('button', { name: 'Änderungen speichern' }));
    await waitFor(() => {
      expect(MOCK_SETTINGS_VALUE.saveSettings).toHaveBeenCalledTimes(1);
    });
    const sentPayload = MOCK_SETTINGS_VALUE.saveSettings.mock.calls[0][0];
    expect(sentPayload).not.toHaveProperty('release_auto_merge_enabled');
    expect(sentPayload).not.toHaveProperty('worker_host');
    expect(sentPayload).not.toHaveProperty('ai_worker_profiles');
    expect(sentPayload).toEqual({ litellm_default_model: 'modell-neu' });
  });
});

describe('SettingsPage Worker-Adapter (TW-571)', () => {
  let originalSettings = MOCK_SETTINGS_VALUE.settings;
  beforeEach(() => {
    originalSettings = MOCK_SETTINGS_VALUE.settings;
  });
  afterEach(() => {
    MOCK_SETTINGS_VALUE.settings = originalSettings;
  });

  it('liest die Adapterliste über die API und bietet OpenCode an', async () => {
    apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
    apiMock.getWorkerAdapters.mockResolvedValue([
      { value: 'claude', label: 'Claude Code CLI' },
      { value: 'opencode', label: 'OpenCode CLI' },
    ]);
    MOCK_SETTINGS_VALUE.settings = {
      ...originalSettings,
      ai_worker_profiles: [
        { id: 'worker-opencode', name: 'OpenCode', kind: 'CLI', target: 'Worker', adapter: 'opencode', enabled: true, purposes: ['IMPLEMENTATION'], auth_mode: 'CLI-Konto', model: 'anthropic/x' },
      ],
    } as typeof originalSettings;
    renderArea('anwendung/worker');

    await waitFor(() => expect(apiMock.getWorkerAdapters).toHaveBeenCalled());
    const findDropdown = () => document.getElementById('worker-adapter-worker-opencode')?.closest('.p-dropdown') as HTMLElement | null;
    await waitFor(() => expect(findDropdown()?.textContent).toContain('OpenCode CLI'), { timeout: 5000 });
    const dropdown = findDropdown() as HTMLElement;
    fireEvent.click(dropdown.querySelector('.p-dropdown-trigger') as Element);
    const labels = () => Array.from(document.querySelectorAll('.p-dropdown-item')).map((el) => el.textContent?.trim());
    await waitFor(() => expect(labels()).toEqual(['Claude Code CLI', 'OpenCode CLI']));
    expect(screen.getAllByDisplayValue('anthropic/x').length).toBeGreaterThan(0);
  });
});

describe('SettingsPage mobile Touch-Ziele und Button-Umbruch (TW-586)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
  });

  it('versieht Dateiauswahlen und Farbwähler mit tw-touch-target und erlaubt Umbruch bei Standardwerte und Rollenprofil-Dialog', async () => {
    renderArea('anwendung/aussenauftritt');

    // Dateiauswahl für Logo und Symbol
    expect(document.getElementById('brand_logo_data_url_file')).toHaveClass('tw-touch-target');
    expect(document.getElementById('brand_mark_data_url_file')).toHaveClass('tw-touch-target');

    // Farbwähler (44×40 -> mobil 44×44 über tw-touch-target)
    expect(screen.getByLabelText('Primärfarbe (Buttons, Navigation) auswählen')).toHaveClass('tw-touch-target');
    expect(screen.getByLabelText('Akzentfarbe (Hervorhebungen) auswählen')).toHaveClass('tw-touch-target');

    // Kopfleiste mit „Standardwerte“ und „Änderungen speichern“ darf umbrechen
    const resetBtn = screen.getByRole('button', { name: 'Standardwerte' });
    expect(resetBtn.parentElement).toHaveStyle({ flexWrap: 'wrap' });

    // Dialog „Rollenprofil bearbeiten“: Fußzeile darf umbrechen und Knöpfe ohne überflüssige PrimeReact-Margins
    openArea('Rollenprofile');
    await screen.findByText('Product Owner');
    fireEvent.click(screen.getAllByRole('button', { name: 'Bearbeiten' })[0]);
    const dialog = await screen.findByRole('dialog', { name: /Rollenprofil bearbeiten/ });
    const cancelBtn = within(dialog).getByRole('button', { name: 'Abbrechen' });
    const saveBtn = within(dialog).getByRole('button', { name: 'Speichern' });
    expect(cancelBtn.parentElement).toHaveStyle({ flexWrap: 'wrap' });
    expect(cancelBtn).toHaveClass('m-0');
    expect(saveBtn).toHaveClass('m-0');
  });
});
