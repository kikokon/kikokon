import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { QuotaWindow, WorkerQuota } from '../types';
import { currentQuota, quotaText } from '../utils/quota';

const REFRESH_MS = 60_000;
/** Längere Wartezeiten kennt der Browser nicht. */
const MAX_TIMER_MS = 2 ** 31 - 1;

/** Gemeldetes Kontingent als Text, ein Eintrag je Fenster. Ohne aktuelle Meldung bleibt die Stelle leer. */
export function QuotaList({ quota }: { quota?: (QuotaWindow & { worker_name?: string })[] }) {
  const [, setExpired] = useState(0);
  const rows = currentQuota(quota);
  const nextReset = Math.min(...rows.map((row) => new Date(row.resets_at).getTime()));

  useEffect(() => {
    if (!Number.isFinite(nextReset)) return undefined;
    const timer = window.setTimeout(() => setExpired(nextReset), Math.min(Math.max(nextReset - Date.now(), 0), MAX_TIMER_MS));
    return () => window.clearTimeout(timer);
  }, [nextReset]);

  if (!rows.length) return null;
  const severalWorkers = new Set(rows.map((row) => row.worker_name)).size > 1;
  return (
    <ul className="list-none m-0 p-0 flex flex-column gap-1 text-xs text-700" style={{ overflowWrap: 'anywhere' }} aria-label="Kontingent">
      {rows.map((row) => (
        <li key={`${row.worker_name ?? ''}-${row.cli}-${row.window_minutes ?? ''}`} className={row.status === 'exhausted' ? 'text-red-600' : undefined}>
          {severalWorkers && `${row.worker_name}: `}{quotaText(row)}
        </li>
      ))}
    </ul>
  );
}

/** Kontingent zum gewählten Worker-Profil; leere ID = Route des Zwecks. */
export function ProfileQuotaHint({ profileId, purpose = 'IMPLEMENTATION' }: { profileId: string; purpose?: string }) {
  const [loaded, setLoaded] = useState<{ profileId: string; quota: WorkerQuota[] } | null>(null);

  useEffect(() => {
    if (typeof api.getWorkerQuota !== 'function') return undefined;
    let active = true;
    const load = async () => {
      let quota: WorkerQuota[] = [];
      try {
        quota = await api.getWorkerQuota(profileId, purpose);
      } catch {
        // Die Anzeige ist eine Zusatzangabe: Ein Fehler blendet sie nur aus.
      }
      if (active) setLoaded({ profileId, quota });
    };
    void load();
    const timer = window.setInterval(() => void load(), REFRESH_MS);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [profileId, purpose]);

  return loaded?.profileId === profileId ? <QuotaList quota={loaded.quota} /> : null;
}
