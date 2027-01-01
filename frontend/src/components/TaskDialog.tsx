import React, { useState, useEffect, useRef } from 'react';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Dropdown } from 'primereact/dropdown';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Chips } from 'primereact/chips';
import { Tag } from 'primereact/tag';
import { Message } from 'primereact/message';
import { Application, DummyApprovalSummary, Task, TaskKind, TaskPriority, TaskStatus, TaskCategory, TaskRequiredSkill, TaskUiPhase, Project, ProjectRelease, ProjectThread, TaskLink, TaskLinkRelation, TaskPendingLink } from '../types';
import { api } from '../api/client';
import { useSettings } from '../context/SettingsContext';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { PublicRoadmapPanel } from './PublicRoadmapPanel';
import { AttachmentPanel } from './AttachmentPanel';
import { AutomationRunPanel } from './AutomationRunPanel';
import { CancelRunConfirmDialog } from './CancelRunConfirmDialog';
import { TaskIncidentNotices } from './RunIncidentNotice';
import { RunUsageSummary } from './RunUsageSummary';
import { CommentStream } from './CommentStream';
import { DeliveryStatus } from './DeliveryStatus';
import { DesignMockupsGallery } from './DesignMockupsGallery';
import { DuplicateTaskDialog } from './DuplicateTaskDialog';
import { MarkdownEditor } from './MarkdownEditor';
import { ThreadDialog } from './ThreadDialog';
import { TaskFlowView } from './TaskFlowView';
import { RecordTimestamps } from './RecordTimestamps';
import { getTaskDialogAiButton } from '../utils/aiImplementState';
import {
  TASK_STATUS_OPTIONS,
  TASK_UI_PHASE_FORM_OPTIONS,
  taskPhaseBadge,
  taskPhaseStatusLabel,
  taskPhaseStatusOptions,
  taskStatusLabel,
} from '../utils/taskPhase';

const LINK_RELATION_OPTIONS: Array<{ label: string; value: TaskLinkRelation }> = [
  { label: 'hängt ab von (wird blockiert von)', value: 'BLOCKED_BY' },
  { label: 'blockiert', value: 'BLOCKS' },
  { label: 'hängt zusammen mit', value: 'RELATES_TO' },
  { label: 'dupliziert', value: 'DUPLICATES' },
];

export type TaskSaveResult = void | boolean | { taskId: string; unsentFiles: File[] };

interface TaskDialogProps {
  visible: boolean;
  onHide: () => void;
  /** Liefert false (oder wirft), wenn das Speichern fehlschlug: dann bleibt der Dialog mit allen Eingaben offen. */
  /** false: nicht gespeichert. unsentFiles: Der Task mit dieser Kennung ist gespeichert, diese Bilder nicht. In beiden Fällen bleibt der Dialog offen. */
  onSave: (taskData: Partial<Task>, pendingFiles?: File[]) => TaskSaveResult | Promise<TaskSaveResult>;
  onDelete?: (task: Task) => void;
  onSnippetsSaved?: () => void;
  onSelectTask?: (task: Task) => void;
  onOpenRunLogs?: (task: Task) => void;
  onOpenAiImplement?: (task: Task) => void;
  onSaved?: () => void;
  /** Ein im Hintergrund laufender KI-Lauf dieses Tasks ist fertig geworden (Liste/Board neu laden). */
  onAiRunFinished?: () => void;
  task?: Task | null;
  initialValues?: Partial<Task> | null;
  breadcrumbLabel?: string;
  onBackToBreadcrumb?: () => void;
}

const AI_RUN_POLL_MS = 10_000;
const DUMMY_SUMMARY_POLL_MS = 4_000;

const KIND_OPTIONS: { label: string; value: TaskKind }[] = [
  { label: 'Umsetzung (ändert Code, Pull-Request)', value: 'UMSETZUNG' },
  { label: 'Prüfaufgabe (liest nur, Bericht)', value: 'PRUEFUNG' },
];

const SKILL_OPTIONS: { label: string; value: TaskRequiredSkill }[] = [
  { label: 'Kein spezifischer Skill (Standard)', value: 'none' },
  { label: '🔥 Superpowers: Grill Me (Anforderungen schärfen)', value: 'grill-me' },
  { label: '⚡ Superpowers: Test-Driven Development (TDD)', value: 'test-driven-development' },
  { label: '🔍 Superpowers: Systematisches Debugging', value: 'systematic-debugging' },
  { label: '🛡️ Superpowers: Verifikation & Sicherheits-Audit', value: 'verification-audit' },
  { label: '💡 Superpowers: Architektur & Brainstorming', value: 'brainstorming-design' },
  { label: '🧹 Superpowers: Refactoring & Clean Code', value: 'refactoring-clean-code' },
];

export const TaskDialog: React.FC<TaskDialogProps> = ({
  visible,
  onHide,
  onSave,
  onDelete,
  onSnippetsSaved,
  onSelectTask: selectTask,
  onOpenRunLogs,
  onOpenAiImplement,
  onSaved,
  onAiRunFinished,
  task,
  initialValues,
  breadcrumbLabel,
  onBackToBreadcrumb,
}) => {
  const { settings } = useSettings();
  const notify = useNotify();
  const { currentUser } = useUser();
  const [phaseBusy, setPhaseBusy] = useState(false);
  const changedPhaseTask = useRef<Task | null>(null);
  const [titleError, setTitleError] = useState('');
  const [flowVisible, setFlowVisible] = useState(false);
  // TW-507: Zwischenfall-Warnung und Automatiklauf gegenseitig neu laden
  const [incidentStamp, setIncidentStamp] = useState(0);
  const [automationStamp, setAutomationStamp] = useState(0);
  // Eigene und importierte Skills (TW-11) kommen zu den eingebauten dazu
  const [customSkills, setCustomSkills] = useState<Array<{ label: string; value: TaskRequiredSkill }>>([]);
  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    Promise.resolve(api.getSuperpowersSkills())
      .then((list) => {
        if (cancelled || !Array.isArray(list)) return;
        setCustomSkills(list.filter((s) => s.builtin === false).map((s) => ({ label: `🧩 Eigener Skill: ${s.name}`, value: s.id })));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [visible]);
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [status, setStatus] = useState<TaskStatus>('TODO');
  const [uiPhase, setUiPhase] = useState<TaskUiPhase>();
  const [priority, setPriority] = useState<TaskPriority>('MEDIUM');
  const [category, setCategory] = useState<TaskCategory>('BACKEND_SERVICE');
  const [requiredSkill, setRequiredSkill] = useState<TaskRequiredSkill>('none');
  const [taskKind, setTaskKind] = useState<TaskKind>('UMSETZUNG');
  const [projectId, setProjectId] = useState<string | null>(null);
  const [applicationId, setApplicationId] = useState<string | null>(null);
  const [releaseId, setReleaseId] = useState<string | null>(null);
  const [releases, setReleases] = useState<ProjectRelease[] | null>(null);
  const [releaseLoadFailed, setReleaseLoadFailed] = useState(false);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [editingThread, setEditingThread] = useState<ProjectThread | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [applications, setApplications] = useState<Application[]>([]);
  const [threads, setThreads] = useState<ProjectThread[]>([]);
  const [deviceTarget, setDeviceTarget] = useState('');
  const [tags, setTags] = useState<string[]>([]);
  const [isForDeveloper, setIsForDeveloper] = useState(false);
  const [isPaused, setIsPaused] = useState(false);
  const [storyPoints, setStoryPoints] = useState<number>(1);
  const [taskLinks, setTaskLinks] = useState<TaskLink[]>([]);
  const [allTasksForLink, setAllTasksForLink] = useState<Task[]>([]);
  const [existingTags, setExistingTags] = useState<string[]>([]);
  const [newLinkTargetId, setNewLinkTargetId] = useState<string | null>(null);
  const [newLinkType, setNewLinkType] = useState<TaskLinkRelation>('BLOCKED_BY');
  /** Beziehungen eines noch nicht gespeicherten Tasks; sie entstehen beim Anlegen mit. */
  const [pendingLinks, setPendingLinks] = useState<TaskPendingLink[]>([]);
  const [linkAllProjects, setLinkAllProjects] = useState(false);
  const [linkBusy, setLinkBusy] = useState(false);
  const [pendingImages, setPendingImages] = useState<File[]>([]);
  // Beim Speichern bleibt dieser Task offen und nimmt keine Eingaben an. Bilder kämen sonst zum nächsten Task oder gingen verloren.
  const [saving, setSaving] = useState(false);
  /** Ein Bild lädt gerade zu einem vorhandenen Task hoch. Scheitert das, muss der Dialog noch offen sein. */
  const [uploading, setUploading] = useState(false);
  /** Task, für den die Bilder in `pendingImages` nach einem gescheiterten Hochladen noch gedacht sind */
  const [unsentFor, setUnsentFor] = useState('');
  const onSelectTask = selectTask && ((next: Task) => {
    if (next.id !== task?.id && (saving || uploading || pendingImages.length > 0)) {
      notify.warn('Hier warten noch Bilder auf das Hochladen. Bitte zuerst speichern oder die Bilder entfernen.');
      return;
    }
    selectTask(next);
  });
  const hide = () => { if (!saving) onHide(); };
  const [showDetailsSidebar, setShowDetailsSidebar] = useState(true);
  const [duplicateOpen, setDuplicateOpen] = useState(false);
  // Frischer KI-Zustand, solange ein Lauf im Hintergrund läuft (der übergebene Task ist nur ein Schnappschuss).
  const [liveAi, setLiveAi] = useState<Pick<Task, 'status' | 'has_active_ai_run' | 'active_ai_run_id' | 'has_ai_result' | 'last_run_usage' | 'last_run_notice'> | null>(null);
  const [cancelRunConfirmOpen, setCancelRunConfirmOpen] = useState(false);
  const [cancellingRun, setCancellingRun] = useState(false);
  const [cancelRunNotice, setCancelRunNotice] = useState<{ severity: 'info' | 'warn' | 'error'; text: string } | null>(null);
  const [approvalSummary, setApprovalSummary] = useState<DummyApprovalSummary | null>(null);
  const [summaryDraft, setSummaryDraft] = useState('');
  const [summaryBusy, setSummaryBusy] = useState(false);
  const [pendingAdopt, setPendingAdopt] = useState<{ text: string; advance: boolean } | null>(null);

  const collectUniqueTags = (tasksList: Task[]): string[] => {
    const seen = new Map<string, string>();
    for (const item of tasksList) {
      for (const raw of item.tags || []) {
        const trimmed = raw.trim();
        if (!trimmed) continue;
        const key = trimmed.toLowerCase();
        if (!seen.has(key)) seen.set(key, trimmed);
      }
    }
    return Array.from(seen.values()).sort((a, b) =>
      a.localeCompare(b, 'de', { sensitivity: 'base' })
    );
  };

  const loadLinks = async (id: string) => {
    try {
      const [links, tasksList] = await Promise.all([api.getTaskLinks(id), api.getTasks()]);
      setTaskLinks(links);
      setAllTasksForLink(tasksList.filter((t) => t.id !== id));
      setExistingTags(collectUniqueTags(tasksList));
    } catch {
      setTaskLinks([]);
    }
  };

  useEffect(() => {
    if (unsentFor && unsentFor !== task?.id) {
      setUnsentFor('');
      setPendingImages([]);
    }
  }, [unsentFor, task?.id]);

  useEffect(() => {
    if (visible && task?.id) {
      loadLinks(task.id);
    } else if (visible) {
      setTaskLinks([]);
      setNewLinkTargetId(null);
      setPendingLinks([]);
      api
        .getTasks()
        .then((tasksList) => {
          setExistingTags(collectUniqueTags(tasksList));
          setAllTasksForLink(tasksList); // auch ein neuer Task kann schon Abhängigkeiten bekommen
        })
        .catch(() => setExistingTags([]));
    } else {
      setTaskLinks([]);
      setNewLinkTargetId(null);
      setPendingLinks([]);
      setPendingImages([]);
    }
  }, [visible, task?.id]);

  useEffect(() => {
    api.getProjects().then(setProjects).catch(() => setProjects([]));
  }, []);

  useEffect(() => {
    if (!visible) return;
    if (typeof api.getApplications === 'function') {
      api
        .getApplications()
        .then((list) => setApplications(Array.isArray(list) ? list : []))
        .catch(() => setApplications([]));
    }
  }, [visible]);

  useEffect(() => {
    setReleases(null);
    setReleaseLoadFailed(false);
    if (!visible) return;
    const request = applicationId
      ? api.getApplicationReleases(applicationId)
      : projectId && api.getProjectReleases(projectId);
    if (!request) return;

    let cancelled = false;
    request.then((list) => {
      if (!cancelled) setReleases(list);
    }).catch(() => {
      if (!cancelled) setReleaseLoadFailed(true);
    });
    return () => { cancelled = true; };
  }, [visible, applicationId, projectId]);

  useEffect(() => {
    if (projectId) {
      api.getThreads(projectId).then(setThreads).catch(() => setThreads([]));
    } else {
      setThreads([]);
      setThreadId(null);
    }
  }, [projectId]);

  useEffect(() => {
    if (task && task === changedPhaseTask.current) {
      changedPhaseTask.current = null;
      return;
    }
    if (task) {
      setTitle(task.title);
      setTitleError('');
      setDescription(task.description || '');
      setStatus(task.status);
      setUiPhase(task.ui_phase || '');
      setPriority(task.priority);
      setCategory(task.category);
      setRequiredSkill(task.required_skill || 'none');
      setTaskKind(task.task_kind || 'UMSETZUNG');
      setProjectId(task.project_id || null);
      setApplicationId(task.application_id || null);
      setReleaseId(task.release_id ?? null);
      setThreadId(task.thread_id || null);
      setDeviceTarget(task.device_target || '');
      setTags(task.tags || []);
      setIsForDeveloper(task.is_for_developer || false);
      setIsPaused(task.is_paused || false);
      setStoryPoints(task.story_points || 1);
    } else {
      setTitle(initialValues?.title || '');
      setTitleError('');
      setDescription(initialValues?.description || '');
      setStatus(initialValues?.status || 'TODO');
      setUiPhase(initialValues?.ui_phase);
      setPriority(initialValues?.priority || 'MEDIUM');
      setCategory(
        initialValues?.category ||
          (settings.default_task_category as TaskCategory) ||
          'GENERAL'
      );
      setRequiredSkill(initialValues?.required_skill || 'none');
      setTaskKind(initialValues?.task_kind || 'UMSETZUNG');
      setProjectId(initialValues?.project_id ?? null);
      setApplicationId(initialValues?.application_id ?? null);
      setReleaseId(initialValues?.release_id ?? null);
      setThreadId(initialValues?.thread_id ?? null);
      setDeviceTarget(initialValues?.device_target || '');
      setTags(initialValues?.tags || []);
      setIsForDeveloper(initialValues?.is_for_developer || false);
      setIsPaused(initialValues?.is_paused || false);
      setStoryPoints(initialValues?.story_points || 1);
    }
  }, [task, initialValues, visible]);

  useEffect(() => {
    setLiveAi(null);
    setCancelRunNotice(null);
    setCancelRunConfirmOpen(false);
    const nextSummary = task?.dummy_state?.approval_summary ?? null;
    setApprovalSummary(nextSummary);
    setSummaryDraft(nextSummary?.proposal ?? '');
  }, [task]);

  // Der Automatiklauf ändert Status und Pull-Request des Tasks im Hintergrund: Anzeige nachziehen
  const refreshAfterAutomation = () => {
    if (!task?.id) return;
    setIncidentStamp((n) => n + 1);
    const snapshotStatus = task.status;
    api
      .getTask(task.id)
      .then((fresh) => {
        setLiveAi({
          status: fresh.status,
          has_active_ai_run: fresh.has_active_ai_run,
          active_ai_run_id: fresh.active_ai_run_id,
          has_ai_result: fresh.has_ai_result,
          last_run_usage: fresh.last_run_usage ?? null,
          last_run_notice: fresh.last_run_notice ?? null,
        });
        setStatus((current) => (current === snapshotStatus ? fresh.status : current));
        onAiRunFinished?.();
      })
      .catch(() => undefined);
  };

  const dummySummaryRunning = approvalSummary?.status === 'RUNNING';
  useEffect(() => {
    if (!visible || !task?.id || !dummySummaryRunning) return undefined;
    const taskId = task.id;
    let cancelled = false;
    const timer = window.setInterval(() => {
      api
        .getTask(taskId)
        .then((fresh) => {
          if (cancelled) return;
          const next = fresh.dummy_state?.approval_summary ?? null;
          setApprovalSummary(next);
          if (next?.status === 'DONE' && next.proposal) {
            setSummaryDraft(next.proposal);
          }
          if (next?.status !== 'RUNNING') {
            changedPhaseTask.current = fresh;
            onSelectTask?.(fresh);
          }
        })
        .catch(() => undefined);
    }, DUMMY_SUMMARY_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible, task?.id, dummySummaryRunning]);

  const aiRunActive = Boolean((liveAi ?? task)?.has_active_ai_run);
  useEffect(() => {
    if (!visible || !task?.id || !aiRunActive) return undefined;
    const taskId = task.id;
    const snapshotStatus = task.status;
    let cancelled = false;
    const timer = window.setInterval(() => {
      api
        .getTask(taskId)
        .then((fresh) => {
          if (cancelled) return;
          setLiveAi({
            status: fresh.status,
            has_active_ai_run: fresh.has_active_ai_run,
            active_ai_run_id: fresh.active_ai_run_id,
            has_ai_result: fresh.has_ai_result,
            last_run_usage: fresh.last_run_usage ?? null,
            last_run_notice: fresh.last_run_notice ?? null,
          });
          if (!fresh.has_active_ai_run) {
            // Status nur nachziehen, wenn ihn niemand im Formular geändert hat – sonst würde Speichern ihn zurücksetzen.
            setStatus((current) => (current === snapshotStatus ? fresh.status : current));
            onAiRunFinished?.();
          }
        })
        .catch(() => undefined);
    }, AI_RUN_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible, task, aiRunActive]);

  const effectiveLastRunUsage =
    liveAi !== null ? liveAi.last_run_usage ?? null : task?.last_run_usage ?? null;
  const effectiveLastRunNotice =
    liveAi !== null ? liveAi.last_run_notice ?? null : task?.last_run_notice ?? null;
  useEffect(() => {
    if (!visible || !task?.id || aiRunActive) return undefined;
    if (task.last_run_usage !== undefined || task.last_run_notice !== undefined) return undefined;
    if (typeof api.getTask !== 'function') return undefined;
    let cancelled = false;
    api
      .getTask(task.id)
      .then((fresh) => {
        if (cancelled) return;
        setLiveAi((prev) => ({
          status: prev?.status ?? fresh.status,
          has_active_ai_run: prev?.has_active_ai_run ?? fresh.has_active_ai_run,
          active_ai_run_id: prev?.active_ai_run_id ?? fresh.active_ai_run_id,
          has_ai_result: prev?.has_ai_result ?? fresh.has_ai_result,
          last_run_usage: fresh.last_run_usage ?? null,
          last_run_notice: fresh.last_run_notice ?? null,
        }));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [visible, task?.id, task?.has_ai_result, task?.last_run_usage, task?.last_run_notice, aiRunActive]);

  const [hasReadyImageMockup, setHasReadyImageMockup] = useState(false);

  const primaryApplicationId = projects.find((project) => project.id === projectId)
    ?.applications?.find((application) => application.is_primary)?.id;
  const targetApplication = applications.find((app) => app.id === (applicationId ?? primaryApplicationId));
  const isImagesProfile = targetApplication?.dummy_profile === 'IMAGES';

  const refreshImageMockupState = () => {
    if (!visible || !task?.id || !isImagesProfile) {
      setHasReadyImageMockup(false);
      return;
    }
    api
      .getDesignMockups({ task_id: task.id })
      .then((items) => setHasReadyImageMockup(items.some((m) => m.render_status === 'ready')))
      .catch(() => setHasReadyImageMockup(false));
  };

  useEffect(() => {
    refreshImageMockupState();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible, task?.id, isImagesProfile]);
  const suggestedPhase = !task && targetApplication?.dummy_profile && targetApplication.dummy_profile !== 'NONE' &&
    (category === 'FEATURE_FULLSTACK' || category === 'FRONTEND_UI') ? 'DUMMY' : '';
  const effectivePhase = uiPhase ?? suggestedPhase;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (uploading) return;
    if (!title.trim()) {
      // Nicht still abbrechen: sagen, was fehlt, und das Feld zeigen
      setTitleError('Bitte einen Titel eingeben. Ohne Titel lässt sich der Task nicht speichern.');
      document.getElementById('title')?.focus();
      return;
    }
    setTitleError('');
    let ok: TaskSaveResult = undefined;
    setSaving(true);
    try {
      ok = await onSave({
      title,
      description,
      // Status nur mitschicken, wenn er im Dialog geändert wurde: Der Dialog kennt nur den Stand beim Öffnen,
      // ein unveränderter Wert würde einen inzwischen geänderten Status (z. B. nach „PR mergen“) zurücksetzen.
      ...(task && status === task.status ? {} : { status }),
      ...(task
        ? effectivePhase !== (task.ui_phase || '') ? { ui_phase: effectivePhase } : {}
        : uiPhase !== undefined || suggestedPhase ? { ui_phase: effectivePhase } : {}),
      priority,
      category,
      required_skill: requiredSkill,
      task_kind: taskKind,
      project_id: projectId,
      application_id: applicationId,
      ...(releaseId !== (task?.release_id ?? null) ? { release_id: releaseId } : {}),
      thread_id: threadId,
      device_target: deviceTarget,
      tags,
      is_for_developer: isForDeveloper,
      is_paused: isPaused,
      story_points: storyPoints,
      ...(!task && pendingLinks.length > 0 ? { pending_links: pendingLinks } : {}),
    }, pendingImages);
    } catch {
      ok = false;
    } finally {
      setSaving(false);
    }
    // Bei Fehler offen lassen, damit keine Eingaben verloren gehen
    if (ok === false) return;
    if (typeof ok === 'object') {
      setUnsentFor(ok.taskId);
      setPendingImages(ok.unsentFiles);
      return;
    }
    setUnsentFor('');
    setPendingImages([]);
    onHide();
  };

  const releaseOptions = (releases ?? [])
    .filter((release) => (release.status === 'PLANNED' || release.status === 'READY') &&
      (applicationId || !release.application_id || release.application_id === primaryApplicationId))
    .map((release) => ({ label: `${release.version} · ${release.title}`, value: release.id }));
  const assignedRelease = releases?.find((release) => release.id === releaseId);
  const assignedReleaseVersion = assignedRelease?.version ?? task?.release_version ?? initialValues?.release_version;

  const hasPr = Boolean(task?.forgejo_pr_number || task?.forgejo_pr_url || task?.forgejo_pr_merged);
  const prMerged = Boolean(task?.forgejo_pr_merged);
  const archivedDummyPr = task?.dummy_state?.archived_prs?.at(-1) ?? task?.dummy_state?.archived_pr;
  const activePhaseBadge = taskPhaseBadge(task?.ui_phase);
  const displayStatusOptions = taskPhaseStatusOptions(effectivePhase, TASK_STATUS_OPTIONS, prMerged);
  const canEditUiPhase =
    !task?.id ||
    (task.ui_phase !== 'UMSETZUNG' && !hasPr && !archivedDummyPr?.number);
  const uiPhaseOptions =
    effectivePhase === 'UMSETZUNG'
      ? [...TASK_UI_PHASE_FORM_OPTIONS, { label: 'Umsetzung (nach Dummy-Freigabe)', value: 'UMSETZUNG' as TaskUiPhase }]
      : TASK_UI_PHASE_FORM_OPTIONS;

  const canManageDummySummary = !task?.is_paused && (currentUser.role === 'PRODUCT_OWNER' || currentUser.role === 'ADMIN');
  const canCancelRun = currentUser.role === 'PRODUCT_OWNER' || currentUser.role === 'ADMIN';

  const handleConfirmCancelRun = async () => {
    if (!task?.id) return;
    setCancellingRun(true);
    setCancelRunNotice(null);
    try {
      let runId = (liveAi ?? task)?.active_ai_run_id || null;
      if (!runId) {
        const runs = await api.getExecutionRuns(task.id).catch(() => []);
        runId = runs.find((r) => r.status === 'PENDING')?.id || null;
      }
      if (!runId) {
        const fresh = await api.getTask(task.id).catch(() => null);
        if (fresh) {
          setLiveAi({
            status: fresh.status,
            has_active_ai_run: fresh.has_active_ai_run,
            active_ai_run_id: fresh.active_ai_run_id,
            has_ai_result: fresh.has_ai_result,
            last_run_usage: fresh.last_run_usage ?? null,
            last_run_notice: fresh.last_run_notice ?? null,
          });
        }
        const msg = 'Der KI-Lauf ist bereits beendet.';
        notify.info(msg);
        setCancelRunNotice({ severity: 'info', text: msg });
        onAiRunFinished?.();
        return;
      }
      const res = await api.cancelExecutionRun(runId);
      const fresh = await api.getTask(task.id).catch(() => null);
      if (fresh) {
        setLiveAi({
          status: fresh.status,
          has_active_ai_run: fresh.has_active_ai_run,
          active_ai_run_id: fresh.active_ai_run_id,
          has_ai_result: fresh.has_ai_result,
          last_run_usage: fresh.last_run_usage ?? null,
          last_run_notice: fresh.last_run_notice ?? null,
        });
      }
      if (res.cancelled) {
        notify.info(res.message);
        setCancelRunNotice({ severity: 'info', text: res.message });
        setAutomationStamp((n) => n + 1);
        onAiRunFinished?.();
      } else {
        notify.warn(res.message);
        setCancelRunNotice({ severity: 'warn', text: res.message });
      }
    } catch (err: any) {
      const msg = err?.message || 'Der KI-Lauf konnte nicht abgebrochen werden.';
      notify.error(msg);
      setCancelRunNotice({ severity: 'error', text: msg });
    } finally {
      setCancellingRun(false);
      setCancelRunConfirmOpen(false);
    }
  };
  const canChangePhase = Boolean(onSelectTask) && canManageDummySummary;
  const canApproveDummy =
    task?.ui_phase === 'DUMMY' &&
    ((prMerged && Boolean(task.forgejo_pr_number) && (task.status === 'REVIEW' || task.status === 'APPROVED')) ||
      (isImagesProfile && !hasPr && hasReadyImageMockup));
  const canReturnToDummy = canApproveDummy || (task?.ui_phase === 'UMSETZUNG' && !hasPr &&
    !['DONE', 'CLOSED', 'WONT_DO'].includes(task.status));

  const handleDummyPhase = async (action: 'approve' | 'return') => {
    if (!task || !onSelectTask) return;
    setPhaseBusy(true);
    try {
      const updated = await api.changeDummyPhase(task.id, action);
      changedPhaseTask.current = updated;
      setStatus(updated.status);
      setUiPhase(updated.ui_phase || '');
      const nextSummary = updated.dummy_state?.approval_summary ?? null;
      setApprovalSummary(nextSummary);
      setSummaryDraft(nextSummary?.proposal ?? '');
      onSelectTask(updated);
      onSaved?.();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Phasenwechsel fehlgeschlagen.');
    } finally {
      setPhaseBusy(false);
    }
  };

  const handleApplyDummySummary = async () => {
    if (!task?.id || !summaryDraft.trim()) return;
    setSummaryBusy(true);
    try {
      const localEdited = description !== (task.description || '') ? description : undefined;
      const updated = await api.applyDummySummary(task.id, summaryDraft, localEdited);
      changedPhaseTask.current = updated;
      setDescription(updated.description || '');
      setApprovalSummary(null);
      setSummaryDraft('');
      onSelectTask?.(updated);
      onSaved?.();
      notify.success('Abstimmung in die Beschreibung übernommen.');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Zusammenfassung konnte nicht übernommen werden.');
    } finally {
      setSummaryBusy(false);
    }
  };

  const handleRetryDummySummary = async () => {
    if (!task?.id) return;
    setSummaryBusy(true);
    try {
      const updated = await api.retryDummySummary(task.id);
      changedPhaseTask.current = updated;
      const nextSummary = updated.dummy_state?.approval_summary ?? null;
      setApprovalSummary(nextSummary);
      setSummaryDraft(nextSummary?.proposal ?? '');
      onSelectTask?.(updated);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Zusammenfassung konnte nicht gestartet werden.');
    } finally {
      setSummaryBusy(false);
    }
  };

  const handleDiscardDummySummary = async () => {
    if (!task?.id) return;
    setSummaryBusy(true);
    try {
      const updated = await api.discardDummySummary(task.id);
      changedPhaseTask.current = updated;
      setApprovalSummary(null);
      setSummaryDraft('');
      onSelectTask?.(updated);
      onSaved?.();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Vorschlag konnte nicht verworfen werden.');
    } finally {
      setSummaryBusy(false);
    }
  };

  const handleAddLink = async () => {
    if (!newLinkTargetId) return;
    if (!task?.id) {
      // Neuer Task: vormerken, die Beziehung entsteht beim Anlegen mit
      setPendingLinks((prev) =>
        prev.some((l) => l.other_task_id === newLinkTargetId && l.relation === newLinkType)
          ? prev
          : [...prev, { other_task_id: newLinkTargetId, relation: newLinkType }]
      );
      setNewLinkTargetId(null);
      return;
    }
    setLinkBusy(true);
    try {
      if (newLinkType === 'BLOCKED_BY') {
        // „hängt ab von“ = der andere Task blockiert diesen
        await api.createTaskLink(newLinkTargetId, task.id, 'BLOCKS');
      } else {
        await api.createTaskLink(task.id, newLinkTargetId, newLinkType);
      }
      setNewLinkTargetId(null);
      await loadLinks(task.id);
    } catch (err: any) {
      notify.error(err?.message || 'Verknüpfung fehlgeschlagen');
    } finally {
      setLinkBusy(false);
    }
  };

  const handleRemoveLink = async (linkId: string) => {
    if (!task?.id) return;
    try {
      await api.deleteTaskLink(task.id, linkId);
      await loadLinks(task.id);
    } catch (err: any) {
      notify.error(err?.message || 'Verknüpfung konnte nicht entfernt werden');
    }
  };

  const isFinished = (value: string) => value === 'DONE' || value === 'CLOSED' || value === 'WONT_DO';
  const relationLabel = (relation: TaskLinkRelation) =>
    LINK_RELATION_OPTIONS.find((o) => o.value === relation)?.label ?? relation;

  // Eine Liste für beide Fälle: gespeicherte Beziehungen oder vorgemerkte eines neuen Tasks
  const linkRows = task?.id
    ? taskLinks.map((lnk) => {
        const target = allTasksForLink.find((t) => t.id === lnk.related_task_id);
        return {
          id: lnk.id,
          label: lnk.relation_label,
          blocking: lnk.link_type === 'BLOCKS',
          key: lnk.related_task_key || target?.task_key || '',
          title: lnk.related_task_title,
          status: lnk.related_task_status,
          target,
          remove: () => void handleRemoveLink(lnk.id),
        };
      })
    : pendingLinks.map((lnk) => {
        const target = allTasksForLink.find((t) => t.id === lnk.other_task_id);
        return {
          id: `${lnk.relation}:${lnk.other_task_id}`,
          label: relationLabel(lnk.relation),
          blocking: lnk.relation === 'BLOCKS' || lnk.relation === 'BLOCKED_BY',
          key: target?.task_key || '',
          title: target?.title || 'Task',
          status: target?.status || '',
          target,
          remove: () =>
            setPendingLinks((prev) => prev.filter((l) => !(l.other_task_id === lnk.other_task_id && l.relation === lnk.relation))),
        };
      });

  // Zielauswahl: standardmäßig nur das Projekt des Tasks, offene Tasks zuerst
  const linkTargetOptions = allTasksForLink
    .filter((t) => t.id !== task?.id)
    .filter((t) => linkAllProjects || !projectId || t.project_id === projectId)
    .slice()
    .sort((x, y) => Number(isFinished(x.status)) - Number(isFinished(y.status)) || (y.task_number ?? 0) - (x.task_number ?? 0))
    .map((t) => ({
      label: `${t.task_key ? `${t.task_key} · ` : ''}${t.title} (${taskStatusLabel(t.status)})`,
      value: t.id,
    }));

  // Offene Blocker dieses Tasks: oben im Dialog sichtbar
  const openBlockers = taskLinks.filter(
    (lnk) => lnk.link_type === 'BLOCKS' && lnk.direction === 'INCOMING' && !isFinished(lnk.related_task_status)
  );

  // Ein Skill, den es nicht mehr gibt (gelöscht oder abgeschaltet), bleibt sichtbar, statt still zu verschwinden
  const skillOptions = [
    ...SKILL_OPTIONS,
    ...customSkills,
    ...(requiredSkill && ![...SKILL_OPTIONS, ...customSkills].some((o) => o.value === requiredSkill)
      ? [{ label: `Nicht mehr vorhanden: ${requiredSkill}`, value: requiredSkill }]
      : []),
  ];

  const priorityOptions = [
    { label: 'Niedrig', value: 'LOW' },
    { label: 'Mittel', value: 'MEDIUM' },
    { label: 'Hoch', value: 'HIGH' },
    { label: 'Kritisch', value: 'CRITICAL' },
  ];

  const categoryOptions = [
    { label: '✨ Feature (Frontend & Backend)', value: 'FEATURE_FULLSTACK' },
    { label: '🐛 Bugfix / Fehlerbehebung', value: 'BUGFIX' },
    { label: '🏛️ Backend Service & API', value: 'BACKEND_SERVICE' },
    { label: '💻 Web UI & Frontend', value: 'FRONTEND_UI' },
    { label: '☸️ OpenShift / K8s & CI/CD', value: 'KUBERNETES_DEVOPS' },
    { label: '🗄️ Datenbank & Schnittstellen (GIS/SAP)', value: 'DATABASE_MIGRATION' },
    { label: '🛡️ Sicherheit & DSGVO', value: 'SECURITY_COMPLIANCE' },
    { label: 'Allgemeine Anforderung', value: 'GENERAL' },
  ];

  const toggleTag = (tagToToggle: string) => {
    const normalized = tagToToggle.trim().toLowerCase();
    setTags((prev) => {
      const exists = prev.some((t) => t.trim().toLowerCase() === normalized);
      if (exists) {
        return prev.filter((t) => t.trim().toLowerCase() !== normalized);
      }
      return [...prev, tagToToggle];
    });
  };

  // TW-115: KI-Umsetzung erst ab „In Bearbeitung“ – Not-Aus/Human Challenge blenden den Knopf aus.
  const aiButton = onOpenAiImplement && task?.id && !isForDeveloper && !isPaused ? getTaskDialogAiButton(liveAi ? { ...task, ...liveAi } : task) : null;

  return (
    <>
    <Dialog
      header={
        task
          ? task.task_key
            ? `${task.task_key} · Task bearbeiten`
            : 'Task bearbeiten'
          : 'Neuen Task anlegen'
      }
      visible={visible}
      style={{ width: '92vw', maxWidth: '1600px' }}
      maximizable
      // TW-561: PrimeReact vergibt dem Maximieren-Knopf keinen Namen.
      pt={{ maximizableButton: { 'aria-label': 'Maximieren' }, content: { inert: saving } }}
      modal
      onHide={hide}
      footer={
        // TW-519: Zeilen dürfen umbrechen, sonst ragt „Speichern“ bei 375/390 px aus dem Dialog.
        <div className="flex flex-wrap justify-content-between align-items-center gap-2 w-full">
          <div>
            {task && onDelete && (
              <Button
                type="button"
                label="Task löschen"
                icon="pi pi-trash"
                severity="danger"
                outlined
                size="small"
                disabled={saving}
                onClick={() => {
                  onHide();
                  onDelete(task);
                }}
              />
            )}
          </div>
          <div className="flex flex-wrap align-items-center justify-content-end gap-2">
            {titleError && <Message severity="error" text="Nicht gespeichert: Der Titel fehlt." className="py-1" />}
            <Button label="Abbrechen" icon="pi pi-times" className="p-button-text" disabled={saving} onClick={hide} />
            <Button label="Speichern" icon="pi pi-check" loading={saving} disabled={phaseBusy || saving || uploading} onClick={handleSubmit} />
          </div>
        </div>
      }
    >
      {breadcrumbLabel && (
        <div className="flex align-items-center gap-2 text-xs text-600 mb-3 pb-2 border-bottom-1 surface-border">
          <button
            type="button"
            className="tw-touch-target bg-transparent border-none p-0 cursor-pointer text-purple-700 font-semibold hover:underline flex align-items-center gap-1"
            disabled={saving}
            onClick={onBackToBreadcrumb || onHide}
          >
            <i className="pi pi-arrow-left text-xs" />
            <span>{breadcrumbLabel}</span>
          </button>
          <i className="pi pi-angle-right text-400" />
          <span className="font-semibold text-800">{task ? task.title : 'Neuer Task'}</span>
        </div>
      )}
      {task?.ui_phase && activePhaseBadge && (
        <div
          data-testid="dummy-phase-bar"
          className="surface-50 border-1 surface-border border-round px-3 py-2 mb-2 flex flex-wrap align-items-center justify-content-between gap-2 text-xs"
        >
          <div className="flex flex-wrap align-items-center gap-2">
            <Tag value={activePhaseBadge.label} icon={activePhaseBadge.icon} severity={activePhaseBadge.severity} />
            <span className="text-600">
              <strong className={task.ui_phase === 'DUMMY' ? 'text-900' : 'text-500'}>1. Klick-Dummy</strong>
              {' → '}
              <strong className={task.ui_phase === 'UMSETZUNG' ? 'text-900' : 'text-500'}>2. Umsetzung</strong>
            </span>
            <span className="text-400">·</span>
            <span className="text-700">{`Stand: ${taskPhaseStatusLabel(task.ui_phase, status, taskStatusLabel(status), prMerged)}`}</span>
            {typeof task.dummy_state?.round === 'number' && (
              <>
                <span className="text-400">·</span>
                <span className="text-600">Runde {task.dummy_state.round}</span>
              </>
            )}
            {archivedDummyPr?.number && (
              <>
                <span className="text-400">·</span>
                <span className="text-600 font-mono">Dummy-PR #{archivedDummyPr.number}</span>
              </>
            )}
            {task.dummy_state?.approved_by && (
              <>
                <span className="text-400">·</span>
                <span className="text-600">Freigegeben von {task.dummy_state.approved_by}</span>
              </>
            )}
          </div>
          <div className="flex flex-wrap align-items-center gap-2">
            {task.forgejo_pr_url && (
              <a
                href={task.forgejo_pr_url}
                target="_blank"
                rel="noreferrer"
                className="p-button p-button-outlined p-button-sm p-button-secondary no-underline text-xs py-1 px-2"
              >
                <i className="pi pi-external-link mr-1 text-xs" />
                {task.forgejo_pr_number ? `PR #${task.forgejo_pr_number}` : 'Pull-Request'}
              </a>
            )}
            {canChangePhase && task.ui_phase === 'DUMMY' && (
              <Button
                key="dummy-approve"
                type="button"
                size="small"
                label="Dummy freigeben"
                icon="pi pi-check"
                severity="success"
                outlined
                disabled={!canApproveDummy}
                loading={phaseBusy}
                title={
                  canApproveDummy
                    ? 'Klick-Dummy abnehmen und für die Umsetzung freigeben'
                    : 'Nach dem Merge des Dummy-Pull-Requests verfügbar'
                }
                onClick={() => handleDummyPhase('approve')}
              />
            )}
            {canChangePhase && canReturnToDummy && (
              <Button
                key="dummy-return"
                type="button"
                size="small"
                label="Zurück an Dummy"
                icon="pi pi-undo"
                severity="warning"
                outlined
                loading={phaseBusy}
                title="Eine neue Klick-Dummy-Runde starten"
                onClick={() => handleDummyPhase('return')}
              />
            )}
          </div>
        </div>
      )}
      {approvalSummary && (
        <div
          data-testid="dummy-approval-summary"
          className="surface-50 border-1 border-purple-300 border-round px-3 py-2 mb-2 flex flex-column gap-2 text-xs"
        >
          {approvalSummary.status === 'RUNNING' && (
            <div className="flex flex-wrap align-items-center justify-content-between gap-2">
              <div className="flex align-items-center gap-2 text-700">
                <i className="pi pi-spin pi-spinner text-purple-600" />
                <span>
                  KI fasst die Kundenkommentare (Runde {approvalSummary.round ?? task?.dummy_state?.round ?? 1}) als Abschnitt
                  „Am Dummy abgestimmt (Runde {approvalSummary.round ?? task?.dummy_state?.round ?? 1})“ zusammen …
                </span>
              </div>
              {canManageDummySummary && (
                <Button
                  type="button"
                  size="small"
                  text
                  severity="secondary"
                  label="Verwerfen"
                  disabled={summaryBusy}
                  onClick={() => void handleDiscardDummySummary()}
                />
              )}
            </div>
          )}
          {approvalSummary.status === 'FAILED' && (
            <div className="flex flex-wrap align-items-center justify-content-between gap-2">
              <div className="flex align-items-center gap-2 text-orange-800">
                <i className="pi pi-exclamation-triangle" />
                <span>
                  Zusammenfassung der Kundenkommentare fehlgeschlagen:{' '}
                  <strong>{approvalSummary.error || 'Unbekannter Fehler'}</strong>
                </span>
              </div>
              {canManageDummySummary && (
                <div className="flex align-items-center gap-2">
                  <Button
                    type="button"
                    size="small"
                    outlined
                    icon="pi pi-refresh"
                    label="Erneut zusammenfassen"
                    loading={summaryBusy}
                    onClick={() => void handleRetryDummySummary()}
                  />
                  <Button
                    type="button"
                    size="small"
                    text
                    severity="secondary"
                    label="Verwerfen"
                    disabled={summaryBusy}
                    onClick={() => void handleDiscardDummySummary()}
                  />
                </div>
              )}
            </div>
          )}
          {approvalSummary.status === 'DONE' && (
            <>
              <div className="flex flex-wrap align-items-center justify-content-between gap-2">
                <div className="flex flex-wrap align-items-center gap-2">
                  <Tag value="KI-Vorschlag" severity="info" icon="pi pi-sparkles" />
                  <span className="font-semibold text-900">
                    Am Dummy abgestimmt (Runde {approvalSummary.round ?? task?.dummy_state?.round ?? 1})
                  </span>
                  {approvalSummary.model && <span className="text-500">({approvalSummary.model})</span>}
                  <span className="text-600">– bei Bedarf anpassen und in die Beschreibung übernehmen</span>
                </div>
              </div>
              <InputTextarea
                value={summaryDraft}
                onChange={(e) => setSummaryDraft(e.target.value)}
                rows={5}
                autoResize
                aria-label="Vorschlag Abstimmung am Dummy"
                className="w-full text-sm font-mono"
                readOnly={!canManageDummySummary}
              />
              {canManageDummySummary && (
                <div className="flex flex-wrap justify-content-end gap-2">
                  <Button
                    type="button"
                    size="small"
                    text
                    severity="secondary"
                    icon="pi pi-times"
                    label="Verwerfen"
                    disabled={summaryBusy}
                    onClick={() => void handleDiscardDummySummary()}
                  />
                  <Button
                    type="button"
                    size="small"
                    severity="success"
                    icon="pi pi-check"
                    label="In Beschreibung übernehmen"
                    loading={summaryBusy}
                    disabled={!summaryDraft.trim() || summaryBusy}
                    onClick={() => void handleApplyDummySummary()}
                  />
                </div>
              )}
            </>
          )}
        </div>
      )}
      {!showDetailsSidebar && (
        <div className="flex justify-content-between align-items-center bg-gray-50 border-1 surface-border border-round px-3 py-2 mb-2 text-xs">
          <div className="flex align-items-center gap-2 text-600">
            <span className="font-semibold text-800">Eigenschaften ausgeblendet</span>
            <span>·</span>
            <span>Status: <strong>{taskPhaseStatusLabel(effectivePhase, status, taskStatusLabel(status), prMerged)}</strong></span>
            <span>·</span>
            <span>Priorität: <strong>{priority}</strong></span>
          </div>
          <Button
            type="button"
            label="Eigenschaften einblenden"
            icon="pi pi-angle-double-left"
            size="small"
            outlined
            onClick={() => setShowDetailsSidebar(true)}
          />
        </div>
      )}
      {openBlockers.length > 0 && (
        <Message
          severity="warn"
          className="w-full justify-content-start mb-2"
          text={`Hängt ab von: ${openBlockers
            .map((l) => `${l.related_task_key ? `${l.related_task_key} ` : ''}„${l.related_task_title}“ (${taskStatusLabel(l.related_task_status)})`)
            .join(', ')}`}
        />
      )}
      {task?.id && (
        <TaskIncidentNotices
          taskId={task.id}
          refreshKey={incidentStamp}
          onAcknowledged={() => setAutomationStamp((n) => n + 1)}
        />
      )}
      <div className="grid mt-1">
        {/* Linke Hauptspalte: viel Platz zum Schreiben (Jira-Stil) */}
        <div className={`${showDetailsSidebar ? 'col-12 lg:col-8' : 'col-12'} p-fluid flex flex-column gap-3`}>
          <div className="field m-0">
            <label htmlFor="title" className="font-bold text-xs text-600 uppercase">Titel * <span className="font-normal normal-case">(Pflichtfeld)</span></label>
            <InputText
              id="title"
              value={title}
              onChange={(e) => {
                setTitle(e.target.value);
                if (titleError && e.target.value.trim()) setTitleError('');
              }}
              placeholder="z. B. OIDC-Claim-Mapping umsetzen"
              className={`text-base font-semibold${titleError ? ' p-invalid' : ''}`}
              required
              autoFocus
              aria-invalid={Boolean(titleError)}
              aria-describedby={titleError ? 'title-error' : undefined}
            />
            {titleError && (
              <small id="title-error" className="p-error block mt-1" role="alert">
                {titleError}
              </small>
            )}
          </div>

          <div className="field m-0">
            <label htmlFor="description" className="font-bold text-xs text-600 uppercase">
              Beschreibung &amp; Akzeptanzkriterien (Markdown)
            </label>
            <MarkdownEditor
              id="description"
              value={description}
              onChange={setDescription}
              rows={12}
              defaultMode={task?.id ? 'preview' : 'edit'}
              resetKey={visible ? task?.id || 'new' : 'closed'}
              placeholder="Anforderungen, technische Details, Akzeptanzkriterien (Markdown unterstützt)..."
            />
          </div>

          <div className="field m-0">
            <label className="font-bold text-xs text-600 uppercase">Tags (Enter zum Hinzufügen)</label>
            <Chips
              value={tags}
              onChange={(e) => setTags(e.value || [])}
              separator=","
              placeholder={tags.length === 0 ? 'oidc, api, ui' : ''}
            />
            <div className="mt-2">
              <span className="text-xs text-500 block mb-1">
                Bereits vergebene Tags (Klick zum Hinzufügen/Entfernen):
              </span>
              {existingTags.length > 0 ? (
                <div
                  className="flex flex-wrap gap-1 pr-1"
                  style={{ maxHeight: '3.75rem', overflowY: 'auto' }}
                >
                  {existingTags.map((existingTag) => {
                    const isSelected = tags.some(
                      (t) => t.trim().toLowerCase() === existingTag.toLowerCase()
                    );
                    return (
                      <button
                        key={existingTag}
                        type="button"
                        onClick={() => toggleTag(existingTag)}
                        className={`border-1 border-round px-2 py-1 text-xs cursor-pointer flex align-items-center gap-1 transition-colors ${
                          isSelected
                            ? 'bg-purple-600 text-white border-purple-600 font-semibold'
                            : 'bg-white text-700 surface-border hover:surface-100'
                        }`}
                      >
                        <i className={`pi ${isSelected ? 'pi-check' : 'pi-plus'} text-xs`} />
                        <span>{existingTag}</span>
                      </button>
                    );
                  })}
                </div>
              ) : (
                <span className="text-xs text-400 italic">
                  Noch keine Tags in anderen Tasks vergeben.
                </span>
              )}
            </div>
          </div>

          {task?.id && isImagesProfile && (
            <DesignMockupsGallery
              taskId={task.id}
              applicationId={targetApplication?.id || null}
              compact
              onChanged={refreshImageMockupState}
            />
          )}

          {task?.id && <PublicRoadmapPanel kind="task" id={task.id} />}

          <AttachmentPanel
            taskId={task?.id || null}
            pendingFiles={pendingImages}
            onPendingFilesChange={(files) => {
              setPendingImages(files);
              // An einem vorhandenen Task warten hier nur gescheiterte Bilder. Sie gehören zu ihm und zu keinem anderen.
              if (task) setUnsentFor(task.id);
            }}
            listenGlobalPaste={visible}
            onUploadingChange={setUploading}
            readOnly={saving}
            onInsertMarkdown={(md) =>
              setDescription((prev) => (prev ? `${prev}\n\n${md}` : md))
            }
          />

          <div className="surface-50 border-1 surface-border border-round p-3 flex flex-column gap-2" data-testid="task-links">
            <div className="font-bold text-xs text-600 uppercase">Abhängigkeiten & verknüpfte Tasks</div>
            {linkRows.length > 0 ? (
              <div className="flex flex-column gap-1">
                {linkRows.map((row) => (
                  <div
                    key={row.id}
                    className="flex align-items-center justify-content-between gap-2 bg-white border-1 surface-border border-round px-2 py-1 text-xs"
                  >
                    <div className="flex align-items-center gap-2 min-w-0">
                      <Tag value={row.label} severity={row.blocking ? 'warning' : 'info'} />
                      <button
                        type="button"
                        className="tw-touch-target bg-transparent border-none p-0 text-left min-w-0 flex align-items-center gap-1 cursor-pointer"
                        disabled={!row.target || !onSelectTask || !task?.id}
                        title={row.target && onSelectTask && task?.id ? 'Diesen Task öffnen' : row.title}
                        onClick={() => row.target && onSelectTask?.(row.target)}
                      >
                        {row.key && <span className="font-mono font-bold text-purple-700 flex-shrink-0">{row.key}</span>}
                        <span className="font-semibold text-900 white-space-nowrap overflow-hidden text-overflow-ellipsis">
                          {row.title}
                        </span>
                      </button>
                      {row.status && <Tag value={taskStatusLabel(row.status)} severity="secondary" />}
                    </div>
                    <Button
                      type="button"
                      icon="pi pi-times"
                      className="p-button-text p-button-sm p-button-danger"
                      aria-label={`Beziehung zu ${row.key || row.title} entfernen`}
                      onClick={row.remove}
                    />
                  </div>
                ))}
              </div>
            ) : (
              <span className="text-xs text-500">Noch keine Abhängigkeiten oder Beziehungen hinterlegt.</span>
            )}
            <div className="flex flex-wrap gap-2 mt-1">
              <Dropdown
                value={newLinkType}
                options={LINK_RELATION_OPTIONS}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setNewLinkType(e.value)}
                aria-label="Art der Beziehung"
                data-testid="link-relation"
                className="p-inputtext-sm w-16rem"
              />
              <Dropdown
                value={newLinkTargetId}
                options={linkTargetOptions}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setNewLinkTargetId(e.value)}
                placeholder={linkAllProjects || !projectId ? 'Task wählen (alle Projekte)...' : 'Task aus diesem Projekt wählen...'}
                emptyMessage="Keine passenden Tasks"
                filter
                aria-label="Anderer Task"
                data-testid="link-target"
                className="p-inputtext-sm flex-1"
              />
              <Button
                type="button"
                label={task?.id ? 'Verknüpfen' : 'Vormerken'}
                icon="pi pi-link"
                size="small"
                outlined
                loading={linkBusy}
                disabled={!newLinkTargetId}
                onClick={handleAddLink}
              />
            </div>
            <div className="flex flex-wrap align-items-center gap-1 text-xs text-600">
              {projectId && (
                <>
                  {/* TW-520: PrimeReact-Checkbox mit globaler 44×44-px-Trefferfläche statt nativem 13×13-px-Input. */}
                  <Checkbox
                    inputId="link-all-projects"
                    checked={linkAllProjects}
                    onChange={(e) => setLinkAllProjects(Boolean(e.checked))}
                  />
                  <label htmlFor="link-all-projects" className="cursor-pointer py-2">Alle Projekte einbeziehen</label>
                </>
              )}
              {!task?.id && pendingLinks.length > 0 && <span>Vorgemerkte Beziehungen entstehen beim Speichern.</span>}
            </div>
          </div>

          {task?.id && (
            <CommentStream
              taskId={task.id}
              currentProjectId={projectId}
              onAdoptToDescription={(text) => {
                if (description.trim() && description.trim() !== text.trim()) {
                  setPendingAdopt({ text, advance: false });
                  return;
                }
                setDescription(text);
                notify.success('In Task-Beschreibung übernommen – bei Bedarf oben anpassen und speichern.');
              }}
              onAdoptAndAdvance={(text) => {
                if (description.trim() && description.trim() !== text.trim()) {
                  setPendingAdopt({ text, advance: true });
                  return;
                }
                setDescription(text);
                setStatus((prev) => (prev === 'TODO' ? 'IN_PROGRESS' : prev));
                notify.success('Beschreibung übernommen & Status auf "In Bearbeitung" gesetzt. Jetzt noch Speichern klicken.');
              }}
              onSnippetsSaved={onSnippetsSaved}
              onTaskMutated={() => {
                if (task?.id) {
                  api
                    .getTask(task.id)
                    .then((fresh) => {
                      setStatus(fresh.status);
                      setApplicationId(fresh.application_id || null);
                    })
                    .catch(() => undefined);
                  loadLinks(task.id);
                }
                onSaved?.();
              }}
            />
          )}
        </div>

        {/* Rechte Jira-Sidebar: Status, Zuordnung & Governance */}
        {showDetailsSidebar && (
          <div className="col-12 lg:col-4">
            <div className="bg-gray-50 border-1 surface-border border-round p-3 p-fluid flex flex-column gap-2 text-xs">
              <div className="flex align-items-center justify-content-between">
                <div className="font-bold text-500 uppercase">Details</div>
                <Button
                  type="button"
                  icon="pi pi-angle-double-right"
                  label="Ausblenden"
                  size="small"
                  text
                  severity="secondary"
                  className="p-0 text-xs"
                  tooltip="Eigenschaften-Leiste wegklappen"
                  onClick={() => setShowDetailsSidebar(false)}
                />
              </div>

            <div className="grid">
              <div className="col-6 field m-0">
                <label className="font-semibold">Status</label>
                <Dropdown
                  value={status}
                  options={displayStatusOptions}
                  optionLabel="label"
                  optionValue="value"
                  valueTemplate={(option) => option && taskPhaseStatusLabel(effectivePhase, option.value, option.label, prMerged)}
                  ariaLabel="Status"
                  onChange={(e) => setStatus(e.value)}
                  className="p-inputtext-sm"
                />
              </div>
              <div className="col-6 field m-0">
                <label className="font-semibold">Priorität</label>
                <Dropdown
                  value={priority}
                  options={priorityOptions}
                  onChange={(e) => setPriority(e.value)}
                  className="p-inputtext-sm"
                />
              </div>
            </div>

            <div className="field m-0">
              <label htmlFor="taskUiPhase" className="font-semibold">Klick-Dummy-Phase</label>
              <Dropdown
                inputId="taskUiPhase"
                ariaLabel="Klick-Dummy-Phase"
                value={effectivePhase}
                options={uiPhaseOptions}
                optionLabel="label"
                optionValue="value"
                disabled={!canEditUiPhase}
                pt={{ list: { 'aria-label': 'Klick-Dummy-Phase' } }}
                onChange={(e) => setUiPhase((e.value ?? '') as TaskUiPhase)}
                className="p-inputtext-sm"
              />
              {!canEditUiPhase && (
                <small className="text-xs text-500">
                  Phasenwechsel zwischen Klick-Dummy und Umsetzung erfolgt über die Knopf-Leiste oben.
                </small>
              )}
            </div>

            <div className="field m-0">
              <label className="font-semibold">Projekt</label>
              <Dropdown
                optionValue="value"
                value={projectId}
                options={[
                  { label: 'Kein Projekt zugeordnet', value: null },
                  ...projects.map((p) => ({ label: p.name, value: p.id })),
                ]}
                optionLabel="label"
                onChange={(e) => {
                  setProjectId(e.value ?? null);
                  setThreadId(null);
                  setReleaseId(task?.release_id ?? null);
                }}
                disabled={Boolean(task?.id && task.project_id)}
                placeholder="Projekt wählen..."
                className="p-inputtext-sm"
              />
              {task?.id && task.project_id && (
                <small className="text-xs text-500">
                  Projektwechsel gesperrt – nutze „Duplizieren“ für ein anderes Projekt.
                </small>
              )}
            </div>

            {(() => {
              const selectedProj = projects.find((p) => p.id === projectId) || null;
              const primaryProjApp = selectedProj?.applications?.find((a) => a.is_primary) || null;
              const selectedAppObj = applications.find((a) => a.id === applicationId) || null;
              const defaultLabel = projectId
                ? primaryProjApp
                  ? `Standard des Projekts (${primaryProjApp.name})`
                  : 'Standard des Projekts'
                : 'Keine Ziel-Anwendung';
              const isRepoOverride =
                Boolean(applicationId) &&
                Boolean(projectId) &&
                applicationId !== (primaryProjApp?.id ?? null);

              return (
                <div className="field m-0">
                  <label htmlFor="task-target-application" className="font-semibold">
                    Ziel-Anwendung / Repository
                  </label>
                  <Dropdown
                    inputId="task-target-application"
                    optionValue="value"
                    value={applicationId}
                    options={[
                      { label: defaultLabel, value: null },
                      ...applications.map((a) => ({
                        label: a.git_url ? `${a.name} (Repo)` : a.name,
                        value: a.id,
                      })),
                    ]}
                    optionLabel="label"
                    onChange={(e) => {
                      setApplicationId(e.value ?? null);
                      setReleaseId(task?.release_id ?? null);
                    }}
                    filter
                    showClear={Boolean(applicationId)}
                    placeholder={defaultLabel}
                    className="p-inputtext-sm"
                  />
                  {isRepoOverride && (
                    <div
                      className="mt-1 p-1.5 border-round bg-yellow-50 border-1 border-yellow-300 text-yellow-900 flex align-items-center gap-1.5 text-xs"
                      data-testid="task-repo-override-hint"
                    >
                      <i className="pi pi-sitemap text-yellow-700" />
                      <span>
                        Abweichendes Ziel-Repo aktiv:{' '}
                        <strong>{selectedAppObj?.name || task?.application_name || 'Anwendung'}</strong>{' '}
                        (Vorrang vor Projekt-Repo)
                      </span>
                    </div>
                  )}
                </div>
              );
            })()}

            <div className="field m-0">
              <label htmlFor="task-release" className="font-semibold">Release</label>
              <Dropdown
                inputId="task-release"
                ariaLabel="Release"
                optionValue="value"
                value={releaseId ?? ''}
                options={[
                  { label: 'Kein Release', value: '' },
                  ...releaseOptions,
                  ...(releaseId && !releaseOptions.some((option) => option.value === releaseId) ? [{
                    label: assignedReleaseVersion ?? 'Aktuell zugeordnetes Release',
                    value: releaseId,
                    disabled: true,
                  }] : []),
                ]}
                onChange={(e) => setReleaseId(e.value || null)}
                loading={Boolean((applicationId || projectId) && !releases && !releaseLoadFailed)}
                pt={{
                  list: { 'aria-label': 'Release' },
                  item: (options) => ({ 'aria-disabled': options?.context.disabled || undefined }),
                }}
                className="p-inputtext-sm"
              />
              {releaseLoadFailed && <small role="status">Releases konnten nicht geladen werden.</small>}
            </div>

            {projectId && threads.length > 0 && (
              <div className="field m-0">
                <label className="font-semibold text-indigo-700">Feature-Thread / Epic</label>
                <div className="flex align-items-center gap-1">
                <Dropdown
                  optionValue="value"
                  value={threadId}
                  options={[
                    { label: 'Kein spezifischer Thread', value: null },
                    ...threads.map((t) => ({ label: t.title, value: t.id })),
                  ]}
                  optionLabel="label"
                  onChange={(e) => setThreadId(e.value ?? null)}
                  placeholder="Thread zuordnen..."
                  className="p-inputtext-sm flex-1 min-w-0"
                />
                <Button type="button" icon="pi pi-pencil" text rounded className="flex-shrink-0" aria-label="Thread bearbeiten" tooltip="Thread bearbeiten" disabled={!threadId || !threads.find((item) => item.id === threadId)} onClick={() => setEditingThread(threads.find((item) => item.id === threadId) || null)} />
                </div>
              </div>
            )}

            <div className="grid">
              <div className="col-7 field m-0">
                <label className="font-semibold">Kategorie</label>
                <Dropdown
                  value={category}
                  options={categoryOptions}
                  onChange={(e) => setCategory(e.value)}
                  className="p-inputtext-sm"
                />
              </div>
              <div className="col-5 field m-0">
                <label className="font-semibold">Story Points</label>
                <Dropdown
                  value={storyPoints}
                  options={[
                    { label: '1 SP', value: 1 },
                    { label: '2 SP', value: 2 },
                    { label: '3 SP', value: 3 },
                    { label: '5 SP', value: 5 },
                    { label: '8 SP', value: 8 },
                    { label: '13 SP', value: 13 },
                  ]}
                  onChange={(e) => setStoryPoints(e.value)}
                  className="p-inputtext-sm"
                />
              </div>
            </div>

            <div className="field m-0" data-testid="task-kind-field">
              <label htmlFor="taskKind" className="font-semibold">Art</label>
              <Dropdown
                inputId="taskKind"
                value={taskKind}
                options={KIND_OPTIONS}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setTaskKind(e.value)}
                className="p-inputtext-sm"
              />
              {taskKind === 'PRUEFUNG' && (
                <small className="text-600">
                  Die KI liest nur und liefert einen Bericht, der als Kommentar am Task steht. Kein Worktree, keine
                  Überschneidungsprüfung, Abschluss ohne Pull-Request.
                </small>
              )}
            </div>

            <div className="field m-0">
              <label className="font-semibold text-purple-700">KI-Skill (Superpowers)</label>
              <Dropdown
                value={requiredSkill}
                options={skillOptions}
                onChange={(e) => setRequiredSkill(e.value)}
                className="p-inputtext-sm"
              />
            </div>

            <details className="border-top-1 surface-border pt-2" open={Boolean(deviceTarget)}>
              <summary className="cursor-pointer text-500 font-semibold select-none">
                Erweiterte Technik-Details (Zielsystem)
              </summary>
              <div className="field m-0 mt-2">
                <label htmlFor="deviceTarget" className="font-semibold">Zielsystem / Host</label>
                <InputText
                  id="deviceTarget"
                  value={deviceTarget}
                  onChange={(e) => setDeviceTarget(e.target.value)}
                  placeholder="z. B. openshift-app, pi5"
                  className="p-inputtext-sm"
                />
              </div>
            </details>

            <div className="border-top-1 surface-border pt-2 flex flex-column gap-1">
              <div className="flex align-items-center gap-1">
                <Checkbox
                  inputId="isForDeveloper"
                  checked={isForDeveloper}
                  onChange={(e) => setIsForDeveloper(Boolean(e.checked))}
                />
                <label htmlFor="isForDeveloper" className="font-semibold cursor-pointer py-2">
                  Spec / Human Challenge (Dev)
                </label>
              </div>
              <div className="flex align-items-center gap-1">
                <Checkbox
                  inputId="isPaused"
                  checked={isPaused}
                  onChange={(e) => setIsPaused(Boolean(e.checked))}
                />
                <label htmlFor="isPaused" className="font-semibold text-red-600 cursor-pointer py-2">
                  Not-Aus / Pausieren
                </label>
              </div>
            </div>

            {task?.id && (
              <RecordTimestamps
                createdAt={task.created_at}
                updatedAt={task.updated_at}
                className="border-top-1 surface-border pt-2"
              />
            )}

            {/* Verbundene Tasks (Abhängigkeiten + gleicher Thread) mit Absprung */}
            {task?.id && (() => {
              const threadSiblings = threadId
                ? allTasksForLink.filter((t) => t.thread_id === threadId)
                : [];
              if (taskLinks.length === 0 && threadSiblings.length === 0) return null;

              const jumpToTask = (targetId: string) => {
                const found = allTasksForLink.find((t) => t.id === targetId);
                if (found && onSelectTask) onSelectTask(found);
              };

              return (
                <div className="border-top-1 surface-border pt-2 flex flex-column gap-2">
                  <div className="font-bold text-500 uppercase flex align-items-center justify-content-between">
                    <span>Verbundene Tasks</span>
                    <span>{taskLinks.length + threadSiblings.length}</span>
                  </div>

                  {threadId && threads.find((item) => item.id === threadId) && (
                    <button type="button" className="tw-touch-target text-left bg-transparent border-none p-0 cursor-pointer text-indigo-700 font-semibold" onClick={() => setEditingThread(threads.find((item) => item.id === threadId) || null)}>
                      {threads.find((item) => item.id === threadId)?.thread_key ? `${threads.find((item) => item.id === threadId)?.thread_key} · ` : ''}{threads.find((item) => item.id === threadId)?.title}
                    </button>
                  )}
                  {taskLinks.length > 0 && (
                    <div className="flex flex-column gap-1">
                      <span className="text-500 font-semibold">Beziehungen</span>
                      {taskLinks.map((lnk) => {
                        const targetTask = allTasksForLink.find((t) => t.id === lnk.related_task_id);
                        return (
                          <button
                            key={lnk.id}
                            type="button"
                            disabled={!targetTask || !onSelectTask}
                            onClick={() => jumpToTask(lnk.related_task_id)}
                            className="tw-touch-target w-full text-left bg-white border-1 surface-border border-round px-2 py-1.5 flex align-items-center justify-content-between gap-1 cursor-pointer hover:surface-100 transition-colors"
                            title={targetTask && onSelectTask ? 'Zu diesem Task springen' : lnk.related_task_title}
                          >
                            <div className="flex align-items-center gap-1 min-w-0">
                              <Tag
                                value={lnk.relation_label}
                                severity={lnk.link_type === 'BLOCKS' ? 'warning' : 'info'}
                                className="text-xxs px-1 py-0"
                              />
                              {targetTask?.task_key && (
                                <span className="font-mono font-bold text-purple-700 flex-shrink-0">
                                  {targetTask.task_key}
                                </span>
                              )}
                              <span className="text-900 font-medium white-space-nowrap overflow-hidden text-overflow-ellipsis">
                                {lnk.related_task_title}
                              </span>
                            </div>
                            <div className="flex align-items-center gap-1 flex-shrink-0">
                              <Tag value={lnk.related_task_status} severity="secondary" className="text-xxs px-1 py-0" />
                              {targetTask && onSelectTask && <i className="pi pi-arrow-right text-500 text-xs" />}
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}

                  {threadSiblings.length > 0 && (
                    <div className="flex flex-column gap-1">
                      <span className="text-indigo-700 font-semibold">Im selben Thread</span>
                      <div className="flex flex-column gap-1" style={{ maxHeight: '10rem', overflowY: 'auto' }}>
                        {threadSiblings.map((sib) => (
                          <button
                            key={sib.id}
                            type="button"
                            disabled={!onSelectTask}
                            onClick={() => onSelectTask?.(sib)}
                            className="tw-touch-target w-full text-left bg-white border-1 surface-border border-round px-2 py-1.5 flex align-items-center justify-content-between gap-1 cursor-pointer hover:surface-100 transition-colors"
                            title="Zu diesem Thread-Task springen"
                          >
                            <div className="flex align-items-center gap-1 min-w-0">
                              {sib.task_key && (
                                <span className="font-mono font-bold text-purple-700 flex-shrink-0">
                                  {sib.task_key}
                                </span>
                              )}
                              <span className="text-900 font-medium white-space-nowrap overflow-hidden text-overflow-ellipsis">
                                {sib.title}
                              </span>
                            </div>
                            <div className="flex align-items-center gap-1 flex-shrink-0">
                              <Tag value={sib.status} severity="secondary" className="text-xxs px-1 py-0" />
                              {onSelectTask && <i className="pi pi-arrow-right text-500 text-xs" />}
                            </div>
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              );
            })()}

            {task?.id && (
              <div className="mt-2 p-2 border-round border-1 surface-border bg-white flex flex-column gap-2 text-xs">
                <div className="font-bold text-700">Aktionen &amp; KI</div>
                <div className="flex flex-wrap gap-2">
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="secondary"
                    icon="pi pi-copy"
                    label="Duplizieren"
                    // TW-519: flex-auto statt flex-1 – Breite nach Beschriftung, sonst wird der Text bei 375/390 px abgeschnitten; bei Platzmangel bricht die Zeile um.
                    className="flex-auto"
                    tooltip="Task im selben oder in ein anderes Projekt duplizieren"
                    onClick={() => setDuplicateOpen(true)}
                  />
                  {onOpenRunLogs && (
                    <Button
                      type="button"
                      size="small"
                      outlined
                      severity="secondary"
                      icon="pi pi-history"
                      label="Run-Logs"
                      className="flex-auto"
                      onClick={() => onOpenRunLogs(task)}
                    />
                  )}
                  {aiButton && onOpenAiImplement && (
                    // TW-387: Eigene Hülle – PrimeReact hängt einen deaktivierten Knopf mit showOnDisabled
                    // in ein fremdes Wrapper-div um. Ohne Hülle scheitert React beim Ausblenden
                    // (z. B. Not-Aus während eines Laufs) mit removeChild und die Seite bleibt leer.
                    <span className="tw-tooltip-host flex-auto flex">
                      <Button
                        type="button"
                        size="small"
                        outlined
                        severity="info"
                        icon={aiButton.icon}
                        label={aiButton.label}
                        disabled={aiButton.disabled}
                        tooltip={aiButton.tooltip}
                        tooltipOptions={{ position: 'top', showOnDisabled: true }}
                        className="flex-1"
                        onClick={() => onOpenAiImplement(task)}
                      />
                    </span>
                  )}
                  {aiRunActive && canCancelRun && (
                    <Button
                      type="button"
                      size="small"
                      outlined
                      severity="danger"
                      icon="pi pi-stop-circle"
                      label="Lauf abbrechen"
                      className="flex-auto"
                      disabled={cancellingRun}
                      data-testid="task-cancel-run-btn"
                      onClick={() => setCancelRunConfirmOpen(true)}
                    />
                  )}
                </div>
                {cancelRunNotice && (
                  <Message
                    severity={cancelRunNotice.severity}
                    text={cancelRunNotice.text}
                    className="w-full justify-content-start text-xs"
                    data-testid="task-cancel-run-notice"
                  />
                )}
                {aiButton?.hint && (
                  <small className="text-600 flex align-items-center gap-1" data-testid="ai-implement-hint">
                    <i className="pi pi-info-circle" />
                    {aiButton.hint}
                  </small>
                )}
                {!aiRunActive && effectiveLastRunNotice?.cli_outcome === 'ZEITLIMIT' && (
                  <Message
                    severity={effectiveLastRunNotice.worktree_has_changes === false ? 'error' : 'warn'}
                    text={effectiveLastRunNotice.message}
                    className="w-full justify-content-start text-xs"
                    data-testid="task-timeout-notice"
                  />
                )}
                {effectiveLastRunUsage && (
                  <div className="border-top-1 surface-border pt-2">
                    <RunUsageSummary info={effectiveLastRunUsage} label="Letzter KI-Lauf" />
                  </div>
                )}
              </div>
            )}

            {task?.id && (
              <div className="mt-2 p-2 border-round border-1 surface-border bg-white">
                <DeliveryStatus taskId={task.id} refreshKey={liveAi?.status ?? task.status} />
              </div>
            )}

            {task?.id && (
              <Button
                type="button"
                size="small"
                outlined
                severity="secondary"
                icon="pi pi-map"
                label="Wo steht dieser Task?"
                className="mt-2 w-full"
                onClick={() => setFlowVisible(true)}
              />
            )}

            {task?.id && (
              <AutomationRunPanel
                task={{ id: task.id, status: liveAi?.status ?? task.status }}
                onTaskChanged={refreshAfterAutomation}
                refreshKey={automationStamp}
                onOpenPullRequest={onOpenAiImplement ? () => onOpenAiImplement(task) : undefined}
              />
            )}
          </div>
        </div>
        )}
      </div>

      <CancelRunConfirmDialog
        visible={cancelRunConfirmOpen}
        loading={cancellingRun}
        runTitle={task?.task_key ? `${task.task_key} · ${task.title}` : task?.title}
        onCancel={() => setCancelRunConfirmOpen(false)}
        onConfirm={handleConfirmCancelRun}
      />

      <Dialog
        header="Bestehende Beschreibung vorhanden"
        visible={Boolean(pendingAdopt)}
        style={{ width: '480px', maxWidth: '94vw' }}
        modal
        onHide={() => setPendingAdopt(null)}
        footer={
          <div className="flex flex-wrap justify-content-end gap-2">
            <Button
              type="button"
              label="Abbrechen"
              className="p-button-text"
              onClick={() => setPendingAdopt(null)}
            />
            <Button
              type="button"
              label="Unten anhängen"
              icon="pi pi-plus"
              outlined
              onClick={() => {
                if (!pendingAdopt) return;
                setDescription((prev) => `${prev.trimEnd()}\n\n---\n\n${pendingAdopt.text}`);
                if (pendingAdopt.advance) {
                  setStatus((prev) => (prev === 'TODO' || prev === 'REFINEMENT' ? 'IN_PROGRESS' : prev));
                  notify.success('Unten angehängt & Status auf "In Bearbeitung" gesetzt. Jetzt noch Speichern klicken.');
                } else {
                  notify.success('Unten an bestehende Beschreibung angehängt (mit Strg+Z rückgängig machbar).');
                }
                setPendingAdopt(null);
              }}
            />
            <Button
              type="button"
              label="Ersetzen"
              icon="pi pi-refresh"
              severity="warning"
              onClick={() => {
                if (!pendingAdopt) return;
                setDescription(pendingAdopt.text);
                if (pendingAdopt.advance) {
                  setStatus((prev) => (prev === 'TODO' || prev === 'REFINEMENT' ? 'IN_PROGRESS' : prev));
                  notify.success('Beschreibung ersetzt & Status auf "In Bearbeitung" gesetzt. Jetzt noch Speichern klicken.');
                } else {
                  notify.success('Beschreibung ersetzt (mit Strg+Z rückgängig machbar).');
                }
                setPendingAdopt(null);
              }}
            />
          </div>
        }
      >
        <p className="m-0 text-sm text-700 line-height-3">
          Im Feld <strong>Beschreibung &amp; Akzeptanzkriterien</strong> steht bereits Text. Möchtest du ihn{' '}
          <strong>ersetzen</strong> oder die KI-Antwort <strong>unten anhängen</strong>?
        </p>
      </Dialog>

      <DuplicateTaskDialog
        visible={duplicateOpen}
        task={task || null}
        onHide={() => setDuplicateOpen(false)}
        onDuplicated={() => {
          onSnippetsSaved?.();
        }}
      />
    </Dialog>
      <Dialog
        header="So läuft ein Task durch KIKokon"
        visible={flowVisible}
        style={{ width: '1100px', maxWidth: '97vw' }}
        onHide={() => setFlowVisible(false)}
        dismissableMask
      >
        {flowVisible && task && <TaskFlowView task={{ ...task, links: taskLinks, status }} />}
      </Dialog>
      <ThreadDialog visible={Boolean(editingThread)} projectId={projectId || ''} thread={editingThread} onClose={() => setEditingThread(null)} onSaved={() => {
        onSaved?.();
        if (projectId) api.getThreads(projectId).then(setThreads).catch(() => setThreads([]));
        if (task?.id) loadLinks(task.id);
      }} baseZIndex={3000} />
    </>
  );
};
