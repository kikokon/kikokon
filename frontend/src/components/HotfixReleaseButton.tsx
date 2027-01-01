import { useState } from 'react';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { Checkbox } from 'primereact/checkbox';
import { api } from '../api/client';
import type { HotfixPreview } from '../types';

interface Props {
  projectId: string;
  onFeedback: (message: string) => void;
  /** Nach dem Anlegen: Releases neu laden und das neue auswählen. */
  onCreated: (releaseId: string) => void | Promise<void>;
}

const SHA_RE = /^([0-9a-fA-F]{40}|[0-9a-fA-F]{64})$/;

/**
 * Hotfix-Release vom Prod-Stand (TW-125): zeigt Basis-Release, Version und Zweig und legt beides
 * erst nach Bestätigung an. Fehlt am Basis-Release der Prod-Commit, wird er hier einmal nachgetragen.
 */
export function HotfixReleaseButton({ projectId, onFeedback, onCreated }: Props) {
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<HotfixPreview | null>(null);
  const [version, setVersion] = useState('');
  const [title, setTitle] = useState('');
  const [commit, setCommit] = useState('');
  const [useRunning, setUseRunning] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const show = async () => {
    setOpen(true);
    setPreview(null);
    setError('');
    try {
      const data = await api.previewHotfixRelease(projectId);
      setPreview(data);
      setVersion(data.version ?? '');
      setTitle(data.base_version ? `Hotfix für ${data.base_version}` : '');
      setCommit('');
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const create = async () => {
    setBusy(true);
    setError('');
    try {
      const release = await api.createHotfixRelease(projectId, {
        version: version.trim(),
        title: title.trim(),
        prod_commit_sha: preview?.needs_commit ? commit.trim() : '',
        ...(preview?.stale ? { use_running_commit: useRunning } : {}),
      });
      setOpen(false);
      onFeedback(`Hotfix-Release ${release.version} angelegt. Der Zweig ${release.target_branch} zweigt vom Prod-Stand ab.`);
      await onCreated(release.id);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const versionOk = /^v?\d+\.\d+\.\d+$/i.test(version.trim());
  const commitOk = !preview?.needs_commit || SHA_RE.test(commit.trim());
  // TW-172: Weicht der vermerkte Prod-Stand vom laufenden ab, nur bewusst vom laufenden Stand abzweigen
  const staleOk = !preview?.stale || useRunning;
  const branch = versionOk ? `hotfix/${version.trim().replace(/^v/i, '')}` : '';

  return (
    <>
      <Button type="button" size="small" outlined severity="danger" icon="pi pi-bolt" label="Hotfix-Release" onClick={() => void show()} />
      <Dialog
        header="Hotfix-Release vom Prod-Stand"
        visible={open}
        style={{ width: '520px', maxWidth: '94vw' }}
        modal
        onHide={() => setOpen(false)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button type="button" text severity="secondary" label="Abbrechen" onClick={() => setOpen(false)} />
            <Button
              type="button"
              label="Hotfix-Release anlegen"
              disabled={busy || !preview?.possible || !versionOk || !commitOk || !staleOk}
              loading={busy}
              onClick={() => void create()}
            />
          </div>
        }
      >
        <div className="flex flex-column gap-2 text-sm">
          {error && <Message severity="error" text={error} />}
          {!preview && !error && <span className="text-500">Lädt…</span>}
          {preview && !preview.possible && <Message severity="warn" text={preview.reason} />}
          {preview?.possible && (
            <>
              <p className="m-0">
                Basis ist das zuletzt ausgerollte Release <strong>{preview.base_version}</strong> ({preview.base_title}). Der Hotfix bekommt einen
                eigenen Zweig, der genau vom Prod-Stand abzweigt. Tasks des Hotfix arbeiten auf diesem Zweig, ihre Pull-Requests zielen dorthin.
              </p>
              <label htmlFor="hotfix-version" className="font-semibold">
                Version (Prod plus Patch)
              </label>
              <InputText id="hotfix-version" value={version} maxLength={50} onChange={(e) => setVersion(e.target.value)} />
              <small className="text-600" data-testid="hotfix-branch">
                {branch ? `Zweig: ${branch}` : 'Bitte eine Version der Form x.y.z angeben.'}
              </small>
              <label htmlFor="hotfix-title" className="font-semibold">
                Titel
              </label>
              <InputText id="hotfix-title" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} />
              {preview.stale && (
                <>
                  <Message severity="warn" className="w-full justify-content-start" text={preview.stale_message || ''} />
                  <div className="flex align-items-start gap-2">
                    <Checkbox inputId="hotfix-use-running" checked={useRunning} onChange={(e) => setUseRunning(Boolean(e.checked))} />
                    <label htmlFor="hotfix-use-running">
                      Vom Stand abzweigen, der auf Prod läuft ({(preview.running_commit || '').slice(0, 12)}). Den vermerkten Prod-Stand bitte
                      danach im Releaseplan nachtragen.
                    </label>
                  </div>
                </>
              )}
              {preview.needs_commit && !preview.stale ? (
                <>
                  <label htmlFor="hotfix-commit" className="font-semibold">
                    Prod-Commit von {preview.base_version}
                  </label>
                  <InputText id="hotfix-commit" value={commit} maxLength={64} onChange={(e) => setCommit(e.target.value)} placeholder="vollständiger Commit-Hash" />
                  <small className="text-600">
                    Am Basis-Release ist noch kein Prod-Commit hinterlegt. Trage den Commit, der auf Prod läuft, einmal ein (40 Hex-Zeichen); er
                    wird am Release gespeichert.
                  </small>
                </>
              ) : (
                !preview.stale && <small className="text-600">Prod-Commit: {preview.prod_commit_sha?.slice(0, 12)}</small>
              )}
            </>
          )}
        </div>
      </Dialog>
    </>
  );
}
