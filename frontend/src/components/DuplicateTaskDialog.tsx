import React, { useEffect, useState } from 'react';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { Checkbox } from 'primereact/checkbox';
import { Button } from 'primereact/button';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { Project, ProjectThread, Task } from '../types';

interface DuplicateTaskDialogProps {
  visible: boolean;
  task: Task | null;
  onHide: () => void;
  onDuplicated?: (clonedTask: Task) => void;
}

export const DuplicateTaskDialog: React.FC<DuplicateTaskDialogProps> = ({
  visible,
  task,
  onHide,
  onDuplicated,
}) => {
  const notify = useNotify();
  const [projects, setProjects] = useState<Project[]>([]);
  const [targetProjectId, setTargetProjectId] = useState<string | null>(null);
  const [targetThreadId, setTargetThreadId] = useState<string | null>(null);
  const [title, setTitle] = useState('');
  const [includeSnippets, setIncludeSnippets] = useState(true);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!visible) return;
    api.getProjects().then(setProjects).catch(() => setProjects([]));
  }, [visible]);

  useEffect(() => {
    if (!visible || !task) return;
    setTargetProjectId(task.project_id || null);
    setTargetThreadId(task.thread_id || null);
    setTitle(task.title);
    setIncludeSnippets(true);
  }, [visible, task]);

  const selectedProject = projects.find((p) => p.id === targetProjectId) || null;
  const availableThreads: ProjectThread[] = selectedProject?.threads || [];
  const sameProject = (targetProjectId || null) === (task?.project_id || null);

  const handleDuplicate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!task) return;
    setBusy(true);
    try {
      const trimmed = title.trim();
      const effectiveTitle =
        sameProject && trimmed === task.title ? `${trimmed} (Kopie)` : trimmed || task.title;
      const cloned = await api.duplicateTask(task.id, {
        target_project_id: targetProjectId,
        target_thread_id: targetThreadId,
        include_snippets: includeSnippets,
        title: effectiveTitle,
      });
      const key = cloned.task_key || (cloned.task_number ? `TW-${cloned.task_number}` : '');
      notify.success(
        `Task ${key ? `${key} ` : ''}erfolgreich in "${cloned.project_name || 'Workspace'}" dupliziert.`
      );
      onDuplicated?.(cloned);
      onHide();
    } catch (err: unknown) {
      notify.error(`Duplizieren fehlgeschlagen: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      header={`Task duplizieren${task?.task_key ? ` (${task.task_key})` : ''}`}
      visible={visible}
      style={{ width: '520px', maxWidth: '94vw' }}
      modal
      onHide={onHide}
    >
      <form onSubmit={handleDuplicate} className="flex flex-column gap-3 pt-1">
        <div className="text-xs text-600 line-height-3">
          Erstellt eine unabhängige Kopie (Status <strong>TODO</strong>) — im selben Projekt oder
          direkt für ein anderes Projekt.
        </div>

        <div className="field m-0">
          <label className="block text-xs font-semibold mb-1">Zielprojekt</label>
          <Dropdown
            optionValue="value"
            value={targetProjectId}
            options={[
              { label: 'Kein Projekt zugeordnet', value: null },
              ...projects.map((p) => ({ label: p.name, value: p.id })),
            ]}
            optionLabel="label"
            onChange={(e) => {
              setTargetProjectId(e.value ?? null);
              setTargetThreadId(null);
            }}
            filter
            placeholder="Zielprojekt wählen..."
            className="w-full p-inputtext-sm"
          />
        </div>

        {targetProjectId && availableThreads.length > 0 && (
          <div className="field m-0">
            <label className="block text-xs font-semibold mb-1">Ziel-Thread (optional)</label>
            <Dropdown
              optionValue="value"
              value={targetThreadId}
              options={[
                { label: 'Ohne Feature-Thread', value: null },
                ...availableThreads.map((th) => ({
                  label: `${th.thread_key ? `${th.thread_key} · ` : ''}${th.title}`,
                  value: th.id,
                })),
              ]}
              optionLabel="label"
              onChange={(e) => setTargetThreadId(e.value ?? null)}
              filter
              showClear
              placeholder="Thread wählen..."
              className="w-full p-inputtext-sm"
            />
          </div>
        )}

        <div className="field m-0">
          <label className="block text-xs font-semibold mb-1">Titel der Kopie</label>
          <InputText
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            className="w-full p-inputtext-sm"
            required
          />
          {sameProject && title.trim() === (task?.title || '') && (
            <small className="text-500 text-xs">
              Im selben Projekt wird automatisch „(Kopie)“ angehängt.
            </small>
          )}
        </div>

        <label className="flex align-items-center gap-2 text-xs text-700 cursor-pointer">
          <Checkbox
            checked={includeSnippets}
            onChange={(e) => setIncludeSnippets(Boolean(e.checked))}
          />
          <span>Code-Snippets mitkopieren</span>
        </label>

        <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
          <Button type="button" label="Abbrechen" text onClick={onHide} />
          <Button
            type="submit"
            label="Task duplizieren"
            icon="pi pi-copy"
            loading={busy}
            disabled={!task || !title.trim()}
          />
        </div>
      </form>
    </Dialog>
  );
};
