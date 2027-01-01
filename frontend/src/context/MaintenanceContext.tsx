import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { api } from '../api/client';
import type { MaintenanceStatus } from '../types';

const POLL_MS = 30_000;
const WAITING_POLL_MS = 5_000;

interface MaintenanceContextValue {
  /** null, solange der Stand unbekannt ist */
  status: MaintenanceStatus | null;
  /** `withRunning`: laufende Arbeit auch ohne Wartung nennen (Promote-Dialog) */
  refresh: (withRunning?: boolean) => Promise<void>;
  begin: (reason: string) => Promise<void>;
  end: () => Promise<void>;
}

const nothing = async () => {};
const MaintenanceContext = createContext<MaintenanceContextValue>({ status: null, refresh: nothing, begin: nothing, end: nothing });

export function MaintenanceProvider({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<MaintenanceStatus | null>(null);

  const refresh = useCallback(async (withRunning = false) => {
    try {
      setStatus(await api.getMaintenance(withRunning));
    } catch {
      // Beim Neustart nach dem Promote bleibt der letzte Stand stehen.
    }
  }, []);
  const begin = useCallback(async (reason: string) => setStatus(await api.beginMaintenance(reason)), []);
  const end = useCallback(async () => setStatus(await api.endMaintenance()), []);

  const waiting = Boolean(status?.active && !status.ready);
  useEffect(() => {
    void refresh();
    const timer = setInterval(() => void refresh(), waiting ? WAITING_POLL_MS : POLL_MS);
    return () => clearInterval(timer);
  }, [refresh, waiting]);

  const value = useMemo(() => ({ status, refresh, begin, end }), [status, refresh, begin, end]);
  return <MaintenanceContext.Provider value={value}>{children}</MaintenanceContext.Provider>;
}

export const useMaintenance = () => useContext(MaintenanceContext);
