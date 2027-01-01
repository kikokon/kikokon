import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api/client';
import type { ClaudeAuditResult } from '../types';
import { appLocalStorage } from '../utils/appStorage';

const POLL_MS = 4000;
const STORAGE_KEY = 'tw_ai_audit_run';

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
    // ohne Speicher merkt sich die Seite den Audit eben nicht
  }
}

/** Der Audit läuft auf dem Server (TW-828). Die Seite merkt sich nur den Lauf und fragt nach, bis er fertig ist. */
export function useCodeAudit(enabled: boolean, onDone: () => void) {
  const [runId, setRunId] = useState<string>(() => readStoredId());
  const [audit, setAudit] = useState<ClaudeAuditResult | null>(null);
  const done = useRef(onDone);
  done.current = onDone;
  const current = useRef(runId);

  const load = useCallback(async (id: string) => {
    try {
      const next = await api.getClaudeAudit(id);
      if (next?.run_id !== id || current.current !== id) return; // inzwischen läuft ein neuer Audit
      setAudit(next);
      if (next.state === 'DONE') done.current();
    } catch (err: any) {
      // Den Lauf gibt es nicht mehr. Bei anderen Fehlern (z. B. Neustart) fragt die Seite weiter.
      if (current.current === id && /nicht gefunden|not found|404/i.test(err?.message || '')) {
        current.current = '';
        storeId('');
        setRunId('');
        setAudit(null);
      }
    }
  }, []);

  const running = Boolean(runId) && audit?.state !== 'DONE';
  useEffect(() => {
    if (!enabled || !running) return undefined;
    void load(runId);
    const timer = window.setInterval(() => void load(runId), POLL_MS);
    return () => window.clearInterval(timer);
  }, [enabled, running, runId, load]);

  const start = useCallback(async (data: Parameters<typeof api.runClaudeAudit>[0]) => {
    const started = await api.runClaudeAudit(data);
    current.current = started.run_id;
    storeId(started.run_id);
    setAudit(started);
    setRunId(started.run_id);
  }, []);

  return { audit, running, start };
}
