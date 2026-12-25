import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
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

const apiMock = vi.hoisted(() => ({
  getRoleProfiles: vi.fn(),
  updateRoleProfile: vi.fn(),
  toggleProjectPause: vi.fn(),
  listNotificationChannelTypes: vi.fn(async () => []),
  listNotificationChannels: vi.fn(async () => []),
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
  MOCK_PROJECTS_VALUE: { projects: [], refreshProjects: vi.fn() },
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

import { SettingsPage } from './SettingsPage';

it('speichert den deaktivierten Abschlusslauf nach Zeitüberschreitung', async () => {
  apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
  render(
    <PrimeReactProvider>
      <SettingsPage />
    </PrimeReactProvider>
  );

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
  render(
    <PrimeReactProvider>
      <SettingsPage />
    </PrimeReactProvider>
  );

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
  render(
    <PrimeReactProvider>
      <SettingsPage />
    </PrimeReactProvider>
  );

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
  render(
    <PrimeReactProvider>
      <SettingsPage />
    </PrimeReactProvider>
  );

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
  render(
    <PrimeReactProvider>
      <SettingsPage />
    </PrimeReactProvider>
  );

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

describe('SettingsPage Rollenprofile', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getRoleProfiles.mockResolvedValue(SAMPLE_PROFILES);
  });

  it('zeigt alle 6 Rollenprofile auf Deutsch an', async () => {
    render(
      <PrimeReactProvider>
        <SettingsPage />
      </PrimeReactProvider>
    );

    expect(await screen.findByText('Rollenprofile')).toBeTruthy();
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

    render(
      <PrimeReactProvider>
        <SettingsPage />
      </PrimeReactProvider>
    );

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

  it('zeigt Backend-Fehlermeldungen (400/403) über useNotify() an und lässt Dialog offen', async () => {
    apiMock.updateRoleProfile.mockRejectedValue(
      new Error("API Fehler (403): Systemeinstellungen dürfen nur Administratoren ändern.")
    );

    render(
      <PrimeReactProvider>
        <SettingsPage />
      </PrimeReactProvider>
    );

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

  it('zeigt Profil und Stufe im Entwicklungsprofil ohne gesperrte Werte an', async () => {
    MOCK_SETTINGS_VALUE.settings = {
      ...originalSettings,
      operating_profile: DEV_OPERATING_PROFILE,
    } as typeof MOCK_SETTINGS_VALUE.settings;

    render(
      <PrimeReactProvider>
        <SettingsPage />
      </PrimeReactProvider>
    );

    const card = screen.getByTestId('operating-profile-card');
    expect(within(card).getByText('Entwicklung (entwicklung)')).toBeInTheDocument();
    expect(within(card).getByText('Test (test)')).toBeInTheDocument();
    expect(screen.queryByTestId('profile-locked-settings')).not.toBeInTheDocument();
    await screen.findByText('Product Owner');
  });

  it('zeigt im Profil organisation gesperrte Werte mit Hinweis „durch Profil festgelegt“ und verhindert Lockern', async () => {
    MOCK_SETTINGS_VALUE.settings = {
      ...originalSettings,
      release_auto_merge_enabled: false,
      operating_profile: ORG_OPERATING_PROFILE,
    } as typeof MOCK_SETTINGS_VALUE.settings;

    render(
      <PrimeReactProvider>
        <SettingsPage />
      </PrimeReactProvider>
    );

    const card = screen.getByTestId('operating-profile-card');
    expect(within(card).getByText('Organisation (organisation)')).toBeInTheDocument();
    expect(within(card).getByText('Produktion (produktion)')).toBeInTheDocument();

    const lockedSection = screen.getByTestId('profile-locked-settings');
    expect(within(lockedSection).getByText('Pflichtanmeldung')).toBeInTheDocument();
    expect(within(lockedSection).getByText('Schlüssel für Zugangsdaten')).toBeInTheDocument();
    expect(within(lockedSection).getAllByText('durch Profil festgelegt').length).toBeGreaterThanOrEqual(6);

    // Gesperrte Steuerelemente auf der Einstellungsseite sind deaktiviert
    const autoMergeCheckbox = screen.getByRole<HTMLInputElement>('checkbox', { name: /Automatischen Merge im Release-Lauf erlauben/ });
    expect(autoMergeCheckbox.checked).toBe(false);
    expect(autoMergeCheckbox).toBeDisabled();

    const workerHostInput = screen.getByLabelText(/Worker Host \/ IP/) as HTMLInputElement;
    expect(workerHostInput).toBeDisabled();

    const addCliButton = screen.getByRole('button', { name: 'CLI-Profil hinzufügen' });
    expect(addCliButton).toBeDisabled();

    // Beim Speichern werden gesperrte Felder nicht mitgeschickt
    fireEvent.click(screen.getByRole('button', { name: 'Änderungen speichern' }));
    await waitFor(() => {
      expect(MOCK_SETTINGS_VALUE.saveSettings).toHaveBeenCalledTimes(1);
    });
    const sentPayload = MOCK_SETTINGS_VALUE.saveSettings.mock.calls[0][0];
    expect(sentPayload).not.toHaveProperty('release_auto_merge_enabled');
    expect(sentPayload).not.toHaveProperty('worker_host');
    expect(sentPayload).not.toHaveProperty('ai_worker_profiles');
    expect(sentPayload).toHaveProperty('max_context_tokens', 60000);
  });
});
