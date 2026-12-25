import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { AppShell } from './AppShell';
import { ThemeProvider } from '../context/ThemeContext';
import { NAV_GROUPS } from './navigation';
import { api } from '../api/client';
import { getInstanceTimeZone, resetInstanceTimeZone } from '../utils/timeZone';
import type { RoleProfile } from '../types';
import { ROLE_START_REDIRECT_STORAGE_KEY } from '../utils/roleProfile';

vi.mock('./NotificationBell', () => ({
  NotificationBell: () => <div data-testid="notification-bell" />,
}));

vi.mock('./UserSwitcher', () => ({
  UserSwitcher: () => <div data-testid="user-switcher" />,
}));

const mockUseUser = vi.fn();
vi.mock('../context/UserContext', () => ({
  useUser: () => mockUseUser(),
}));

const LocationDisplay: React.FC = () => {
  const location = useLocation();
  return <div data-testid="location-path">{location.pathname}</div>;
};

function renderAppShell(initialEntry = '/') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <AppShell>
        <Routes>
          <Route path="*" element={<LocationDisplay />} />
        </Routes>
      </AppShell>
    </MemoryRouter>
  );
}

describe('AppShell Rollenprofil-Navigation & Startseiten-Umleitung', () => {
  beforeEach(() => {
    sessionStorage.clear();
    localStorage.clear();
    mockUseUser.mockReturnValue({
      currentUser: {
        id: 1,
        username: 'ops',
        display_name: 'Betrieb',
        role: 'OPERATOR',
        avatar_color: '#0d9488',
      },
      users: [],
      setCurrentUser: vi.fn(),
      refreshUsers: vi.fn(),
    });

    vi.spyOn(api, 'getHealth').mockResolvedValue({
      status: 'ok',
      service: 'KIKokon Backend',
      profile: 'entwicklung',
      stage: 'test',
      instance_mode: 'local-pc',
      gemini_configured: false,
    });
    vi.spyOn(api, 'getWorkerStatus').mockResolvedValue({
      is_awake: false,
      host: 'localhost',
      mac: '',
      cpu_temp_c: 0,
      idle_minutes: 0,
      idle_threshold_minutes: 15,
      claude_installed: false,
      claude_version: '',
      claude_authenticated: false,
      claude_auth_info: '',
      gemini_installed: false,
      gemini_version: '',
      gemini_authenticated: false,
      gemini_auth_info: '',
    });
    vi.spyOn(api, 'getTasks').mockResolvedValue([]);
    vi.spyOn(api, 'getServiceDeskTickets').mockResolvedValue([]);
    vi.spyOn(api, 'getPipelineStatus').mockResolvedValue({
      latest_build: null,
      total_builds: 0,
      success_rate_percent: 100,
      current_commit_sha: '',
      is_deployed: false,
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('filtert Sidebar-Navigation und Schnellsuche anhand des geladenen Rollenprofils', async () => {
    const profile: RoleProfile = {
      key: 'OPERATOR',
      label: 'Infrastruktur/Betrieb',
      dashboard_tiles: [],
      thread_templates: [],
      updated_at: '2026-12-01T10:00:00Z',
      start_route: '/',
      hidden_routes: ['/specs', '/pulse'],
      extra_nav: [
        {
          to: '/applications',
          label: 'Anwendungen',
          icon: 'pi pi-sitemap',
          group: 'WISSEN & QUALITÄT',
        },
      ],
    };
    const profileSpy = vi.spyOn(api, 'getRoleProfile').mockResolvedValue(profile);

    renderAppShell('/tasks');

    await waitFor(() => {
      expect(profileSpy).toHaveBeenCalledWith('OPERATOR');
    });

    const nav = screen.getByRole('navigation');
    await waitFor(() => {
      expect(within(nav).getByText('Anwendungen')).toBeTruthy();
    });
    expect(within(nav).queryByText('Spezifikationen')).toBeNull();
    expect(within(nav).queryByText('Team-Puls')).toBeNull();
    expect(within(nav).getByText('Aufgabenboard')).toBeTruthy();

    // Schnellsuche öffnen und prüfen, dass sie dieselbe gefilterte Liste nutzt
    fireEvent.click(screen.getByRole('button', { name: 'Suche' }));

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Anwendungen')).toBeTruthy();
    expect(within(dialog).queryByText('Spezifikationen')).toBeNull();
    expect(within(dialog).queryByText('Team-Puls')).toBeNull();
  });

  it('fällt bei 404/API-Fehler beim Profil-Laden ohne Absturz auf NAV_GROUPS zurück', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('API Fehler (404): Not found'));

    renderAppShell('/tasks');

    const nav = screen.getByRole('navigation');
    await waitFor(() => {
      expect(api.getRoleProfile).toHaveBeenCalledWith('OPERATOR');
    });

    for (const item of NAV_GROUPS.flatMap((g) => g.items)) {
      expect(within(nav).getByText(item.label)).toBeTruthy();
    }
  });

  it('leitet von / einmalig auf start_route um und speichert den Status in sessionStorage', async () => {
    vi.spyOn(api, 'getRoleProfile').mockResolvedValue({
      key: 'OPERATOR',
      label: 'Infrastruktur/Betrieb',
      dashboard_tiles: [],
      thread_templates: [],
      updated_at: '2026-12-01T10:00:00Z',
      start_route: '/applications',
      hidden_routes: [],
      extra_nav: [],
    });

    renderAppShell('/');

    await waitFor(() => {
      expect(screen.getByTestId('location-path').textContent).toBe('/applications');
    });
    expect(sessionStorage.getItem(ROLE_START_REDIRECT_STORAGE_KEY)).toBe('1');
  });

  it('leitet nicht erneut um, wenn sessionStorage die Umleitung bereits vermerkt hat', async () => {
    sessionStorage.setItem(ROLE_START_REDIRECT_STORAGE_KEY, '1');
    vi.spyOn(api, 'getRoleProfile').mockResolvedValue({
      key: 'OPERATOR',
      label: 'Infrastruktur/Betrieb',
      dashboard_tiles: [],
      thread_templates: [],
      updated_at: '2026-12-01T10:00:00Z',
      start_route: '/applications',
      hidden_routes: [],
      extra_nav: [],
    });

    renderAppShell('/');

    await waitFor(() => {
      expect(api.getRoleProfile).toHaveBeenCalledWith('OPERATOR');
    });
    expect(screen.getByTestId('location-path').textContent).toBe('/');
  });

  it('leitet nicht um, wenn ein anderer Pfad als / direkt aufgerufen wird', async () => {
    vi.spyOn(api, 'getRoleProfile').mockResolvedValue({
      key: 'OPERATOR',
      label: 'Infrastruktur/Betrieb',
      dashboard_tiles: [],
      thread_templates: [],
      updated_at: '2026-12-01T10:00:00Z',
      start_route: '/applications',
      hidden_routes: [],
      extra_nav: [],
    });

    renderAppShell('/tasks');

    await waitFor(() => {
      expect(api.getRoleProfile).toHaveBeenCalledWith('OPERATOR');
    });
    expect(screen.getByTestId('location-path').textContent).toBe('/tasks');
    expect(sessionStorage.getItem(ROLE_START_REDIRECT_STORAGE_KEY)).toBeNull();
  });

  it('stürzt bei fehlerhaftem sessionStorage nicht ab und leitet trotzdem sicher um', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('SecurityError');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('SecurityError');
    });
    vi.spyOn(api, 'getRoleProfile').mockResolvedValue({
      key: 'OPERATOR',
      label: 'Infrastruktur/Betrieb',
      dashboard_tiles: [],
      thread_templates: [],
      updated_at: '2026-12-01T10:00:00Z',
      start_route: '/applications',
      hidden_routes: [],
      extra_nav: [],
    });

    renderAppShell('/');

    await waitFor(() => {
      expect(screen.getByTestId('location-path').textContent).toBe('/applications');
    });
  });
  it('schaltet über den Knopf in der Kopfzeile in den Dark Mode und tauscht das Logo (TW-169)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('API Fehler (404): Not found'));
    render(
      <ThemeProvider>
        <MemoryRouter initialEntries={['/tasks']}>
          <AppShell>
            <div />
          </AppShell>
        </MemoryRouter>
      </ThemeProvider>
    );
    const logos = () => screen.getAllByAltText(/– Logo$/).map((img) => img.getAttribute('src'));
    expect(logos()).toContain('/brand/KIKokon-horizontal-light.svg');
    // Das dunkle Komponenten-Theme selbst lädt hier nicht (kein Stylesheet im Test); geprüft wird der Schalter
    fireEvent.click(screen.getByRole('button', { name: 'Zum Dark Mode wechseln' }));
    const back = await screen.findByRole('button', { name: 'Zum hellen Modus wechseln' });
    expect(back).toHaveAttribute('aria-pressed', 'true');
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(localStorage.getItem('tw_theme')).toBe('dark');
    expect(logos().every((src) => src === '/brand/KIKokon-horizontal-dark.svg')).toBe(true);
    fireEvent.click(back);
    await screen.findByRole('button', { name: 'Zum Dark Mode wechseln' });
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(logos()).toContain('/brand/KIKokon-horizontal-light.svg');
  });

  it('zeigt die aktive Stufe aus /health an (test | staging | produktion)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
    vi.spyOn(api, 'getHealth').mockResolvedValue({
      status: 'ok',
      service: 'KIKokon Backend',
      profile: 'heimserver',
      stage: 'staging',
      instance_mode: 'raspberry-pi',
      gemini_configured: false,
    });

    renderAppShell('/tasks');

    await waitFor(() => {
      expect(screen.getAllByText('Staging').length).toBeGreaterThan(0);
    });
  });

  it('übernimmt die Zeitzone der Instanz aus /health (TW-223)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
    vi.spyOn(api, 'getHealth').mockResolvedValue({
      status: 'ok',
      service: 'KIKokon Backend',
      stage: 'test',
      time_zone: 'America/New_York',
    });

    try {
      renderAppShell('/tasks');
      await waitFor(() => expect(getInstanceTimeZone()).toBe('America/New_York'));
    } finally {
      resetInstanceTimeZone();
    }
  });
});
