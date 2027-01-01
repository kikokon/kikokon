import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { AppShell } from './AppShell';
import { ThemeProvider } from '../context/ThemeContext';
import { NAV_GROUPS } from './navigation';
import { api } from '../api/client';
import { getInstanceTimeZone, resetInstanceTimeZone } from '../utils/timeZone';
import type { RoleProfile, WorkerStatus } from '../types';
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

  it('zeigt den Wechsel der Organisation in der Kopfzeile, ohne Proxy-Anmeldung nicht (TW-831)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('nicht geladen'));
    mockUseUser.mockReturnValue({
      ...mockUseUser(),
      session: { via: 'proxy', organisation: 'Amt Mitte', other_installations: [{ name: 'Amt Nord', url: 'https://nord.example.org' }] },
    });
    const { unmount } = renderAppShell('/tasks');
    expect(within(screen.getByRole('banner')).getByRole('button', { name: /Organisation wechseln/ })).toBeVisible();
    unmount();
    mockUseUser.mockReturnValue({ ...mockUseUser(), session: undefined });
    renderAppShell('/tasks');
    expect(screen.queryByRole('button', { name: /Organisation wechseln/ })).toBeNull();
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
    expect(within(nav).queryByText('Service Desk')).toBeNull();
    expect(within(nav).queryByText('System-Logs')).toBeNull();
    expect(within(nav).queryByText('Schwachstellen')).toBeNull();
    expect(api.getServiceDeskTickets).not.toHaveBeenCalled();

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

    for (const item of NAV_GROUPS.flatMap((g) => g.items).filter((entry) => !entry.adminOnly)) {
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

  it('lässt den Knopf „Navigation öffnen“ im Header nicht schrumpfen (TW-518)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
    renderAppShell('/tasks');

    const header = document.querySelector('header');
    expect(header).not.toBeNull();
    const navButton = within(header as HTMLElement).getByRole('button', { name: 'Navigation öffnen' });
    expect(navButton).toHaveClass('flex-shrink-0');
    await waitFor(() => expect(api.getRoleProfile).toHaveBeenCalled());
  });

  it('gibt allen Header-Zielen bei 375/390 px eine 44×44-px-Trefferfläche (TW-562)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
    renderAppShell('/tasks');

    const header = document.querySelector('header') as HTMLElement;
    const targets = [
      within(header).getByRole('button', { name: 'Navigation öffnen' }),
      within(header).getByRole('link', { name: 'KIKokon' }),
      within(header).getByRole('button', { name: 'Suche' }),
      await within(header).findByRole('button', { name: 'Wake: Worker per Wake-on-LAN aufwecken' }),
      within(header).getByRole('button', { name: 'Zum Dark Mode wechseln' }),
    ];
    for (const target of targets) {
      expect(target).toHaveClass('tw-touch-target');
    }
    // Rahmen und Status-Badge des Worker-Schalters erst ab sm, damit der Header bei 375 px in eine Zeile passt
    const workerGroup = targets[3].closest('.tw-worker-group') as HTMLElement;
    expect(workerGroup).not.toBeNull();
    expect(workerGroup).toHaveClass('sm:border-1');
    expect(workerGroup).not.toHaveClass('border-1');
    // Dark Mode sitzt unter sm in der mobilen Navigation, ab sm (Desktop) weiter im Header
    expect(targets[4]).toHaveClass('hidden', 'sm:inline-flex');
    await waitFor(() => expect(api.getRoleProfile).toHaveBeenCalled());
  });

  it('macht die Menüpunkte der mobilen Navigation mindestens 44 px hoch (TW-562)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
    renderAppShell('/tasks');

    fireEvent.click(screen.getByRole('button', { name: 'Navigation öffnen' }));
    const drawer = await waitFor(() => {
      const el = document.querySelector('.p-sidebar.tw-mobile-nav');
      expect(el).not.toBeNull();
      return el as HTMLElement;
    });
    const links = within(drawer).getAllByRole('link').filter((a) => a.closest('nav'));
    expect(links.length).toBe(NAV_GROUPS.flatMap((g) => g.items).filter((entry) => !entry.adminOnly).length);
    for (const link of links) {
      expect(link).toHaveClass('tw-touch-target');
    }
    expect(drawer.querySelector('.p-dropdown')).toHaveClass('tw-touch-target');
    const themeToggle = within(drawer).getByRole('button', { name: 'Zum Dark Mode wechseln' });
    expect(themeToggle).toHaveClass('tw-touch-target', 'sm:hidden');
    await waitFor(() => expect(api.getRoleProfile).toHaveBeenCalled());
  });

  it('begrenzt die Einträge der Befehlspalette auf die Dialogbreite (TW-562)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
    vi.spyOn(api, 'getTasks').mockResolvedValue([
      {
        id: 't1',
        task_key: 'TW-999',
        title: 'Ein ausgesprochen langer Task-Titel, der in einem schmalen Dialog nicht in eine Zeile passt',
        status: 'IN_PROGRESS',
      } as unknown as import('../types').Task,
    ]);
    renderAppShell('/tasks');

    fireEvent.click(screen.getByRole('button', { name: 'Suche' }));
    const dialog = await screen.findByRole('dialog');
    const taskButton = (await within(dialog).findByText(/ausgesprochen langer Task-Titel/)).closest('button') as HTMLElement;

    const list = dialog.querySelector('.tw-cmd-list') as HTMLElement;
    expect(list).not.toBeNull();
    expect(list).toHaveClass('overflow-x-hidden');
    expect(taskButton).toHaveClass('w-full', 'tw-touch-target');
    const titleSpan = taskButton.querySelector('.tw-cmd-title') as HTMLElement;
    expect(titleSpan).toHaveClass('min-w-0', 'flex-1', 'text-overflow-ellipsis');
    expect(taskButton.querySelector('.p-badge')?.parentElement).toHaveClass('flex-shrink-0');

    const areaButton = within(dialog).getByRole('button', { name: 'Aufgabenboard' });
    expect(areaButton).toHaveClass('tw-touch-target', 'tw-cmd-entry');
  });

  it('definiert die mobilen 44-px-Touch-Ziele zentral in theme.css (TW-562)', () => {
    const fs = (
      globalThis as unknown as {
        process: { getBuiltinModule: (id: string) => { readFileSync: (p: string, enc: string) => string } };
      }
    ).process.getBuiltinModule('node:fs');
    const css = fs.readFileSync('src/theme.css', 'utf8');
    const block = css.match(/\/\* TW-562[\s\S]*?@media \(max-width: 575\.98px\) \{([\s\S]*?)\n\}/);
    expect(block).not.toBeNull();
    const rules = (block as RegExpMatchArray)[1];
    expect(rules).toMatch(/html \.tw-touch-target,\s*html \.tw-touch-target\.p-button \{[^}]*min-width: 44px !important;[^}]*min-height: 44px !important;/);
    expect(rules).toMatch(/html \.p-dialog \.p-dialog-header-icon \{[^}]*width: 44px;[^}]*height: 44px;/);
    expect(rules).toMatch(/\.tw-worker-btn\.p-button \.p-button-label \{[^}]*display: none/);
    // Desktop bleibt unverändert: die kompakten Header-Größen außerhalb der Media Query bestehen weiter
    expect(css).toMatch(/\.tw-icon-btn\.p-button \{\s*width: 2rem !important;/);
  });

  it('zeigt OpenCode in der Worker-Statusanzeige, wenn der Worker es meldet (TW-571)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
    vi.spyOn(api, 'getWorkerStatus').mockResolvedValue({
      is_awake: true,
      host: 'worker.example.org',
      mac: '',
      cpu_temp_c: 40,
      idle_minutes: 0,
      idle_threshold_minutes: 15,
      claude_installed: true,
      claude_version: '',
      claude_authenticated: true,
      claude_auth_info: '',
      gemini_installed: false,
      gemini_version: '',
      gemini_authenticated: false,
      gemini_auth_info: '',
      capabilities: ['jobs', 'opencode'],
      opencode_installed: true,
      opencode_version: '1.2.3',
    });

    renderAppShell('/tasks');

    expect(await screen.findByText('OpenCode 1.2.3')).toBeInTheDocument();
  });

  it('blendet OpenCode aus, wenn der Worker es nicht meldet (TW-571)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
    renderAppShell('/tasks');
    await waitFor(() => expect(api.getWorkerStatus).toHaveBeenCalled());
    expect(screen.queryByText(/OpenCode/)).not.toBeInTheDocument();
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

  it('zeigt bei getrenntem wachem Worker dauerhaft „Getrennt“, Warnpunkt und erreichbaren Hinweistext (TW-640)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
    vi.spyOn(api, 'getWorkerStatus').mockResolvedValue({
      is_awake: true,
      host: 'worker.example.org',
      mac: '',
      host_reachable: true,
      agent_reachable: true,
      disconnected: true,
      cpu_temp_c: 42,
      idle_minutes: 0,
      idle_threshold_minutes: 15,
      claude_installed: true,
      claude_version: '',
      claude_authenticated: true,
      claude_auth_info: '',
      gemini_installed: false,
      gemini_version: '',
      gemini_authenticated: false,
      gemini_auth_info: '',
    });

    renderAppShell('/tasks');

    const header = document.querySelector('header') as HTMLElement;
    const badge = await within(header).findByText('Getrennt');
    expect(badge).toHaveClass('p-badge-warning');
    expect(within(header).queryByText('42°C')).toBeNull();
    expect(within(header).queryByText('Wach')).toBeNull();
    expect(within(header).queryByText('Host wach')).toBeNull();
    expect(within(header).queryByText('S3')).toBeNull();

    // Sleep-Knopf bleibt unverändert
    const sleepBtn = within(header).getByRole('button', { name: 'Sleep: Worker schlafen legen' });
    expect(sleepBtn).toBeInTheDocument();

    // Statuspunkt in der schmalen Ansicht trägt die Warnfarbe
    const workerGroup = sleepBtn.closest('.tw-worker-group') as HTMLElement;
    const statusDot = workerGroup.querySelector('span.sm\\:hidden.border-circle') as HTMLElement;
    expect(statusDot).not.toBeNull();
    expect(statusDot.style.backgroundColor).toBe('rgb(245, 158, 11)');

    // Hinweistext ist per Screenreader und Tastatur/Klick/Handy erreichbar
    const expectedNotice =
      'Worker getrennt: KI-Läufe starten nicht. Aufheben im Backend-Container mit python manage.py doctor_worker reconnect.';
    const statusNotice = within(workerGroup).getByRole('status');
    expect(statusNotice.textContent).toBe(expectedNotice);

    const hintTrigger = badge.closest('button') as HTMLElement;
    expect(hintTrigger).not.toBeNull();
    expect(hintTrigger).toHaveClass('tw-touch-target');
    expect(hintTrigger).toHaveAttribute('aria-describedby', statusNotice.id);

    fireEvent.click(hintTrigger);
    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain(expectedNotice);
    expect(within(dialog).getByText('python manage.py doctor_worker reconnect')).toBeInTheDocument();
  });

  it('zeigt bei disconnected: false die bisherige Worker-Anzeige ohne Trennungshinweis (TW-640)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
    vi.spyOn(api, 'getWorkerStatus').mockResolvedValue({
      is_awake: true,
      host: 'worker.example.org',
      mac: '',
      host_reachable: true,
      agent_reachable: true,
      disconnected: false,
      cpu_temp_c: 41,
      idle_minutes: 0,
      idle_threshold_minutes: 15,
      claude_installed: true,
      claude_version: '',
      claude_authenticated: true,
      claude_auth_info: '',
      gemini_installed: false,
      gemini_version: '',
      gemini_authenticated: false,
      gemini_auth_info: '',
    });

    renderAppShell('/tasks');

    const header = document.querySelector('header') as HTMLElement;
    expect(await within(header).findByText('41°C')).toBeInTheDocument();
    expect(within(header).queryByText('Getrennt')).toBeNull();
    expect(within(header).queryByText(/doctor_worker reconnect/)).toBeNull();

    const sleepBtn = within(header).getByRole('button', { name: 'Sleep: Worker schlafen legen' });
    const workerGroup = sleepBtn.closest('.tw-worker-group') as HTMLElement;
    const statusDot = workerGroup.querySelector('span.sm\\:hidden.border-circle') as HTMLElement;
    expect(statusDot.style.backgroundColor).toBe('rgb(34, 197, 94)');
  });

  it('behält Badge „Getrennt“ und Hinweistext auch nach „Wake“ bei (TW-640)', async () => {
    vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
    const sleepingDisconnected = {
      is_awake: false,
      host: 'worker.example.org',
      mac: '00:00:5e:00:53:01',
      host_reachable: false,
      agent_reachable: false,
      disconnected: true,
      cpu_temp_c: 0,
      idle_minutes: 0,
      idle_threshold_minutes: 15,
      claude_installed: true,
      claude_version: '',
      claude_authenticated: true,
      claude_auth_info: '',
      gemini_installed: false,
      gemini_version: '',
      gemini_authenticated: false,
      gemini_auth_info: '',
    };
    const awakeDisconnected = {
      ...sleepingDisconnected,
      is_awake: true,
      host_reachable: true,
      agent_reachable: true,
      cpu_temp_c: 44,
    };
    vi.spyOn(api, 'getWorkerStatus').mockResolvedValue(sleepingDisconnected);
    const wakeSpy = vi.spyOn(api, 'wakeWorker').mockResolvedValue({
      success: true,
      is_awake: true,
      message: 'Worker geweckt',
      status: awakeDisconnected,
    });

    renderAppShell('/tasks');

    const header = document.querySelector('header') as HTMLElement;
    expect(await within(header).findByText('Getrennt')).toBeInTheDocument();
    expect(within(header).queryByText('S3')).toBeNull();

    const wakeBtn = within(header).getByRole('button', { name: 'Wake: Worker per Wake-on-LAN aufwecken' });
    fireEvent.click(wakeBtn);

    await waitFor(() => expect(wakeSpy).toHaveBeenCalledWith(true));
    await within(header).findByRole('button', { name: 'Sleep: Worker schlafen legen' });

    expect(within(header).getByText('Getrennt')).toBeInTheDocument();
    expect(within(header).queryByText('44°C')).toBeNull();
    expect(within(header).getByRole('status').textContent).toContain('python manage.py doctor_worker reconnect');
  });

  describe('dauerhaft laufender Worker (TW-762)', () => {
    const alwaysOn = {
      is_awake: false, always_on: true, host: 'worker.example.org', mac: '',
      host_reachable: false, agent_reachable: false, disconnected: false, status_detail: 'Worker nicht erreichbar.',
      cpu_temp_c: 0, idle_minutes: 0, idle_threshold_minutes: 15,
      claude_installed: true, claude_version: '', claude_authenticated: false, claude_auth_info: '',
      gemini_installed: false, gemini_version: '', gemini_authenticated: false, gemini_auth_info: '',
    };
    const renderHeader = async (status: WorkerStatus) => {
      vi.spyOn(api, 'getRoleProfile').mockRejectedValue(new Error('404'));
      vi.spyOn(api, 'getWorkerStatus').mockResolvedValue(status);
      renderAppShell('/tasks');
      return document.querySelector('header') as HTMLElement;
    };
    const expectNoPowerControls = (header: HTMLElement) => {
      expect(within(header).queryByRole('button', { name: /Sleep|Wake/ })).toBeNull();
      expect(within(header).queryByText('S3')).toBeNull();
      expect(header.innerHTML).not.toMatch(/S3|Ruhezustand|Wake-on-LAN/);
    };

    it('zeigt beim Ausfall „nicht erreichbar“ statt „S3“ und keine Schlaf- oder Weckknöpfe', async () => {
      const header = await renderHeader(alwaysOn);
      const badge = await within(header).findByText('nicht erreichbar');
      expect(badge).toHaveClass('p-badge-danger');
      expectNoPowerControls(header);
      // Schmale Ansicht: ohne Knopf bleibt ein Symbol mit Statuspunkt und Namen.
      expect(within(header).getByRole('img', { name: 'Worker nicht erreichbar' })).toBeInTheDocument();
      const group = badge.closest('.tw-worker-group') as HTMLElement;
      const dot = group.querySelector('span.sm\\:hidden.border-circle') as HTMLElement;
      expect(dot.style.backgroundColor).toBe('rgb(239, 68, 68)');
    });

    it('zeigt vor der ersten Abfrage „noch nicht geprüft“ statt „nicht erreichbar“', async () => {
      const header = await renderHeader({ ...alwaysOn, not_checked: true, status_detail: 'Worker noch nicht geprüft.' });
      const badge = await within(header).findByText('noch nicht geprüft');
      expect(badge).toHaveClass('p-badge-secondary');
      expect(within(header).queryByText('nicht erreichbar')).toBeNull();
      expect(within(header).getByRole('img', { name: 'Worker noch nicht geprüft' })).toBeInTheDocument();
      const dot = badge.closest('.tw-worker-group')?.querySelector('span.sm\\:hidden.border-circle') as HTMLElement;
      expect(dot.style.backgroundColor).toBe('rgb(148, 163, 184)');
      expectNoPowerControls(header);
    });

    it('zeigt im Betrieb „Erreichbar“ ohne Schlafknopf', async () => {
      const header = await renderHeader({ ...alwaysOn, is_awake: true, agent_reachable: true, status_detail: '' });
      expect(await within(header).findByText('Erreichbar')).toHaveClass('p-badge-success');
      expect(within(header).getByRole('img', { name: 'Worker erreichbar' })).toBeInTheDocument();
      expectNoPowerControls(header);
    });

    it('zeigt absichtlich ausgeschaltete Worker ohne Ausfall und ohne Weckknopf (TW-766)', async () => {
      const header = await renderHeader({ ...alwaysOn, always_on: false, operating_state: 'OFF', status_detail: '' });
      expect(await within(header).findByText('ausgeschaltet')).toHaveClass('p-badge-secondary');
      expect(within(header).getByRole('img', { name: 'Worker absichtlich ausgeschaltet' })).toBeInTheDocument();
      expect(within(header).queryByRole('button', { name: /Sleep|Wake/ })).toBeNull();
    });

    it('behält den Hinweis „Getrennt“ ohne Schlafknopf', async () => {
      const header = await renderHeader({ ...alwaysOn, disconnected: true });
      expect(await within(header).findByText('Getrennt')).toBeInTheDocument();
      expectNoPowerControls(header);
    });
  });
});
