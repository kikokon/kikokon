import { useEffect, useState } from 'react';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import type { BuildRun, PipelineStatus } from '../types';

interface Props {
  /** Builds dieser Anwendung (hat Vorrang vor projectId). */
  applicationId?: string;
  /** Builds des Projekts (Hauptanwendung bzw. eigenständiges Projekt). */
  projectId?: string;
  /** Ändert sich dieser Wert, wird neu geladen. */
  refreshKey?: string | number;
}

const STATUS_LABEL: Record<BuildRun['status'], string> = {
  SUCCESS: 'Erfolgreich',
  FAILURE: 'Fehlgeschlagen',
  IN_PROGRESS: 'Läuft',
  PENDING: 'Wartet',
};

const STATUS_SEVERITY: Record<BuildRun['status'], 'success' | 'danger' | 'info' | 'warning'> = {
  SUCCESS: 'success',
  FAILURE: 'danger',
  IN_PROGRESS: 'info',
  PENDING: 'warning',
};

function rateSeverity(rate: number): 'success' | 'warning' | 'danger' {
  if (rate >= 80) return 'success';
  if (rate >= 50) return 'warning';
  return 'danger';
}

function formatDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : date.toLocaleString('de-DE', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

/**
 * Kompakter CI-Status einer Anwendung bzw. eines Projekts: letzter Build und Erfolgsquote.
 * Nutzt die anwendungsbezogene Abgrenzung von /cicd/status (TW-377).
 */
export function TargetPipelineStatus({ applicationId, projectId, refreshKey }: Props) {
  const [status, setStatus] = useState<PipelineStatus | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!applicationId && !projectId) return undefined;
    let cancelled = false;
    setFailed(false);
    api
      .getPipelineStatus({ applicationId, projectId })
      .then((data) => {
        if (!cancelled) setStatus(data);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [applicationId, projectId, refreshKey]);

  if (!applicationId && !projectId) return null;

  const latest = status?.latest_build ?? null;
  return (
    <div
      className="flex flex-wrap align-items-center gap-2 text-xs"
      data-testid={`pipeline-status-${applicationId ?? projectId}`}
    >
      <span className="font-semibold text-700">
        <i className="pi pi-server mr-1 text-purple-600" />
        Pipeline:
      </span>
      {failed && <span className="text-500">Status nicht verfügbar</span>}
      {!failed && !status && <i className="pi pi-spin pi-spinner text-500" aria-label="Pipeline-Status lädt" />}
      {!failed && status && status.total_builds === 0 && <span className="text-500">Noch keine Builds</span>}
      {!failed && status && latest && (
        <>
          <Tag
            value={`Letzter Build: ${STATUS_LABEL[latest.status] ?? latest.status}`}
            severity={STATUS_SEVERITY[latest.status] ?? 'info'}
            className="text-xs"
          />
          <span className="text-600" title={latest.commit_message || undefined} style={{ overflowWrap: 'anywhere' }}>
            <code className="font-mono">{latest.commit_sha.slice(0, 7)}</code>
            {latest.branch && <> · {latest.branch}</>} · {formatDate(latest.created_at)}
          </span>
          {latest.status === 'FAILURE' && latest.failed_job && (
            <span className="text-red-700 font-semibold" style={{ overflowWrap: 'anywhere' }}>Job: {latest.failed_job}</span>
          )}
          {latest.status === 'FAILURE' && latest.run_url && /^https?:\/\//i.test(latest.run_url) && (
            <a href={latest.run_url} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-primary font-semibold">
              Lauf öffnen ↗
            </a>
          )}
          <Tag
            value={`Erfolgsquote ${status.success_rate_percent}% (${status.total_builds} Builds)`}
            severity={rateSeverity(status.success_rate_percent)}
            className="text-xs"
          />
        </>
      )}
    </div>
  );
}
