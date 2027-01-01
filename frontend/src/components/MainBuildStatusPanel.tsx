import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useUser } from '../context/UserContext';
import type { MainBuildStatus, StageVersion } from '../types';

const ALLOWED_RESTART_ROLES = new Set(['ADMIN', 'ARCHITECT', 'PRODUCT_OWNER']);

interface Props {
  projectId?: string;
  applicationId?: string;
  compact?: boolean;
  refreshKey?: string | number;
  onFeedback?: (message: string) => void;
}

function safeHttpUrl(raw: string | undefined): string {
  const value = (raw ?? '').trim();
  return /^https?:\/\//i.test(value) ? value : '';
}

function stageVersionText(v: StageVersion): string {
  if (!v.base_version) return '';
  if (v.exact) return `Version ${v.base_version}${v.base_on_prod ? ' (auf Prod)' : ''}`;
  const unit = v.change_unit === 'PR'
    ? (v.change_count === 1 ? 'Änderung' : 'Änderungen')
    : (v.change_count === 1 ? 'Commit' : 'Commits');
  return `nach ${v.base_version}${v.base_on_prod ? ' (auf Prod)' : ''}, ${v.change_count} ${unit} weiter`;
}

/**
 * Stand-Anzeige für die Test-Stage und den Releaseplan (TW-402):
 * - zeigt „:staging stammt von <sha7>, main steht auf <sha7>“ inkl. Abweichungshinweis
 * - ordnet :staging zu den Versionen ein (letztes Prod-Release, Änderungen seither, Tasks offener Releases)
 * - zeigt Fehler-Job und Lauf-Link bei rotem main-Lauf
 * - bietet ADMIN/ARCHITECT/PRODUCT_OWNER bei rotem main-Lauf den Knopf „main-Build neu starten“
 *   mit Bestätigung, Sperre gegen Doppelklick und klickbarem Link zum gestarteten Lauf.
 */
export function MainBuildStatusPanel({ projectId, applicationId, compact = false, refreshKey, onFeedback }: Props) {
  const { currentUser } = useUser();
  const [status, setStatus] = useState<MainBuildStatus | null>(null);
  // undefined = noch nicht geladen, null = nicht verfügbar; die übrige Anzeige wartet nicht darauf
  const [version, setVersion] = useState<StageVersion | null | undefined>(undefined);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [dispatchedUrl, setDispatchedUrl] = useState('');
  const [errorMsg, setErrorMsg] = useState('');
  const restartingRef = useRef(false);

  const hasApi = typeof api.getMainBuildStatus === 'function';

  const load = useCallback(async () => {
    if (!hasApi || (!projectId && !applicationId)) return;
    try {
      const next = await api.getMainBuildStatus({ applicationId, projectId });
      setStatus(next);
      if (next.last_dispatch_run_url) {
        setDispatchedUrl(next.last_dispatch_run_url);
      }
    } catch {
      // Optionaler Hinweis: Fehler beim Laden dürfen die Stage-/Release-Ansicht nie blockieren
    }
    try {
      setVersion(typeof api.getStagingVersion === 'function' ? await api.getStagingVersion({ applicationId, projectId }) : null);
    } catch {
      setVersion(null);
    }
  }, [applicationId, hasApi, projectId]);

  useEffect(() => {
    setStatus(null);
    setVersion(undefined);
    setDispatchedUrl('');
    setErrorMsg('');
    void load();
  }, [load, refreshKey]);

  if (!hasApi || (!projectId && !applicationId) || !status) return null;

  const hasStandInfo = Boolean(status.staging_commit_sha7 || status.main_head_sha7);
  const latestMain = status.latest_main_build;
  // Zwischen den beiden Abrufen kann :staging weitergerückt sein; dann passt die Einordnung nicht zum Commit
  const matching = version && version.staging_commit_sha === status.staging_commit_sha ? version : null;
  const versionText = matching ? stageVersionText(matching) : '';
  const stageUpdateUrl = safeHttpUrl(matching?.stage_update_url);
  const failedRunUrl = safeHttpUrl(latestMain?.run_url);
  const newRunUrl = safeHttpUrl(dispatchedUrl || status.last_dispatch_run_url);
  const canRoleRestart = ALLOWED_RESTART_ROLES.has((currentUser?.role ?? '').toUpperCase());
  const showRestartButton = Boolean(status.latest_main_failed && status.can_restart_main_build && canRoleRestart);
  const restartLocked = restarting || Boolean(dispatchedUrl) || status.restart_in_flight;

  if (!hasStandInfo && !status.latest_main_failed) return null;

  const triggerRestart = async () => {
    if (restartingRef.current || restartLocked) return;
    restartingRef.current = true;
    setConfirmOpen(false);
    setRestarting(true);
    setErrorMsg('');
    try {
      const res = await api.restartMainBuild({ applicationId, projectId });
      const link = safeHttpUrl(res.run_url);
      if (link) setDispatchedUrl(link);
      onFeedback?.(res.message);
      void load();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'main-Build konnte nicht neu gestartet werden.';
      setErrorMsg(msg);
      onFeedback?.(`main-Build-Neustart fehlgeschlagen: ${msg}`);
    } finally {
      setRestarting(false);
      restartingRef.current = false;
    }
  };

  const containerClass = compact
    ? 'p-2 border-round border-1 surface-border bg-white flex flex-column gap-1 text-xs'
    : 'p-2.5 border-round border-1 surface-border bg-white flex flex-column gap-2 text-xs';

  return (
    <div className={containerClass} data-testid="main-build-status">
      {hasStandInfo && (
        <div className="flex flex-wrap align-items-center gap-2">
          <span className="text-700">
            {status.staging_commit_sha7 ? (
              <>
                <code className="font-mono font-semibold">:staging</code> stammt von{' '}
                <code className="font-mono font-semibold">{status.staging_commit_sha7}</code>
              </>
            ) : (
              <>
                <code className="font-mono font-semibold">:staging</code> noch nicht gebaut
              </>
            )}
            {status.main_head_sha7 && (
              <>
                , <code className="font-mono">main</code> steht auf{' '}
                <code className="font-mono font-semibold">{status.main_head_sha7}</code>
              </>
            )}
          </span>
          {status.staging_diverges && matching?.build_state === 'RUNNING' && (
            <Tag value="Neuer Build läuft" severity="info" className="text-xs" data-testid="staging-build-running" />
          )}
          {status.staging_diverges && version !== undefined && matching?.build_state !== 'RUNNING' && (
            <Tag
              value="Abweichung: :staging veraltet"
              severity="warning"
              className="text-xs"
              data-testid="staging-divergence-warning"
            />
          )}
        </div>
      )}

      {versionText && (
        <div className="text-700" data-testid="staging-version">
          <span className="font-semibold">{versionText}</span>
          {matching && matching.releases.length > 0 && (
            <div className="mt-1">
              enthält Tasks aus:{' '}
              {matching.releases.map((r, index) => (
                <span key={r.version} title={r.title || undefined}>
                  {index > 0 && ', '}
                  <span className="white-space-nowrap">{r.version} ({r.contained} von {r.total})</span>
                </span>
              ))}
            </div>
          )}
        </div>
      )}

      {version?.runner_waiting && (
        <div className="p-2 border-round bg-orange-50 border-1 border-orange-200" role="status" style={{ overflowWrap: 'anywhere' }}>
          {version.runner_waiting}
        </div>
      )}

      {matching?.stage_update_failed && (
        <div className="p-2 border-round bg-red-50 border-1 border-red-200 flex flex-wrap align-items-center gap-2" role="status">
          <Tag value="Teststage nicht aktualisiert" severity="danger" className="text-xs" />
          <span>Das Image ist gebaut, das Aktualisieren der Teststage ist gescheitert.</span>
          {stageUpdateUrl && (
            <a href={stageUpdateUrl} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-primary font-semibold">
              CI-Lauf öffnen ↗
            </a>
          )}
        </div>
      )}

      {status.latest_main_failed && latestMain && (
        <div className="p-2 border-round bg-red-50 border-1 border-red-200 flex flex-column gap-1" role="status">
          <div className="flex flex-wrap align-items-center gap-2">
            <Tag value="Letzter main-Lauf fehlgeschlagen" severity="danger" className="text-xs" />
            <code className="font-mono text-700">{latestMain.commit_sha.slice(0, 7)}</code>
            {latestMain.failed_job && (
              <span className="font-semibold text-red-900">Job: {latestMain.failed_job}</span>
            )}
            {failedRunUrl && (
              <a href={failedRunUrl} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-primary font-semibold">
                CI-Lauf öffnen ↗
              </a>
            )}
          </div>
          {showRestartButton && (
            <div className="flex flex-wrap align-items-center gap-2 mt-1">
              <Button
                type="button"
                size="small"
                outlined
                severity="danger"
                icon="pi pi-refresh"
                label="main-Build neu starten"
                loading={restarting}
                disabled={restartLocked}
                onClick={() => setConfirmOpen(true)}
              />
              {newRunUrl && (
                <a href={newRunUrl} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-primary font-semibold">
                  Neuen Lauf öffnen ↗
                </a>
              )}
            </div>
          )}
          {errorMsg && <span className="text-red-700">{errorMsg}</span>}
        </div>
      )}

      <Dialog
        header="main-Build neu starten"
        visible={confirmOpen}
        style={{ width: '440px', maxWidth: '94vw' }}
        modal
        onHide={() => setConfirmOpen(false)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button type="button" text severity="secondary" label="Abbrechen" onClick={() => setConfirmOpen(false)} />
            <Button
              type="button"
              severity="danger"
              icon="pi pi-refresh"
              label="Jetzt neu starten"
              loading={restarting}
              disabled={restartLocked}
              onClick={() => void triggerRestart()}
            />
          </div>
        }
      >
        <p className="m-0 text-sm">
          Soll der CI-Build für den aktuellen Stand von <code>main</code> neu gestartet werden? Der Lauf prüft{' '}
          <code>main</code> erneut und aktualisiert danach <code>:staging</code>.
        </p>
      </Dialog>
    </div>
  );
}
