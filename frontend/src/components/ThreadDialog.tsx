import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useNotify } from '../context/ToastContext';
import { taskCreatedMessage } from '../utils/taskCreated';
import { sortByPosition } from '../utils/conceptPlan';
import { Button } from 'primereact/button';
import { Tag } from 'primereact/tag';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Dropdown } from 'primereact/dropdown';
import { api } from '../api/client';
import type { ProjectThread, ProjectThreadIn, Task } from '../types';
import { CollaborationWidgetsSection } from './CollaborationWidgetsSection';
import { DuplicateTaskDialog } from './DuplicateTaskDialog';
import { RecordTimestamps } from './RecordTimestamps';
import { ThreadHistory } from './ThreadHistory';

const THREAD_STATUS_OPTIONS = [
  { label: 'Aktiv / In Arbeit', value: 'ACTIVE' },
  { label: 'In Planung', value: 'PLANNING' },
  { label: 'In Prüfung / Review', value: 'IN_REVIEW' },
  { label: 'Abgeschlossen', value: 'COMPLETED' },
];

const THREAD_PRIORITY_OPTIONS = [
  { label: 'Niedrig', value: 'LOW' },
  { label: 'Mittel', value: 'MEDIUM' },
  { label: 'Hoch', value: 'HIGH' },
  { label: 'Kritisch', value: 'CRITICAL' },
];

// ─── Thread Dialog (Epics & Feature Streams) ─────────────────────────────────

interface ThreadDialogProps {
  visible: boolean;
  projectId: string;
  thread?: ProjectThread | null;
  onClose: () => void;
  onSaved: () => void;
  onOpenDocs?: (th: ProjectThread) => void;
  onOpenProtocol?: (th: ProjectThread) => void;
  baseZIndex?: number;
}

export const ThreadDialog: React.FC<ThreadDialogProps> = ({
  visible,
  projectId,
  thread,
  onClose,
  onSaved,
  onOpenDocs,
  onOpenProtocol,
  baseZIndex,
}) => {
  const navigate = useNavigate();
  const notify = useNotify();
  const isEdit = !!thread;
  const [form, setForm] = useState<ProjectThreadIn>({
    title: '',
    description: '',
    objective: '',
    status: 'ACTIVE',
    phase: 'SPECIFICATION',
    priority: 'MEDIUM',
    tags: [],
  });
  const [saving, setSaving] = useState(false);
  const [threadTasks, setThreadTasks] = useState<Task[]>([]);
  const [loadingTasks, setLoadingTasks] = useState(false);
  const [duplicateTaskTarget, setDuplicateTaskTarget] = useState<Task | null>(null);
  const [newTaskTitle, setNewTaskTitle] = useState('');
  const [addingTask, setAddingTask] = useState(false);

  const loadThreadTasks = async (projId: string, thId: string) => {
    setLoadingTasks(true);
    try {
      const list = await api.getTasks({ project_id: projId });
      setThreadTasks(sortByPosition(list.filter((t) => t.thread_id === thId)));
    } catch {
      setThreadTasks([]);
    } finally {
      setLoadingTasks(false);
    }
  };

  useEffect(() => {
    if (thread) {
      setForm({
        title: thread.title,
        description: thread.description,
        objective: thread.objective,
        status: thread.status,
        phase: thread.phase || 'SPECIFICATION',
        priority: thread.priority,
        tags: thread.tags || [],
        public_summary: thread.public_summary || '',
      });
      if (visible && projectId) {
        loadThreadTasks(projectId, thread.id);
      }
    } else {
      setForm({ title: '', description: '', objective: '', status: 'ACTIVE', phase: 'SPECIFICATION', priority: 'MEDIUM', tags: [], public_summary: '' });
      setThreadTasks([]);
    }
    setNewTaskTitle('');
    // Nur beim Öffnen oder Wechsel: Ein neu geladener Stand desselben Threads darf keine Eingaben verwerfen
  }, [thread?.id, visible, projectId]);

  const handleMoveThreadTask = async (index: number, delta: number) => {
    if (!thread) return;
    const target = index + delta;
    if (target < 0 || target >= threadTasks.length) return;
    const next = [...threadTasks];
    const [moved] = next.splice(index, 1);
    next.splice(target, 0, moved);
    setThreadTasks(next.map((t, i) => ({ ...t, position: i + 1 })));
    try {
      await api.setThreadTasksOrder(projectId, thread.id, next.map((t) => t.id));
    } catch (err: any) {
      notify.error(err.message);
      await loadThreadTasks(projectId, thread.id);
    }
  };

  const handleToggleThreadTaskDone = async (t: Task) => {
    if (!thread) return;
    const nextStatus = t.status === 'DONE' ? 'TODO' : 'DONE';
    try {
      await api.updateTask(t.id, { status: nextStatus });
      await loadThreadTasks(projectId, thread.id);
      onSaved();
    } catch (err: any) {
      notify.error(err.message);
    }
  };

  const handleQuickAddThreadTask = async () => {
    if (!thread || !newTaskTitle.trim()) return;
    setAddingTask(true);
    try {
      const created = await api.createTask({
        project_id: projectId,
        thread_id: thread.id,
        title: newTaskTitle.trim(),
        status: 'TODO',
        priority: (form.priority || 'MEDIUM') as Task['priority'],
        category: 'BACKEND_SERVICE',
      });
      setNewTaskTitle('');
      notify.success(taskCreatedMessage(created));
      await loadThreadTasks(projectId, thread.id);
      onSaved();
    } catch (err: any) {
      notify.error(err.message);
    } finally {
      setAddingTask(false);
    }
  };

  const handleSave = async () => {
    if (!form.title.trim()) return;
    setSaving(true);
    try {
      if (isEdit && thread) {
        await api.updateThread(projectId, thread.id, form);
      } else {
        await api.createThread(projectId, form);
      }
      onSaved();
      onClose();
    } catch (err: any) {
      notify.error(err.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      header={
        isEdit
          ? thread?.thread_key
            ? `${thread.thread_key} · Feature-Thread bearbeiten`
            : 'Feature-Thread bearbeiten'
          : 'Neuen Feature-Thread anlegen'
      }
      visible={visible}
      onHide={onClose}
      style={{ width: '92vw', maxWidth: '1600px' }}
      maximizable
      baseZIndex={baseZIndex}
      footer={
        <div className="flex justify-content-end gap-2">
          <Button label="Abbrechen" icon="pi pi-times" className="p-button-text" onClick={onClose} />
          <Button label={isEdit ? 'Speichern' : 'Anlegen'} icon="pi pi-check" loading={saving} onClick={handleSave} />
        </div>
      }
    >
      <div className="grid mt-1">
        {/* Linke Hauptspalte: viel Platz zum Schreiben (Jira-Stil) */}
        <div className="col-12 lg:col-8 flex flex-column gap-3">
          <div>
            <label className="block text-xs font-bold text-600 uppercase mb-1">Thread-Titel / Feature *</label>
            <InputText
              className="w-full text-base font-semibold"
              placeholder="z. B. OIDC-Anbindung oder Klimasteuerung"
              value={form.title}
              onChange={(e) => setForm({ ...form, title: e.target.value })}
              autoFocus
            />
          </div>
          <div>
            <label className="block text-xs font-bold text-purple-700 uppercase mb-1">
              <i className="pi pi-compass mr-1" />
              Thread-Ziel / User Story (KI-Kontext)
            </label>
            <InputTextarea
              className="w-full text-sm"
              rows={4}
              autoResize
              placeholder="Als Fachanwender möchte ich..."
              value={form.objective}
              onChange={(e) => setForm({ ...form, objective: e.target.value })}
            />
            <small className="text-500 block mt-1">Wird an alle KI-Tasks innerhalb dieses Threads vererbt.</small>
          </div>
          <div>
            <label className="block text-xs font-bold text-600 uppercase mb-1">Beschreibung &amp; Akzeptanzkriterien</label>
            <InputTextarea
              className="w-full text-sm"
              rows={8}
              autoResize
              placeholder="Fachliche Details, Schnittstellen, Akzeptanzkriterien..."
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
            />
          </div>
          <div>
            <label htmlFor="thread-public-summary" className="block text-xs font-bold text-600 uppercase mb-1">
              Öffentliche Kurzbeschreibung (optional)
            </label>
            <InputTextarea
              id="thread-public-summary"
              className="w-full text-sm"
              rows={2}
              autoResize
              maxLength={600}
              placeholder="z. B. Mehrere Teams planen auf einem gemeinsamen Board."
              value={form.public_summary ?? ''}
              onChange={(e) => setForm({ ...form, public_summary: e.target.value })}
            />
            <small className="text-500 block mt-1">
              Ein bis zwei Sätze zum Nutzen für den Roadmap-Entwurf. Leer = nur der Titel erscheint; die Beschreibung wird nie verwendet.
            </small>
          </div>

          {isEdit && thread && (
            <div className="border-top-1 surface-border pt-3 flex flex-column gap-2">
              <div className="flex align-items-center justify-content-between">
                <span className="text-xs font-bold text-600 uppercase">
                  Zugehörige Tasks ({threadTasks.filter((t) => t.status === 'DONE').length} / {threadTasks.length} erledigt)
                </span>
              </div>

              {loadingTasks ? (
                <div className="text-xs text-500 py-1">Lade Tasks...</div>
              ) : threadTasks.length === 0 ? (
                <div className="text-xs text-500 italic py-1">Noch keine Tasks in diesem Thread.</div>
              ) : (
                <div className="flex flex-column gap-1">
                  {threadTasks.map((t, taskIndex) => (
                    <div
                      key={t.id}
                      className="flex align-items-center justify-content-between gap-2 p-2 border-1 surface-border border-round bg-white"
                    >
                      <div className="flex align-items-center gap-2 min-w-0 flex-1">
                        <Tag
                          value={t.status}
                          severity={
                            t.status === 'DONE'
                              ? 'success'
                              : t.status === 'IN_PROGRESS'
                              ? 'info'
                              : t.status === 'REVIEW'
                              ? 'warning'
                              : 'secondary'
                          }
                        />
                        <button
                          type="button"
                          className={`text-left bg-transparent border-none p-0 cursor-pointer text-xs font-semibold hover:text-purple-700 white-space-nowrap overflow-hidden text-overflow-ellipsis ${
                            t.status === 'DONE' ? 'line-through text-500' : 'text-900'
                          }`}
                          onClick={() => {
                            onClose();
                            const returnTo = encodeURIComponent(`/projects?project=${projectId}&thread=${thread.id}`);
                            const returnLabel = encodeURIComponent(thread.title);
                            navigate(`/tasks?task=${t.id}&returnTo=${returnTo}&returnLabel=${returnLabel}`);
                          }}
                        >
                          {t.task_key ? `${t.task_key} · ` : ''}{t.title}
                        </button>
                        {(t.links || [])
                          .filter((l) => l.link_type === 'BLOCKS')
                          .map((l) => (
                            <Tag
                              key={l.id}
                              value={`${l.direction === 'INCOMING' ? 'hängt ab von' : 'blockiert'} ${l.related_task_key || l.related_task_title}`}
                              severity={
                                l.direction === 'INCOMING' && !['DONE', 'CLOSED', 'WONT_DO'].includes(l.related_task_status)
                                  ? 'warning'
                                  : 'secondary'
                              }
                              className="text-xs flex-shrink-0"
                              title={`${l.related_task_key ? `${l.related_task_key} · ` : ''}${l.related_task_title} (${l.related_task_status})`}
                            />
                          ))}
                      </div>
                      <Button
                        type="button"
                        icon="pi pi-arrow-up"
                        text
                        size="small"
                        severity="secondary"
                        aria-label="Task nach oben"
                        tooltip="Reihenfolge: nach oben"
                        disabled={taskIndex === 0}
                        onClick={() => handleMoveThreadTask(taskIndex, -1)}
                      />
                      <Button
                        type="button"
                        icon="pi pi-arrow-down"
                        text
                        size="small"
                        severity="secondary"
                        aria-label="Task nach unten"
                        tooltip="Reihenfolge: nach unten"
                        disabled={taskIndex === threadTasks.length - 1}
                        onClick={() => handleMoveThreadTask(taskIndex, 1)}
                      />
                      <Button
                        type="button"
                        icon="pi pi-copy"
                        text
                        size="small"
                        severity="secondary"
                        aria-label="Task duplizieren (auch in anderes Projekt)"
                        tooltip="Task duplizieren (auch in anderes Projekt)"
                        onClick={() => setDuplicateTaskTarget(t)}
                      />
                      <Button
                        type="button"
                        size="small"
                        outlined={t.status !== 'DONE'}
                        severity={t.status === 'DONE' ? 'secondary' : 'success'}
                        icon={t.status === 'DONE' ? 'pi pi-replay' : 'pi pi-check'}
                        label={t.status === 'DONE' ? 'Öffnen' : 'Erledigt'}
                        onClick={() => handleToggleThreadTaskDone(t)}
                        className="flex-shrink-0"
                      />
                    </div>
                  ))}
                </div>
              )}

              <div className="flex gap-2 mt-1">
                <InputText
                  value={newTaskTitle}
                  onChange={(e) => setNewTaskTitle(e.target.value)}
                  placeholder="Neuen Task in diesem Thread anlegen..."
                  className="flex-1 p-inputtext-sm"
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      handleQuickAddThreadTask();
                    }
                  }}
                />
                <Button
                  type="button"
                  size="small"
                  icon="pi pi-plus"
                  label="Task"
                  loading={addingTask}
                  disabled={!newTaskTitle.trim()}
                  onClick={handleQuickAddThreadTask}
                />
              </div>
            </div>
          )}

          {isEdit && thread && (
            <div className="border-top-1 surface-border pt-2">
              <CollaborationWidgetsSection threadId={thread.id} />
            </div>
          )}
        </div>

        {/* Rechte Jira-Sidebar: Status & Metadaten */}
        <div className="col-12 lg:col-4">
          <div className="bg-gray-50 border-1 surface-border border-round p-3 flex flex-column gap-3">
            <div className="text-xs font-bold text-500 uppercase">Details &amp; Status</div>
            <div>
              <label className="block text-xs font-semibold mb-1">Status</label>
              <Dropdown
                className="w-full p-inputtext-sm"
                options={THREAD_STATUS_OPTIONS}
                value={form.status}
                onChange={(e) => setForm({ ...form, status: e.value })}
              />
            </div>
            <div>
              <label className="block text-xs font-semibold mb-1">Priorität</label>
              <Dropdown
                className="w-full p-inputtext-sm"
                options={THREAD_PRIORITY_OPTIONS}
                value={form.priority}
                onChange={(e) => setForm({ ...form, priority: e.value })}
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-purple-800 mb-1">Lifecycle-Phase</label>
              <Dropdown
                className="w-full p-inputtext-sm"
                options={[
                  { label: '1. PO Spezifikation', value: 'SPECIFICATION' },
                  { label: '2. KI Coden', value: 'IN_DEVELOPMENT' },
                  { label: '3. Architekt-Gate', value: 'ARCH_APPROVAL' },
                  { label: '4. Code-Review', value: 'PEER_REVIEW' },
                  { label: '5. Doku & Runbook', value: 'DOCS_READY' },
                  { label: '6. Fertig / Deploy', value: 'COMPLETED' },
                ]}
                value={form.phase || 'SPECIFICATION'}
                onChange={(e) => setForm({ ...form, phase: e.value })}
              />
            </div>

            {isEdit && thread && (
              <RecordTimestamps
                createdAt={thread.created_at}
                updatedAt={thread.updated_at}
                className="border-top-1 surface-border pt-3"
              />
            )}

            {visible && isEdit && thread && <ThreadHistory threadId={thread.id} />}

            {isEdit && thread && (onOpenDocs || onOpenProtocol) && (
              <div className="border-top-1 surface-border pt-3 flex flex-column gap-2">
                <div className="text-xs font-bold text-500 uppercase">Dokumente &amp; Abnahme</div>
                {onOpenDocs && (
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="secondary"
                    icon="pi pi-book"
                    label={thread.documentation_markdown ? 'Doku & Runbook' : 'Doku erstellen'}
                    className="w-full"
                    onClick={() => onOpenDocs(thread)}
                  />
                )}
                {onOpenProtocol && (
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="success"
                    icon="pi pi-check-square"
                    label="Abnahmeprotokoll"
                    className="w-full"
                    onClick={() => onOpenProtocol(thread)}
                  />
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      <DuplicateTaskDialog
        visible={Boolean(duplicateTaskTarget)}
        task={duplicateTaskTarget}
        onHide={() => setDuplicateTaskTarget(null)}
        onDuplicated={() => {
          if (thread) {
            loadThreadTasks(projectId, thread.id);
          }
          onSaved();
        }}
      />
    </Dialog>
  );
};

