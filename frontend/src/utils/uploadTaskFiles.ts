import { isUnclearImage, uploadAttachmentOnce } from './uploadAttachmentOnce';

/**
 * Lädt wartende Bilder hoch. Nach dem ersten Fehler bleiben dieses und alle folgenden übrig. Nur ein Bild, das schon vorher ungeklärt war,
 * hält die übrigen nicht auf, denn darüber entscheidet der Benutzer am Bild.
 */
export async function uploadWaitingFiles(
  target: Parameters<typeof uploadAttachmentOnce>[1],
  files: File[] = [],
): Promise<{ unsentFiles: File[]; reason: string }> {
  const unsentFiles: File[] = [];
  let reason = '';
  for (const [index, file] of files.entries()) {
    const wasUnclear = isUnclearImage(file, target);
    try {
      await uploadAttachmentOnce(file, target);
    } catch (err: unknown) {
      reason ||= (err instanceof Error && err.message) || 'unbekannter Fehler';
      unsentFiles.push(file);
      if (!wasUnclear) return { unsentFiles: [...unsentFiles, ...files.slice(index + 1)], reason };
    }
  }
  return { unsentFiles, reason };
}

export const uploadTaskFiles = (taskId: string, files?: File[]) => uploadWaitingFiles({ task_id: taskId }, files);

export const unsentFilesMessage = (taskKey: string | null | undefined, reason: string): string =>
  `${taskKey || 'Task'} gespeichert, aber nicht alle Bilder. Der Rest ist noch im Dialog: ${reason}`;
