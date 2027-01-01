import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, NavLink, useLocation, useNavigate } from 'react-router-dom';
import { Badge } from 'primereact/badge';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { IconField } from 'primereact/iconfield';
import { InputIcon } from 'primereact/inputicon';
import { InputText } from 'primereact/inputtext';
import { Sidebar } from 'primereact/sidebar';
import { api } from '../api/client';
import { useActiveProject } from '../context/ProjectContext';
import { useSettings } from '../context/SettingsContext';
import { useUser } from '../context/UserContext';
import { brandLogoUrl, brandProductName, DEFAULT_BRAND } from '../utils/branding';
import { formatBuildLabel } from '../utils/buildStamp';
import { setInstanceTimeZone, useInstanceTimeZone } from '../utils/timeZone';
import { useTheme } from '../context/ThemeContext';
import {
  navGroupsForRole,
  hasStartRouteRedirected,
  markStartRouteRedirected,
  ROLE_PROFILE_UPDATED_EVENT,
  startRouteFor,
} from '../utils/roleProfile';
import { WorkerStatus, PipelineStatus, RoleProfile, Task } from '../types';
import { NAV_GROUPS, ROUTE_TITLES } from './navigation';
import { MaintenanceBanner } from './Maintenance';
import { NotificationBell } from './NotificationBell';
import { OrganisationSwitcher } from './OrganisationSwitcher';
import { UserSwitcher } from './UserSwitcher';
import { appLocalStorage, openAppChannel } from '../utils/appStorage';
import { openAppWindow } from '../utils/basePath';

const WORKER_DISCONNECTED_COMMAND = 'python manage.py doctor_worker reconnect';
const WORKER_DISCONNECTED_NOTICE = `Worker getrennt: KI-Läufe starten nicht. Aufheben im Backend-Container mit ${WORKER_DISCONNECTED_COMMAND}.`;

export const AppShell: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const location = useLocation();
  const navigate = useNavigate();
  const { projects, activeProjectId, activeProject, setActiveProjectId } = useActiveProject();
  const { settings } = useSettings();
  const { theme, toggleTheme } = useTheme();
  const { currentUser } = useUser();
  const isAdmin = currentUser.role === 'ADMIN';
  const isStandalone = new URLSearchParams(location.search).get('standalone') === '1';

  const [roleProfile, setRoleProfile] = useState<RoleProfile | null>(null);
  const redirectedInMemoryRef = useRef(false);
  const [workerStatus, setWorkerStatus] = useState<WorkerStatus | null>(null);
  const [workerBusy, setWorkerBusy] = useState(false);
  const [pipelineStatus, setPipelineStatus] = useState<PipelineStatus | null>(null);
  const [stage, setStage] = useState<'test' | 'staging' | 'produktion'>('test');
  const instanceTimeZone = useInstanceTimeZone();
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [inboxCount, setInboxCount] = useState<number>(0);
  const [versionDialogOpen, setVersionDialogOpen] = useState(false);
  const [workerDisconnectedDialogOpen, setWorkerDisconnectedDialogOpen] = useState(false);
  const [activeDialogTitle, setActiveDialogTitle] = useState<string | null>(null);

  // Global Quick-Search (Ctrl+K / Cmd+K)
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchTasks, setSearchTasks] = useState<Task[]>([]);
  const [recentSearches, setRecentSearches] = useState<string[]>(() => {
    try {
      const raw = appLocalStorage.getItem('tw_recent_searches');
      return raw ? (JSON.parse(raw) as string[]).slice(0, 6) : [];
    } catch {
      return [];
    }
  });

  const recordSearch = (term: string) => {
    const clean = term.trim();
    if (clean.length < 2) return;
    setRecentSearches((prev) => {
      const next = [clean, ...prev.filter((item) => item.toLowerCase() !== clean.toLowerCase())].slice(0, 6);
      try {
        appLocalStorage.setItem('tw_recent_searches', JSON.stringify(next));
      } catch {
        // ignore storage errors
      }
      return next;
    });
  };

  const clearRecentSearches = () => {
    setRecentSearches([]);
    try {
      appLocalStorage.removeItem('tw_recent_searches');
    } catch {
      // ignore storage errors
    }
  };

  const refreshWorkerStatus = () => {
    api.getWorkerStatus().then(setWorkerStatus).catch(() => null);
  };

  const refreshInboxCount = () => {
    Promise.all([
      api.getTasks(activeProjectId ? { project_id: activeProjectId } : undefined).catch(() => [] as Task[]),
      isAdmin ? api.getServiceDeskTickets(activeProjectId ? { project_id: activeProjectId } : undefined).catch(() => []) : [],
    ]).then(([tasks, tickets]) => {
      const taskGates = tasks.filter((t) => t.is_paused || t.status === 'REVIEW').length;
      const ticketGates = tickets.filter((sd) => sd.status === 'OPEN' || sd.status === 'ANALYZING').length;
      setInboxCount(taskGates + ticketGates);
    });
  };

  useEffect(() => {
    if (isStandalone || !roleProfile) return;
    const alreadyRedirected = redirectedInMemoryRef.current || hasStartRouteRedirected();
    const targetRoute = startRouteFor(roleProfile, location.pathname, alreadyRedirected);
    if (targetRoute) {
      redirectedInMemoryRef.current = true;
      markStartRouteRedirected();
      navigate(targetRoute, { replace: true });
    }
  }, [roleProfile, location.pathname, isStandalone, navigate]);

  useEffect(() => {
    refreshInboxCount();
  }, [activeProjectId]);

  useEffect(() => {
    let cancelled = false;
    const loadRoleProfile = () => {
      const roleKey = currentUser?.role?.trim();
      if (!roleKey) {
        setRoleProfile(null);
        return;
      }
      api
        .getRoleProfile(roleKey)
        .then((profile) => {
          if (!cancelled) setRoleProfile(profile);
        })
        .catch(() => {
          if (!cancelled) setRoleProfile(null);
        });
    };

    loadRoleProfile();
    const onUpdated = () => loadRoleProfile();
    window.addEventListener(ROLE_PROFILE_UPDATED_EVENT, onUpdated);
    return () => {
      cancelled = true;
      window.removeEventListener(ROLE_PROFILE_UPDATED_EVENT, onUpdated);
    };
  }, [currentUser?.role]);

  useEffect(() => {
    api
      .getHealth()
      .then((h) => {
        if (h.stage === 'produktion' || h.stage === 'staging' || h.stage === 'test') {
          setStage(h.stage);
        }
        setInstanceTimeZone(h.time_zone);
      })
      .catch(() => null);

    refreshWorkerStatus();
    refreshInboxCount();
    api.getPipelineStatus().then(setPipelineStatus).catch(() => null);

    const pollMs = Math.max(5, settings.ui_polling_seconds || 30) * 1000;
    const interval = setInterval(() => {
      refreshWorkerStatus();
      refreshInboxCount();
    }, pollMs);
    return () => clearInterval(interval);
  }, [settings.ui_polling_seconds, isAdmin, activeProjectId]);

  useEffect(() => {
    if (isStandalone) return;
    const openHelpWindow = () => {
      const popup = openAppWindow(
        '/ai?tab=help&standalone=1',
        'kikokon-help',
        'width=560,height=800,resizable=yes,scrollbars=yes'
      );
      if (!popup) {
        navigate('/ai?tab=help');
      } else {
        popup.focus();
      }
    };

    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setSearchOpen((prev) => !prev);
        return;
      }
      if (e.key === 'F1') {
        e.preventDefault();
        openHelpWindow();
        return;
      }
      if (e.key === '?' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        const target = e.target as HTMLElement | null;
        const tag = target?.tagName?.toLowerCase();
        const isTyping =
          tag === 'input' ||
          tag === 'textarea' ||
          tag === 'select' ||
          Boolean(target?.isContentEditable);
        if (!isTyping) {
          e.preventDefault();
          openHelpWindow();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isStandalone, navigate]);

  useEffect(() => {
    if (!searchOpen) return;
    api.getTasks().then(setSearchTasks).catch(() => null);
  }, [searchOpen]);

  useEffect(() => {
    if (isStandalone) return;
    const readTopDialogTitle = () => {
      const titles = Array.from(document.querySelectorAll('.p-dialog .p-dialog-title'))
        .map((el) => el.textContent?.trim() || '')
        .filter(Boolean);
      const top = titles.length > 0 ? titles[titles.length - 1] : null;
      setActiveDialogTitle((prev) => (prev === top ? prev : top));
    };

    readTopDialogTitle();
    const observer = new MutationObserver(() => readTopDialogTitle());
    observer.observe(document.body, {
      childList: true,
      subtree: true,
      characterData: true,
      attributes: true,
      attributeFilter: ['class', 'style'],
    });
    return () => observer.disconnect();
  }, [isStandalone]);

  useEffect(() => {
    if (isStandalone) return;
    const payload = {
      route: location.pathname + location.search,
      pageTitle: ROUTE_TITLES[location.pathname.startsWith('/settings/') ? '/settings' : location.pathname] || 'KIKokon',
      projectName: activeProject?.name || 'KIKokon',
      activeDialogTitle,
      updatedAt: Date.now(),
    };
    try {
      appLocalStorage.setItem('tw_last_active_context', JSON.stringify(payload));
      const channel = openAppChannel('kikokon-help-context');
      channel?.postMessage(payload);
      channel?.close();
    } catch {
      // ignore storage/channel errors
    }
  }, [location.pathname, location.search, activeProject?.name, activeDialogTitle, isStandalone]);

  const handleToggleWorkerPower = async () => {
    if (workerBusy) return;
    setWorkerBusy(true);
    try {
      if (workerStatus?.is_awake) {
        const res = await api.sleepWorker();
        setWorkerStatus(res.status);
      } else {
        const res = await api.wakeWorker(true);
        setWorkerStatus(res.status);
      }
      setTimeout(refreshWorkerStatus, 2500);
    } catch {
      refreshWorkerStatus();
    } finally {
      setWorkerBusy(false);
    }
  };

  const appBuildLabel = formatBuildLabel(
    typeof __APP_BUILD_LABEL__ !== 'undefined' ? __APP_BUILD_LABEL__ : 'v0.0.0',
    typeof __APP_BUILT_AT__ !== 'undefined' ? __APP_BUILT_AT__ : undefined,
    instanceTimeZone,
  );
  const stageLabel =
    stage === 'produktion' ? 'Produktion' : stage === 'staging' ? 'Staging' : 'Test';
  const stageColor =
    stage === 'produktion' ? '#1E8A6E' : stage === 'staging' ? '#3B82F6' : '#D9822B';
  const versionTooltip = [
    `Version / Build: ${appBuildLabel}`,
    `Stage: ${stageLabel}`,
    pipelineStatus?.latest_build
      ? `CI-Pipeline: ${pipelineStatus.latest_build.status} (${pipelineStatus.latest_build.commit_sha.slice(0, 7)})`
      : 'CI-Pipeline: lokal / kein Build-Status',
  ].join('\n');

  const getBuildBadge = () => {
    if (!pipelineStatus?.latest_build) {
      return <Badge value="v1.0.0" severity="info" />;
    }
    const b = pipelineStatus.latest_build;
    const shortSha = b.commit_sha.slice(0, 7);
    if (b.status === 'SUCCESS') {
      return <Badge value={`CI: ${shortSha} ✓`} severity="success" />;
    }
    if (b.status === 'IN_PROGRESS') {
      return <Badge value={`Building ${shortSha}...`} severity="warning" />;
    }
    return <Badge value={`CI: ${shortSha} ✗`} severity="danger" />;
  };

  const workerDisconnected = Boolean(workerStatus?.disconnected);
  const workerOff = workerStatus?.operating_state === 'OFF';

  const currentPageTitle = ROUTE_TITLES[location.pathname.startsWith('/settings/') ? '/settings' : location.pathname] || 'Workspace';

  const navGroups = useMemo(() => navGroupsForRole(NAV_GROUPS, roleProfile, isAdmin), [roleProfile, isAdmin]);

  const filteredRoutes = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const allItems = navGroups.flatMap((g) => g.items);
    if (!q) return allItems;
    return allItems.filter((item) => item.label.toLowerCase().includes(q));
  }, [searchQuery, navGroups]);

  const filteredTasks = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return searchTasks.slice(0, 5);
    return searchTasks
      .filter(
        (t) =>
          t.title.toLowerCase().includes(q) ||
          (t.task_key && t.task_key.toLowerCase().includes(q)) ||
          (t.thread_title && t.thread_title.toLowerCase().includes(q))
      )
      .slice(0, 8);
  }, [searchQuery, searchTasks]);

  const navLinkClass = ({ isActive }: { isActive: boolean }) =>
    `tw-touch-target flex align-items-center justify-content-between px-3 py-2 border-round text-sm font-medium no-underline transition-colors transition-duration-150 ${
      isActive
        ? 'bg-primary text-white shadow-1 font-semibold'
        : 'text-700 hover:bg-gray-100'
    }`;

  const renderThemeToggle = (extraClassName: string) => (
    <Button
      type="button"
      text
      rounded
      className={`tw-icon-btn tw-touch-target ${extraClassName}`}
      icon={theme === 'dark' ? 'pi pi-sun' : 'pi pi-moon'}
      aria-label={theme === 'dark' ? 'Zum hellen Modus wechseln' : 'Zum Dark Mode wechseln'}
      aria-pressed={theme === 'dark'}
      tooltip={theme === 'dark' ? 'Heller Modus' : 'Dark Mode'}
      tooltipOptions={{ position: 'bottom' }}
      onClick={toggleTheme}
    />
  );

  const renderSidebarContent = (onNavigate?: () => void) => (
    <div className="flex flex-column h-full justify-content-between bg-white">
      <div>
        {/* Brand Header */}
        <Link
          to="/"
          onClick={onNavigate}
          className="flex align-items-center px-3 py-3 border-bottom-1 surface-border no-underline"
        >
          <img
            src={brandLogoUrl(settings, theme)}
            alt={`${brandProductName(settings)} – Logo`}
            style={{ width: '100%', maxWidth: '215px', height: 'auto', objectFit: 'contain', display: 'block' }}
          />
        </Link>

        {/* Global Workspace / Project Filter */}
        <div className="p-3 border-bottom-1 surface-border">
          <div className="text-xs font-bold text-500 tracking-wider mb-1">WORKSPACE / PROJEKT</div>
          <Dropdown
            optionValue="value"
            value={activeProjectId}
            options={[
              { label: 'Alle Projekte', value: null },
              ...projects.map((p) => ({ label: p.name, value: p.id })),
            ]}
            optionLabel="label"
            onChange={(e) => setActiveProjectId(e.value ?? null)}
            placeholder="Alle Projekte"
            className="w-full p-inputtext-sm tw-touch-target align-items-center"
            showClear={Boolean(activeProjectId)}
          />
        </div>

        {/* Grouped Navigation */}
        <nav className="p-2 flex flex-column gap-3">
          {navGroups.map((group) => (
            <div key={group.heading}>
              <div className="px-3 mb-1 text-xs font-bold text-500 tracking-wider">
                {group.heading}
              </div>
              <div className="flex flex-column gap-1">
                {group.items.map((item) => (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    end={item.to === '/'}
                    className={navLinkClass}
                    onClick={onNavigate}
                  >
                    <span className="flex align-items-center gap-2">
                      <i className={`${item.icon} text-sm`} />
                      <span>{item.label}</span>
                    </span>
                    {item.to === '/inbox' && inboxCount > 0 && (
                      <Badge value={String(inboxCount)} severity="danger" />
                    )}
                    {item.to === '/ai?tab=help' && (
                      <span className="text-xs font-mono opacity-70">F1 / ?</span>
                    )}
                    {item.badge && <Badge value={item.badge} severity="danger" />}
                  </NavLink>
                ))}
              </div>
            </div>
          ))}
        </nav>
      </div>

      {/* Bottom User / Role Switcher */}
      <div className="p-3 border-top-1 surface-border bg-gray-50">
        <div className="text-xs font-semibold text-500 mb-2">Aktiver Benutzer</div>
        {onNavigate ? (
          <div className="flex align-items-center justify-content-between gap-2">
            <UserSwitcher />
            {renderThemeToggle('sm:hidden flex-shrink-0')}
          </div>
        ) : (
          <UserSwitcher />
        )}
      </div>
    </div>
  );

  if (isStandalone) {
    return <div className="min-h-screen bg-gray-50"><MaintenanceBanner />{children}</div>;
  }

  return (
    <div className="min-h-screen flex bg-gray-50">
      {/* Desktop Left Sidebar */}
      <aside
        className="hidden lg:block flex-shrink-0 border-right-1 surface-border bg-white sticky top-0 h-screen overflow-y-auto"
        style={{ width: '250px' }}
      >
        {renderSidebarContent()}
      </aside>

      {/* Mobile Drawer Sidebar */}
      <Sidebar
        visible={mobileNavOpen}
        onHide={() => setMobileNavOpen(false)}
        className="p-0 tw-mobile-nav"
        style={{ width: '270px' }}
        showCloseIcon={false}
      >
        {renderSidebarContent(() => setMobileNavOpen(false))}
      </Sidebar>

      {/* Main Column: Slim Topbar + Page Content */}
      <div className="flex-1 flex flex-column min-w-0">
        <header className="sticky top-0 z-4">
          <OrganisationSwitcher />
          <MaintenanceBanner />
          <div className="bg-white border-bottom-1 surface-border px-2 sm:px-4 py-1 sm:py-2 flex align-items-center justify-content-between gap-1 sm:gap-2">
          {/* Left: Mobile Menu + Breadcrumb */}
          <div className="flex align-items-center gap-1 sm:gap-2 min-w-0">
            <Button
              type="button"
              icon="pi pi-bars"
              text
              rounded
              severity="secondary"
              className="lg:hidden flex-shrink-0 tw-touch-target"
              aria-label="Navigation öffnen"
              onClick={() => setMobileNavOpen(true)}
            />
            <Link
              to="/"
              className="flex lg:hidden flex-shrink-0 align-items-center justify-content-center tw-touch-target"
              aria-label={brandProductName(settings)}
            >
              <img src={settings.brand_mark_data_url || DEFAULT_BRAND.markUrl} alt="" style={{ width: "24px", height: "24px", objectFit: "contain" }} />
            </Link>
            <div className="flex align-items-center gap-2 text-sm min-w-0">
              {location.pathname !== '/' && (
                <>
                  <Link
                    to="/"
                    className="hidden lg:flex text-500 hover:text-purple-700 font-medium no-underline align-items-center gap-1 flex-shrink-0"
                    title="Zurück zur Übersicht"
                  >
                    <i className="pi pi-home text-xs" />
                    <span className="hidden md:inline">Übersicht</span>
                  </Link>
                  <i className="hidden lg:inline pi pi-angle-right text-xs text-400" />
                </>
              )}
              <span className="hidden sm:inline text-500 font-medium white-space-nowrap overflow-hidden text-overflow-ellipsis" style={{ maxWidth: '220px' }}>
                {activeProject ? activeProject.name : 'Alle Projekte'}
              </span>
              <i className="hidden sm:inline pi pi-angle-right text-xs text-400" />
              <span className="font-semibold text-900 white-space-nowrap overflow-hidden text-overflow-ellipsis">
                {currentPageTitle}
              </span>
            </div>
          </div>

          {/* Right: Quick Search + Ask AI + Worker + Pipeline + Notifications */}
          <div className="flex align-items-center gap-1 sm:gap-2 flex-shrink-0">
            <Button
              type="button"
              size="small"
              outlined
              severity="secondary"
              icon="pi pi-search"
              label="Suche  ⌘K"
              className="hidden md:inline-flex text-xs"
              onClick={() => setSearchOpen(true)}
            />
            <Button
              type="button"
              size="small"
              outlined
              severity="secondary"
              icon="pi pi-search"
              className="md:hidden tw-touch-target"
              aria-label="Suche"
              onClick={() => setSearchOpen(true)}
            />

            <Button
              type="button"
              size="small"
              icon="pi pi-sparkles"
              label="KI fragen"
              className="hidden sm:inline-flex text-xs"
              onClick={() => navigate('/ai')}
            />

            {/* Worker Toggle */}
            {/* TW-562: Unter sm nur der Schalter (44×44 px) mit Statuspunkt, Rahmen und Badge erst ab sm */}
            <div
              className="tw-worker-group relative flex align-items-center gap-1 text-xs sm:border-1 surface-border border-round sm:px-2 sm:py-1 bg-surface-50 white-space-nowrap"
              title={
                workerDisconnected
                  ? WORKER_DISCONNECTED_NOTICE
                  : workerStatus?.status_detail ||
                    (workerStatus?.is_awake
                      ? 'Worker-Agent aktiv'
                      : workerStatus?.host_reachable
                        ? 'Worker-Host wach, Worker-Agent auf Port 8099 antwortet nicht'
                        : workerStatus?.always_on
                          ? 'Worker nicht erreichbar'
                          : 'Worker im Ruhezustand (S3 Sleep)')
              }
            >
              <span className="hidden sm:inline text-500 font-medium">Worker:</span>
              <span
                aria-hidden="true"
                className="sm:hidden absolute border-circle pointer-events-none z-1"
                style={{
                  top: '6px',
                  right: '6px',
                  width: '8px',
                  height: '8px',
                  backgroundColor: workerDisconnected
                    ? '#f59e0b'
                    : workerOff
                      ? '#94a3b8'
                    : workerStatus?.is_awake
                      ? '#22c55e'
                      : workerStatus?.always_on
                        ? workerStatus.not_checked
                          ? '#94a3b8'
                          : '#ef4444'
                        : workerStatus?.host_reachable
                          ? '#f59e0b'
                          : '#94a3b8',
                }}
              />
              {/* TW-762: Ohne Schalter bleibt in der schmalen Ansicht ein Symbol mit Statuspunkt */}
              {(workerStatus?.always_on || workerOff) && !workerDisconnected && (
                <span
                  role="img"
                  aria-label={
                    workerOff
                      ? 'Worker absichtlich ausgeschaltet'
                      : workerStatus?.is_awake
                      ? 'Worker erreichbar'
                      : workerStatus?.not_checked
                        ? 'Worker noch nicht geprüft'
                        : 'Worker nicht erreichbar'
                  }
                  className="sm:hidden tw-touch-target inline-flex align-items-center justify-content-center"
                >
                  <i className="pi pi-desktop text-500 text-sm" aria-hidden="true" />
                </span>
              )}
              {workerDisconnected ? (
                <>
                  <span id="tw-worker-disconnected-hint" className="tw-sr-only" role="status">
                    {WORKER_DISCONNECTED_NOTICE}
                  </span>
                  <button
                    type="button"
                    className="tw-touch-target inline-flex align-items-center justify-content-center p-0 border-none bg-transparent cursor-pointer"
                    aria-label="Worker getrennt – Hinweis anzeigen"
                    aria-describedby="tw-worker-disconnected-hint"
                    aria-haspopup="dialog"
                    aria-expanded={workerDisconnectedDialogOpen}
                    title={WORKER_DISCONNECTED_NOTICE}
                    onClick={() => setWorkerDisconnectedDialogOpen(true)}
                  >
                    <i className="pi pi-exclamation-triangle text-orange-500 text-sm sm:hidden" aria-hidden="true" />
                    <Badge className="hidden sm:inline-block" value="Getrennt" severity="warning" />
                  </button>
                </>
              ) : workerOff ? (
                <Badge className="hidden sm:inline-block" value="ausgeschaltet" severity="secondary" />
              ) : workerStatus?.is_awake ? (
                <Badge
                  className="hidden sm:inline-block"
                  value={workerStatus.cpu_temp_c ? `${workerStatus.cpu_temp_c}°C` : workerStatus.always_on ? 'Erreichbar' : 'Wach'}
                  severity="success"
                />
              ) : workerStatus?.always_on ? (
                <Badge
                  className="hidden sm:inline-block"
                  value={workerStatus.not_checked ? 'noch nicht geprüft' : 'nicht erreichbar'}
                  severity={workerStatus.not_checked ? 'secondary' : 'danger'}
                />
              ) : workerStatus?.host_reachable ? (
                <Badge className="hidden sm:inline-block" value="Host wach" severity="warning" />
              ) : (
                <Badge className="hidden sm:inline-block" value="S3" severity="secondary" />
              )}
              {workerStatus?.operating_state === 'DRAINING' && (
                <Badge className="hidden sm:inline-block" value="wird geleert" severity="warning" />
              )}
              {workerStatus?.jdk_version && <span className="hidden xl:inline">JDK {workerStatus.jdk_version}</span>}
              {workerStatus?.node_version && <span className="hidden xl:inline">Node.js {workerStatus.node_version}</span>}
              {/* TW-571: nur, wenn der Worker OpenCode meldet (opencode_installed/opencode_version) */}
              {workerStatus?.opencode_installed && workerStatus.opencode_version && (
                <span className="hidden xl:inline">OpenCode {workerStatus.opencode_version}</span>
              )}
              {!workerStatus?.always_on && !workerOff && (
                <Button
                  type="button"
                  size="small"
                  text
                  rounded
                  loading={workerBusy}
                  icon={workerStatus?.is_awake ? 'pi pi-moon' : 'pi pi-power-off'}
                  label={workerStatus?.is_awake ? 'Sleep' : 'Wake'}
                  severity={workerStatus?.is_awake ? 'secondary' : 'help'}
                  className="tw-worker-btn tw-touch-target font-semibold"
                  aria-label={workerStatus?.is_awake ? 'Sleep: Worker schlafen legen' : 'Wake: Worker per Wake-on-LAN aufwecken'}
                  tooltip={
                    workerStatus?.is_awake
                      ? `Worker in ACPI S3 Deep Sleep versetzen (Auto-Sleep in ${Math.max(0, (workerStatus.idle_threshold_minutes || 15) - (workerStatus.idle_minutes || 0))} Min.)`
                      : 'Worker per Wake-on-LAN aufwecken'
                  }
                  tooltipOptions={{ position: 'bottom' }}
                  onClick={handleToggleWorkerPower}
                />
              )}
            </div>

            <button
              type="button"
              className="hidden lg:flex align-items-center gap-2 text-xs border-1 surface-border border-round px-2 py-1 bg-surface-50 hover:bg-gray-100 white-space-nowrap cursor-pointer"
              title={versionTooltip}
              onClick={() => setVersionDialogOpen(true)}
            >
              <span className="flex align-items-center gap-1 text-600 font-medium">
                <span
                  className="inline-block border-circle"
                  style={{ width: '6px', height: '6px', backgroundColor: stageColor }}
                />
                <span>{stageLabel}</span>
              </span>
              {getBuildBadge()}
            </button>

            {/* TW-562: unter sm sitzt der Schalter in der mobilen Navigation, damit der Header in eine Zeile passt */}
            {renderThemeToggle('hidden sm:inline-flex')}

            <NotificationBell />
          </div>
          </div>
        </header>

        <main className="flex-1">{children}</main>
      </div>

      {/* Global Search / Command Palette Dialog */}
      <Dialog
        header="Schnellsuche (⌘K / Strg+K)"
        visible={searchOpen}
        onHide={() => setSearchOpen(false)}
        style={{ width: '92vw', maxWidth: '580px', height: '520px', maxHeight: '85vh' }}
        contentStyle={{ display: 'flex', flexDirection: 'column', height: '100%', overflow: 'hidden' }}
        dismissableMask
      >
        <div className="flex flex-column gap-3 h-full overflow-hidden">
          <IconField iconPosition="left" className="w-full flex-shrink-0">
            <InputIcon className="pi pi-search" />
            <InputText
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && searchQuery.trim()) {
                  recordSearch(searchQuery);
                }
              }}
              placeholder="Bereich oder Task suchen..."
              className="w-full"
              autoFocus
            />
          </IconField>

          {/* TW-562: Einträge auf Dialogbreite begrenzen, kein horizontales Scrollen */}
          <div className="tw-cmd-list flex-1 overflow-y-auto overflow-x-hidden flex flex-column gap-3 pr-1 min-w-0">
            {!searchQuery.trim() && recentSearches.length > 0 && (
              <div>
                <div className="flex align-items-center justify-content-between mb-2">
                  <span className="text-xs font-bold text-500">LETZTE SUCHEN</span>
                  <button
                    type="button"
                    className="tw-touch-target px-2 py-0 border-none bg-transparent text-xs text-500 hover:text-900 cursor-pointer"
                    onClick={clearRecentSearches}
                  >
                    Löschen
                  </button>
                </div>
                <div className="flex flex-wrap gap-2">
                  {recentSearches.map((term) => (
                    <Button
                      key={term}
                      type="button"
                      size="small"
                      outlined
                      severity="secondary"
                      icon="pi pi-history"
                      label={term}
                      className="tw-cmd-entry tw-touch-target"
                      onClick={() => setSearchQuery(term)}
                    />
                  ))}
                </div>
              </div>
            )}

            {filteredRoutes.length > 0 && (
              <div>
                <div className="text-xs font-bold text-500 mb-2">BEREICHE</div>
                <div className="flex flex-wrap gap-2">
                  {filteredRoutes.map((item) => (
                    <Button
                      key={item.to}
                      type="button"
                      size="small"
                      outlined
                      severity="secondary"
                      icon={item.icon}
                      label={item.label}
                      className="tw-cmd-entry tw-touch-target"
                      onClick={() => {
                        recordSearch(searchQuery);
                        navigate(item.to);
                        setSearchOpen(false);
                      }}
                    />
                  ))}
                </div>
              </div>
            )}

            {filteredTasks.length > 0 && (
              <div>
                <div className="text-xs font-bold text-500 mb-2">TASKS</div>
                <div className="flex flex-column gap-1">
                  {filteredTasks.map((t) => (
                    <button
                      key={t.id}
                      type="button"
                      title={t.title}
                      className="tw-touch-target w-full p-2 border-round border-1 surface-border bg-white hover:bg-gray-100 text-left cursor-pointer flex align-items-center justify-content-between gap-2"
                      onClick={() => {
                        recordSearch(searchQuery);
                        navigate(`/tasks?task=${t.id}`);
                        setSearchOpen(false);
                      }}
                    >
                      <span className="tw-cmd-title min-w-0 flex-1 text-sm font-medium text-900 white-space-nowrap overflow-hidden text-overflow-ellipsis">
                        {t.task_key && (
                          <span className="font-mono text-xs font-bold text-purple-700 mr-2">{t.task_key}</span>
                        )}
                        {t.title}
                      </span>
                      <span className="flex-shrink-0">
                        <Badge value={t.status} severity="info" />
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {filteredRoutes.length === 0 && filteredTasks.length === 0 && (
              <div className="text-sm text-500 text-center py-5">
                Keine passenden Bereiche oder Tasks gefunden.
              </div>
            )}
          </div>
        </div>
      </Dialog>

      {/* Worker Disconnected Info Dialog (TW-640) */}
      <Dialog
        header="Worker getrennt"
        visible={workerDisconnectedDialogOpen && workerDisconnected}
        onHide={() => setWorkerDisconnectedDialogOpen(false)}
        style={{ width: '92vw', maxWidth: '460px' }}
        dismissableMask
      >
        <div className="flex flex-column gap-3 text-sm">
          <div className="flex align-items-start gap-2 p-3 border-round bg-orange-50 border-1 border-orange-200 text-900">
            <i className="pi pi-exclamation-triangle text-orange-600 mt-1 flex-shrink-0" aria-hidden="true" />
            <p className="m-0 line-height-3">
              Worker getrennt: KI-Läufe starten nicht. Aufheben im Backend-Container mit{' '}
              <code className="surface-100 px-1 border-round" style={{ overflowWrap: 'anywhere' }}>
                {WORKER_DISCONNECTED_COMMAND}
              </code>
              .
            </p>
          </div>
        </div>
      </Dialog>

      {/* Version, Stage & Build Info Dialog */}
      <Dialog
        header="Version, Stage & Build-Info"
        visible={versionDialogOpen}
        onHide={() => setVersionDialogOpen(false)}
        style={{ width: '92vw', maxWidth: '460px' }}
        dismissableMask
      >
        <div className="flex flex-column gap-3 text-sm">
          <div className="flex flex-column align-items-center gap-1 py-2 border-bottom-1 surface-border">
            <img
              src={brandLogoUrl(settings, theme)}
              alt={`${brandProductName(settings)} – Logo`}
              style={{ width: '100%', maxWidth: '280px', height: 'auto', objectFit: 'contain' }}
            />
            <span className="text-600">{DEFAULT_BRAND.claim}</span>
          </div>
          <div className="flex align-items-center justify-content-between p-2 border-round surface-50 border-1 surface-border">
            <span className="text-600 font-medium">Stage / Instanz</span>
            <span className="flex align-items-center gap-2 font-semibold text-900">
              <span
                className="inline-block border-circle"
                style={{ width: '8px', height: '8px', backgroundColor: stageColor }}
              />
              {stageLabel}
            </span>
          </div>
          <div className="flex align-items-center justify-content-between p-2 border-round surface-50 border-1 surface-border gap-2">
            <span className="text-600 font-medium">Frontend-Build</span>
            <span className="font-mono text-xs text-900 text-right">{appBuildLabel}</span>
          </div>
          <div className="flex align-items-center justify-content-between p-2 border-round surface-50 border-1 surface-border gap-2">
            <span className="text-600 font-medium">Backend-Build</span>
            <span className="font-mono text-xs text-900 text-right">
              {pipelineStatus?.backend_build || '—'}
            </span>
          </div>
          <div className="p-2 border-round surface-50 border-1 surface-border flex flex-column gap-2">
            <div className="flex align-items-center justify-content-between">
              <span className="text-600 font-medium">CI/CD-Pipeline</span>
              {getBuildBadge()}
            </div>
            {pipelineStatus ? (
              <div className="flex flex-column gap-1 text-xs text-600 pt-1 border-top-1 surface-border">
                <div className="flex justify-content-between">
                  <span>Aktiver Commit</span>
                  <span className="font-mono text-900">
                    {pipelineStatus.current_commit_sha
                      ? pipelineStatus.current_commit_sha.slice(0, 7)
                      : '—'}
                  </span>
                </div>
                <div className="flex justify-content-between">
                  <span>Builds gesamt / Erfolgsrate</span>
                  <span className="text-900">
                    {pipelineStatus.total_builds} ({pipelineStatus.success_rate_percent}%)
                  </span>
                </div>
                <div className="flex justify-content-between">
                  <span>Deployed</span>
                  <span className="text-900">{pipelineStatus.is_deployed ? 'Ja' : 'Nein'}</span>
                </div>
              </div>
            ) : (
              <div className="text-xs text-500">Keine CI-Build-Daten verfügbar (lokaler Modus).</div>
            )}
          </div>
        </div>
      </Dialog>
    </div>
  );
};
