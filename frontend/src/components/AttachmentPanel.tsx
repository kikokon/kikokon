import React, { useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { TaskAttachment } from '../types';

const EMPTY_PENDING_FILES: File[] = [];

interface AttachmentPanelProps {
  taskId?: string | null;
  threadId?: string | null;
  ticketId?: string | null;
  pendingFiles?: File[];
  onPendingFilesChange?: (files: File[]) => void;
  onInsertMarkdown?: (markdown: string) => void;
  readOnly?: boolean;
  listenGlobalPaste?: boolean;
}

export const AttachmentPanel: React.FC<AttachmentPanelProps> = ({
  taskId,
  threadId,
  ticketId,
  pendingFiles = EMPTY_PENDING_FILES,
  onPendingFilesChange,
  onInsertMarkdown,
  readOnly = false,
  listenGlobalPaste = false,
}) => {
  const notify = useNotify();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [attachments, setAttachments] = useState<TaskAttachment[]>([]);
  const [uploading, setUploading] = useState(false);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewTitle, setPreviewTitle] = useState<string>('');
  const [pendingPreviews, setPendingPreviews] = useState<string[]>([]);

  const loadAttachments = async () => {
    if (!taskId && !threadId && !ticketId) {
      setAttachments([]);
      return;
    }
    try {
      const list = await api.getAttachments({
        task_id: taskId || undefined,
        thread_id: threadId || undefined,
        ticket_id: ticketId || undefined,
      });
      setAttachments(list);
    } catch {
      setAttachments([]);
    }
  };

  useEffect(() => {
    loadAttachments();
  }, [taskId, threadId, ticketId]);

  useEffect(() => {
    setPendingPreviews((current) => current.length === 0 ? current : []);
    const readers = pendingFiles.map((file, idx) => {
      const reader = new FileReader();
      reader.onload = () => {
        const url = reader.result;
        if (typeof url === 'string') {
          setPendingPreviews((current) => {
            const next = [...current];
            next[idx] = url;
            return next;
          });
        }
      };
      reader.readAsDataURL(file);
      return reader;
    });
    return () => {
      readers.forEach((reader) => {
        reader.onload = null;
        reader.abort();
      });
    };
  }, [pendingFiles]);

  const handleIncomingFiles = async (files: File[]) => {
    const images = files.filter((f) => f.type.startsWith('image/') || /\.(png|jpe?g|gif|webp)$/i.test(f.name));
    if (images.length === 0) return;

    if (!taskId && !threadId && !ticketId) {
      if (onPendingFilesChange) {
        onPendingFilesChange([...pendingFiles, ...images]);
      }
      return;
    }

    setUploading(true);
    try {
      let lastInserted: TaskAttachment | null = null;
      for (const img of images) {
        lastInserted = await api.uploadAttachment(img, {
          task_id: taskId || undefined,
          thread_id: threadId || undefined,
          ticket_id: ticketId || undefined,
        });
      }
      await loadAttachments();
      if (onInsertMarkdown && lastInserted && images.length === 1) {
        onInsertMarkdown(`![${lastInserted.filename}](${lastInserted.url})`);
      }
      notify.success(`${images.length} Bild(er) angehängt.`);
    } catch (err: any) {
      notify.error(err?.message || 'Bild-Upload fehlgeschlagen');
    } finally {
      setUploading(false);
    }
  };

  const extractClipboardImages = (clipboardData: DataTransfer | null): File[] => {
    if (!clipboardData) return [];
    const collected: File[] = [];
    for (let i = 0; i < clipboardData.items.length; i++) {
      const item = clipboardData.items[i];
      if (item.type.startsWith('image/')) {
        const blob = item.getAsFile();
        if (blob) {
          const ext = item.type.split('/')[1] || 'png';
          collected.push(
            new File([blob], `screenshot-${Date.now()}-${i + 1}.${ext}`, { type: item.type })
          );
        }
      }
    }
    return collected;
  };

  useEffect(() => {
    if (!listenGlobalPaste || readOnly) return;
    const onWindowPaste = (e: ClipboardEvent) => {
      const imgs = extractClipboardImages(e.clipboardData);
      if (imgs.length > 0) {
        e.preventDefault();
        handleIncomingFiles(imgs);
      }
    };
    window.addEventListener('paste', onWindowPaste);
    return () => window.removeEventListener('paste', onWindowPaste);
  }, [listenGlobalPaste, readOnly, taskId, threadId, ticketId, pendingFiles]);

  const handleDelete = async (attId: string) => {
    try {
      await api.deleteAttachment(attId);
      await loadAttachments();
    } catch (err: any) {
      notify.error(err?.message || 'Bild konnte nicht gelöscht werden');
    }
  };

  return (
    <div
      className="surface-50 border-1 surface-border border-round p-3 flex flex-column gap-2"
      onPaste={(e) => {
        if (readOnly) return;
        const imgs = extractClipboardImages(e.clipboardData);
        if (imgs.length > 0) {
          e.preventDefault();
          e.stopPropagation();
          handleIncomingFiles(imgs);
        }
      }}
      onDragOver={(e) => {
        if (!readOnly) e.preventDefault();
      }}
      onDrop={(e) => {
        if (readOnly) return;
        e.preventDefault();
        const dropped = Array.from(e.dataTransfer.files || []);
        if (dropped.length > 0) handleIncomingFiles(dropped);
      }}
    >
      <div className="flex flex-wrap justify-content-between align-items-center gap-2">
        <span className="font-bold text-xs text-600 uppercase">
          <i className="pi pi-image mr-1" />
          Screenshots &amp; Bilder ({attachments.length + pendingFiles.length})
        </span>
        {!readOnly && (
          <div className="flex align-items-center gap-2">
            <span className="text-xs text-500">Strg+V zum Einfügen oder</span>
            <input
              ref={fileInputRef}
              type="file"
              accept="image/*"
              multiple
              style={{ display: 'none' }}
              onChange={(e) => {
                const picked = Array.from(e.target.files || []);
                if (picked.length > 0) handleIncomingFiles(picked);
                e.target.value = '';
              }}
            />
            <Button
              type="button"
              size="small"
              outlined
              icon="pi pi-upload"
              label={uploading ? 'Lädt hoch...' : 'Bild hochladen'}
              loading={uploading}
              onClick={() => fileInputRef.current?.click()}
            />
          </div>
        )}
      </div>

      {attachments.length === 0 && pendingFiles.length === 0 ? (
        <div className="text-xs text-500 border-1 border-dashed surface-border border-round p-3 text-center bg-white">
          {readOnly
            ? 'Keine Screenshots angehängt.'
            : 'Screenshot per Strg+V einfügen, hierher ziehen oder über „Bild hochladen“ auswählen.'}
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          {attachments.map((att) => (
            <div
              key={att.id}
              className="bg-white border-1 surface-border border-round p-1 flex flex-column gap-1"
              style={{ width: '124px' }}
            >
              <button
                type="button"
                className="p-0 border-none bg-transparent cursor-pointer"
                onClick={() => {
                  setPreviewUrl(att.url);
                  setPreviewTitle(att.filename);
                }}
              >
                <img
                  src={att.url}
                  alt={att.filename}
                  style={{ width: '114px', height: '74px', objectFit: 'cover', borderRadius: '4px' }}
                />
              </button>
              <div className="flex align-items-center justify-content-between gap-1 px-1">
                <span className="text-xs text-700 white-space-nowrap overflow-hidden text-overflow-ellipsis">
                  {att.filename}
                </span>
                <div className="flex align-items-center gap-1 flex-shrink-0">
                  {onInsertMarkdown && !readOnly && (
                    <button
                      type="button"
                      className="p-0 border-none bg-transparent text-purple-700 cursor-pointer"
                      title="Als Bild in Text einfügen"
                      onClick={() => onInsertMarkdown(`![${att.filename}](${att.url})`)}
                    >
                      <i className="pi pi-plus-circle text-xs" />
                    </button>
                  )}
                  {!readOnly && (
                    <button
                      type="button"
                      className="p-0 border-none bg-transparent text-red-500 cursor-pointer"
                      title="Entfernen"
                      onClick={() => handleDelete(att.id)}
                    >
                      <i className="pi pi-times text-xs" />
                    </button>
                  )}
                </div>
              </div>
            </div>
          ))}

          {pendingFiles.map((file, idx) => (
            <div
              key={`${file.name}-${idx}`}
              className="bg-white border-1 border-purple-300 border-round p-1 flex flex-column gap-1"
              style={{ width: '124px' }}
            >
              {pendingPreviews[idx] && (
                <button
                  type="button"
                  className="p-0 border-none bg-transparent cursor-pointer"
                  onClick={() => {
                    setPreviewUrl(pendingPreviews[idx]);
                    setPreviewTitle(file.name || 'Screenshot');
                  }}
                >
                  <img
                    src={pendingPreviews[idx]}
                    alt={file.name || 'Vorschau'}
                    style={{ width: '114px', height: '74px', objectFit: 'cover', borderRadius: '4px' }}
                  />
                </button>
              )}
              <div className="flex align-items-center justify-content-between gap-1 px-1">
                <span className="text-xs text-purple-800 white-space-nowrap overflow-hidden text-overflow-ellipsis">
                  {file.name || 'Neu'}
                </span>
                {!readOnly && onPendingFilesChange && (
                  <button
                    type="button"
                    className="p-0 border-none bg-transparent text-red-500 cursor-pointer"
                    title="Entfernen"
                    onClick={() =>
                      onPendingFilesChange(pendingFiles.filter((_, fileIdx) => fileIdx !== idx))
                    }
                  >
                    <i className="pi pi-times text-xs" />
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      <Dialog
        header={previewTitle || 'Bildvorschau'}
        visible={Boolean(previewUrl)}
        style={{ width: '820px', maxWidth: '95vw' }}
        modal
        dismissableMask
        onHide={() => setPreviewUrl(null)}
      >
        {previewUrl && (
          <div className="text-center">
            <img
              src={previewUrl}
              alt={previewTitle}
              style={{ maxWidth: '100%', maxHeight: '75vh', borderRadius: '6px' }}
            />
          </div>
        )}
      </Dialog>
    </div>
  );
};
