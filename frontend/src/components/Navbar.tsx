import React, { useEffect, useState } from 'react';
import { NavLink } from 'react-router-dom';
import { Badge } from 'primereact/badge';
import { Button } from 'primereact/button';
import { api } from '../api/client';
import { WorkerStatus, PipelineStatus } from '../types';
import { NotificationBell } from './NotificationBell';
import { UserSwitcher } from './UserSwitcher';
import { brandLogoUrl, DEFAULT_BRAND } from '../utils/branding';
import { useTheme } from '../context/ThemeContext';

export const Navbar: React.FC = () => {
  const { theme } = useTheme();
  const [workerStatus, setWorkerStatus] = useState<WorkerStatus | null>(null);
  const [workerBusy, setWorkerBusy] = useState(false);
  const [pipelineStatus, setPipelineStatus] = useState<PipelineStatus | null>(null);
  const [stage, setStage] = useState<'test' | 'staging' | 'produktion'>('test');
  const [mobileDetailsOpen, setMobileDetailsOpen] = useState(false);

  const workerOff = workerStatus?.operating_state === 'OFF';

  const refreshWorkerStatus = () => {
    api.getWorkerStatus()
      .then(setWorkerStatus)
      .catch(() => null);
  };

  useEffect(() => {
    api.getHealth()
      .then((h) => {
        if (h.stage === 'produktion' || h.stage === 'staging' || h.stage === 'test') {
          setStage(h.stage);
        }
      })
      .catch(() => null);

    refreshWorkerStatus();

    api.getPipelineStatus()
      .then(setPipelineStatus)
      .catch(() => null);

    const interval = setInterval(refreshWorkerStatus, 30000);
    return () => clearInterval(interval);
  }, []);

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

  const navItemClass = ({ isActive }: { isActive: boolean }) =>
    `flex align-items-center gap-2 px-2 xl:px-3 py-2 border-round text-xs sm:text-sm font-semibold transition-colors transition-duration-150 no-underline white-space-nowrap flex-shrink-0 ${
      isActive
        ? 'bg-primary text-white shadow-1'
        : 'text-700 hover:bg-gray-100'
    }`;

  const stageLabel =
    stage === 'produktion' ? 'Produktion' : stage === 'staging' ? 'Staging' : 'Test';
  const stageSeverity: 'info' | 'secondary' | 'warning' =
    stage === 'produktion' ? 'info' : stage === 'staging' ? 'secondary' : 'warning';

  const getBuildBadge = () => {
    if (!pipelineStatus?.latest_build) {
      return <Badge value="v1.0.0" severity="info" />;
    }
    const b = pipelineStatus.latest_build;
    const shortSha = b.commit_sha.slice(0, 7);
    if (b.status === 'SUCCESS') {
      return <Badge value={`CI: ${shortSha} ✓`} severity="success" />;
    } else if (b.status === 'IN_PROGRESS') {
      return <Badge value={`Building ${shortSha}...`} severity="warning" />;
    } else {
      return <Badge value={`CI: ${shortSha} ✗`} severity="danger" />;
    }
  };

  return (
    <header className="bg-white border-bottom-1 surface-border sticky top-0 z-5 px-2 sm:px-4 py-2 shadow-1">
      {/* Top Row: Brand + Quick Controls (Always fits in 1 line even on 375px phones) */}
      <div className="flex align-items-center justify-content-between gap-2">
        {/* Brand */}
        <div className="flex align-items-center gap-2 min-w-0 flex-shrink-0">
          <img src={DEFAULT_BRAND.markUrl} alt={DEFAULT_BRAND.productName} className="w-2rem h-2rem sm:hidden" style={{ objectFit: 'contain' }} />
          <div className="hidden sm:flex flex-column align-items-start">
            <img src={brandLogoUrl({}, theme)} alt={DEFAULT_BRAND.productName} style={{ width: '145px', height: 'auto' }} />
            <span className="text-xs text-500">{DEFAULT_BRAND.claim}</span>
          </div>
        </div>

        {/* Right Controls: Worker Power Button (always visible!) + Desktop Status + User */}
        <div className="flex align-items-center gap-1 sm:gap-2 flex-shrink-0">
          {/* CI/CD Badge (Desktop only) */}
          <div className="hidden lg:flex align-items-center gap-2 text-xs border-1 surface-border border-round px-2 py-1 bg-surface-50 white-space-nowrap">
            <span className="text-500 font-medium">Pipeline:</span>
            {getBuildBadge()}
          </div>

          {/* Worker (Wake-on-LAN / ACPI S3 Sleep Toggle) - Always visible & compact on mobile */}
          <div className="flex align-items-center gap-1 text-xs border-1 surface-border border-round px-2 py-1 bg-surface-50 white-space-nowrap">
            <span className="hidden sm:inline text-500 font-medium">Worker:</span>
            <i className="pi pi-desktop text-500 text-xs sm:hidden" />
            {workerStatus?.operating_state === 'DRAINING' && <Badge value="wird geleert" severity="warning" />}
            {workerOff ? (
              <Badge value="ausgeschaltet" severity="secondary" />
            ) : workerStatus?.is_awake ? (
              <Badge
                value={workerStatus.cpu_temp_c ? `${workerStatus.cpu_temp_c}°C` : workerStatus.always_on ? 'Erreichbar' : 'Wach'}
                severity="success"
              />
            ) : workerStatus?.always_on ? (
              <Badge
                value={workerStatus.not_checked ? 'noch nicht geprüft' : 'nicht erreichbar'}
                severity={workerStatus.not_checked ? 'secondary' : 'danger'}
              />
            ) : (
              <Badge value="S3" severity="secondary" />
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
                className="tw-worker-btn font-semibold"
                tooltip={
                  workerStatus?.is_awake
                    ? `Worker in ACPI S3 Deep Sleep versetzen (Auto-Sleep in ${Math.max(0, (workerStatus.idle_threshold_minutes || 15) - (workerStatus.idle_minutes || 0))} Min.)`
                    : 'Worker per Wake-on-LAN (Magic Packet) aufwecken – z. B. für Claude Remote Control oder KI-Jobs'
                }
                tooltipOptions={{ position: 'bottom' }}
                onClick={handleToggleWorkerPower}
              />
            )}
          </div>

          {/* Deployment Environment (Desktop only) */}
          <div className="hidden xl:flex align-items-center gap-2 text-xs border-1 surface-border border-round px-2 py-1 bg-surface-50 white-space-nowrap">
            <span className="text-500 font-medium">Stufe:</span>
            <Badge
              value={stageLabel}
              severity={stageSeverity}
            />
          </div>

          <div className="border-left-1 surface-border pl-1 sm:pl-2 flex align-items-center gap-1">
            <NotificationBell />
            <UserSwitcher />
            <Button
              type="button"
              icon={mobileDetailsOpen ? 'pi pi-times' : 'pi pi-sliders-h'}
              className="p-button-rounded p-button-text p-button-secondary tw-icon-btn lg:hidden"
              aria-label={mobileDetailsOpen ? 'Systemstatus ausblenden' : 'Systemstatus einblenden'}
              aria-expanded={mobileDetailsOpen}
              tooltip={mobileDetailsOpen ? 'Systemstatus ausblenden' : 'Systemstatus einblenden'}
              onClick={() => setMobileDetailsOpen(!mobileDetailsOpen)}
            />
          </div>
        </div>
      </div>

      {/* Row 2: Clean single-line Navigation across all viewports (touch-scrollable on mobile) */}
      <nav className="flex align-items-center gap-1 sm:gap-2 overflow-x-auto pt-2 mt-2 border-top-1 surface-border tw-no-scrollbar">
        <NavLink to="/" className={navItemClass}>
          <i className="pi pi-home"></i> Dashboard
        </NavLink>
        <NavLink to="/tasks" className={navItemClass}>
          <i className="pi pi-list-check"></i> Tasks & Code
        </NavLink>
        <NavLink to="/projects" className={navItemClass}>
          <i className="pi pi-folder"></i> Projekte & Threads
        </NavLink>
        <NavLink to="/compliance" className={navItemClass}>
          <i className="pi pi-shield"></i> DSGVO & CVE
        </NavLink>
        <NavLink to="/servicedesk" className={navItemClass}>
          <i className="pi pi-ticket"></i> Service Desk
        </NavLink>
        <NavLink to="/ai" className={navItemClass}>
          <i className="pi pi-sparkles"></i> AI Studio
        </NavLink>
        <NavLink to="/pulse" className={navItemClass}>
          <i className="pi pi-heart-fill"></i> Team Pulse
        </NavLink>
      </nav>

      {/* Collapsible Mobile System Status Drawer */}
      {mobileDetailsOpen && (
        <div className="flex lg:hidden flex-wrap align-items-center gap-2 pt-2 mt-2 border-top-1 surface-border text-xs">
          <div className="flex align-items-center gap-2 border-1 surface-border border-round px-2 py-1 bg-surface-50">
            <span className="text-500 font-medium">Pipeline:</span>
            {getBuildBadge()}
          </div>
          <div className="flex align-items-center gap-2 border-1 surface-border border-round px-2 py-1 bg-surface-50">
            <span className="text-500 font-medium">Stufe:</span>
            <Badge
              value={stageLabel}
              severity={stageSeverity}
            />
          </div>
        </div>
      )}
    </header>
  );
};
