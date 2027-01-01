import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { api, ApiError } from '../api/client';
import { useActiveProject } from '../context/ProjectContext';
import { useNotify } from '../context/ToastContext';
import type { ProjectRelease, ProjectThread, Task, Whiteboard } from '../types';
import type { WhiteboardEditorHandle } from '../components/WhiteboardEditor';
import { formatBytes, taskIdFromLink, taskLink, type SelectionItem, type WhiteboardScene } from '../utils/whiteboard';
import { withBase } from '../utils/basePath';

// Die Zeichenbibliothek ist groß und kommt erst, wenn ein Whiteboard geöffnet wird.
// Ihre Schriften liegen in der eigenen Auslieferung (siehe vite.config.ts), nicht bei einem fremden Dienst.
const WhiteboardEditor = lazy(() => {
  (window as unknown as { EXCALIDRAW_ASSET_PATH?: string }).EXCALIDRAW_ASSET_PATH = withBase('/excalidraw-assets/');
  return import('../components/WhiteboardEditor');
});

interface BoardForm {
  id: string | null;
  title: string;
  project_id: string;
  release_id: string;
  thread_id: string;
}

interface OpenBoard {
  board: Whiteboard;
  scene: WhiteboardScene;
  /** Zählt hoch, wenn die Fläche neu aufgebaut werden muss (anderes Board, neu geladen) */
  mount: number;
}

function errorText(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return err.detail || fallback;
  return (err as Error)?.message || fallback;
}

export const WhiteboardPage: React.FC = () => {
  const notify = useNotify();
  const { projects, activeProjectId } = useActiveProject();
  const [searchParams, setSearchParams] = useSearchParams();
  const boardId = searchParams.get('board') || '';

  const [boards, setBoards] = useState<Whiteboard[]>([]);
  const [open, setOpen] = useState<OpenBoard | null>(null);
  const [loadingBoard, setLoadingBoard] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState<string>('');
  const [form, setForm] = useState<BoardForm | null>(null);
  const [formBusy, setFormBusy] = useState(false);
  const [releases, setReleases] = useState<ProjectRelease[]>([]);
  const [threads, setThreads] = useState<ProjectThread[]>([]);
  const [linkItems, setLinkItems] = useState<SelectionItem[] | null>(null);
  const [linkTaskId, setLinkTaskId] = useState('');
  const [tasks, setTasks] = useState<Task[]>([]);
  const [createItems, setCreateItems] = useState<SelectionItem[] | null>(null);
  const [creating, setCreating] = useState(false);
  const editorRef = useRef<WhiteboardEditorHandle>(null);
  const mountRef = useRef(0);
  const dirtyRef = useRef(false);
  dirtyRef.current = dirty;

  const loadBoards = useCallback(async () => {
    try {
      setBoards(await api.listWhiteboards(activeProjectId));
    } catch (err) {
      notify.error(errorText(err, 'Whiteboards konnten nicht geladen werden.'));
    }
  }, [activeProjectId, notify]);

  useEffect(() => {
    void loadBoards();
  }, [loadBoards]);

  const loadBoard = useCallback(
    async (id: string) => {
      setLoadingBoard(true);
      setConflict('');
      try {
        const [list, loaded] = await Promise.all([api.listWhiteboards(null), api.getWhiteboardScene(id)]);
        const board = list.find((b) => b.id === id);
        if (!board) throw new Error('Dieses Whiteboard gibt es nicht mehr.');
        mountRef.current += 1;
        setOpen({ board: { ...board, version: loaded.version }, scene: loaded.scene, mount: mountRef.current });
        setDirty(false);
      } catch (err) {
        setOpen(null);
        notify.error(errorText(err, 'Das Whiteboard konnte nicht geladen werden.'));
        setSearchParams({}, { replace: true });
      } finally {
        setLoadingBoard(false);
      }
    },
    [notify, setSearchParams],
  );

  useEffect(() => {
    if (!boardId) {
      setOpen(null);
      setDirty(false);
      setConflict('');
      return;
    }
    void loadBoard(boardId);
  }, [boardId, loadBoard]);

  // Tab schließen oder neu laden mit ungespeicherter Zeichnung: der Browser fragt nach
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {
      if (dirtyRef.current) event.preventDefault();
    };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, []);

  /** Führt `action` aus – bei ungespeicherter Zeichnung erst nach Rückfrage. */
  const leaveSafely = (action: () => void) => {
    if (!dirtyRef.current) {
      action();
      return;
    }
    confirmDialog({
      header: 'Ungespeicherte Zeichnung',
      message: 'Die Änderungen an diesem Whiteboard sind noch nicht gespeichert. Ohne Speichern gehen sie verloren.',
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Verwerfen',
      rejectLabel: 'Zurück zur Zeichnung',
      acceptClassName: 'p-button-danger',
      accept: action,
    });
  };

  const selectBoard = (id: string) => {
    if (id === boardId) return;
    leaveSafely(() => setSearchParams(id ? { board: id } : {}));
  };

  const save = async (overwrite = false): Promise<boolean> => {
    if (!open || !editorRef.current) return false;
    setSaving(true);
    try {
      let version = open.board.version;
      if (overwrite) version = (await api.getWhiteboardScene(open.board.id)).version;
      const saved = await api.saveWhiteboardScene(open.board.id, editorRef.current.getScene(), version);
      editorRef.current.markSaved();
      setOpen((prev) => (prev && prev.board.id === saved.id ? { ...prev, board: saved } : prev));
      setBoards((prev) => prev.map((b) => (b.id === saved.id ? saved : b)));
      setConflict('');
      notify.success(`Gespeichert (${formatBytes(saved.size_bytes)}, ${saved.element_count} Elemente).`);
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) setConflict(err.detail);
      else notify.error(errorText(err, 'Das Whiteboard konnte nicht gespeichert werden.'));
      return false;
    } finally {
      setSaving(false);
    }
  };

  const loadProjectLists = async (projectId: string) => {
    if (!projectId) {
      setReleases([]);
      setThreads([]);
      return;
    }
    try {
      const [rel, thr] = await Promise.all([api.getProjectReleases(projectId), api.getThreads(projectId)]);
      setReleases(rel);
      setThreads(thr);
    } catch (err) {
      notify.error(errorText(err, 'Releases und Feature-Threads konnten nicht geladen werden.'));
    }
  };

  const openForm = (board: Whiteboard | null) => {
    const projectId = board?.project_id || activeProjectId || (projects.length === 1 ? projects[0].id : '');
    setForm({
      id: board?.id || null,
      title: board?.title || '',
      project_id: projectId,
      release_id: board?.release_id || '',
      thread_id: board?.thread_id || '',
    });
    void loadProjectLists(projectId);
  };

  const submitForm = async () => {
    if (!form) return;
    const title = form.title.trim();
    if (!title || !form.project_id) return;
    setFormBusy(true);
    try {
      if (form.id) {
        const updated = await api.updateWhiteboard(form.id, {
          title,
          release_id: form.release_id || null,
          thread_id: form.thread_id || null,
          clear_release: !form.release_id,
          clear_thread: !form.thread_id,
        });
        // Die Version der Zeichnung ändert sich dabei nicht; die geöffnete Fläche bleibt, wie sie ist
        setOpen((prev) => (prev && prev.board.id === updated.id ? { ...prev, board: { ...updated, version: prev.board.version } } : prev));
        setBoards((prev) => prev.map((b) => (b.id === updated.id ? updated : b)));
        setForm(null);
      } else {
        const created = await api.createWhiteboard({
          project_id: form.project_id,
          title,
          release_id: form.release_id || null,
          thread_id: form.thread_id || null,
        });
        setForm(null);
        await loadBoards();
        setSearchParams({ board: created.id });
      }
    } catch (err) {
      notify.error(errorText(err, 'Das Whiteboard konnte nicht gespeichert werden.'));
    } finally {
      setFormBusy(false);
    }
  };

  const removeBoard = () => {
    if (!open) return;
    const board = open.board;
    confirmDialog({
      header: 'Whiteboard löschen',
      message: `„${board.title}“ wird mit der ganzen Zeichnung gelöscht. Das lässt sich nicht rückgängig machen.`,
      icon: 'pi pi-trash',
      acceptLabel: 'Löschen',
      rejectLabel: 'Abbrechen',
      acceptClassName: 'p-button-danger',
      accept: async () => {
        try {
          await api.deleteWhiteboard(board.id);
          setDirty(false);
          dirtyRef.current = false;
          setBoards((prev) => prev.filter((b) => b.id !== board.id));
          setSearchParams({});
        } catch (err) {
          notify.error(errorText(err, 'Das Whiteboard konnte nicht gelöscht werden.'));
        }
      },
    });
  };

  const selection = (): SelectionItem[] => {
    const items = editorRef.current?.getSelection() || [];
    if (!items.length) notify.info('Bitte zuerst in der Zeichnung ein oder mehrere Elemente auswählen.');
    return items;
  };

  const openLinkDialog = async () => {
    const items = selection();
    if (!items.length || !open) return;
    setLinkTaskId(taskIdFromLink(items.find((item) => item.link)?.link) || '');
    setLinkItems(items);
    try {
      setTasks(await api.getTasks({ project_id: open.board.project_id, limit: 1000 }));
    } catch (err) {
      notify.error(errorText(err, 'Die Tasks konnten nicht geladen werden.'));
    }
  };

  const applyLink = (taskId: string) => {
    if (!linkItems) return;
    editorRef.current?.setLinks(Object.fromEntries(linkItems.map((item) => [item.id, taskId ? taskLink(taskId) : ''])));
    setLinkItems(null);
    notify.info(
      taskId
        ? 'Verknüpft. Ein Klick auf das Link-Symbol am Element öffnet den Task in einem neuen Tab. Bitte speichern.'
        : 'Verknüpfung entfernt. Bitte speichern.',
    );
  };

  const openCreateDialog = () => {
    const items = selection();
    if (!items.length) return;
    const usable = items.filter((item) => item.text && !taskIdFromLink(item.link));
    if (!usable.length) {
      notify.info('In der Auswahl ist kein Element mit Text, das noch keinen Task hat.');
      return;
    }
    setCreateItems(usable);
  };

  const createTasks = async () => {
    if (!createItems || !open) return;
    setCreating(true);
    const links: Record<string, string> = {};
    let failed = '';
    for (const item of createItems) {
      try {
        const task = await api.createTask({
          title: item.text.slice(0, 200),
          description: `Angelegt aus dem Whiteboard „${open.board.title}“.`,
          project_id: open.board.project_id,
          thread_id: open.board.thread_id || undefined,
        } as Partial<Task>);
        links[item.id] = taskLink(task.id);
      } catch (err) {
        failed = errorText(err, 'Ein Task konnte nicht angelegt werden.');
        break;
      }
    }
    const count = Object.keys(links).length;
    if (count) editorRef.current?.setLinks(links);
    setCreating(false);
    setCreateItems(null);
    if (failed) notify.error(`${count} von ${createItems.length} Tasks angelegt. Dann: ${failed}`);
    if (count) {
      // Sofort speichern, damit kein Task ohne seine Verknüpfung in der Zeichnung zurückbleibt
      const stored = await save();
      if (stored && !failed) notify.success(`${count} ${count === 1 ? 'Task' : 'Tasks'} angelegt und mit der Zeichnung verknüpft.`);
    }
  };

  const boardOptions = useMemo(
    () =>
      boards.map((b) => ({
        value: b.id,
        label: [b.title, b.release_version ? `Release ${b.release_version}` : '', b.thread_title || ''].filter(Boolean).join(' · '),
      })),
    [boards],
  );
  const taskOptions = useMemo(
    () => tasks.map((t) => ({ value: t.id, label: `${t.task_key ? `${t.task_key} · ` : ''}${t.title}` })),
    [tasks],
  );
  const projectName = (id: string) => projects.find((p) => p.id === id)?.name || '';

  return (
    <div className="p-2 sm:p-4 flex flex-column gap-3">
      <ConfirmDialog />

      <div className="surface-card p-3 border-round shadow-1 border-1 surface-border flex flex-column gap-2">
        <div className="flex flex-wrap align-items-center gap-2">
          <h2 className="text-xl font-bold text-900 m-0 mr-2">Whiteboard</h2>
          <Dropdown
            inputId="whiteboard-select"
            aria-label="Whiteboard wählen"
            value={boardId || null}
            options={boardOptions}
            optionLabel="label"
            optionValue="value"
            onChange={(e) => selectBoard(e.value || '')}
            placeholder={boards.length ? 'Whiteboard öffnen …' : 'Noch kein Whiteboard'}
            filter={boards.length > 8}
            showClear={Boolean(boardId)}
            disabled={!boards.length}
            style={{ minWidth: '16rem', maxWidth: '28rem' }}
          />
          <Button label="Neues Whiteboard" icon="pi pi-plus" outlined size="small" onClick={() => leaveSafely(() => openForm(null))} />
          {open && (
            <>
              <span className="flex-1" />
              <Button
                label="Auswahl mit Task verknüpfen"
                icon="pi pi-link"
                text
                size="small"
                onClick={() => void openLinkDialog()}
              />
              <Button label="Aus Auswahl Tasks anlegen" icon="pi pi-list-check" text size="small" onClick={openCreateDialog} />
              <Button icon="pi pi-cog" text size="small" aria-label="Titel und Zuordnung ändern" tooltip="Titel und Zuordnung ändern" tooltipOptions={{ position: 'bottom' }} onClick={() => openForm(open.board)} />
              <Button icon="pi pi-trash" text severity="danger" size="small" aria-label="Whiteboard löschen" tooltip="Whiteboard löschen" tooltipOptions={{ position: 'bottom' }} onClick={removeBoard} />
              <Button
                label={dirty ? 'Speichern' : 'Gespeichert'}
                icon="pi pi-save"
                size="small"
                loading={saving}
                disabled={!dirty || saving}
                onClick={() => void save()}
              />
            </>
          )}
        </div>
        {open && (
          <small className="text-600">
            {projectName(open.board.project_id)}
            {open.board.release_version ? ` · Release ${open.board.release_version}` : ''}
            {open.board.thread_title ? ` · ${open.board.thread_title}` : ''}
            {open.board.version > 0
              ? ` · zuletzt gespeichert ${new Date(open.board.updated_at).toLocaleString('de-DE')}${open.board.updated_by ? ` von ${open.board.updated_by}` : ''}`
              : ' · noch nicht gespeichert'}
            {dirty ? ' · ungespeicherte Änderungen' : ''}
          </small>
        )}
        {conflict && (
          <div className="flex flex-column gap-2">
            <Message severity="warn" text={conflict} />
            <div className="flex flex-wrap gap-2">
              <Button
                label="Stand vom Server laden (meine Änderungen verwerfen)"
                icon="pi pi-refresh"
                outlined
                size="small"
                onClick={() => open && void loadBoard(open.board.id)}
              />
              <Button label="Mit meinem Stand überschreiben" icon="pi pi-upload" severity="warning" outlined size="small" onClick={() => void save(true)} />
            </div>
          </div>
        )}
      </div>

      {!boardId && (
        <Message
          severity="info"
          text="Ein Whiteboard ist eine freie Zeichenfläche für die Runde am Bildschirm: Eine Person zeichnet, gespeichert wird ausdrücklich. Elemente lassen sich mit Tasks verknüpfen, und aus beschrifteten Elementen können Tasks entstehen."
        />
      )}
      {boardId && loadingBoard && !open && <Message severity="info" text="Whiteboard wird geladen …" />}

      {open && (
        <div
          className="surface-card border-round shadow-1 border-1 surface-border"
          style={{ height: 'calc(100vh - 230px)', minHeight: '480px', overflow: 'hidden' }}
          data-testid="whiteboard-canvas"
        >
          <Suspense fallback={<div className="p-4 text-600">Zeichenfläche wird geladen …</div>}>
            <WhiteboardEditor key={open.mount} ref={editorRef} scene={open.scene} onDirtyChange={setDirty} />
          </Suspense>
        </div>
      )}

      <Dialog
        header={form?.id ? 'Whiteboard: Titel und Zuordnung' : 'Neues Whiteboard'}
        visible={Boolean(form)}
        onHide={() => setForm(null)}
        style={{ width: 'min(32rem, 95vw)' }}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button label="Abbrechen" text onClick={() => setForm(null)} />
            <Button
              label={form?.id ? 'Übernehmen' : 'Anlegen'}
              icon="pi pi-check"
              loading={formBusy}
              disabled={!form?.title.trim() || !form?.project_id || formBusy}
              onClick={() => void submitForm()}
            />
          </div>
        }
      >
        {form && (
          <div className="flex flex-column gap-3">
            <div>
              <label htmlFor="whiteboard-title" className="block font-semibold text-sm mb-1">
                Titel
              </label>
              <InputText
                id="whiteboard-title"
                value={form.title}
                onChange={(e) => setForm({ ...form, title: e.target.value })}
                placeholder="z. B. Ablauf Bestellung, Runde vom Dienstag"
                maxLength={200}
                autoFocus
                className="w-full"
              />
            </div>
            <div>
              <label htmlFor="whiteboard-project" className="block font-semibold text-sm mb-1">
                Projekt
              </label>
              <Dropdown
                inputId="whiteboard-project"
                value={form.project_id || null}
                options={projects.map((p) => ({ value: p.id, label: p.name }))}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => {
                  setForm({ ...form, project_id: e.value || '', release_id: '', thread_id: '' });
                  void loadProjectLists(e.value || '');
                }}
                placeholder="Projekt wählen"
                disabled={Boolean(form.id)}
                className="w-full"
              />
            </div>
            <div>
              <label htmlFor="whiteboard-release" className="block font-semibold text-sm mb-1">
                Release (optional)
              </label>
              <Dropdown
                inputId="whiteboard-release"
                value={form.release_id}
                options={[{ value: '', label: 'Kein Release' }, ...releases.map((r) => ({ value: r.id, label: [r.version, r.title].filter(Boolean).join(' · ') }))]}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setForm({ ...form, release_id: e.value || '' })}
                className="w-full"
              />
            </div>
            <div>
              <label htmlFor="whiteboard-thread" className="block font-semibold text-sm mb-1">
                Feature-Thread (optional)
              </label>
              <Dropdown
                inputId="whiteboard-thread"
                value={form.thread_id}
                options={[{ value: '', label: 'Kein Feature-Thread' }, ...threads.map((t) => ({ value: t.id, label: t.title }))]}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setForm({ ...form, thread_id: e.value || '' })}
                filter={threads.length > 8}
                className="w-full"
              />
              <small className="text-600">Tasks, die aus diesem Whiteboard entstehen, landen in diesem Feature-Thread.</small>
            </div>
          </div>
        )}
      </Dialog>

      <Dialog
        header="Auswahl mit Task verknüpfen"
        visible={Boolean(linkItems)}
        onHide={() => setLinkItems(null)}
        style={{ width: 'min(34rem, 95vw)' }}
        footer={
          <div className="flex justify-content-between gap-2">
            <Button
              label="Verknüpfung entfernen"
              text
              severity="danger"
              disabled={!linkItems?.some((item) => item.link)}
              onClick={() => applyLink('')}
            />
            <span className="flex gap-2">
              <Button label="Abbrechen" text onClick={() => setLinkItems(null)} />
              <Button label="Verknüpfen" icon="pi pi-link" disabled={!linkTaskId} onClick={() => applyLink(linkTaskId)} />
            </span>
          </div>
        }
      >
        <div className="flex flex-column gap-2">
          <span className="text-sm text-700">
            {linkItems?.length === 1 ? '1 Element ausgewählt' : `${linkItems?.length || 0} Elemente ausgewählt`}
            {linkItems?.some((item) => item.text) ? `: ${linkItems.filter((i) => i.text).map((i) => `„${i.text.slice(0, 40)}“`).join(', ')}` : ''}
          </span>
          <Dropdown
            inputId="whiteboard-link-task"
            aria-label="Task wählen"
            value={linkTaskId || null}
            options={taskOptions}
            optionLabel="label"
            optionValue="value"
            onChange={(e) => setLinkTaskId(e.value || '')}
            placeholder="Task suchen …"
            filter
            emptyMessage="Keine Tasks in diesem Projekt"
            className="w-full"
          />
        </div>
      </Dialog>

      <Dialog
        header="Aus Auswahl Tasks anlegen"
        visible={Boolean(createItems)}
        onHide={() => !creating && setCreateItems(null)}
        style={{ width: 'min(34rem, 95vw)' }}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button label="Abbrechen" text disabled={creating} onClick={() => setCreateItems(null)} />
            <Button
              label={createItems?.length === 1 ? '1 Task anlegen' : `${createItems?.length || 0} Tasks anlegen`}
              icon="pi pi-check"
              loading={creating}
              onClick={() => void createTasks()}
            />
          </div>
        }
      >
        <p className="mt-0 text-sm text-700">
          Je beschriftetem Element entsteht ein Task mit diesem Titel im Projekt {open ? `„${projectName(open.board.project_id)}“` : ''}
          {open?.board.thread_title ? `, Feature-Thread „${open.board.thread_title}“` : ''}. Das Element wird mit seinem Task verknüpft, und
          die Zeichnung wird gespeichert. Einem Release ordnen Sie die Tasks wie gewohnt im Releaseplan zu.
        </p>
        <ul className="m-0 pl-3 text-sm">
          {createItems?.map((item) => (
            <li key={item.id}>{item.text.slice(0, 200)}</li>
          ))}
        </ul>
      </Dialog>
    </div>
  );
};
