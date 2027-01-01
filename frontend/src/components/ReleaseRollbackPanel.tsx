import { useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Dialog } from 'primereact/dialog';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useUser } from '../context/UserContext';
import type { ProjectRelease, RollbackPreview } from '../types';
import { looksLikeRestart, waitUntilBack } from '../utils/deployFeedback';
import { canRollback } from '../utils/permissions';

interface Props {
  projectId: string;
  release: Pick<ProjectRelease, 'id' | 'version' | 'status'>;
  onFeedback: (message: string) => void;
  onChanged: () => void | Promise<void>;
}

const LEVEL_TAG: Record<string, { label: string; severity: 'success' | 'info' | 'warning' }> = {
  NONE: { label: 'keine Migration', severity: 'success' },
  ADDITIVE: { label: 'nur hinzufügend', severity: 'info' },
  WARN: { label: 'Warnung', severity: 'warning' },
};

/**
 * Notfall-Rückweg (TW-176): Prod zurück auf ein Release, das schon einmal auf Prod war.
 * Das Image wird wieder auf :latest und :prod gehängt; die Datenbank bleibt, wie sie ist.
 * Deshalb zeigt der Dialog vorher die Migrationen zwischen Ziel und laufendem Stand.
 */
export function ReleaseRollbackPanel({ projectId, release, onFeedback, onChanged }: Props) {
  const { currentUser } = useUser();
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<RollbackPreview | null>(null);
  const [loadError, setLoadError] = useState('');
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState(false);

  if (release.status !== 'DEPLOYED_PROD' || !canRollback(currentUser.role)) return null;

  const show = async () => {
    setOpen(true);
    setPreview(null);
    setLoadError('');
    setAck(false);
    try {
      setPreview(await api.getReleaseRollback(projectId, release.id));
    } catch (err: unknown) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  };

  const run = async () => {
    setBusy(true);
    try {
      const res = await api.rollbackRelease(projectId, release.id, ack);
      setOpen(false);
      onFeedback(`⏳ ${res.message}`);
      await onChanged();
    } catch (err: unknown) {
      if (looksLikeRestart(err)) {
        // Watchtower startet das Backend mit dem alten Stand neu; die Antwort geht dabei verloren
        setOpen(false);
        onFeedback('⏳ Prod startet mit dem früheren Stand neu. Die Seite fragt nach, bis er wieder antwortet …');
        const back = await waitUntilBack(() => api.getReleaseRollback(projectId, release.id));
        onFeedback(
          back
            ? `✅ Prod antwortet wieder. Release ${release.version} ist als zurückgeholt vermerkt; den Stand zeigt die Versionsanzeige oben.`
            : '❌ Prod antwortet seit vier Minuten nicht. Bitte Health und Container auf dem Pi prüfen.',
        );
        await onChanged();
      } else {
        onFeedback(`❌ Rücksprung nicht ausgeführt: ${err instanceof Error ? err.message : String(err)}`);
      }
    } finally {
      setBusy(false);
    }
  };

  const level = preview?.level ? LEVEL_TAG[preview.level] : null;

  return (
    <div className="flex flex-column gap-1">
      <div>
        <Button
          type="button"
          size="small"
          outlined
          severity="warning"
          icon="pi pi-history"
          label="Zurück auf dieses Release …"
          onClick={() => void show()}
        />
      </div>
      <Dialog
        header={`Prod zurück auf Release ${release.version}`}
        visible={open}
        onHide={() => !busy && setOpen(false)}
        style={{ width: 'min(40rem, 95vw)' }}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button type="button" text label="Abbrechen" disabled={busy} onClick={() => setOpen(false)} />
            <Button
              type="button"
              severity="danger"
              icon="pi pi-history"
              label={`Jetzt zurück auf ${release.version}`}
              loading={busy}
              disabled={busy || !preview?.possible || (preview.needs_ack && !ack)}
              onClick={() => void run()}
            />
          </div>
        }
      >
        <div className="flex flex-column gap-2 text-sm">
          {loadError && <Message severity="error" text={loadError} />}
          {!preview && !loadError && <span className="text-600">Vorprüfung läuft …</span>}
          {preview && !preview.possible && <Message severity="warn" className="w-full justify-content-start" text={preview.reason} />}
          {preview?.possible && (
            <>
              <p className="m-0" style={{ overflowWrap: 'anywhere' }}>
                Prod läuft auf <code>{preview.running_commit.slice(0, 7)}</code>. Zurück geht es auf Release <strong>{preview.target_version}</strong>{' '}
                (Commit <code>{preview.target_commit.slice(0, 7)}</code>, Image <code>:{preview.tag.slice(0, 24)}</code>, in der Registry vorhanden).
              </p>
              <div className="flex align-items-center gap-2">
                <span className="font-semibold">Migrationen dazwischen:</span>
                {level && <Tag value={level.label} severity={level.severity} />}
              </div>
              <Message
                severity={preview.level === 'WARN' ? 'warn' : 'info'}
                className="w-full justify-content-start"
                text={preview.level_note}
              />
              {preview.migrations.length > 0 && (
                <ul className="m-0 pl-3 flex flex-column gap-1" aria-label="Migrationen">
                  {preview.migrations.map((m) => (
                    <li key={m.path} style={{ overflowWrap: 'anywhere' }}>
                      <code className="text-xs">{m.path.replace(/^backend\/apps\//, '')}</code>{' '}
                      <Tag value={m.level === 'WARN' ? 'prüfen' : 'hinzufügend'} severity={m.level === 'WARN' ? 'warning' : 'info'} className="text-xs" />
                      {m.notes.map((note) => (
                        <div key={note} className="text-xs text-700">
                          {note}
                        </div>
                      ))}
                    </li>
                  ))}
                </ul>
              )}
              <small className="text-600">
                Die Datenbank wird nicht zurückgesetzt. Vor jeder Migration legt der Backend-Start eine Sicherung an (/app/data/backups);
                sie zurückzuspielen kostet alle Änderungen seitdem und ist nur der letzte Ausweg.
              </small>
              {preview.needs_ack && (
                <div className="flex align-items-start gap-2">
                  <Checkbox inputId="rollback-ack" checked={ack} onChange={(e) => setAck(Boolean(e.checked))} />
                  <label htmlFor="rollback-ack">Ich habe die markierten Migrationen geprüft und will trotzdem zurück.</label>
                </div>
              )}
            </>
          )}
        </div>
      </Dialog>
    </div>
  );
}
