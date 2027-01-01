import { api } from '../api/client';
import type { TaskAttachment } from '../types';
import { isUnclearUpload } from './attachmentUpload';
import { appFetch } from './basePath';

type Target = Parameters<typeof api.uploadAttachment>[1];

/** Bilder, bei denen offen ist, ob der Server sie gespeichert hat, je Datei die betroffenen Ziele. Gilt in jeder Warteliste. */
const unclear = new WeakMap<File, Set<string>>();
const targetKey = (target: Target) => target.task_id || target.thread_id || target.ticket_id || '';

/** Dieses Bild lädt nur noch der Knopf am Bild erneut hoch, nie „Speichern“. */
export const isUnclearImage = (file: File, target: Target): boolean => unclear.get(file)?.has(targetKey(target)) ?? false;

const sameBytes = (a: Uint8Array, b: Uint8Array) => a.length === b.length && a.every((value, i) => value === b[i]);

/** Sucht das Bild unter den gespeicherten Anhängen. Wirft einen Fehler, wenn sich das nicht prüfen lässt. */
async function findStored(file: File, target: Target): Promise<TaskAttachment | undefined> {
  const list = await api.getAttachments(target);
  for (const entry of list.filter((item) => item.filename === (file.name || 'screenshot.png') && item.size_bytes === file.size)) {
    // Gleicher Name und gleiche Größe genügen nicht, sonst ginge ein anderes Bild verloren
    const response = await appFetch(entry.url);
    if (!response.ok || !(response.headers.get('content-type') || '').startsWith('image/')) throw new Error(`HTTP ${response.status}`);
    if (sameBytes(new Uint8Array(await response.arrayBuffer()), new Uint8Array(await file.arrayBuffer()))) return entry;
  }
  return undefined;
}

/**
 * Lädt ein Bild hoch, ohne es nach einer unklaren Antwort (z. B. 502) doppelt anzulegen (TW-863): Dann zählt, was der Server gespeichert hat.
 * Fehlt es dort, kann die erste Anfrage im Backend noch laufen. Deshalb wiederholt nur `force` das Hochladen, also ein ausdrücklicher
 * Wunsch für genau dieses Bild. Bis es gespeichert ist, bleibt das so, auch wenn der zweite Versuch klar abgelehnt wird.
 */
export async function uploadAttachmentOnce(file: File, target: Target, force = false): Promise<TaskAttachment> {
  const done = (stored: TaskAttachment) => {
    unclear.get(file)?.delete(targetKey(target));
    return stored;
  };
  if (isUnclearImage(file, target)) {
    const stored = await findStored(file, target).catch(() => undefined);
    if (stored) return done(stored);
    if (!force) throw new Error(`„${file.name || 'Bild'}“ wird vielleicht noch gespeichert. Erneut hochladen kannst du es mit dem Knopf am Bild.`);
  }
  try {
    return done(await api.uploadAttachment(file, target));
  } catch (error) {
    if (!isUnclearUpload(error)) throw error;
    const stored = await findStored(file, target).catch(() => undefined);
    if (stored) return done(stored);
    unclear.set(file, (unclear.get(file) ?? new Set()).add(targetKey(target)));
    throw error;
  }
}
