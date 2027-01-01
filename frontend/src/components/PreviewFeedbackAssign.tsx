import { useState } from 'react';
import { Button } from 'primereact/button';
import { Dropdown } from 'primereact/dropdown';
import { ApiError, api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { PreviewFeedbackOption } from '../types';
import { withBase } from '../utils/basePath';

interface Props {
  feedbackId: number;
  screenshotUrl?: string | null;
  stories: PreviewFeedbackOption[];
  aiStatus?: string | null;
  aiTaskId?: string | null;
  aiTaskKey?: string | null;
  aiTaskTitle?: string | null;
  aiReason?: string | null;
  disabled?: boolean;
  disabledHint?: string;
  onAssigned?: () => void;
}

/**
 * PO-Zuordnung für mehrdeutiges Vorschau-Feedback direkt auf der Posteingangs-Karte (TW-322 / TW-310).
 */
export function PreviewFeedbackAssign({
  feedbackId,
  screenshotUrl,
  stories,
  aiStatus,
  aiTaskId,
  aiTaskKey,
  aiTaskTitle,
  aiReason,
  disabled = false,
  disabledHint,
  onAssigned,
}: Props) {
  const notify = useNotify();
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const locked = disabled || busy;

  const candidates = stories.filter((s) => s.is_candidate);
  const options = stories.map((s) => ({
    value: s.task_id,
    label: s.task_key ? `${s.task_key} · ${s.title}` : s.title,
  }));

  const assign = async (taskId?: string, taskIds?: string[]) => {
    setBusy(true);
    try {
      const res = taskIds && taskIds.length > 0
        ? await api.assignPreviewFeedback(feedbackId, undefined, taskIds)
        : await api.assignPreviewFeedback(feedbackId, taskId);
      const keysLabel = res.assigned_task_keys?.length
        ? res.assigned_task_keys.join(', ')
        : (res.task_key || 'Story');
      notify.success(`Vorschau-Feedback als Hinweis an ${keysLabel} übernommen.`);
      setSelectedTaskId(null);
      onAssigned?.();
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'Vorschau-Feedback konnte nicht zugeordnet werden.');
      onAssigned?.();
    } finally {
      setBusy(false);
    }
  };

  const createNewTask = async () => {
    setBusy(true);
    try {
      const res = await api.createTaskFromPreviewFeedback(feedbackId);
      notify.success(`Neuer Task ${res.task_key} (${res.task_title}) aus Vorschau-Rückmeldung angelegt.`);
      onAssigned?.();
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'Neuer Task konnte nicht angelegt werden.');
      onAssigned?.();
    } finally {
      setBusy(false);
    }
  };

  const retrySuggestion = async () => {
    setBusy(true);
    try {
      await api.retryPreviewFeedbackSuggestion(feedbackId);
      notify.info('KI-Zuordnungsvorschlag wurde im Worker gestartet.');
      onAssigned?.();
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'KI-Vorschlag konnte nicht gestartet werden.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-column gap-2" data-testid={`preview-feedback-assign-${feedbackId}`}>
      {screenshotUrl && (
        <div>
          <img
            src={withBase(screenshotUrl)}
            alt="Vorschau-Screenshot"
            className="border-1 surface-border border-round block"
            style={{ maxWidth: '100%', maxHeight: '12rem', objectFit: 'contain' }}
          />
        </div>
      )}
      {aiStatus === 'running' && (
        <div className="p-2 border-round surface-100 text-xs text-700 flex align-items-center gap-2">
          <i className="pi pi-spin pi-spinner text-primary" />
          <span>KI-Vorschlag wird im Worker ermittelt (anhand von Seite, Text und touch_surface)…</span>
        </div>
      )}
      {aiStatus === 'done' && (
        <div className="p-2 border-round bg-blue-50 border-1 border-blue-200 flex flex-column gap-2">
          <div className="text-xs font-semibold text-900">
            <i className="pi pi-sparkles mr-1 text-primary" />
            {aiTaskId
              ? `KI-Vorschlag: ${aiTaskKey ? `${aiTaskKey} · ` : ''}${aiTaskTitle || ''}`
              : 'KI-Vorschlag: Keine eindeutige Story erkannt'}
          </div>
          {aiReason && <div className="text-xs text-700">{aiReason}</div>}
          {aiTaskId && (
            <div>
              <Button
                type="button"
                size="small"
                icon="pi pi-sparkles"
                label={`KI-Vorschlag übernehmen (${aiTaskKey || 'Story'})`}
                disabled={locked}
                loading={busy}
                onClick={() => void assign(aiTaskId)}
              />
            </div>
          )}
        </div>
      )}
      {aiStatus === 'failed' && (
        <div className="p-2 border-round surface-100 flex flex-wrap align-items-center justify-content-between gap-2 text-xs text-700">
          <span>{aiReason || 'KI-Vorschlag konnte nicht ermittelt werden.'}</span>
          <Button
            type="button"
            size="small"
            outlined
            severity="secondary"
            icon="pi pi-refresh"
            label="KI-Vorschlag neu starten"
            disabled={locked}
            loading={busy}
            onClick={() => void retrySuggestion()}
          />
        </div>
      )}
      {candidates.length > 0 && (
        <div className="flex flex-column md:flex-row md:flex-wrap gap-2">
          {candidates.map((story) => (
            <Button
              key={story.task_id}
              type="button"
              size="small"
              outlined
              icon="pi pi-link"
              label={story.task_key ? `${story.task_key}: ${story.title}` : story.title}
              className="w-full md:w-auto text-left"
              disabled={locked}
              loading={busy}
              onClick={() => void assign(story.task_id)}
            />
          ))}
          {candidates.length > 1 && (
            <Button
              type="button"
              size="small"
              outlined
              severity="secondary"
              icon="pi pi-sitemap"
              label={`An alle markierten Stories (${candidates.length})`}
              className="w-full md:w-auto"
              disabled={locked}
              loading={busy}
              onClick={() => void assign(undefined, candidates.map((c) => c.task_id))}
            />
          )}
        </div>
      )}
      {options.length > 0 && (
        <div className="flex flex-column md:flex-row gap-2">
          <Dropdown
            value={selectedTaskId}
            options={options}
            onChange={(e) => setSelectedTaskId(e.value ?? null)}
            placeholder="Story für Hinweis wählen..."
            filter
            showClear
            disabled={locked}
            className="flex-1 p-inputtext-sm"
            aria-label="Story für Vorschau-Feedback auswählen"
          />
          <Button
            type="button"
            size="small"
            icon="pi pi-check"
            label="Als Hinweis übernehmen"
            className="w-full md:w-auto"
            disabled={locked || !selectedTaskId}
            loading={busy}
            onClick={() => {
              if (selectedTaskId) void assign(selectedTaskId);
            }}
          />
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          size="small"
          outlined
          severity="help"
          icon="pi pi-plus"
          label="Neuen Task anlegen"
          disabled={locked}
          loading={busy}
          onClick={() => void createNewTask()}
        />
      </div>
      {disabled && disabledHint && <small className="text-600">{disabledHint}</small>}
    </div>
  );
}
