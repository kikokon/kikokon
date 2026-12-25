import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Dialog } from 'primereact/dialog';
import { Button } from 'primereact/button';
import { InputText } from 'primereact/inputtext';
import { InputNumber } from 'primereact/inputnumber';
import { InputTextarea } from 'primereact/inputtextarea';
import { Dropdown } from 'primereact/dropdown';
import { Calendar } from 'primereact/calendar';
import { Tag } from 'primereact/tag';
import { Checkbox } from 'primereact/checkbox';
import { ProgressBar } from 'primereact/progressbar';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { Application, Project, ProjectRelease, ProjectReleaseUpdateIn, Task } from '../types';
import { HotfixReleaseButton } from './HotfixReleaseButton';
import { MarkdownEditor } from './MarkdownEditor';
import { PlanningSessionPanel } from './PlanningSessionPanel';
import { ReleaseAutomationPanel } from './ReleaseAutomationPanel';
import { ReleaseGatePanel } from './ReleaseGatePanel';
import { MainBuildStatusPanel } from './MainBuildStatusPanel';
import { ReleaseHistoryDetailDialog } from './ReleaseHistoryDetailDialog';
import { ReleaseRollbackPanel } from './ReleaseRollbackPanel';
import { UrgentChangePanel } from './UrgentChangePanel';
import { ReleaseProcessDiagram } from './ReleaseProcessDiagram';
import { PublicRoadmapPanel } from './PublicRoadmapPanel';
import { ReleaseTaskOrderList } from './ReleaseTaskOrderList';
import { buildStandaloneReleaseNotesHtml } from '../utils/markdownExport';

interface ReleasePlanModalProps {
  visible: boolean;
  onHide: () => void;
  project: Project | null;
  onUpdated?: () => void;
  planningTask?: Task;
  planningApplication?: Application;
  initialReleaseId?: string;
}

const STATUS_BADGE: Record<string, { label: string; severity: 'info' | 'success' | 'warning' | 'secondary' }> = {
  PLANNED: { label: 'Geplant', severity: 'secondary' },
  READY: { label: 'Bereit für Release', severity: 'info' },
  DEPLOYED_TEST: { label: 'Auf Test deployed', severity: 'warning' },
  DEPLOYED_PROD: { label: 'Auf Prod deployed', severity: 'success' },
};

const taskStatusSeverity = (
  status: Task['status']
): 'success' | 'warning' | 'danger' | 'info' | 'secondary' => {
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

const getTomorrowDate = (): Date => {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() + 1);
  return d;
};

const toIsoDateString = (d: Date | null): string | null => {
  if (!d) return null;
  const year = d.getFullYear();
  const month = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
};

export const ReleasePlanModal: React.FC<ReleasePlanModalProps> = ({
  visible,
  onHide,
  project,
  onUpdated,
  planningTask,
  planningApplication,
  initialReleaseId,
}) => {
  const notify = useNotify();
  const [planningSelected, setPlanningSelected] = useState(true);
  const [releases, setReleases] = useState<ProjectRelease[]>([]);
  const [projectTasks, setProjectTasks] = useState<Task[]>([]);
  const [applicationTasks, setApplicationTasks] = useState<Record<string, Task[]>>({});
  const [selectedReleaseId, setSelectedReleaseId] = useState<string | null>(initialReleaseId ?? null);
  const [activeTab, setActiveTab] = useState<'active' | 'history' | 'planning'>(planningTask && !planningApplication ? 'planning' : 'active');
  const [showReleasedTasks, setShowReleasedTasks] = useState(false);
  const [taskSearch, setTaskSearch] = useState('');
  const [groupByThread, setGroupByThread] = useState(true);
  const [onlyReadyOrAssigned, setOnlyReadyOrAssigned] = useState(false);
  const [changelogCopied, setChangelogCopied] = useState(false);
  const [historyDetailId, setHistoryDetailId] = useState<string | null>(null);
  const [editRelease, setEditRelease] = useState<ProjectRelease | null>(null);
  const [metadata, setMetadata] = useState<ProjectReleaseUpdateIn>({});
  const [deleteTarget, setDeleteTarget] = useState<ProjectRelease | null>(null);
  const [editError, setEditError] = useState<string | null>(null);
  const projectId = project?.id;
  const applicationId = planningApplication?.id;
  const primaryApplicationId = project?.applications?.find((app) => app.is_primary)?.id;
  const ownerId = applicationId ?? projectId;
  const projectContext = project && !applicationId;
  const updateRelease = applicationId ? api.updateApplicationRelease : api.updateProjectRelease;
  const assignTasks = applicationId ? api.assignApplicationReleaseTasks : api.assignReleaseTasks;
  const generateNotes = applicationId ? api.generateApplicationReleaseNotesDraft : api.generateReleaseNotesDraft;
  const deleteRelease = applicationId ? api.deleteApplicationRelease : api.deleteProjectRelease;
  const loadRequest = useRef(0);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);

  // Neues Release anlegen
  const [newVersion, setNewVersion] = useState('');
  const [newTitle, setNewTitle] = useState('');
  const [newOrder, setNewOrder] = useState<number | null>(null);
  const [newTargetDate, setNewTargetDate] = useState<Date | null>(() => getTomorrowDate());
  const [baseReleaseId, setBaseReleaseId] = useState<string | null>(null);

  // Release-Bearbeitung
  const [assignedTaskIds, setAssignedTaskIds] = useState<string[]>([]);
  const [notesDraft, setNotesDraft] = useState('');
  const [structureDraft, setStructureDraft] = useState('');
  const [feedback, setFeedback] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [semverPreview, setSemverPreview] = useState<{
    current_highest: string;
    next_patch: string;
    next_minor: string;
    next_major: string;
  } | null>(null);

  const activeReleases = useMemo(
    () =>
      releases
        .filter((r) => r.status !== 'DEPLOYED_PROD')
        .sort((a, b) => {
          const aOrd = typeof a.order === 'number' ? a.order : Number.POSITIVE_INFINITY;
          const bOrd = typeof b.order === 'number' ? b.order : Number.POSITIVE_INFINITY;
          if (aOrd !== bOrd) return aOrd - bOrd;
          if (a.target_date && b.target_date) return a.target_date.localeCompare(b.target_date);
          if (a.target_date) return -1;
          if (b.target_date) return 1;
          return a.created_at.localeCompare(b.created_at);
        }),
    [releases]
  );

  const deployedReleases = useMemo(
    () => releases.filter((r) => r.status === 'DEPLOYED_PROD'),
    [releases]
  );

  const prodTaskIds = useMemo(() => {
    const ids = new Set<string>();
    for (const rel of deployedReleases) {
      for (const t of rel.tasks) {
        ids.add(t.id);
      }
    }
    return ids;
  }, [deployedReleases]);

  const selectedRelease = useMemo(
    () => activeReleases.find((r) => r.id === selectedReleaseId) || null,
    [activeReleases, selectedReleaseId]
  );

  const targetApplicationId = selectedRelease?.application_id ?? applicationId ?? primaryApplicationId;
  const selectedApplicationTasks = applicationId ? projectTasks : applicationTasks[targetApplicationId ?? ''];
  const releaseContextTasks = useMemo(
    () => Array.from(new Map([...projectTasks, ...(selectedApplicationTasks ?? [])].map((task) => [task.id, task])).values()),
    [projectTasks, selectedApplicationTasks]
  );

  const releaseTaskLookup = useMemo(
    () => new Map(releaseContextTasks.map((task) => [task.id, task])),
    [releaseContextTasks]
  );

  const eligibleReleaseTasks = useMemo(() => {
    if (!selectedRelease) return projectTasks;
    // Der Anwendungsfilter umfasst explizite Ziel-Anwendungen und Tasks ihrer Hauptprojekte.
    return selectedRelease.application_id ? selectedApplicationTasks ?? [] : releaseContextTasks.filter((task) =>
      task.application_id
        ? task.application_id === targetApplicationId
        : task.project_id === selectedRelease.project_id
    );
  }, [selectedRelease, projectTasks, selectedApplicationTasks, releaseContextTasks, targetApplicationId]);

  const releaseTaskCandidates = useMemo(() => {
    if (!selectedRelease) return eligibleReleaseTasks;
    const existingIds = new Set(selectedRelease.tasks.map((task) => task.id));
    const existingTasks = releaseContextTasks.filter((task) => existingIds.has(task.id));
    return Array.from(new Map([...eligibleReleaseTasks, ...existingTasks].map((task) => [task.id, task])).values());
  }, [selectedRelease, eligibleReleaseTasks, releaseContextTasks]);

  const visibleProjectTasks = useMemo(() => {
    const base =
      showReleasedTasks || !selectedRelease
        ? releaseTaskCandidates
        : releaseTaskCandidates.filter((t) => assignedTaskIds.includes(t.id) || !prodTaskIds.has(t.id));

    const q = taskSearch.trim().toLowerCase();
    return base
      .filter((t) => {
        if (
          onlyReadyOrAssigned &&
          !assignedTaskIds.includes(t.id) &&
          t.status !== 'APPROVED' &&
          t.status !== 'DONE'
        ) {
          return false;
        }
        if (!q) return true;
        const key = (t.task_key || (t.task_number ? `TW-${t.task_number}` : '')).toLowerCase();
        return (
          key.includes(q) ||
          t.title.toLowerCase().includes(q) ||
          (t.thread_key || '').toLowerCase().includes(q) ||
          (t.thread_title || '').toLowerCase().includes(q)
        );
      })
      .sort((a, b) => {
        const aAssigned = assignedTaskIds.includes(a.id) ? 0 : 1;
        const bAssigned = assignedTaskIds.includes(b.id) ? 0 : 1;
        if (aAssigned !== bAssigned) return aAssigned - bAssigned;
        const statusOrder: Record<string, number> = {
          APPROVED: 0,
          DONE: 1,
          CLOSED: 1,
          REVIEW: 2,
          IN_PROGRESS: 3,
          REFINEMENT: 4,
          TODO: 5,
          BLOCKED: 6,
          WONT_DO: 7,
        };
        const diff = (statusOrder[a.status] ?? 9) - (statusOrder[b.status] ?? 9);
        if (diff !== 0) return diff;
        return (b.task_number ?? 0) - (a.task_number ?? 0);
      });
  }, [releaseTaskCandidates, showReleasedTasks, selectedRelease, assignedTaskIds, prodTaskIds, taskSearch, onlyReadyOrAssigned]);

  const groupedProjectTasks = useMemo(() => {
    if (!groupByThread) {
      return [{ key: '__ALL__', label: 'Alle Tasks', threadKey: '', tasks: visibleProjectTasks }];
    }
    const groups = new Map<string, { key: string; label: string; threadKey: string; tasks: Task[] }>();
    for (const t of visibleProjectTasks) {
      const key = t.thread_id || '__NONE__';
      const existing = groups.get(key);
      if (existing) {
        existing.tasks.push(t);
      } else {
        groups.set(key, {
          key,
          label: t.thread_title || 'Ohne Feature-Thread',
          threadKey: t.thread_key || '',
          tasks: [t],
        });
      }
    }
    return Array.from(groups.values());
  }, [visibleProjectTasks, groupByThread]);

  const toggleThreadTasks = (tasksInThread: Task[]) => {
    const ids = tasksInThread.map((t) => t.id);
    const allSelected = ids.every((id) => assignedTaskIds.includes(id));
    setAssignedTaskIds((prev) =>
      allSelected ? prev.filter((id) => !ids.includes(id)) : Array.from(new Set([...prev, ...ids]))
    );
  };

  const handleCopyFullChangelog = async () => {
    const md = deployedReleases
      .map((rel) => {
        const header = `## ${rel.version} – ${rel.title}${rel.target_date ? ` (${rel.target_date})` : ''}`;
        const notes = rel.release_notes_user ? `\n${rel.release_notes_user.trim()}\n` : '';
        const taskLines =
          rel.tasks.length > 0
            ? `\n**Enthaltene Tasks (${rel.tasks.length}):**\n${rel.tasks.map((t) => `- ${t.task_key ? `${t.task_key}: ` : ''}${t.title}`).join('\n')}`
            : '';
        return `${header}${notes}${taskLines}`;
      })
      .join('\n\n---\n\n');
    await navigator.clipboard.writeText(md);
    setChangelogCopied(true);
    setTimeout(() => setChangelogCopied(false), 2000);
  };

  const loadData = useCallback(async () => {
    if (!ownerId) return false;
    const requestId = ++loadRequest.current;
    setLoading(true);
    try {
      const [rels, tasks, semver] = await Promise.all([
        applicationId ? api.getApplicationReleases(applicationId) : api.getProjectReleases(ownerId),
        api.getTasks(applicationId ? { application_id: applicationId } : { project_id: ownerId }),
        applicationId ? Promise.resolve(null) : api.getReleaseSemverPreview(ownerId).catch(() => null),
      ]);
      if (requestId !== loadRequest.current) return false;
      const releaseApplicationIds = applicationId ? [] : Array.from(new Set(
        rels.flatMap((release) => {
          const targetId = release.application_id ?? primaryApplicationId;
          return targetId && release.status !== 'DEPLOYED_PROD' ? [targetId] : [];
        })
      ));
      const appTasks = await Promise.all(releaseApplicationIds.map(async (id) =>
        [id, await api.getTasks({ application_id: id })] as const
      ));
      if (requestId !== loadRequest.current) return false;
      setReleases(rels);
      setProjectTasks(tasks);
      setApplicationTasks(Object.fromEntries(appTasks));
      setSemverPreview(semver);
      const activeOnly = rels.filter((r) => r.status !== 'DEPLOYED_PROD');
      setSelectedReleaseId((previous) =>
        activeOnly.some((r) => r.id === previous) ? previous : activeOnly[0]?.id ?? null
      );
      return true;
    } catch (err: unknown) {
      if (requestId === loadRequest.current) {
        setFeedback(`Fehler beim Laden: ${err instanceof Error ? err.message : String(err)}`);
      }
      return false;
    } finally {
      if (requestId === loadRequest.current) setLoading(false);
    }
  }, [ownerId, applicationId, primaryApplicationId]);

  useEffect(() => {
    if (visible) {
      setFeedback(null);
      setReleases([]);
      setProjectTasks([]);
      setApplicationTasks({});
      setSelectedReleaseId(initialReleaseId ?? null);
      setTaskSearch('');
      setActiveTab(planningTask && !applicationId ? 'planning' : 'active');
      setHistoryDetailId(initialReleaseId ?? null);
      setEditRelease(null);
      setDeleteTarget(null);
      void loadData();
    }
    return () => { loadRequest.current += 1; };
  }, [visible, loadData, initialReleaseId, planningTask?.id, applicationId]);

  const historyDetail = deployedReleases.find((release) => release.id === historyDetailId) ?? null;

  useEffect(() => {
    if (historyDetail) setActiveTab('history');
  }, [historyDetail?.id]);

  useEffect(() => {
    if (selectedRelease) {
      setAssignedTaskIds(selectedRelease.tasks.map((t) => t.id));
      setNotesDraft(selectedRelease.release_notes_user || '');
      setStructureDraft(selectedRelease.target_structure || '');
    } else {
      setAssignedTaskIds([]);
      setNotesDraft('');
      setStructureDraft('');
    }
  }, [selectedRelease]);

  const handleSelectBaseRelease = (releaseId: string | null) => {
    setBaseReleaseId(releaseId);
    if (!releaseId) return;
    const base = releases.find((r) => r.id === releaseId);
    if (!base) return;
    if (!newTitle.trim()) {
      setNewTitle(base.title);
    }
    if (!newVersion.trim()) {
      const m = base.version.match(/^(v?\d+\.\d+\.)(\d+)(.*)$/i);
      if (m) {
        setNewVersion(`${m[1]}${Number(m[2]) + 1}${m[3]}`);
      }
    }
  };

  const handleCreateRelease = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!project || !newTitle.trim()) return;
    setBusy(true);
    setFeedback(null);
    try {
      const baseRel = baseReleaseId ? releases.find((r) => r.id === baseReleaseId) || null : null;
      if (baseReleaseId && !baseRel) {
        throw new Error('Das ausgewählte Basis-Release ist nicht mehr verfügbar.');
      }
      const created = await api.createProjectRelease(project.id, {
        version: newVersion.trim(),
        title: newTitle.trim(),
        order: newOrder,
        target_date: toIsoDateString(newTargetDate),
        ...(baseRel && {
          task_ids: baseRel.tasks.map((t) => t.id),
          release_notes_user: baseRel.release_notes_user?.trim() ? baseRel.release_notes_user : '',
        }),
      });
      if (baseRel) {
        setFeedback(`Release ${created.version} angelegt und aus ${baseRel.version} vorbefüllt.`);
      }
      setNewVersion('');
      setNewTitle('');
      setNewOrder(null);
      setNewTargetDate(getTomorrowDate());
      setBaseReleaseId(null);
      setSelectedReleaseId(created.id);
      await loadData();
      onUpdated?.();
    } catch (err: unknown) {
      setFeedback(`Fehler beim Anlegen: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleAssignVersion = async (bumpType: 'PATCH' | 'MINOR' | 'MAJOR') => {
    if (!project || !selectedRelease) return;
    setBusy(true);
    setFeedback(null);
    try {
      const updated = await api.assignReleaseVersion(project.id, selectedRelease.id, {
        bump_type: bumpType,
      });
      setFeedback(`Releasenummer nach SemVer (${bumpType}) auf ${updated.version} festgelegt.`);
      await loadData();
      onUpdated?.();
    } catch (err: unknown) {
      setFeedback(`Fehler bei Versionsvergabe: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const toggleTask = (taskId: string) => {
    setAssignedTaskIds((prev) =>
      prev.includes(taskId) ? prev.filter((id) => id !== taskId) : [...prev, taskId]
    );
  };

  const handleSaveTasks = async () => {
    if (!ownerId || !selectedRelease) return;
    setBusy(true);
    setFeedback(null);
    try {
      const result = await assignTasks(ownerId, selectedRelease.id, assignedTaskIds, 'replace');
      setReleases((previous) => previous.map((release) => release.id === result.id ? result : release));
      const refreshed = await loadData();
      onUpdated?.();
      const parts = [
        result.added_task_keys.length ? `Hinzugefügt: ${result.added_task_keys.join(', ')}` : '',
        result.removed_task_keys.length ? `Gelöst: ${result.removed_task_keys.join(', ')}` : '',
      ].filter(Boolean);
      notify.success(parts.length ? parts.join(' · ') : 'Keine Änderung an der Zuordnung.', 'Tasks zugeordnet');
      if (refreshed) setFeedback('Task-Zuordnung für das Release gespeichert.');
    } catch (err: unknown) {
      setFeedback(`Fehler: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleGenerateNotes = async () => {
    if (!ownerId || !selectedRelease) return;
    setBusy(true);
    setFeedback(null);
    try {
      const updated = await generateNotes(ownerId, selectedRelease.id);
      setReleases((previous) => previous.map((release) => release.id === updated.id ? updated : release));
      setNotesDraft(updated.release_notes_user);
      const refreshed = await loadData();
      onUpdated?.();
      if (refreshed) setFeedback('Enduser-Änderungsbericht als Vorschlag erstellt.');
    } catch (err: unknown) {
      setFeedback(`Fehler: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleSaveNotes = async () => {
    if (!ownerId || !selectedRelease) return;
    setBusy(true);
    setFeedback(null);
    try {
      const updated = await updateRelease(ownerId, selectedRelease.id, {
        release_notes_user: notesDraft,
      });
      setReleases((previous) => previous.map((release) => release.id === updated.id ? updated : release));
      const refreshed = await loadData();
      onUpdated?.();
      if (refreshed) setFeedback('Änderungsbericht gespeichert.');
    } catch (err: unknown) {
      setFeedback(`Fehler: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const openMetadata = (release: ProjectRelease) => {
    setMetadata({
      title: release.title,
      order: release.order ?? null,
      target_date: release.target_date ?? null,
      goal: release.goal ?? '',
      constraints: release.constraints ?? '',
      target_date_kind: release.target_date_kind ?? 'FIXED',
      release_kind: release.release_kind ?? 'FEATURE',
      target_branch: release.target_branch ?? 'main',
      git_tag: release.git_tag ?? '',
    });
    setEditError(null);
    setEditRelease(release);
  };

  const handleSaveMetadata = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!ownerId || !editRelease || !metadata.title?.trim()) return;
    setBusy(true);
    setEditError(null);
    setFeedback(null);
    try {
      const updated = await updateRelease(ownerId, editRelease.id, { ...metadata, title: metadata.title.trim() });
      setReleases((previous) => previous.map((release) => release.id === updated.id ? updated : release));
      setEditRelease(null);
      const refreshed = await loadData();
      onUpdated?.();
      if (refreshed) setFeedback('Release-Metadaten gespeichert.');
    } catch (err: unknown) {
      setEditError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async () => {
    if (!ownerId || !deleteTarget || deleteTarget.delete_block_reason) return;
    setBusy(true);
    setFeedback(null);
    try {
      await deleteRelease(ownerId, deleteTarget.id);
      setReleases((previous) => previous.filter((release) => release.id !== deleteTarget.id));
      setSelectedReleaseId(null);
      setHistoryDetailId(null);
      setDeleteTarget(null);
      const refreshed = await loadData();
      onUpdated?.();
      if (refreshed) setFeedback('Release gelöscht.');
    } catch (err: unknown) {
      setDeleteTarget(null);
      setFeedback(`Fehler beim Löschen: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const releaseDeleteReason = (release: ProjectRelease) => release.delete_block_reason ||
    (release.status === 'DEPLOYED_TEST' || release.status === 'DEPLOYED_PROD' ? 'Dieses Release wurde bereits ausgerollt.' : '');

  const releaseActions = (release: ProjectRelease) => (
    <div className="flex flex-wrap align-items-center gap-2">
      <Button label="Release bearbeiten" icon="pi pi-pencil" size="small" outlined
        disabled={busy} onClick={() => openMetadata(release)} />
      <Button label="Release löschen" icon="pi pi-trash" size="small" severity="danger" outlined
        disabled={busy || Boolean(releaseDeleteReason(release))} onClick={() => setDeleteTarget(release)} />
      {releaseDeleteReason(release) && <span className="text-sm text-600">{releaseDeleteReason(release)}</span>}
    </div>
  );

  const handleSaveDiagram = async (code: string): Promise<boolean> => {
    if (!ownerId || !selectedRelease) return false;
    setBusy(true);
    setFeedback(null);
    try {
      const updated = await updateRelease(ownerId, selectedRelease.id, { process_diagram: code });
      if (updated?.id) {
        setReleases((previous) => previous.map((release) => release.id === updated.id ? updated : release));
      }
      const refreshed = await loadData();
      onUpdated?.();
      if (refreshed) {
        setFeedback(code ? 'Prozessdiagramm gespeichert.' : 'Das Prozessdiagramm entsteht wieder automatisch aus den Tasks.');
      }
      return true;
    } catch (err: unknown) {
      setFeedback(`Fehler: ${err instanceof Error ? err.message : String(err)}`);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const handleSaveStructure = async () => {
    if (!ownerId || !selectedRelease) return;
    setBusy(true);
    setFeedback(null);
    try {
      await updateRelease(ownerId, selectedRelease.id, {
        target_structure: structureDraft.trim(),
      });
      await loadData();
      onUpdated?.();
      setFeedback('Ziel-Struktur gespeichert.');
    } catch (err: unknown) {
      setFeedback(`Fehler: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleCopyNotes = () => {
    if (!notesDraft) return;
    navigator.clipboard.writeText(notesDraft);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const handleExportHtml = () => {
    if (!ownerId || !selectedRelease || !notesDraft.trim()) return;
    const html = buildStandaloneReleaseNotesHtml({
      projectName: planningApplication?.name ?? project?.name ?? '',
      version: selectedRelease.version,
      releaseTitle: selectedRelease.title,
      markdown: notesDraft,
    });
    const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    const safeVersion = selectedRelease.version.replace(/[^a-zA-Z0-9._-]/g, '_');
    link.href = url;
    link.download = `Release-Notes-${safeVersion}.html`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  const handlePrintPdf = () => {
    if (!ownerId || !selectedRelease || !notesDraft.trim()) return;
    const html = buildStandaloneReleaseNotesHtml({
      projectName: planningApplication?.name ?? project?.name ?? '',
      version: selectedRelease.version,
      releaseTitle: selectedRelease.title,
      markdown: notesDraft,
    });
    const win = window.open('', '_blank', 'width=900,height=720');
    if (!win) return;
    win.document.open();
    win.document.write(html);
    win.document.close();
    win.focus();
    setTimeout(() => win.print(), 250);
  };

  if (!project && !planningApplication) return null;

  const progressPercent =
    selectedRelease && selectedRelease.tasks_total > 0
      ? Math.round((selectedRelease.tasks_merged / selectedRelease.tasks_total) * 100)
      : 0;

  return (
    <Dialog
      header={
        <div className="flex align-items-center gap-2">
          <i className="pi pi-box text-primary text-xl" />
          <span>{planningApplication
            ? `Releaseplan: ${planningApplication.name}`
            : `Releaseplan & PO-Stage-Freigabe: ${project?.name}`}</span>
        </div>
      }
      visible={visible}
      onHide={() => !busy && onHide()}
      closable={!busy}
      style={{ width: '92vw', maxWidth: '1050px' }}
      modal
      draggable={false}
    >
      <div className="flex flex-column gap-4 pt-2">
        {feedback && (
          <div className="p-2 border-round surface-100 text-sm text-800 border-left-3 border-primary">
            {feedback}
          </div>
        )}

        {planningTask && (
          <section aria-label="Task-Vorauswahl" className="flex flex-column gap-2 surface-100 border-round p-3">
            <label className="flex align-items-center gap-2">
              <Checkbox checked={planningSelected} onChange={(e) => setPlanningSelected(Boolean(e.checked))} />
              <span>{[planningTask.task_key, planningTask.title].filter(Boolean).join(' · ')}</span>
            </label>
            <p className="m-0 text-sm">
              {planningApplication
                ? 'Ungespeicherte Vorauswahl. Die KI-Planungssitzung gibt es bisher nur am Projekt-Releaseplan.'
                : 'Ungespeicherte Vorauswahl. Im Reiter „Planungssitzung“ kannst du diesen Task mit der KI einplanen.'}
            </p>
          </section>
        )}

        {/* Tabs: Aktive Planung vs. Release-Historie */}
        <div className="flex flex-wrap align-items-center justify-content-between gap-2 border-bottom-1 surface-border pb-2">
          <div className="flex gap-2">
            <Button
              type="button"
              size="small"
              text={activeTab !== 'active'}
              outlined={activeTab === 'active'}
              icon="pi pi-box"
              label={`Aktive Planung (${activeReleases.length})`}
              onClick={() => setActiveTab('active')}
            />
            <Button
              type="button"
              size="small"
              text={activeTab !== 'history'}
              outlined={activeTab === 'history'}
              severity={activeTab === 'history' ? undefined : 'secondary'}
              icon="pi pi-history"
              label={`Release-Historie (${deployedReleases.length})`}
              onClick={() => setActiveTab('history')}
            />
            {projectContext && <Button
              type="button"
              size="small"
              text={activeTab !== 'planning'}
              outlined={activeTab === 'planning'}
              severity={activeTab === 'planning' ? undefined : 'secondary'}
              icon="pi pi-comments"
              label="Planungssitzung"
              onClick={() => setActiveTab('planning')}
            />}
          </div>
          {activeTab === 'active' && projectContext && (
            <HotfixReleaseButton
              projectId={project.id}
              onFeedback={setFeedback}
              onCreated={async (releaseId) => {
                setSelectedReleaseId(releaseId);
                await loadData();
                onUpdated?.();
              }}
            />
          )}
          {activeTab === 'history' && deployedReleases.length > 0 && (
            <Button
              type="button"
              size="small"
              outlined
              icon={changelogCopied ? 'pi pi-check' : 'pi pi-copy'}
              label={changelogCopied ? 'Changelog kopiert!' : 'Gesamt-Changelog kopieren'}
              onClick={handleCopyFullChangelog}
            />
          )}
        </div>

        {activeTab === 'planning' && projectContext ? (
          <PlanningSessionPanel
            projectId={project.id}
            tasks={projectTasks}
            preselectedTask={planningTask && planningSelected ? planningTask : undefined}
            onConfirmed={async () => {
              await loadData();
              onUpdated?.();
            }}
          />
        ) : activeTab === 'history' ? (
          <div className="flex flex-column gap-3" style={{ maxHeight: '520px', overflowY: 'auto' }}>
            {deployedReleases.length === 0 ? (
              <div className="text-sm text-500 py-4 text-center">
                Noch keine Releases auf Produktion ausgerollt.
              </div>
            ) : (
              deployedReleases.map((rel) => (
                <div
                  key={rel.id}
                  className="bg-white border-1 surface-border border-round p-3 flex flex-column gap-2"
                >
                  <div className="flex flex-wrap align-items-center justify-content-between gap-2">
                    <div className="flex align-items-center gap-2">
                      <span className="font-mono font-bold text-sm text-900">{rel.version}</span>
                      <span className="font-semibold text-sm text-800">{rel.title}</span>
                      <Tag value="Auf Prod deployed" severity="success" className="text-xs" />
                    </div>
                    <div className="flex align-items-center gap-2 text-xs text-500">
                      <span>
                        {rel.target_date ? `Zieldatum: ${rel.target_date} · ` : ''}
                        {rel.tasks_total} Task(s)
                      </span>
                      <Button
                        type="button"
                        size="small"
                        text
                        icon="pi pi-eye"
                        label="Details"
                        aria-label={`Details zu Release ${rel.version}`}
                        onClick={() => setHistoryDetailId(rel.id)}
                      />
                    </div>
                  </div>
                  {rel.release_notes_user && (
                    <div className="text-xs text-700 bg-gray-50 border-round p-2 white-space-pre-line">
                      {rel.release_notes_user}
                    </div>
                  )}
                  {rel.tasks.length > 0 && (
                    <div className="flex flex-wrap gap-1">
                      {rel.tasks.map((t) => (
                        <Tag key={t.id} value={t.title} severity="secondary" className="text-xs" />
                      ))}
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
        ) : (
          <>
        {/* Neues Release anlegen */}
        {projectContext && <form onSubmit={handleCreateRelease} className="surface-50 p-3 border-round border-1 surface-border">
          <div className="text-xs font-bold uppercase text-500 mb-2">Neues Release-Paket planen</div>
          <div className="flex flex-wrap gap-2 align-items-center">
            <InputText
              value={newVersion}
              onChange={(e) => setNewVersion(e.target.value)}
              placeholder="Version (leer = Entwurf)"
              className="p-inputtext-sm"
              style={{ width: '175px' }}
              title="Optional – kann nach der Task-Zuordnung per SemVer (Patch/Minor/Major) vergeben werden"
            />
            <InputText
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              placeholder="Release-Titel (z. B. November-Update)"
              className="p-inputtext-sm flex-1"
              style={{ minWidth: '220px' }}
              required
            />
            <InputNumber
              value={newOrder}
              onValueChange={(e) => setNewOrder(e.value ?? null)}
              min={0}
              max={10000}
              placeholder="Reihenfolge"
              inputClassName="p-inputtext-sm"
              style={{ width: '120px' }}
              inputStyle={{ width: '120px' }}
              title="Optionale feste Release-Reihenfolge (kleinere Zahl = früheres Release)"
            />
            <Calendar
              value={newTargetDate}
              onChange={(e) => setNewTargetDate((e.value as Date | null) ?? null)}
              minDate={getTomorrowDate()}
              dateFormat="dd.mm.yy"
              showIcon
              placeholder="Zieldatum"
              inputClassName="p-inputtext-sm"
            />
            <Button
              type="submit"
              label="Release anlegen"
              icon="pi pi-plus"
              size="small"
              loading={busy}
            />
          </div>
          {releases.length > 0 && (
            <div className="flex flex-wrap align-items-center gap-2 mt-2 pt-2 border-top-1 surface-border text-xs">
              <span className="text-600 font-medium">
                <i className="pi pi-copy mr-1 text-purple-600" />
                Basis-Release zum Vorbefüllen (optional):
              </span>
              <Dropdown
                value={baseReleaseId}
                options={releases.map((r) => ({
                  label: `${r.version} · ${r.title} (${r.tasks_total} Tasks)`,
                  value: r.id,
                }))}
                onChange={(e) => handleSelectBaseRelease(e.value ?? null)}
                placeholder="Keins (leer starten)"
                showClear
                filter
                className="p-inputtext-sm"
                style={{ minWidth: '260px' }}
              />
            </div>
          )}
        </form>}

        {/* Release-Auswahl (nur aktive Releases) */}
        {loading ? (
          <div className="text-sm text-500 py-3">Lade Releaseplan...</div>
        ) : activeReleases.length === 0 ? (
          <div className="text-sm text-500 py-3">
            Aktuell kein offenes Release geplant. {projectContext ? 'Lege oben ein neues Release an oder wechsle in die ' : 'Wechsle in die '}
            <strong>Release-Historie ({deployedReleases.length})</strong>.
          </div>
        ) : (
          <>
            {/* Zeitliche Abfolge der geplanten Releases (Timeline) */}
            <div className="flex flex-column gap-2">
              <div className="text-xs font-bold uppercase text-500 flex align-items-center gap-2">
                <i className="pi pi-calendar text-purple-600" />
                <span>Zeitliche Abfolge der geplanten Releases</span>
              </div>
              <div className="flex flex-wrap gap-2 align-items-stretch">
                {activeReleases.map((rel, idx) => {
                  const badge = STATUS_BADGE[rel.status] || { label: rel.status, severity: 'secondary' as const };
                  const isSelected = rel.id === selectedReleaseId;
                  const isDraft = /^DRAFT-/i.test(rel.version);
                  const dateLabel = rel.target_date
                    ? new Date(`${rel.target_date}T00:00:00`).toLocaleDateString('de-DE')
                    : 'Ohne Zieldatum';
                  return (
                    <button
                      key={rel.id}
                      type="button"
                      disabled={busy}
                      onClick={() => setSelectedReleaseId(rel.id)}
                      className={`p-2 border-round border-1 cursor-pointer text-left flex flex-column gap-1 ${
                        isSelected ? 'border-primary bg-purple-50 font-semibold' : 'surface-border surface-0'
                      }`}
                      style={{ minWidth: '210px' }}
                    >
                      <div className="flex align-items-center justify-content-between gap-2 w-full text-xs text-500">
                        <span className="font-bold text-purple-700">
                          #{idx + 1}
                          {typeof rel.order === 'number' ? ` (Pos. ${rel.order})` : ''} · {dateLabel}
                        </span>
                        <span>{rel.tasks_total} Tasks</span>
                      </div>
                      <div className="flex align-items-center gap-2">
                        <Tag
                          value={isDraft ? `Entwurf (${rel.version})` : rel.version}
                          severity={isDraft ? 'warning' : 'info'}
                          className="font-mono text-xs"
                        />
                        <span className="text-sm text-900">{rel.title}</span>
                      </div>
                      <Tag value={badge.label} severity={badge.severity} className="text-xs align-self-start" />
                    </button>
                  );
                })}
              </div>
            </div>

            {selectedRelease && releaseActions(selectedRelease)}

            {selectedRelease && semverPreview && selectedRelease.status !== 'DEPLOYED_PROD' && (
              <div className="surface-50 p-2 border-round border-1 surface-border flex flex-wrap align-items-center justify-content-between gap-2 text-xs">
                <div className="flex flex-column gap-1">
                  <span className="font-bold text-800">
                    <i className="pi pi-tag mr-1 text-purple-600" />
                    Releasenummer nach zentraler SemVer-Vorgabe vergeben
                    <span className="font-normal text-500 ml-2">
                      (bisher höchstes Release: <code className="font-mono">{semverPreview.current_highest}</code>)
                    </span>
                  </span>
                  <span className="text-600">
                    <strong>Patch</strong> = Bugfix/Hotfix · <strong>Minor</strong> = neues Feature (abwärtskompatibel) · <strong>Major</strong> = Breaking Change / Architekturumbau
                  </span>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="secondary"
                    label={`Patch → ${semverPreview.next_patch}`}
                    onClick={() => handleAssignVersion('PATCH')}
                    loading={busy}
                  />
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="info"
                    label={`Minor → ${semverPreview.next_minor}`}
                    onClick={() => handleAssignVersion('MINOR')}
                    loading={busy}
                  />
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="warning"
                    label={`Major → ${semverPreview.next_major}`}
                    onClick={() => handleAssignVersion('MAJOR')}
                    loading={busy}
                  />
                </div>
              </div>
            )}

            {selectedRelease && (
              <div className="grid">
                {/* Linke Spalte: Tasks bündeln */}
                <div className="col-12 md:col-5 flex flex-column gap-2">
                  <div className="surface-card p-3 border-round border-1 surface-border flex flex-column gap-2">
                    <div className="flex justify-content-between align-items-center flex-wrap gap-2">
                      <span className="font-bold text-sm">
                        Tasks im Release ({selectedRelease.tasks_merged}/{selectedRelease.tasks_total} gemergt)
                      </span>
                      <Button
                        label="Zuordnung speichern"
                        icon="pi pi-save"
                        size="small"
                        onClick={handleSaveTasks}
                        loading={busy}
                      />
                    </div>
                    <ProgressBar value={progressPercent} showValue={false} style={{ height: '6px' }} />

                    <div className="flex flex-column gap-1">
                      <label htmlFor="release-target-structure" className="text-xs font-semibold text-700">
                        Ziel-Struktur (optional)
                      </label>
                      <InputTextarea
                        id="release-target-structure"
                        value={structureDraft}
                        onChange={(e) => setStructureDraft(e.target.value)}
                        rows={3}
                        autoResize
                        maxLength={6000}
                        className="w-full text-sm"
                        placeholder="z. B. Backend unter backend/apps/…, Katalog wiederverwenden statt kopieren"
                      />
                      <div className="flex align-items-center justify-content-between gap-2">
                        <small className="text-600">
                          Geht in den Prompt jedes Tasks dieses Releases, der aus keinem Konzept mit eigener
                          Ziel-Struktur stammt.
                        </small>
                        <Button
                          type="button"
                          size="small"
                          outlined
                          icon="pi pi-check"
                          label="Speichern"
                          onClick={handleSaveStructure}
                          loading={busy}
                          disabled={structureDraft.trim() === (selectedRelease.target_structure || '').trim()}
                        />
                      </div>
                    </div>

                    <div className="flex flex-column gap-2 pt-1">
                      <InputText
                        value={taskSearch}
                        onChange={(e) => setTaskSearch(e.target.value)}
                        placeholder="Suche (TW-Nr., Titel, Thread)..."
                        className="w-full p-inputtext-sm"
                      />
                      <div className="flex flex-wrap align-items-center justify-content-between gap-2 text-xs text-600">
                        <label className="flex align-items-center gap-1.5 cursor-pointer">
                          <Checkbox
                            checked={groupByThread}
                            onChange={(e) => setGroupByThread(Boolean(e.checked))}
                          />
                          <span>Nach Thread gruppiert</span>
                        </label>
                        <label className="flex align-items-center gap-1.5 cursor-pointer">
                          <Checkbox
                            checked={onlyReadyOrAssigned}
                            onChange={(e) => setOnlyReadyOrAssigned(Boolean(e.checked))}
                          />
                          <span>Nur Bereit / Zugeordnet</span>
                        </label>
                      </div>
                      <label className="flex align-items-center gap-2 text-xs text-600 cursor-pointer">
                        <Checkbox
                          checked={showReleasedTasks}
                          onChange={(e) => setShowReleasedTasks(Boolean(e.checked))}
                        />
                        <span>Auch bereits auf Prod ausgelieferte Tasks anzeigen</span>
                      </label>
                    </div>

                    <div className="flex flex-column gap-2 mt-1" style={{ maxHeight: '360px', overflowY: 'auto' }}>
                      {visibleProjectTasks.length === 0 ? (
                        <span className="text-xs text-500">Keine passenden Tasks vorhanden.</span>
                      ) : (
                        groupedProjectTasks.map((group) => {
                          const groupSelectedCount = group.tasks.filter((t) =>
                            assignedTaskIds.includes(t.id)
                          ).length;
                          const allGroupSelected =
                            group.tasks.length > 0 && groupSelectedCount === group.tasks.length;
                          return (
                            <div key={group.key} className="flex flex-column gap-1">
                              {groupByThread && (
                                <div className="flex align-items-center justify-content-between gap-2 px-2 py-1 border-round bg-gray-100 border-1 surface-border text-xs">
                                  <div className="flex align-items-center gap-1.5 min-w-0">
                                    <i className="pi pi-sitemap text-purple-600 text-xs" />
                                    {group.threadKey && (
                                      <Tag
                                        value={group.threadKey}
                                        severity="info"
                                        className="font-mono text-xs"
                                      />
                                    )}
                                    <span className="font-semibold text-800 white-space-nowrap overflow-hidden text-overflow-ellipsis">
                                      {group.label}
                                    </span>
                                    <span className="text-500 flex-shrink-0">
                                      ({groupSelectedCount}/{group.tasks.length})
                                    </span>
                                  </div>
                                  <Button
                                    type="button"
                                    text
                                    size="small"
                                    label={allGroupSelected ? 'Keine' : 'Alle'}
                                    className="py-0 px-1 text-xs flex-shrink-0"
                                    onClick={() => toggleThreadTasks(group.tasks)}
                                  />
                                </div>
                              )}
                              {group.tasks.map((t) => {
                                const checked = assignedTaskIds.includes(t.id);
                                const taskKey = t.task_key || (t.task_number ? `TW-${t.task_number}` : '');
                                const openMissingLinks = (t.links || []).filter(
                                  (ln) =>
                                    ln.related_task_status !== 'DONE' &&
                                    ln.related_task_status !== 'APPROVED' &&
                                    !assignedTaskIds.includes(ln.related_task_id)
                                );
                                return (
                                  <label
                                    key={t.id}
                                    className={`flex align-items-start gap-2 p-2 border-round border-1 cursor-pointer text-sm ${
                                      checked
                                        ? 'bg-purple-50 border-purple-300'
                                        : 'surface-50 surface-border'
                                    }`}
                                  >
                                    <Checkbox
                                      checked={checked}
                                      onChange={() => toggleTask(t.id)}
                                    />
                                    <div className="flex flex-column gap-1 flex-1 min-w-0">
                                      <div className="flex align-items-center gap-1.5 flex-wrap">
                                        {taskKey && (
                                          <Tag
                                            value={taskKey}
                                            severity="secondary"
                                            className="font-mono text-xs"
                                          />
                                        )}
                                        <span className="font-medium text-800">{t.title}</span>
                                      </div>
                                      <div className="flex flex-wrap gap-1 align-items-center">
                                        <Tag
                                          value={t.status}
                                          severity={taskStatusSeverity(t.status)}
                                          className="text-xs"
                                        />
                                        {!groupByThread && t.thread_key && (
                                          <Tag
                                            value={`${t.thread_key}${t.thread_title ? ` · ${t.thread_title}` : ''}`}
                                            severity="info"
                                            className="text-xs"
                                          />
                                        )}
                                        {t.forgejo_pr_merged && (
                                          <Tag value="PR gemergt" severity="success" className="text-xs" />
                                        )}
                                        {t.release_version && t.release_id !== selectedRelease.id && (
                                          <Tag value={`in ${t.release_version}`} severity="warning" className="text-xs" />
                                        )}
                                        {(t.links || []).slice(0, 2).map((ln) => (
                                          <Tag
                                            key={ln.id}
                                            value={`${ln.relation_label}: ${ln.related_task_title.slice(0, 22)}${ln.related_task_title.length > 22 ? '…' : ''}`}
                                            severity={
                                              ln.link_type === 'BLOCKS' ? 'warning' : 'secondary'
                                            }
                                            className="text-xs"
                                          />
                                        ))}
                                        {(t.links?.length ?? 0) > 2 && (
                                          <span className="text-xs text-500">
                                            +{(t.links?.length ?? 0) - 2}
                                          </span>
                                        )}
                                      </div>
                                      {checked && openMissingLinks.length > 0 && (
                                        <div className="text-xs text-orange-800">
                                          ⏳ {openMissingLinks.length} verknüpfte(r) Task(s) noch offen / nicht im Release
                                        </div>
                                      )}
                                    </div>
                                  </label>
                                );
                              })}
                            </div>
                          );
                        })
                      )}
                    </div>
                  </div>

                  {/* TW-340: Globale Umsetzungsreihenfolge im Release */}
                  <div className="surface-card p-3 border-round border-1 surface-border flex flex-column gap-2">
                    <span className="font-bold text-sm">Umsetzungsreihenfolge ({selectedRelease.tasks.length})</span>
                    <ReleaseTaskOrderList
                      release={selectedRelease}
                      ownerId={ownerId ?? ''}
                      isApplication={Boolean(applicationId)}
                      taskLookup={releaseTaskLookup}
                      disabled={busy || loading}
                      onReload={() => void loadData()}
                      onSaved={(updated) => {
                        setReleases((previous) => previous.map((release) => release.id === updated.id ? updated : release));
                        onUpdated?.();
                      }}
                    />
                  </div>

                  {/* TW-349: Release-Automatiklauf direkt im Releaseplan bedienen (Deployments bleiben eigene PO-Aktionen) */}
                  <ReleaseAutomationPanel
                    key={selectedRelease.id}
                    releaseId={selectedRelease.id}
                    onChanged={() => {
                      void loadData();
                      onUpdated?.();
                    }}
                  />
                </div>

                {/* Rechte Spalte: Enduser-Bericht & PO Stage-Deploy */}
                <div className="col-12 md:col-7 flex flex-column gap-3">
                  <div className="surface-card p-3 border-round border-1 surface-border flex flex-column gap-2">
                    <div className="flex flex-wrap justify-content-between align-items-center gap-2">
                      <span className="font-bold text-sm">
                        Leicht lesbarer Enduser-Änderungsbericht (Vorschlag)
                        <span className="block font-normal text-xs text-600">
                          Bezieht sich nur auf die {selectedRelease.tasks_total} Task(s) dieses Release.
                        </span>
                      </span>
                      <div className="flex gap-2">
                        <Button
                          label="Vorschlag generieren"
                          icon="pi pi-sparkles"
                          size="small"
                          severity="help"
                          outlined
                          onClick={handleGenerateNotes}
                          loading={busy}
                        />
                        <Button
                          label={copied ? 'Kopiert!' : 'Kopieren'}
                          icon={copied ? 'pi pi-check' : 'pi pi-copy'}
                          size="small"
                          outlined
                          onClick={handleCopyNotes}
                          disabled={!notesDraft}
                        />
                        <Button
                          label="HTML"
                          icon="pi pi-download"
                          size="small"
                          outlined
                          severity="secondary"
                          tooltip="Als eigenständige HTML-Datei für Endanwender exportieren"
                          onClick={handleExportHtml}
                          disabled={!notesDraft.trim()}
                        />
                        <Button
                          label="PDF / Drucken"
                          icon="pi pi-print"
                          size="small"
                          outlined
                          severity="secondary"
                          tooltip="Formatiert drucken oder als PDF speichern"
                          onClick={handlePrintPdf}
                          disabled={!notesDraft.trim()}
                        />
                        <Button
                          label="Speichern"
                          icon="pi pi-save"
                          size="small"
                          onClick={handleSaveNotes}
                          loading={busy}
                        />
                      </div>
                    </div>
                    <MarkdownEditor
                      value={notesDraft}
                      onChange={setNotesDraft}
                      defaultMode="split"
                      rows={10}
                      minHeight="15rem"
                      resetKey={selectedRelease.id}
                      placeholder="Klicke auf 'Vorschlag generieren', um einen leicht lesbaren Änderungsbericht für deine Anwender zu erstellen..."
                    />
                  </div>

                  <PublicRoadmapPanel kind="release" id={selectedRelease.id} />

                  {ownerId && (
                    <ReleaseProcessDiagram
                      release={selectedRelease}
                      tasks={releaseContextTasks}
                      busy={busy}
                      projectId={projectId}
                      applicationId={applicationId}
                      onSave={handleSaveDiagram}
                      // In einem neuen Tab: Der Releaseplan bleibt mit seinem Stand offen
                      onOpenTask={(task) => window.open(`/tasks?task=${task.id}`, '_blank', 'noopener')}
                    />
                  )}

                  {ownerId && <UrgentChangePanel
                    key={`${ownerId}:${selectedRelease.id}`}
                    projectId={projectId}
                    applicationId={applicationId}
                    release={selectedRelease}
                    tasks={eligibleReleaseTasks}
                    onFeedback={setFeedback}
                    onChanged={async () => {
                      await loadData();
                      onUpdated?.();
                    }}
                  />}

                  {!projectContext && applicationId && (selectedRelease.target_branch || 'main') === 'main' && (
                    <MainBuildStatusPanel applicationId={applicationId} onFeedback={setFeedback} />
                  )}

                  {projectContext && <>
                  {/* Merge-Freigabe und Promote (TW-120) */}
                  <ReleaseGatePanel
                    projectId={project.id}
                    release={selectedRelease}
                    onFeedback={setFeedback}
                    onChanged={async () => {
                      await loadData();
                      onUpdated?.();
                    }}
                  />

                  <ReleaseRollbackPanel
                    projectId={project.id}
                    release={selectedRelease}
                    onFeedback={setFeedback}
                    onChanged={async () => {
                      await loadData();
                      onUpdated?.();
                    }}
                  />
                  </>}
                </div>
              </div>
            )}
          </>
        )}
          </>
        )}
      </div>
      <ReleaseHistoryDetailDialog release={historyDetail} onHide={() => setHistoryDetailId(null)}
        actions={historyDetail ? releaseActions(historyDetail) : undefined}
        projectId={applicationId ? undefined : projectId} applicationId={applicationId}
        onReleaseUpdated={(updated) => {
          setReleases((previous) => previous.map((release) => release.id === updated.id ? { ...release, ...updated } : release));
          onUpdated?.();
        }} />
      <Dialog header={editRelease ? `Release bearbeiten · ${editRelease.version}` : 'Release bearbeiten'}
        visible={Boolean(editRelease)} onHide={() => !busy && setEditRelease(null)} modal style={{ width: 'min(90vw, 600px)' }}>
        <form onSubmit={handleSaveMetadata} className="flex flex-column gap-3">
          {editError && <div role="alert" className="text-red-700">{editError}</div>}
          <label htmlFor="edit-release-title">Titel</label>
          <InputText id="edit-release-title" value={metadata.title ?? ''} required
            onChange={(e) => setMetadata({ ...metadata, title: e.target.value })} />
          <label htmlFor="edit-release-order">Reihenfolge</label>
          <InputNumber inputId="edit-release-order" value={metadata.order ?? null} min={0} max={10000}
            onValueChange={(e) => setMetadata({ ...metadata, order: e.value ?? null })} />
          <label htmlFor="edit-release-date">Zieldatum</label>
          <InputText id="edit-release-date" type="date" value={metadata.target_date ?? ''}
            onChange={(e) => setMetadata({ ...metadata, target_date: e.target.value || null })} />
          <label htmlFor="edit-release-date-kind">Art des Zieldatums</label>
          <Dropdown inputId="edit-release-date-kind" value={metadata.target_date_kind}
            options={[{ label: 'Fix', value: 'FIXED' }, { label: 'Unverbindlich', value: 'SOFT' }]}
            onChange={(e) => setMetadata({ ...metadata, target_date_kind: e.value })} />
          <label htmlFor="edit-release-goal">Ziel</label>
          <InputTextarea id="edit-release-goal" value={metadata.goal ?? ''} rows={2}
            onChange={(e) => setMetadata({ ...metadata, goal: e.target.value })} />
          <label htmlFor="edit-release-constraints">Rahmenbedingungen</label>
          <InputTextarea id="edit-release-constraints" value={metadata.constraints ?? ''} rows={2}
            onChange={(e) => setMetadata({ ...metadata, constraints: e.target.value })} />
          <label htmlFor="edit-release-kind">Release-Art</label>
          <Dropdown inputId="edit-release-kind" value={metadata.release_kind}
            options={[{ label: 'Feature', value: 'FEATURE' }, { label: 'Patch', value: 'PATCH' }, { label: 'Hotfix', value: 'HOTFIX' }]}
            onChange={(e) => setMetadata({ ...metadata, release_kind: e.value })} />
          <label htmlFor="edit-release-branch">Ziel-Branch</label>
          <InputText id="edit-release-branch" value={metadata.target_branch ?? ''}
            onChange={(e) => setMetadata({ ...metadata, target_branch: e.target.value })} />
          <label htmlFor="edit-release-tag">Git-Tag</label>
          <InputText id="edit-release-tag" value={metadata.git_tag ?? ''}
            onChange={(e) => setMetadata({ ...metadata, git_tag: e.target.value })} />
          <div className="flex justify-content-end gap-2">
            <Button type="button" label="Abbrechen" text disabled={busy} onClick={() => setEditRelease(null)} />
            <Button type="submit" label="Speichern" loading={busy} disabled={!metadata.title?.trim()} />
          </div>
        </form>
      </Dialog>
      <Dialog header="Release löschen" visible={Boolean(deleteTarget)}
        onHide={() => !busy && setDeleteTarget(null)} modal style={{ width: 'min(90vw, 480px)' }}>
        <p>Release „{deleteTarget?.title}“ ({deleteTarget?.version}) wirklich löschen?</p>
        <p>Die Tasks bleiben erhalten. Ihre Zuordnung zu diesem Release wird gelöst.</p>
        <div className="flex justify-content-end gap-2">
          <Button label="Abbrechen" text disabled={busy} onClick={() => setDeleteTarget(null)} />
          <Button label="Release löschen" severity="danger" loading={busy} onClick={handleDelete} />
        </div>
      </Dialog>
    </Dialog>
  );
};
