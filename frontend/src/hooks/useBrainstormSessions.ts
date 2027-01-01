import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api/client';
import type { BrainstormSession, BrainstormSessionSummary } from '../types';
import { appLocalStorage } from '../utils/appStorage';

const POLL_MS = 4000;
const STORAGE_KEY = 'tw_brainstorm_active_session';

function readStoredId(): string {
  try {
    return appLocalStorage.getItem(STORAGE_KEY) || '';
  } catch {
    return '';
  }
}

function storeId(id: string) {
  try {
    if (id) appLocalStorage.setItem(STORAGE_KEY, id);
    else appLocalStorage.removeItem(STORAGE_KEY);
  } catch {
    // ohne Speicher merkt sich die Seite die Sitzung eben nicht
  }
}

/**
 * Brainstorming-Sitzungen (TW-96): Liste, aktive Sitzung und Abfrage des Stands.
 * Der Verlauf liegt auf dem Server; die Seite fragt nach, solange eine KI-Runde läuft.
 */
export function useBrainstormSessions(enabled: boolean, onError: (message: string) => void) {
  const [sessions, setSessions] = useState<BrainstormSessionSummary[]>([]);
  const [activeId, setActiveIdState] = useState<string>(() => readStoredId());
  const [session, setSession] = useState<BrainstormSession | null>(null);
  const [loading, setLoading] = useState(false);
  const fail = useRef(onError);
  fail.current = onError;

  const setActiveId = useCallback((id: string) => {
    storeId(id);
    setActiveIdState(id);
    if (!id) setSession(null);
  }, []);

  const loadList = useCallback(async () => {
    try {
      setSessions(await api.listBrainstormSessions());
    } catch (err: any) {
      fail.current(err?.message || 'Brainstorming-Sitzungen konnten nicht geladen werden.');
    }
  }, []);

  const loadActive = useCallback(async (id: string) => {
    if (!id) return;
    try {
      const next = await api.getBrainstormSession(id);
      setSession((prev) => (prev && prev.id !== id ? prev : next));
      setSessions((prev) => prev.map((s) => (s.id === next.id ? { ...s, ...next } : s)));
    } catch (err: any) {
      // Die gemerkte Sitzung gibt es nicht mehr (gelöscht): ohne Sitzung weitermachen
      if (/nicht gefunden|not found|404/i.test(err?.message || '')) {
        storeId('');
        setActiveIdState('');
        setSession(null);
      } else {
        fail.current(err?.message || 'Die Sitzung konnte nicht geladen werden.');
      }
    }
  }, []);

  useEffect(() => {
    if (enabled) void loadList();
  }, [enabled, loadList]);

  useEffect(() => {
    if (!enabled || !activeId) return;
    setSession((prev) => (prev && prev.id === activeId ? prev : null));
    setLoading(true);
    void loadActive(activeId).finally(() => setLoading(false));
  }, [enabled, activeId, loadActive]);

  const running = session?.state === 'RUNNING';
  useEffect(() => {
    if (!enabled || !running || !activeId) return undefined;
    const timer = window.setInterval(() => void loadActive(activeId), POLL_MS);
    return () => window.clearInterval(timer);
  }, [enabled, running, activeId, loadActive]);

  const adopt = useCallback((next: BrainstormSession) => {
    setSession(next);
    storeId(next.id);
    setActiveIdState(next.id);
    setSessions((prev) => (prev.some((s) => s.id === next.id) ? prev.map((s) => (s.id === next.id ? { ...s, ...next } : s)) : [next, ...prev]));
  }, []);

  const create = useCallback(
    async (data: Parameters<typeof api.createBrainstormSession>[0]) => {
      const created = await api.createBrainstormSession(data);
      adopt(created);
      return created;
    },
    [adopt],
  );

  const sendTurn = useCallback(
    async (sessionId: string, data: Parameters<typeof api.postBrainstormTurn>[1]) => {
      adopt(await api.postBrainstormTurn(sessionId, data));
    },
    [adopt],
  );

  const retry = useCallback(
    async (cli: string, useRepoContext: boolean) => {
      if (session) adopt(await api.retryBrainstormTurn(session.id, cli, useRepoContext));
    },
    [adopt, session],
  );

  const cancel = useCallback(async () => {
    if (session) adopt(await api.cancelBrainstormTurn(session.id));
  }, [adopt, session]);

  const remove = useCallback(
    async (id: string) => {
      await api.deleteBrainstormSession(id);
      setSessions((prev) => prev.filter((s) => s.id !== id));
      if (id === activeId) setActiveId('');
    },
    [activeId, setActiveId],
  );

  return { sessions, session, activeId, loading, running, setActiveId, create, sendTurn, retry, cancel, remove, reload: loadList };
}
