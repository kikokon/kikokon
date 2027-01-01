/**
 * Whiteboard (TW-108): Hilfen rund um die Zeichnung, ohne die Zeichenbibliothek zu laden.
 * Die Elemente sind hier bewusst lose typisiert – nur die Felder, die diese Datei anfasst.
 */

import { withoutBase } from './basePath';

export interface BoardElement {
  id: string;
  type: string;
  isDeleted?: boolean;
  text?: string;
  link?: string | null;
  containerId?: string | null;
  fileId?: string | null;
  boundElements?: readonly { id: string; type: string }[] | null;
  version?: number;
  versionNonce?: number;
  updated?: number;
  [key: string]: unknown;
}

export interface WhiteboardScene {
  elements: BoardElement[];
  appState: Record<string, unknown>;
  files: Record<string, unknown>;
}

export interface SelectionItem {
  /** Element, das die Verknüpfung trägt (die Form, sonst der freie Text) */
  id: string;
  text: string;
  link: string;
}

/** Von der Ansicht wird nur gespeichert, was beim Wiederöffnen gebraucht wird. */
export const SAVED_APP_STATE_KEYS = ['viewBackgroundColor', 'gridSize', 'gridStep', 'gridModeEnabled', 'scrollX', 'scrollY', 'zoom'] as const;

const TASK_LINK_PREFIX = '/tasks?task=';

export function taskLink(taskId: string): string {
  return `${TASK_LINK_PREFIX}${encodeURIComponent(taskId)}`;
}

/** Kennung und Adresse ohne Unterpfad aus einem Link auf einen Task dieser Adresse, sonst null. */
function readTaskLink(link: string | null | undefined): { id: string; path: string } | null {
  if (!link) return null;
  try {
    const url = new URL(link, 'http://tw.invalid');
    if (url.origin !== 'http://tw.invalid' && url.origin !== globalThis.location?.origin) return null;
    const pathname = withoutBase(url.pathname);
    // Beide Namen versteht auch TasksPage
    const id = url.searchParams.get('task') || url.searchParams.get('taskId');
    return pathname === '/tasks' && id ? { id, path: pathname + url.search + url.hash } : null;
  } catch {
    return null;
  }
}

/** Task-Kennung aus einer Verknüpfung; sonst leer. */
export const taskIdFromLink = (link: string | null | undefined): string => readTaskLink(link)?.id ?? '';

/** Adresse einer Task-Verknüpfung ohne Unterpfad, mit Rücksprung und Anker; sonst leer. */
export const taskPathFromLink = (link: string | null | undefined): string => readTaskLink(link)?.path ?? '';

function oneLine(text: string | undefined): string {
  return (text || '').replace(/\s+/g, ' ').trim();
}

/**
 * Was ist ausgewählt? Eine Form mit Text zählt einmal (mit ihrem Text), freier Text für sich.
 * Text, der in einer ausgewählten Form steckt, taucht nicht noch einmal auf.
 */
export function selectionItems(elements: readonly BoardElement[], selectedIds: Record<string, boolean>): SelectionItem[] {
  const live = elements.filter((el) => !el.isDeleted);
  const byId = new Map(live.map((el) => [el.id, el]));
  const picked = new Map<string, SelectionItem>();
  for (const el of live) {
    if (!selectedIds[el.id]) continue;
    const container = el.type === 'text' && el.containerId ? byId.get(el.containerId) : undefined;
    const carrier = container || el;
    if (picked.has(carrier.id)) continue;
    let text = carrier.type === 'text' ? oneLine(carrier.text) : '';
    if (carrier.type !== 'text') {
      const label = (carrier.boundElements || []).map((ref) => byId.get(ref.id)).find((bound) => bound?.type === 'text');
      text = oneLine(label?.text);
    }
    picked.set(carrier.id, { id: carrier.id, text, link: carrier.link || '' });
  }
  return [...picked.values()];
}

/** Verknüpfungen umschreiben: auf der Zeichenfläche mit Unterpfad (TW-846), gespeichert ohne. Zählt nicht als Änderung. */
export function mapLinks<T extends BoardElement>(elements: readonly T[], map: (link: string) => string): T[] {
  return elements.map((el) => (el.link && map(el.link) !== el.link ? { ...el, link: map(el.link) } : el));
}

/** Setzt (oder löscht mit leerem Wert) Verknüpfungen; die Zeichenfläche erkennt die Änderung an der Version. */
export function withLinks<T extends BoardElement>(elements: readonly T[], links: Record<string, string>): T[] {
  return elements.map((el) => {
    if (!(el.id in links) || (el.link || '') === links[el.id]) return el;
    return {
      ...el,
      link: links[el.id] || null,
      version: (el.version || 0) + 1,
      versionNonce: Math.floor(Math.random() * 2 ** 31),
      updated: Date.now(),
    };
  });
}

/** Das, was gespeichert wird: keine gelöschten Elemente, nur noch verwendete Bilder, nur die nötige Ansicht. */
export function buildScene(
  elements: readonly BoardElement[],
  appState: Record<string, unknown>,
  files: Record<string, unknown>,
): WhiteboardScene {
  const kept = elements.filter((el) => !el.isDeleted);
  const usedFiles = new Set(kept.map((el) => el.fileId).filter((id): id is string => Boolean(id)));
  return {
    elements: kept,
    appState: Object.fromEntries(SAVED_APP_STATE_KEYS.filter((key) => key in appState).map((key) => [key, appState[key]])),
    files: Object.fromEntries(Object.entries(files).filter(([id]) => usedFiles.has(id))),
  };
}

/** Ändert sich mit jeder Änderung an einem Element – daran erkennt die Seite ungespeicherte Arbeit. */
export function sceneFingerprint(elements: readonly BoardElement[]): string {
  let sum = 0;
  let count = 0;
  for (const el of elements) {
    if (el.isDeleted) continue;
    sum += el.version || 0;
    count += 1;
  }
  return `${count}:${sum}`;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} MB`;
}
