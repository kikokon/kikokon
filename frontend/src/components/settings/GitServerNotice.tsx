import { useEffect, useState } from 'react';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../../api/client';
import type { GitServerStatus } from '../../types';

const LABELS = { forgejo: 'Forgejo', github: 'GitHub', '': 'unbekannt' };

/** Stand der Betriebskonfiguration: Git-Server, Grund einer Sperre und gesetzte Werte (nie die Werte selbst). */
export function GitServerNotice() {
  const [status, setStatus] = useState<GitServerStatus | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    api.getGitServerStatus().then(
      (result) => { if (active) setStatus(result); },
      () => { if (active) setFailed(true); },
    );
    return () => { active = false; };
  }, []);

  if (failed) return <small>Der Stand des Git-Servers konnte nicht geladen werden.</small>;
  if (!status) return null;
  return (
    <div className="flex flex-column gap-2">
      {status.error && <Message severity="error" className="justify-content-start" text={`Git-Funktionen sind gesperrt oder eingeschränkt: ${status.error}`} />}
      <div className="flex flex-wrap align-items-center gap-2">
        <span className="font-semibold">Git-Server: {LABELS[status.server]}</span>
        {status.values.map(({ name, is_set }) => (
          <Tag key={name} severity={is_set ? 'success' : 'warning'} value={`${name}: ${is_set ? 'gesetzt' : 'fehlt'}`} />
        ))}
      </div>
    </div>
  );
}
