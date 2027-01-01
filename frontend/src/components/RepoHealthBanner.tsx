import { useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import type { RepoHealth } from '../types';
import { buildProfileLabel } from './BuildProfileHint';

/**
 * Warnt, wenn der Worker-Klon auf dem Worker von Forgejo abweicht (ungepushte Commits im lokalen main)
 * oder mehrere KI-Zweige dieselbe Migrationsnummer anlegen. Zeigt nichts, solange alles in Ordnung ist.
 */
export function RepoHealthBanner({ projectId }: { projectId: string }) {
  const [health, setHealth] = useState<RepoHealth | null>(null);
  const [busy, setBusy] = useState(false);

  const load = async () => {
    setBusy(true);
    try {
      setHealth(await api.getRepoHealth(projectId));
    } catch {
      setHealth(null);
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    setHealth(null);
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  if (!health || !health.supported || health.ok || !(health.warnings || []).length) return null;

  return (
    <Message
      severity="warn"
      className="w-full justify-content-start"
      content={
        <div className="flex flex-column gap-1 text-sm w-full">
          <div className="flex align-items-center justify-content-between gap-2">
            <strong>
              <i className="pi pi-exclamation-triangle mr-2" />
              Worker-Repository auf dem Worker braucht Aufmerksamkeit
            </strong>
            <Button type="button" size="small" text icon="pi pi-refresh" aria-label="Repository-Status aktualisieren" loading={busy} onClick={() => void load()} />
          </div>
          <ul className="m-0 pl-3">
            {(health.warnings || []).map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
          {health.build_profile_warning && (
            <div className="text-xs text-700">
              Build-Profil laut Worker-Repo: {health.build_profile_error ? 'nicht auswertbar' : buildProfileLabel(health.build_profile)} ·
              laut Prüfbefehlen: {buildProfileLabel(health.project_build_profile)}
            </div>
          )}
          {(health.unpushed_commits || []).length > 0 && (
            <div className="text-xs text-700">
              Nicht auf Forgejo: {(health.unpushed_commits || []).slice(0, 5).join(' · ')}
            </div>
          )}
        </div>
      }
    />
  );
}
