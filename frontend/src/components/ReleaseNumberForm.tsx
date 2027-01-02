import { useEffect, useId, useState } from 'react';
import { Button } from 'primereact/button';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import type { ProjectRelease, ReleaseOwner, ReleaseSemverPreview } from '../types';
import { codeVersionWarning } from '../utils/releaseVersion';

interface Props {
  owner: ReleaseOwner;
  release: Pick<ProjectRelease, 'id' | 'version'>;
  /** Prod-Stage, auf die das Release gehen soll. Ohne sie zählt irgendeine. */
  stageId?: string;
  /** Nach der Vergabe: das Release mit seiner neuen Nummer. */
  onAssigned: (release: ProjectRelease) => void | Promise<void>;
}

const KINDS = [
  { label: 'Patch', field: 'next_patch', severity: 'secondary' },
  { label: 'Minor', field: 'next_minor', severity: 'info' },
  { label: 'Major', field: 'next_major', severity: 'warning' },
] as const;

/** Releasenummer vergeben: nächste nach SemVer oder eine eigene. Im Release-Planer und vor dem Promote nach Prod. */
export function ReleaseNumberForm({ owner, release, stageId, onAssigned }: Props) {
  const inputId = useId();
  const [preview, setPreview] = useState<ReleaseSemverPreview | null>(null);
  const [custom, setCustom] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const { kind, id } = owner;

  useEffect(() => {
    let current = true;
    setPreview(null);
    setCustom('');
    setError('');
    api.getReleaseSemverPreview({ kind, id }, release.id, stageId).then(
      (next) => { if (current) setPreview(next); },
      (err: unknown) => { if (current) setError(`Vorschläge nicht abrufbar: ${err instanceof Error ? err.message : String(err)}`); },
    );
    return () => { current = false; };
  }, [kind, id, release.id, release.version, stageId]);

  // Auch ein Vorschlag geht als feste Nummer hinaus. Hat ihn inzwischen jemand vergeben, kommt ein Fehler statt einer anderen Nummer.
  const assign = async (version: string) => {
    setBusy(true);
    setError('');
    try {
      await onAssigned(await api.assignReleaseVersion({ kind, id }, release.id, { custom_version: version }));
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const warning = codeVersionWarning(custom.trim() || release.version, preview?.code_version);

  return (
    <div className="surface-50 p-2 border-round border-1 surface-border flex flex-column gap-2 text-xs" data-testid="release-number-form">
      <div className="flex flex-column gap-1">
        <span className="font-bold text-800">
          <i className="pi pi-tag mr-1 text-purple-600" />
          Releasenummer nach zentraler SemVer-Vorgabe vergeben
          {preview && (
            <span className="font-normal text-500 ml-2">
              (bisher höchstes Release: <code className="font-mono">{preview.current_highest}</code>
              {preview.code_version && <>, im Code: <code className="font-mono">{preview.code_version}</code></>})
            </span>
          )}
        </span>
        <span className="text-600">
          <strong>Patch</strong> = Bugfix/Hotfix · <strong>Minor</strong> = neues Feature (abwärtskompatibel) · <strong>Major</strong> = Breaking Change / Architekturumbau
        </span>
      </div>
      <div className="flex flex-wrap align-items-end gap-2">
        {preview && KINDS.map(({ label, field, severity }) => (
          <Button key={field} type="button" size="small" outlined severity={severity} label={`${label} → ${preview[field]}`}
            disabled={busy} onClick={() => void assign(preview[field])} />
        ))}
        <form
          className="flex align-items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (custom.trim()) void assign(custom.trim());
          }}
        >
          <div className="flex flex-column gap-1">
            <label htmlFor={inputId}>Eigene Nummer</label>
            <InputText id={inputId} value={custom} placeholder="z. B. v1.2.3" maxLength={50} className="p-inputtext-sm w-8rem"
              disabled={busy} onChange={(event) => setCustom(event.target.value)} />
          </div>
          <Button type="submit" size="small" outlined label="Vergeben" disabled={busy || !custom.trim()} loading={busy} />
        </form>
      </div>
      {warning && <Message severity="warn" text={warning} className="justify-content-start" />}
      {error && <Message severity="error" text={error} className="justify-content-start" />}
    </div>
  );
}
