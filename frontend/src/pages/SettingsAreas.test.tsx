import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { BrowserRouter, Link, Route, Routes, useNavigate } from 'react-router-dom';
import type { OperatingProfileInfo } from '../types';

const state = vi.hoisted(() => ({
  role: 'ADMIN',
  session: undefined as { via: string } | undefined,
  settings: {} as Record<string, unknown>,
  saveSettings: vi.fn(),
  resetSettings: vi.fn(),
  loadedModels: vi.fn(async () => ({ models: [] })),
  // Gleiches Objekt je Aufruf wie im echten Kontext, sonst laden Effekte endlos nach
  notify: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() },
}));

vi.mock('../api/client', () => ({
  api: {
    getRoleProfiles: vi.fn(async () => [
      { key: 'ADMIN', label: 'Administrator', start_route: '/', hidden_routes: [], extra_nav: [], dashboard_tiles: [], thread_templates: [] },
    ]),
    getGitServerStatus: vi.fn(async () => ({ server: 'forgejo', error: '', values: [] })),
    getLiteLLMModels: state.loadedModels,
    getWorkerAdapters: vi.fn(async () => []),
    listWorkers: vi.fn(async () => []),
    getWorkerModels: vi.fn(async (cli: string) => ({ cli, models: [], default: '', supported: false, error: '' })),
    getSuperpowersSkills: vi.fn(async () => []),
    listNotificationChannelTypes: vi.fn(async () => []),
    listNotificationChannels: vi.fn(async () => []),
  },
}));
vi.mock('../components/WebPushDeviceSettings', () => ({
  WebPushDeviceSettings: () => <button type="button">Dieses Gerät anmelden</button>,
}));
vi.mock('../components/WriteProtectionSettings', () => ({ WriteProtectionSettings: () => <div>Schreibschutz der API</div> }));
vi.mock('../components/RoadmapDraftPanel', () => ({ RoadmapDraftPanel: () => null }));
vi.mock('../components/RoadmapPreviewPanel', () => ({ RoadmapPreviewPanel: () => null }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => state.notify }));
vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({ projects: [], refreshProjects: vi.fn(), activeProjectId: null, activeProject: null }),
}));
vi.mock('../context/SettingsContext', async (original) => ({
  ...(await original<typeof import('../context/SettingsContext')>()),
  useSettings: () => ({ settings: state.settings, loading: false, saveSettings: state.saveSettings, resetSettings: state.resetSettings }),
}));
vi.mock('../context/UserContext', () => ({ useUser: () => ({ currentUser: { id: 1, username: 'test', role: state.role }, session: state.session }) }));

import { DEFAULT_SYSTEM_SETTINGS } from '../context/SettingsContext';
import { SETTINGS_LEVELS, areaUrl, searchSettings, visibleLevels } from '../components/settings/settingsAreas';
import { settingsFormValues } from '../components/settings/settingsForm';
import { SettingsPage } from './SettingsPage';
import { setBasePath } from '../utils/basePath.testutil';

const AREAS = SETTINGS_LEVELS.flatMap((level) => level.areas);
const PROFILE = (locked: Record<string, string>): OperatingProfileInfo => ({
  profile: 'organisation', profile_label: 'Organisation', stage: 'produktion', stage_label: 'Produktion',
  locked_settings: [], locked_fields: locked,
});

function Other() {
  const navigate = useNavigate();
  return <button type="button" onClick={() => navigate('/settings/anwendung/ki')}>Andere Seite</button>;
}
function GoAway() {
  const navigate = useNavigate();
  return <button type="button" onClick={() => navigate('/tasks')}>Per Code weg</button>;
}
const app = () => (
  <PrimeReactProvider>
    <BrowserRouter>
      <Link to="/tasks">Zu den Tasks</Link>
      <GoAway />
      <Routes>
        <Route path="/settings/*" element={<SettingsPage />} />
        <Route path="*" element={<Other />} />
      </Routes>
    </BrowserRouter>
  </PrimeReactProvider>
);
const open = (url: string) => {
  window.history.pushState({ idx: 1, key: 'start', usr: null }, '', url);
  return render(app());
};
const go = (label: string) => fireEvent.click(screen.getByRole('link', { name: new RegExp(`^${label}`) }));
const model = () => screen.getByLabelText<HTMLInputElement>('Standard-Modell (LiteLLM)');
const type = (field: HTMLElement, value: string) => fireEvent.change(field, { target: { value } });
const saveButton = () => screen.getByRole('button', { name: 'Änderungen speichern' });
const leaveDialog = () => screen.findByRole('dialog', { name: /Ungespeicherte Einstellungen/ });

beforeEach(() => {
  vi.clearAllMocks();
  state.role = 'ADMIN';
  state.session = { via: 'proxy' };
  state.settings = { ...DEFAULT_SYSTEM_SETTINGS, litellm_default_model: 'alt', operating_profile: PROFILE({}) };
  state.saveSettings.mockResolvedValue({});
  state.resetSettings.mockResolvedValue({});
});

describe('Aufteilung der Einstellungen', () => {
  // Ohne Eingabefeld auf der bisherigen Seite; der Wert ist nur über die API änderbar.
  const WITHOUT_INPUT = ['ai_prompt_task_comments_max'];

  it('führt jedes Feld des Formulars in genau einem Bereich', () => {
    const listed = AREAS.flatMap((area) => area.fields.map((field) => field.name)).sort();
    const expected = Object.keys(settingsFormValues(DEFAULT_SYSTEM_SETTINGS)).filter((name) => !WITHOUT_INPUT.includes(name)).sort();
    expect(listed).toEqual(expected);
  });

  it('zeigt jedes Feld nur im eingetragenen Bereich an', async () => {
    open('/settings/anwendung/allgemein');
    for (const area of AREAS) {
      go(area.label);
      await screen.findByTestId(`settings-area-${area.key}`);
    }
    for (const area of AREAS) {
      for (const field of area.fields) {
        const found = document.querySelectorAll(`[id="${field.elementId ?? field.name}"]`);
        expect(found, field.name).toHaveLength(1);
        expect(screen.getByTestId(`settings-area-${area.key}`).contains(found[0]), field.name).toBe(true);
      }
    }
  });

  it('blendet Ebenen ohne Bereiche aus', () => {
    const levels = SETTINGS_LEVELS.map((level) => (level.key === 'rollen' ? { ...level, areas: [] } : level));
    expect(visibleLevels(levels).map((level) => level.key)).toEqual(['meine', 'anwendung']);
    open('/settings');
    const nav = screen.getByRole('navigation', { name: 'Bereiche der Einstellungen' });
    for (const group of within(nav).getAllByRole('group')) expect(within(group).getAllByRole('link').length).toBeGreaterThan(0);
  });
});

describe('Einzelbetrieb (TW-796)', () => {
  it('ist aus, nennt die Folge und speichert nur diesen Schalter', async () => {
    open('/settings/anwendung/allgemein');
    const field = screen.getByLabelText(/^Einzelbetrieb/);
    expect(field).not.toBeChecked();
    expect(screen.getByText(/Dann prüft kein zweiter Mensch/)).toBeInTheDocument();
    fireEvent.click(field);
    fireEvent.click(saveButton());
    await waitFor(() => expect(state.saveSettings).toHaveBeenCalledWith({ solo_mode_enabled: true }));
  });

  it('bleibt ohne die Rolle ADMIN unveränderbar', () => {
    state.role = 'ARCHITECT';
    open('/settings/anwendung/allgemein');
    fireEvent.click(screen.getByLabelText(/^Einzelbetrieb/));
    expect(screen.getByLabelText(/^Einzelbetrieb/)).not.toBeChecked();
    expect(screen.queryByRole('button', { name: 'Änderungen speichern' })).toBeNull();
  });
});

describe('Weitere Installationen (TW-831)', () => {
  const NORD = { organisations: 'OKZ=TEST-02', name: 'Amt Nord', url: 'https://nord.example.org' };

  it.each([
    ['ohne Proxy und Einträge', {}, false],
    ['ohne Proxy mit Eintrag', { other_installations: [NORD] }, true],
    ['ohne Proxy mit Namen', { organisation_name: 'Amt Mitte' }, true],
  ])('zeigt die Karte %s passend, auch in der Suche', async (_name, stored, shown) => {
    state.session = { via: 'session' };
    state.settings = { ...state.settings, ...stored };
    open('/settings/anwendung/verbindungen');
    await screen.findByTestId('settings-area-verbindungen');
    expect(document.querySelectorAll('#organisation_name, #other_installations')).toHaveLength(shown ? 2 : 0);
    type(screen.getByRole('textbox', { name: 'Einstellung suchen' }), 'Weitere Installationen');
    expect(screen.queryAllByText('Weitere Installationen für den Wechsel der Organisation')).toHaveLength(shown ? 1 : 0);
  });

  it('legt einen Eintrag an und speichert ihn mit den anderen Änderungen', async () => {
    open('/settings/anwendung/verbindungen');
    fireEvent.click(await screen.findByRole('button', { name: 'Installation hinzufügen' }));
    const entry = within(screen.getByRole('group', { name: 'Weitere Installation 1' }));
    type(entry.getByLabelText('Anzeigename'), NORD.name);
    type(entry.getByLabelText('Zusatz an der Rolle'), NORD.organisations);
    type(entry.getByLabelText('Adresse'), NORD.url);
    fireEvent.click(saveButton());
    await waitFor(() => expect(state.saveSettings).toHaveBeenCalledWith({ other_installations: [NORD] }));
  });

  it('entfernt nur den gewählten Eintrag', async () => {
    const second = { ...NORD, name: 'Amt Süd', url: 'https://sued.example.org' };
    state.settings = { ...state.settings, other_installations: [NORD, second] };
    open('/settings/anwendung/verbindungen');
    fireEvent.click(await screen.findByRole('button', { name: 'Weitere Installation 1 entfernen' }));
    fireEvent.click(saveButton());
    await waitFor(() => expect(state.saveSettings).toHaveBeenCalledWith({ other_installations: [second] }));
  });
});

describe('Adressen', () => {
  it.each(AREAS.map((area) => [areaUrl(area), area.label]))('öffnet %s direkt', async (url, label) => {
    open(url);
    expect(await screen.findByRole('heading', { level: 2, name: label })).toBeVisible();
    expect(screen.getByRole('link', { name: label })).toHaveAttribute('aria-current', 'page');
    expect(window.location.pathname).toBe(url);
  });

  it.each([
    ['ADMIN', '/settings', '/settings/anwendung/allgemein'],
    ['ADMIN', '/settings/gibt/es-nicht', '/settings/anwendung/allgemein'],
    ['DEVELOPER', '/settings', '/settings/meine/geraete'],
    ['DEVELOPER', '/settings/anwendung/unbekannt', '/settings/meine/geraete'],
  ])('leitet %s von %s weiter', async (role, from, to) => {
    state.role = role;
    open(from);
    await waitFor(() => expect(window.location.pathname).toBe(to));
  });

  it('lädt Modelllisten erst beim Öffnen des Bereichs', () => {
    open('/settings/anwendung/allgemein');
    expect(state.loadedModels).not.toHaveBeenCalled();
    go('KI und Modelle');
    expect(state.loadedModels).toHaveBeenCalledTimes(1);
  });
});

describe('Rechte', () => {
  it('lässt Nicht-ADMIN eigene Geräte verwalten, Rollen und Anwendung nur lesen', async () => {
    state.role = 'DEVELOPER';
    open('/settings');
    expect(await screen.findByRole('button', { name: 'Dieses Gerät anmelden' })).toBeEnabled();
    go('Rollenprofile');
    expect(await screen.findByText('Administrator')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Bearbeiten' })).not.toBeInTheDocument();
    go('KI und Modelle');
    expect(screen.getByText('Nur Lesen (ADMIN erforderlich)')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Änderungen speichern' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Standardwerte' })).not.toBeInTheDocument();
    type(model(), 'neu');
    expect(model()).toHaveValue('alt');
  });

  it('hält durch das Betriebsprofil gesperrte Felder gesperrt', () => {
    state.settings = { ...state.settings, operating_profile: PROFILE({ worker_host: 'durch Profil festgelegt' }) };
    open('/settings/anwendung/verbindungen');
    expect(screen.getByLabelText(/Worker Host/)).toBeDisabled();
  });
});

describe('Speichern', () => {
  it('speichert Änderungen aus zwei Bereichen gemeinsam und sendet nur diese', async () => {
    open('/settings/anwendung/ki');
    expect(saveButton()).toBeDisabled();
    type(model(), 'neu');
    go('Verbindungen');
    type(screen.getByLabelText('Forgejo Basis-URL'), 'https://git.example.org');
    expect(within(screen.getByRole('navigation', { name: 'Bereiche der Einstellungen' })).getAllByLabelText('nicht gespeichert')).toHaveLength(2);
    go('Sicherheit und Konten');
    fireEvent.click(saveButton());
    await waitFor(() => expect(state.saveSettings).toHaveBeenCalledTimes(1));
    expect(state.saveSettings).toHaveBeenCalledWith({ litellm_default_model: 'neu', forgejo_base_url: 'https://git.example.org' });
    await waitFor(() => expect(screen.queryByLabelText('nicht gespeichert')).not.toBeInTheDocument());
  });

  it('sendet beim Bestätigen der Zieladressen die Adressen mit', async () => {
    state.settings = { ...state.settings, worker_host: 'worker.example.org', litellm_base_url: 'https://llm.example.org' };
    open('/settings/anwendung/verbindungen');
    fireEvent.click(screen.getByLabelText(/Zieladressen für gespeicherte Tokens bestätigen/));
    fireEvent.click(saveButton());
    await waitFor(() =>
      expect(state.saveSettings).toHaveBeenCalledWith({
        confirm_credential_targets: true, worker_host: 'worker.example.org', litellm_base_url: 'https://llm.example.org',
      }),
    );
  });

  it('behält Eingaben nach einem Fehler, beim Bereichswechsel und bei einer Aktualisierung im Hintergrund', async () => {
    state.saveSettings.mockRejectedValue(new Error('Server nicht erreichbar'));
    const view = open('/settings/anwendung/ki');
    type(model(), 'neu');
    go('Verbindungen');
    go('KI und Modelle');
    expect(model()).toHaveValue('neu');
    state.settings = { ...state.settings, litellm_audit_model: 'aus dem Hintergrund' };
    view.rerender(app());
    expect(model()).toHaveValue('neu');
    expect(screen.getByLabelText('Vier-Augen-Audit-Modell (LiteLLM)')).toHaveValue('aus dem Hintergrund');
    fireEvent.click(saveButton());
    expect(await screen.findByText('Server nicht erreichbar')).toBeVisible();
    expect(model()).toHaveValue('neu');
  });

  it('setzt Standardwerte erst nach Bestätigung zurück', async () => {
    open('/settings/anwendung/ki');
    type(model(), 'neu');
    fireEvent.click(screen.getByRole('button', { name: 'Standardwerte' }));
    const dialog = await screen.findByRole('dialog', { name: /Standardwerte wiederherstellen/ });
    expect(dialog).toHaveTextContent('Rollenprofile und eigene Geräte bleiben unverändert');
    expect(state.resetSettings).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Alles zurücksetzen' }));
    await waitFor(() => expect(state.resetSettings).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(model()).toHaveValue('alt'));
  });
});

describe('Verlassen mit ungespeicherten Änderungen', () => {
  it.each([
    ['Link', () => fireEvent.click(screen.getByRole('link', { name: 'Zu den Tasks' }))],
    ['navigate()', () => fireEvent.click(screen.getByRole('button', { name: 'Per Code weg' }))],
  ])('fragt bei %s nach und verlässt erst nach Bestätigung', async (_name, leave) => {
    open('/settings/anwendung/ki');
    type(model(), 'neu');
    leave();
    fireEvent.click(within(await leaveDialog()).getByRole('button', { name: 'Hier bleiben' }));
    expect(window.location.pathname).toBe('/settings/anwendung/ki');
    expect(model()).toHaveValue('neu');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    leave();
    fireEvent.click(within(await leaveDialog()).getByRole('button', { name: 'Verwerfen und verlassen' }));
    await waitFor(() => expect(window.location.pathname).toBe('/tasks'));
  });

  it('fragt auch bei der Zurück-Taste nach', async () => {
    window.history.replaceState({ idx: 0, key: 'a', usr: null }, '', '/tasks');
    render(app());
    fireEvent.click(screen.getByRole('button', { name: 'Andere Seite' }));
    type(model(), 'neu');
    act(() => window.history.back());
    const dialog = await leaveDialog();
    await waitFor(() => expect(window.location.pathname).toBe('/settings/anwendung/ki'));
    expect(model()).toHaveValue('neu');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Verwerfen und verlassen' }));
    await waitFor(() => expect(window.location.pathname).toBe('/tasks'));
    expect(await screen.findByRole('button', { name: 'Andere Seite' })).toBeVisible();
  });

  it('warnt beim Schließen nur mit ungespeicherten Änderungen', () => {
    open('/settings/anwendung/ki');
    const close = () => {
      const event = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    expect(close()).toBe(false);
    type(model(), 'neu');
    expect(close()).toBe(true);
    type(model(), 'alt');
    expect(close()).toBe(false);
  });
});

describe('Suche', () => {
  it('findet ein Feld und öffnet den richtigen Bereich', async () => {
    open('/settings/anwendung/allgemein');
    type(screen.getByLabelText('Einstellung suchen'), 'forgejo url');
    const hits = screen.getByRole('list', { name: 'Suchergebnisse' });
    fireEvent.click(within(hits).getByRole('button', { name: /Forgejo Basis-URL/ }));
    await waitFor(() => expect(window.location.pathname).toBe('/settings/anwendung/verbindungen'));
    await waitFor(() => expect(screen.getByLabelText('Forgejo Basis-URL')).toHaveFocus());
    expect(screen.queryByRole('list', { name: 'Suchergebnisse' })).not.toBeInTheDocument();
  });

  it('zeigt Nicht-ADMIN nur Treffer aus Bereichen, die auch im Untermenü stehen', async () => {
    state.role = 'DEVELOPER';
    open('/settings/meine/geraete');
    type(screen.getByLabelText('Einstellung suchen'), 'e');
    const hits = within(screen.getByRole('list', { name: 'Suchergebnisse' })).getAllByRole('button');
    const menu = within(screen.getByRole('navigation', { name: 'Bereiche der Einstellungen' })).getAllByRole('link').map((link) => link.textContent);
    expect(hits.length).toBeGreaterThan(0);
    for (const hit of hits) expect(menu).toContain(hit.querySelector('small')?.textContent?.split(' › ')[1]);
  });

  it('durchsucht nur die übergebenen sichtbaren Ebenen', () => {
    const own = SETTINGS_LEVELS.filter((level) => level.key === 'meine');
    expect(searchSettings(own, 'Forgejo')).toEqual([]);
    expect(searchSettings(SETTINGS_LEVELS, 'schreibschutz')[0].area.key).toBe('sicherheit');
  });
});

describe('Basis-URL für Links in Meldungen unter einem Unterpfad (TW-847)', () => {
  const field = () => screen.getByLabelText('Basis-URL für Links in Meldungen');
  const hint = () => screen.queryByText(/läuft hier unter einem Unterpfad/);
  const address = '/settings/anwendung/aussenauftritt';

  it('nennt die richtige Adresse, solange der Pfad fehlt', () => {
    setBasePath('/org.example.kikokon-t');
    try {
      open(address);
      expect(hint()).toHaveTextContent(`${window.location.origin}/org.example.kikokon-t`);
      type(field(), 'https://portal.example.org/');
      expect(hint()).toBeInTheDocument();
      for (const url of ['https://portal.example.org/org.example.kikokon-t', 'https://portal.example.org/org.example.kikokon-t/']) {
        type(field(), url);
        expect(hint()).toBeNull();
      }
    } finally {
      setBasePath('');
    }
  });

  it('zeigt an der Wurzel keinen Hinweis', () => {
    open(address);
    expect(hint()).toBeNull();
    expect(field()).toHaveAttribute('placeholder', 'z. B. https://kikokon.example.org');
  });
});
