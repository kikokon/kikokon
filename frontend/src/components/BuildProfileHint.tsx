import { useEffect, useState } from 'react';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import type { RepoHealth } from '../types';

export function buildProfileLabel(profile?: string): string {
  return profile ? profile : 'kein Profil (Projektkonfiguration)';
}

/**
 * TW-230: Zeigt das vom Worker im Repo gefundene Build-Profil (.kikokon/build-profile) neben den
 * Prüfbefehlen und warnt, wenn Repo und Projekteinstellung auseinanderlaufen.
 * Zeigt nichts, solange der Worker kein Profil meldet (schläft, ältere Routen, kein Repo-Pfad).
 */
export function BuildProfileHint({ projectId }: { projectId: string }) {
  const [health, setHealth] = useState<RepoHealth | null>(null);

  useEffect(() => {
    let cancelled = false;
    setHealth(null);
    api
      .getRepoHealth(projectId)
      .then((h) => {
        if (!cancelled) setHealth(h);
      })
      .catch(() => {
        if (!cancelled) setHealth(null);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  if (!health?.supported) return null;
  const known = health.build_profile !== undefined || !!health.build_profile_error;
  if (!known) return null;

  return (
    <div className="flex flex-column gap-1 mt-2" data-testid="build-profile-hint">
      <small className="text-600">
        <i className="pi pi-box mr-1" />
        Build-Profil laut Worker-Repo ({health.base_branch || 'main'}):{' '}
        <strong>{health.build_profile_error ? 'nicht auswertbar' : buildProfileLabel(health.build_profile)}</strong>
      </small>
      {health.build_profile_warning && (
        <Message severity="warn" className="w-full justify-content-start text-sm" text={health.build_profile_warning} />
      )}
    </div>
  );
}
