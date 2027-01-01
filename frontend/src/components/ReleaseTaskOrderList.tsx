import React, { useEffect, useMemo, useState } from 'react';
import { Button } from 'primereact/button';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { ApiError, api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { ProjectRelease, ReleaseTaskSummary, Task } from '../types';

interface ReleaseTaskOrderListProps {
  release: ProjectRelease;
  /** Projekt- oder Anwendungs-ID, je nach Kontext des Releaseplans. */
  ownerId: string;
  isApplication?: boolean;
  /** Vollständige Tasks (für Thread-Angaben); Release-Zusammenfassungen enthalten keinen Thread. */
  taskLookup?: Map<string, Task>;
  onSaved: (release: ProjectRelease) => void;
  /** Lädt den aktuellen Stand neu (z. B. nach einem 409-Konflikt). */
  onReload?: () => void;
  disabled?: boolean;
}

const statusSeverity = (status: string): 'success' | 'warning' | 'danger' | 'info' | 'secondary' => {
  switch (status) {
    case 'DONE':
    case 'APPROVED':
      return 'success';
    case 'REVIEW':
      return 'warning';
    case 'BLOCKED':
      return 'danger';
    case 'IN_PROGRESS':
      return 'info';
    default:
      return 'secondary';
  }
};

const move = (ids: string[], from: number, to: number): string[] => {
  if (from === to || from < 0 || to < 0 || from >= ids.length || to >= ids.length) return ids;
  const next = [...ids];
  const [item] = next.splice(from, 1);
  next.splice(to, 0, item);
  return next;
};

const saveErrorMessage = (err: unknown): string => {
  if (err instanceof ApiError) {
    if (err.status === 409) {
      return 'Die Reihenfolge wurde inzwischen von jemand anderem geändert oder es kamen Tasks hinzu. Bitte neu laden und erneut sortieren.';
    }
    return err.detail || err.message;
  }
  return err instanceof Error ? err.message : String(err);
};

/**
 * TW-340: Globale, geordnete Task-Liste eines Releases über Thread- und Statusgrenzen hinweg.
 * Sortieren per Drag-and-drop oder per Schaltflächen, gespeichert über die Reihenfolge-API (TW-337).
 */
export const ReleaseTaskOrderList: React.FC<ReleaseTaskOrderListProps> = ({
  release,
  ownerId,
  isApplication = false,
  taskLookup,
  onSaved,
  onReload,
  disabled = false,
}) => {
  const notify = useNotify();
  const savedKey = release.tasks.map((t) => t.id).join('|');
  const savedIds = useMemo(() => (savedKey ? savedKey.split('|') : []), [savedKey]);
  const [orderIds, setOrderIds] = useState<string[]>(savedIds);
  const [dragId, setDragId] = useState<string | null>(null);
  const [dropTargetId, setDropTargetId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<{ text: string; stale: boolean } | null>(null);

  // Neuer Server-Stand (anderes Release, gespeichert oder neu geladen): lokale Sortierung übernehmen.
  useEffect(() => {
    setOrderIds(savedIds);
    setError(null);
  }, [release.id, release.order_version, savedIds]);

  const byId = useMemo(() => new Map(release.tasks.map((t) => [t.id, t])), [release.tasks]);
  const ordered = orderIds.map((id) => byId.get(id)).filter((t): t is ReleaseTaskSummary => Boolean(t));
  const dirty = orderIds.join('|') !== savedKey;
  const locked = disabled || saving;

  const moveTo = (from: number, to: number) => {
    setOrderIds((prev) => move(prev, from, to));
    setError(null);
  };

  const handleDrop = (targetId: string) => {
    if (dragId && dragId !== targetId) {
      moveTo(orderIds.indexOf(dragId), orderIds.indexOf(targetId));
    }
    setDragId(null);
    setDropTargetId(null);
  };

  const handleSave = async () => {
    setSaving(true);
    setError(null);
    try {
      const payload = { task_ids: orderIds, order_version: release.order_version ?? '' };
      const updated = isApplication
        ? await api.saveApplicationReleaseOrder(ownerId, release.id, payload)
        : await api.saveReleaseOrder(ownerId, release.id, payload);
      onSaved(updated);
      notify.success(`Reihenfolge von ${release.version} gespeichert.`, 'Release-Reihenfolge');
    } catch (err: unknown) {
      setError({ text: saveErrorMessage(err), stale: err instanceof ApiError && err.status === 409 });
    } finally {
      setSaving(false);
    }
  };

  if (ordered.length === 0) {
    return <span className="text-xs text-500">Noch keine Tasks im Release – erst zuordnen und speichern.</span>;
  }

  return (
    <div className="flex flex-column gap-2" aria-label="Umsetzungsreihenfolge im Release">
      <small className="text-600">
        Reihenfolge, in der die Tasks dieses Releases umgesetzt werden – über alle Threads und Status hinweg. Ziehen
        oder mit den Pfeilen verschieben. Gilt für die gespeicherte Zuordnung.
      </small>
      <ol className="list-none m-0 p-0 flex flex-column gap-1" style={{ maxHeight: '320px', overflowY: 'auto' }}>
        {ordered.map((t, index) => {
          const key = t.task_key || t.title;
          const thread = taskLookup?.get(t.id)?.thread_key;
          const conflicts = t.order_conflicts ?? [];
          return (
            <li
              key={t.id}
              data-testid="release-order-row"
              draggable={!locked}
              onDragStart={(e) => {
                e.dataTransfer?.setData('text/plain', t.id);
                setDragId(t.id);
              }}
              onDragEnd={() => {
                setDragId(null);
                setDropTargetId(null);
              }}
              onDragOver={(e) => {
                if (!dragId) return;
                e.preventDefault();
                setDropTargetId(t.id);
              }}
              onDragLeave={() => setDropTargetId((cur) => (cur === t.id ? null : cur))}
              onDrop={(e) => {
                e.preventDefault();
                handleDrop(t.id);
              }}
              className={`flex align-items-start gap-2 p-2 border-round border-1 text-sm ${
                dropTargetId === t.id && dragId !== t.id
                  ? 'border-purple-400 bg-purple-50'
                  : conflicts.length > 0
                    ? 'border-orange-300 bg-orange-50'
                    : 'surface-50 surface-border'
              } ${dragId === t.id ? 'opacity-50' : ''}`}
              style={{ cursor: locked ? 'default' : 'grab' }}
            >
              <i className="pi pi-bars text-500 mt-1" aria-hidden="true" />
              <span className="font-bold text-700 mt-1" style={{ minWidth: '2rem' }}>{index + 1}.</span>
              <div className="flex flex-column gap-1 flex-1 min-w-0">
                <div className="flex align-items-center gap-1 flex-wrap">
                  <span data-testid="release-order-key" className="font-mono text-xs font-semibold">{key}</span>
                  <span className="text-800 white-space-nowrap overflow-hidden text-overflow-ellipsis">{t.title}</span>
                </div>
                <div className="flex align-items-center gap-1 flex-wrap">
                  <Tag value={t.status} severity={statusSeverity(t.status)} className="text-xs" />
                  {thread && <Tag value={thread} severity="info" className="text-xs font-mono" />}
                  {t.forgejo_pr_merged && <Tag value="PR gemergt" severity="success" className="text-xs" />}
                </div>
                {conflicts.map((c) => (
                  <div key={c} className="text-xs text-orange-800" role="note">
                    <i className="pi pi-exclamation-triangle mr-1" aria-hidden="true" />
                    {c}
                  </div>
                ))}
              </div>
              <div className="flex flex-column gap-1">
                <Button
                  type="button"
                  icon="pi pi-angle-up"
                  text
                  size="small"
                  className="p-0 w-2rem h-1.5rem"
                  aria-label={`${key} nach oben`}
                  disabled={locked || index === 0}
                  onClick={() => moveTo(index, index - 1)}
                />
                <Button
                  type="button"
                  icon="pi pi-angle-down"
                  text
                  size="small"
                  className="p-0 w-2rem h-1.5rem"
                  aria-label={`${key} nach unten`}
                  disabled={locked || index === ordered.length - 1}
                  onClick={() => moveTo(index, index + 1)}
                />
              </div>
            </li>
          );
        })}
      </ol>
      {dirty && (
        <small className="text-600">Abhängigkeitskonflikte werden nach dem Speichern neu geprüft.</small>
      )}
      {error && (
        <Message
          severity={error.stale ? 'warn' : 'error'}
          className="w-full justify-content-start"
          content={
            <div className="flex flex-column gap-1 text-sm">
              <span className="font-semibold">Reihenfolge nicht gespeichert.</span>
              <span>{error.text}</span>
              {error.stale && onReload && (
                <Button type="button" label="Neu laden" icon="pi pi-refresh" size="small" text className="align-self-start p-0" onClick={onReload} />
              )}
            </div>
          }
        />
      )}
      <div className="flex justify-content-end gap-2">
        <Button
          type="button"
          label="Verwerfen"
          size="small"
          text
          disabled={!dirty || locked}
          onClick={() => {
            setOrderIds(savedIds);
            setError(null);
          }}
        />
        <Button
          type="button"
          label="Reihenfolge speichern"
          icon="pi pi-save"
          size="small"
          loading={saving}
          disabled={!dirty || disabled}
          onClick={handleSave}
        />
      </div>
    </div>
  );
};
