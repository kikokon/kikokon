import { useEffect, useState } from 'react';
import { Link, Navigate, useParams } from 'react-router-dom';
import { Message } from 'primereact/message';
import { ProgressSpinner } from 'primereact/progressspinner';
import { api } from '../api/client';
import type { ShortLinkHit } from '../types';

const KIND_LABELS: Record<ShortLinkHit['kind'], string> = {
  TASK: 'Task',
  THREAD: 'Thread',
  RELEASE: 'Release',
  PROJECT: 'Projekt',
  APPLICATION: 'Anwendung',
};

type Result = { key: string; hits: ShortLinkHit[]; error?: string };

/** Kurzlinks wie /TW-123, /TH-12, /DRAFT-13, /KASSE und /KASSE/DRAFT-13. Fängt auch unbekannte Adressen ab. */
export function ShortLinkPage() {
  const key = useParams()['*'] ?? '';
  const [result, setResult] = useState<Result | null>(null);

  useEffect(() => {
    let active = true;
    api
      .resolveShortLink(key)
      .then((hits) => { if (active) setResult({ key, hits }); })
      .catch((err: unknown) => {
        if (active) setResult({ key, hits: [], error: err instanceof Error ? err.message : String(err) });
      });
    return () => { active = false; };
  }, [key]);

  if (result?.key !== key) {
    return (
      <div className="flex justify-content-center p-5">
        <ProgressSpinner style={{ width: '40px', height: '40px' }} aria-label="Kürzel wird gesucht" />
      </div>
    );
  }
  const { hits, error } = result;
  if (hits.length === 1) return <Navigate to={hits[0].route} replace />;

  return (
    <div className="p-3 sm:p-4 max-w-screen-md mx-auto flex flex-column gap-3">
      {hits.length > 1 ? (
        <>
          <h2 className="m-0 text-2xl font-bold text-900">„{key}“ gibt es mehrfach</h2>
          <p className="m-0 text-700">Was möchtest du öffnen?</p>
          <ul className="list-none m-0 p-0 flex flex-column gap-2">
            {hits.map((hit) => (
              <li key={`${hit.kind}-${hit.id}`}>
                <Link
                  to={hit.route}
                  className="tw-touch-target flex flex-column gap-1 p-3 border-1 surface-border border-round surface-card no-underline text-900"
                >
                  <span className="text-sm text-600">
                    {KIND_LABELS[hit.kind]} {hit.label}{hit.context && ` · ${hit.context}`}
                  </span>
                  <span className="font-semibold">{hit.title}</span>
                </Link>
              </li>
            ))}
          </ul>
        </>
      ) : (
        <>
          <Message
            severity={error ? 'error' : 'warn'}
            className="justify-content-start"
            text={error ? `„${key}“ konnte nicht gesucht werden: ${error}` : `„${key}“ wurde nicht gefunden.`}
          />
          {!error && (
            <p className="m-0 text-700">
              Kurzlinks gibt es für Tasks (TW-123), Threads (TH-12), Releases (DRAFT-13 oder v1.4.0) und für Projekte und
              Anwendungen, bei denen ein Kürzel hinterlegt ist.
            </p>
          )}
          <Link to="/" className="tw-touch-target inline-flex align-items-center align-self-start">Zur Übersicht</Link>
        </>
      )}
    </div>
  );
}
