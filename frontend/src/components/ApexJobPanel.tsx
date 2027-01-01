import React, { useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { ApexJob } from '../types';
import { canCheckStageConnection, canManageApexDb } from '../utils/permissions';

const POLL_MS = 3000;

const KIND_LABEL: Record<ApexJob['kind'], string> = {
  PING: 'Verbindungstest',
  VALIDATE: 'apex validate',
  IMPORT: 'Einspielen',
  EXPORT: 'Export aus der DB',
  DBSCRIPTS: 'DB-Skripte',
  PREPARE: 'Schema vorbereiten',
  SMOKE: 'Smoke-Test',
};

/** Fragt einen laufenden APEX-Auftrag ab, bis er fertig ist (der Auftrag läuft im Backend weiter). */
export const useApexJobPolling = (initial: ApexJob | null | undefined, onFinished?: (job: ApexJob) => void) => {
  const [job, setJob] = useState<ApexJob | null>(initial ?? null);
  const finished = useRef(onFinished);
  finished.current = onFinished;

  useEffect(() => setJob(initial ?? null), [initial]);

  useEffect(() => {
    if (!job || job.status !== 'RUNNING') return undefined;
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        const next = await api.getApexJob(job.id);
        if (cancelled) return;
        setJob(next);
        if (next.status !== 'RUNNING') finished.current?.(next);
      } catch {
        if (!cancelled) setJob({ ...job }); // erneut versuchen
      }
    }, POLL_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [job]);

  return [job, setJob] as const;
};

export const ApexJobLine: React.FC<{ job: ApexJob | null }> = ({ job }) => {
  const [showOutput, setShowOutput] = useState(false);
  if (!job) return null;
  const severity = job.status === 'DONE' ? 'success' : job.status === 'FAILED' ? 'danger' : 'info';
  const label = job.status === 'RUNNING' ? 'läuft …' : job.status === 'DONE' ? 'ok' : 'fehlgeschlagen';
  return (
    <div className="flex flex-column gap-1 text-xs">
      <div className="flex flex-wrap align-items-center gap-2">
        <Tag value={`${KIND_LABEL[job.kind]}: ${label}`} severity={severity} className="text-xs" />
        {job.commit_sha && <span className="font-mono text-500">{job.commit_sha.slice(0, 12)}</span>}
        <span className="text-600">{job.message}</span>
        {typeof job.result?.pr_url === 'string' && job.result.pr_url && (
          <a href={job.result.pr_url} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-primary">Pull-Request öffnen</a>
        )}
        {job.output && (
          <Button type="button" text size="small" className="p-0 text-xs" label={showOutput ? 'Ausgabe ausblenden' : 'Ausgabe'}
            onClick={() => setShowOutput((v) => !v)} />
        )}
      </div>
      {showOutput && (
        <pre className="m-0 p-2 surface-100 border-round text-xs overflow-auto" style={{ maxHeight: 220, whiteSpace: 'pre-wrap' }}>
          {job.output}
        </pre>
      )}
    </div>
  );
};

/** „Verbindung testen“ und letzte Aufträge einer APEX-Stage (TW-177). */
interface PanelProps {
  stageId: string;
  stageActive: boolean;
  lastPing?: ApexJob | null;
  lastImport?: ApexJob | null;
  lastExport?: ApexJob | null;
  lastDbScripts?: ApexJob | null;
  lastPrepare?: ApexJob | null;
  lastSmoke?: ApexJob | null;
  /** Smoke-Test möglich (Ziel-URL, Testbenutzer und Test-Passwort gesetzt). */
  smokeReady?: boolean;
  disabled?: boolean;
  /** „Stand aus Test-DB holen“ nur an Test-Stages mit App-ID. */
  canExport?: boolean;
}

export const ApexJobPanel: React.FC<PanelProps> = ({
  stageId, stageActive, lastPing, lastImport, lastExport, lastDbScripts, lastPrepare, lastSmoke, smokeReady, disabled, canExport,
}) => {
  const notify = useNotify();
  const { currentUser } = useUser();
  const allowDbActions = canManageApexDb(currentUser.role);
  const allowCheckActions = canCheckStageConnection(currentUser.role);
  const [starting, setStarting] = useState(false);
  const [ping, setPing] = useApexJobPolling(lastPing, (job) => {
    if (job.status === 'DONE') notify.success(job.message, 'Verbindung');
    else notify.error(job.message || 'Verbindungstest fehlgeschlagen.', 'Verbindung');
  });
  const [importJob] = useApexJobPolling(lastImport);
  const [exportJob, setExportJob] = useApexJobPolling(lastExport, (job) => {
    if (job.status === 'DONE') notify.success(job.message, 'Export');
    else notify.error(job.message || 'Export fehlgeschlagen.', 'Export');
  });

  const [dbJob, setDbJob] = useApexJobPolling(lastDbScripts, (job) => {
    if (job.status === 'DONE') notify.success(job.message, 'DB-Skripte');
    else notify.error(job.message || 'DB-Skripte fehlgeschlagen.', 'DB-Skripte');
  });

  const [prepareJob, setPrepareJob] = useApexJobPolling(lastPrepare, (job) => {
    if (job.status === 'DONE') notify.success(job.message, 'Schema');
    else notify.error(job.message || 'Schema vorbereiten fehlgeschlagen.', 'Schema');
  });

  const [smokeJob, setSmokeJob] = useApexJobPolling(lastSmoke, (job) => {
    if (job.status === 'DONE') notify.success(job.message, 'Smoke-Test');
    else notify.error(job.message || 'Smoke-Test fehlgeschlagen.', 'Smoke-Test');
  });

  const handleSmoke = async () => {
    setStarting(true);
    try {
      setSmokeJob(await api.smokeApexStage(stageId));
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Smoke-Test konnte nicht starten.', 'Smoke-Test');
    } finally {
      setStarting(false);
    }
  };

  const handlePrepare = async () => {
    setStarting(true);
    try {
      setPrepareJob(await api.prepareApexSchema(stageId));
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Schema vorbereiten konnte nicht starten.', 'Schema');
    } finally {
      setStarting(false);
    }
  };

  const handleDbScripts = async () => {
    setStarting(true);
    try {
      setDbJob(await api.runApexDbScripts(stageId));
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'DB-Skripte konnten nicht starten.', 'DB-Skripte');
    } finally {
      setStarting(false);
    }
  };

  const handleExport = async () => {
    setStarting(true);
    try {
      setExportJob(await api.exportApexStage(stageId));
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Export konnte nicht starten.', 'Export');
    } finally {
      setStarting(false);
    }
  };

  const handlePing = async () => {
    setStarting(true);
    try {
      setPing(await api.pingApexStage(stageId));
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Verbindungstest konnte nicht starten.', 'Verbindung');
    } finally {
      setStarting(false);
    }
  };

  return (
    <div className="flex flex-column gap-2">
      <div className="flex flex-wrap align-items-center justify-content-between gap-2">
        <span className="text-sm font-bold">Verbindung (über den Worker)</span>
        <div className="flex flex-wrap gap-2">
          {allowCheckActions && (
            <Button type="button" size="small" outlined icon="pi pi-check-square" label="Smoke-Test"
              tooltip={smokeReady ? 'Mit dem Testbenutzer anmelden und alle Seiten der App prüfen.' : 'Dafür Ziel-URL, Testbenutzer und Test-Passwort hinterlegen.'}
              loading={smokeJob?.status === 'RUNNING'} disabled={disabled || starting || !smokeReady} onClick={() => void handleSmoke()} />
          )}
          {allowDbActions && (
            <Button type="button" size="small" outlined icon="pi pi-cog" label="Schema vorbereiten"
              tooltip="Als DB-Benutzer der Stage: Parsing-Schema anlegen (falls nötig), Quota auf DATA, Grundrechte und Zuordnung zum APEX-Workspace."
              loading={prepareJob?.status === 'RUNNING'} disabled={disabled || starting || !stageActive} onClick={() => void handlePrepare()} />
          )}
          {allowDbActions && canExport && (
            <Button type="button" size="small" outlined icon="pi pi-database" label="DB-Skripte einspielen"
              tooltip="Spielt neue db/NN_*.sql vom grünen main-Stand im Parsing-Schema ein (schon eingespielte werden übersprungen)."
              loading={dbJob?.status === 'RUNNING'} disabled={disabled || starting || !stageActive} onClick={() => void handleDbScripts()} />
          )}
          {allowDbActions && canExport && (
            <Button type="button" size="small" outlined icon="pi pi-download" label="Stand aus Test-DB holen"
              tooltip="Exportiert die App als APEXlang in einen Branch und legt einen Pull-Request an."
              loading={exportJob?.status === 'RUNNING'} disabled={disabled || starting} onClick={() => void handleExport()} />
          )}
          {allowCheckActions && (
            <Button type="button" size="small" outlined icon="pi pi-bolt" label="Verbindung testen"
              loading={starting || ping?.status === 'RUNNING'} disabled={disabled} onClick={() => void handlePing()} />
          )}
        </div>
      </div>
      {!stageActive && <Message severity="info" text="Die Stage ist inaktiv. Bitte zuerst aktivieren." />}
      <ApexJobLine job={ping} />
      <ApexJobLine job={importJob} />
      <ApexJobLine job={smokeJob} />
      <ApexJobLine job={prepareJob} />
      <ApexJobLine job={dbJob} />
      <ApexJobLine job={exportJob} />
    </div>
  );
};
