import { useEffect, useId, useRef, useState } from 'react';
import { Checkbox } from 'primereact/checkbox';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import type { ProjectRelease, ReleaseOwner } from '../types';
import { codeVersionWarning, lacksVersionNumber, promoteCheckKey } from '../utils/releaseVersion';
import { ReleaseNumberForm } from './ReleaseNumberForm';

interface Props {
  owner: ReleaseOwner;
  release: Pick<ProjectRelease, 'id' | 'version'>;
  /** Ziel des Promotes, davon hängt der Stand ab, dessen Version verglichen wird. */
  stageId: string;
  /** Der Vergleich mit dem Code ist fertig, mit `promoteCheckKey`. Vorher könnte die Warnung unbemerkt bleiben. */
  onChecked: (key: string) => void;
  withoutVersion: boolean;
  onWithoutVersion: (confirmed: boolean) => void;
  onAssigned: (release: ProjectRelease) => void | Promise<void>;
}

/** Vor dem Promote nach Prod: fehlende Versionsnummer vergeben oder bewusst weglassen, abweichende Nummer nennen. */
export function PromoteNumberCheck({ owner, release, stageId, onChecked, withoutVersion, onWithoutVersion, onAssigned }: Props) {
  const checkboxId = useId();
  const draft = lacksVersionNumber(release.version);
  const [codeVersion, setCodeVersion] = useState('');
  const { kind, id } = owner;

  const key = promoteCheckKey(release, stageId);

  const report = useRef(onChecked);
  report.current = onChecked;

  useEffect(() => {
    report.current('');
    if (draft) return undefined;
    let current = true;
    setCodeVersion('');
    // Nur ein Hinweis: Ohne Antwort geht der Promote wie bisher.
    api.getReleaseSemverPreview({ kind, id }, release.id, stageId).then(
      (preview) => { if (current) setCodeVersion(preview?.code_version ?? ''); },
      () => undefined,
    ).finally(() => { if (current) report.current(key); });
    return () => {
      current = false;
      report.current('');  // Beim nächsten Öffnen wird neu verglichen.
    };
  }, [draft, kind, id, release.id, stageId, key]);

  if (!draft) {
    const warning = codeVersionWarning(release.version, codeVersion);
    return warning ? <Message severity="warn" text={warning} className="justify-content-start" /> : null;
  }
  return (
    <div className="flex flex-column gap-2">
      <p className="m-0 text-sm">
        {release.version} hat noch keine Versionsnummer wie v1.2.3. Vergib sie jetzt, nach dem Promote lässt sie sich nicht mehr ändern.
      </p>
      <ReleaseNumberForm owner={owner} release={release} stageId={stageId} onAssigned={onAssigned} />
      <label htmlFor={checkboxId} className="flex align-items-center gap-2 text-sm cursor-pointer">
        <Checkbox inputId={checkboxId} checked={withoutVersion} onChange={(event) => onWithoutVersion(Boolean(event.checked))} />
        <span>Ohne Versionsnummer promoten (wird am Release vermerkt)</span>
      </label>
    </div>
  );
}
