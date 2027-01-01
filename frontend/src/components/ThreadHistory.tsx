import React, { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { Comment } from '../types';
import { formatDateTime } from '../utils/dateTime';

/** Einträge am Thread, z. B. Freigaben im Einzelbetrieb (TW-796). Ohne Einträge erscheint nichts. */
export const ThreadHistory: React.FC<{ threadId: string }> = ({ threadId }) => {
  const [entries, setEntries] = useState<Comment[]>([]);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let current = true;
    const load = async () => {
      setEntries([]);
      setFailed(false);
      try {
        const list = await api.getComments({ thread_id: threadId });
        if (current) setEntries(list);
      } catch {
        if (current) setFailed(true);
      }
    };
    void load();
    return () => {
      current = false;
    };
  }, [threadId]);

  if (!failed && entries.length === 0) return null;
  return (
    <div className="border-top-1 surface-border pt-3 flex flex-column gap-2">
      <div className="text-xs font-bold text-500 uppercase">Verlauf</div>
      {failed ? (
        <small className="text-600">Der Verlauf konnte nicht geladen werden.</small>
      ) : (
        <ul aria-label="Verlauf" className="list-none p-0 m-0 flex flex-column gap-2 overflow-y-auto" style={{ maxHeight: '16rem' }}>
          {entries.map((entry) => (
            <li key={entry.id} className="text-xs text-700 line-height-3" style={{ whiteSpace: 'pre-line', overflowWrap: 'anywhere' }}>
              <span className="text-600">{formatDateTime(entry.created_at)} · {entry.author_name}</span>
              <br />
              {entry.content}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
};
