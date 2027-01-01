import React, { useEffect, useState, useRef } from 'react';
import { Button } from 'primereact/button';
import { OverlayPanel } from 'primereact/overlaypanel';
import { Badge } from 'primereact/badge';
import { api } from '../api/client';
import { TeamNotification } from '../types';
import { useUser } from '../context/UserContext';

export const NotificationBell: React.FC = () => {
  const { currentUser } = useUser();
  const [notifications, setNotifications] = useState<TeamNotification[]>([]);
  const opRef = useRef<OverlayPanel>(null);

  const loadNotifications = () => {
    api
      .getNotifications(currentUser.username)
      .then(setNotifications)
      .catch(() => setNotifications([]));
  };

  useEffect(() => {
    loadNotifications();
    const interval = setInterval(loadNotifications, 10000); // alle 10s prüfen
    return () => clearInterval(interval);
  }, [currentUser]);

  const unreadCount = notifications.filter((n) => !n.is_read).length;

  const handleMarkRead = async (noti: TeamNotification) => {
    await api.markNotificationRead(noti.id);
    loadNotifications();
  };

  const handleMarkAllRead = async () => {
    await api.markAllNotificationsRead(currentUser.username);
    loadNotifications();
  };

  return (
    <div>
      <div className="relative inline-block">
        <Button
          icon="pi pi-bell"
          className="p-button-rounded p-button-text p-button-secondary tw-icon-btn tw-touch-target"
          aria-label="Benachrichtigungen"
          onClick={(e) => {
            opRef.current?.toggle(e);
            loadNotifications();
          }}
          tooltip="Benachrichtigungen & @Mentions"
          tooltipOptions={{ position: 'bottom' }}
        />
        {unreadCount > 0 && (
          <Badge
            value={unreadCount}
            severity="danger"
            className="absolute -top-1 -right-1 text-xs"
            style={{ minWidth: '1.25rem', height: '1.25rem', lineHeight: '1.25rem' }}
          />
        )}
      </div>

      <OverlayPanel ref={opRef} style={{ width: '360px' }}>
        <div className="flex justify-content-between align-items-center pb-2 mb-2 border-bottom-1 surface-border">
          <span className="font-bold text-sm text-900">
            <i className="pi pi-bell mr-1 text-purple-600"></i>
            Benachrichtigungen ({unreadCount} neu)
          </span>
          {unreadCount > 0 && (
            <Button
              label="Alle gelesen"
              className="p-button-text p-button-sm text-xs p-0"
              onClick={handleMarkAllRead}
            />
          )}
        </div>

        {notifications.length === 0 ? (
          <div className="text-center py-4 text-500 text-xs">
            <i className="pi pi-check-circle text-2xl text-purple-600 mb-1 block"></i>
            Keine neuen Benachrichtigungen oder @Erwähnungen.
          </div>
        ) : (
          <div className="flex flex-column gap-2 max-h-20rem overflow-y-auto">
            {notifications.map((n) => (
              <div
                key={n.id}
                className={`p-2 border-round border-1 surface-border text-xs cursor-pointer transition-colors ${
                  n.is_read ? 'surface-50 text-600' : 'bg-purple-50 border-purple-200 text-purple-950 font-medium'
                }`}
                onClick={() => handleMarkRead(n)}
              >
                <div className="flex justify-content-between align-items-center mb-1">
                  <span className="font-bold text-purple-800">{n.title}</span>
                  {!n.is_read && <span className="w-2 h-2 bg-purple-600 border-circle inline-block" />}
                </div>
                <p className="m-0 mb-1 text-700">{n.message}</p>
                <span className="text-400 text-xxs">
                  {new Date(n.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                </span>
              </div>
            ))}
          </div>
        )}
      </OverlayPanel>
    </div>
  );
};
