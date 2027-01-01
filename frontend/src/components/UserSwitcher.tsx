import React, { useRef } from 'react';
import { Menu } from 'primereact/menu';
import { Button } from 'primereact/button';
import { useUser } from '../context/UserContext';
import { useNotify } from '../context/ToastContext';
import { api } from '../api/client';
import { leaveApp } from '../utils/leaveApp';

export const UserSwitcher: React.FC = () => {
  const { currentUser, users, setCurrentUser, session } = useUser();
  const notify = useNotify();
  const menuRef = useRef<Menu>(null);

  /** Erst die Sitzung in KIKokon beenden, dann die am Proxy. Die Adresse kommt nur vom Server. */
  const logoutAtProxy = async (url: string) => {
    try {
      await api.logout();
    } catch (err: unknown) {
      notify.error(err instanceof Error ? err.message : 'Abmelden fehlgeschlagen.');
      return;
    }
    leaveApp(url);
  };
  const proxyLogoutUrl = session?.via === 'proxy' ? session.logout_url : undefined;

  const menuItems = session ? [
    ...(session.email ? [{ label: session.email, disabled: true }] : []),
    { label: currentUser.role, disabled: true },
    ...(session.via === 'session' ? [{ label: 'Abmelden', icon: 'pi pi-sign-out', command: () => void api.logout() }] : []),
    ...(proxyLogoutUrl ? [{ label: 'Abmelden', icon: 'pi pi-sign-out', command: () => void logoutAtProxy(proxyLogoutUrl) }] : []),
  ] : users.map((u) => ({
    label: `${u.display_name} (${u.role})`,
    icon: u.username === currentUser.username ? 'pi pi-check' : 'pi pi-user',
    command: () => setCurrentUser(u),
  }));

  const initial = currentUser.display_name.charAt(0).toUpperCase();

  return (
    <div className="flex align-items-center">
      <Menu model={menuItems} popup ref={menuRef} />
      <Button
        className="p-button-text p-button-sm tw-user-btn tw-touch-target flex align-items-center gap-1 sm:gap-2"
        onClick={(e) => menuRef.current?.toggle(e)}
        tooltip={`Eingeloggt als: ${currentUser.display_name} (${currentUser.role})`}
        tooltipOptions={{ position: 'bottom' }}
      >
        <span
          className="w-2rem h-2rem border-circle flex align-items-center justify-content-center text-white font-bold text-xs shadow-1 flex-shrink-0"
          style={{ backgroundColor: currentUser.avatar_color || '#0d9488' }}
        >
          {initial}
        </span>
        <span className="text-xs font-semibold text-800 hidden sm:inline">
          {currentUser.display_name}
        </span>
        <i className="pi pi-chevron-down text-xs text-500 hidden sm:inline"></i>
      </Button>
    </div>
  );
};
