import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { Badge } from 'primereact/badge';
import { DataTable } from 'primereact/datatable';
import { Column } from 'primereact/column';
import { Button } from 'primereact/button';
import { InputText } from 'primereact/inputtext';
import { IconField } from 'primereact/iconfield';
import { InputIcon } from 'primereact/inputicon';
import { Dropdown } from 'primereact/dropdown';
import { MultiSelect } from 'primereact/multiselect';
import { Checkbox } from 'primereact/checkbox';
import { OverlayPanel } from 'primereact/overlaypanel';
import { Tag } from 'primereact/tag';
import { Card } from 'primereact/card';
import { Dialog } from 'primereact/dialog';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { PlanStepBadge } from '../components/PlanStepBadge';
import { ReleasePositionBadge } from '../components/ReleasePositionBadge';
import { compareThreadLabels, isClosedRelease, isClosedThread } from '../utils/closedFilter';
import { sortByReleaseOrder } from '../utils/releaseOrder';
import { projectFilterOptions, releaseFilterOptions } from '../utils/taskFilterOptions';
import { api } from '../api/client';
import { mergeWithWorktreeConfirmation } from '../utils/mergeWithWorktreeConfirmation';
import { useActiveProject } from '../context/ProjectContext';
import { useReleaseGate } from '../context/ReleaseGateContext';
import { useNotify } from '../context/ToastContext';
import { Task, TaskUiPhase, CodeSnippet, BurndownStats, Project, ProjectThread, TaskReleaseOption } from '../types';
import { TaskDialog } from '../components/TaskDialog';
import { ThreadDialog } from '../components/ThreadDialog';
import { formatDateTime } from '../utils/dateTime';
import { resolveThreadDeepLink, toggleSelectedThread } from '../utils/threadNavigation';
import { YamlEditorModal } from '../components/YamlEditorModal';
import { AiAssistantModal } from '../components/AiAssistantModal';
import { AgentRunLogModal } from '../components/AgentRunLogModal';
import { CommentStream } from '../components/CommentStream';
import { BurndownWidget } from '../components/BurndownWidget';
import { BoardThreadOverlay } from '../components/BoardThreadOverlay';
import { DuplicateTaskDialog } from '../components/DuplicateTaskDialog';
import { OverlapCheckPanel } from '../components/OverlapCheckPanel';
import { RepoHealthBanner } from '../components/RepoHealthBanner';
import {
  TQL_EXAMPLES,
  TQL_FIELD_HINTS,
  evaluateTql,
  isTqlQuery,
  matchesPlainSearch,
  parseTql,
} from '../utils/tql';
import { AI_DONE_HINT, AI_DONE_LABEL, getAiImplementState, isAiDoneAwaitingRelease } from '../utils/aiImplementState';
import { taskCreatedMessage } from '../utils/taskCreated';
import { unsentFilesMessage, uploadTaskFiles } from '../utils/uploadTaskFiles';
import {
  TASK_STATUS_OPTIONS,
  TASK_UI_PHASE_FILTER_OPTIONS,
  taskPhaseBadge,
  taskPhaseStatusLabel,
  taskStatusLabel,
} from '../utils/taskPhase';
import { BacklogGroomingPanel } from '../components/BacklogGroomingPanel';
import { appLocalStorage } from '../utils/appStorage';

const BOARD_COLUMNS = [
  { status: 'TODO' as const, label: 'BEREIT', dot: '#64748B', next: 'REFINEMENT' as const, nextLabel: 'Schärfen' },
  { status: 'REFINEMENT' as const, label: 'SCHÄRFUNG', dot: '#8B5CF6', next: 'IN_PROGRESS' as const, nextLabel: 'Starten' },
  { status: 'IN_PROGRESS' as const, label: 'IN ARBEIT', dot: '#3D7BD9', next: 'APPROVED' as const, nextLabel: 'Freigeben' },
  { status: 'APPROVED' as const, label: 'FREIGEGEBEN (PR)', dot: '#0D9488', next: 'REVIEW' as const, nextLabel: 'PR mergen' },
  { status: 'REVIEW' as const, label: 'REVIEW / TEST', dot: '#D9822B', next: 'DONE' as const, nextLabel: 'Erledigen' },
  { status: 'DONE' as const, label: 'ERLEDIGT', dot: '#1E8A6E', next: 'CLOSED' as const, nextLabel: 'Schließen' },
  { status: 'CLOSED' as const, label: 'GESCHLOSSEN', dot: '#475569', next: null, nextLabel: '' },
] as const;

type BoardColumnStatus = (typeof BOARD_COLUMNS)[number]['status'];
const VISIBLE_COLUMNS_KEY = 'tw_tasks_visible_columns_v2';
const DEFAULT_VISIBLE_COLUMNS: BoardColumnStatus[] = BOARD_COLUMNS.map((c) => c.status).filter((s) => s !== 'CLOSED');

export const TasksPage: React.FC = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const { activeProjectId } = useActiveProject();
  const notify = useNotify();
  const runWithRelease = useReleaseGate();
  const [viewMode, setViewMode] = useState<'board' | 'table'>('board');
  const [scopeTab, setScopeTab] = useState<'ALL' | 'STORIES' | 'SPECS'>('ALL');
  const [guideBannerDismissed, setGuideBannerDismissed] = useState(false);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectsLoaded, setProjectsLoaded] = useState(false);
  const [burndownStats, setBurndownStats] = useState<BurndownStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [savedFilters] = useState(() => {
    try {
      const raw = appLocalStorage.getItem('tw_tasks_filters');
      return raw ? JSON.parse(raw) : {};
    } catch {
      return {};
    }
  });
  const [globalFilter, setGlobalFilter] = useState<string>(savedFilters.globalFilter || '');
  const [deepLinkBanner, setDeepLinkBanner] = useState<string | null>(null);
  const [selectedProjectIds, setSelectedProjectIds] = useState<string[]>(() => {
    if (Array.isArray(savedFilters.selectedProjectIds)) {
      return savedFilters.selectedProjectIds;
    }
    return savedFilters.selectedProjectId ? [savedFilters.selectedProjectId] : [];
  });
  const [selectedType, setSelectedType] = useState<string | null>(
    typeof savedFilters.selectedType === 'string' ? savedFilters.selectedType : null
  );
  const [selectedCategory, setSelectedCategory] = useState<string | null>(
    typeof savedFilters.selectedCategory === 'string' ? savedFilters.selectedCategory : null
  );
  const [groomingVisible, setGroomingVisible] = useState(false);
  /** Nur Tasks zeigen, an denen gerade eine KI-Umsetzung läuft (TW-106). */
  const [onlyAiRunning, setOnlyAiRunning] = useState<boolean>(savedFilters.onlyAiRunning === true);
  /** Nur Tasks zeigen, deren KI-Umsetzung fertig ist und die auf die Freigabe warten (TW-105). */
  const [onlyAiDone, setOnlyAiDone] = useState<boolean>(savedFilters.onlyAiDone === true);
  const [selectedStatus, setSelectedStatus] = useState<string | null>(
    typeof savedFilters.selectedStatus === 'string' ? savedFilters.selectedStatus : null
  );
  const [selectedUiPhase, setSelectedUiPhase] = useState<TaskUiPhase | null>(
    typeof savedFilters.selectedUiPhase === 'string' ? (savedFilters.selectedUiPhase as TaskUiPhase) : null
  );
  // ?tag=konzept-th30 (Link aus dem Konzept) filtert direkt auf die Tasks eines Konzepts
  const [selectedTag, setSelectedTag] = useState<string | null>(
    () => new URLSearchParams(window.location.search).get('tag') || null,
  );
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
  // TW-341: Release-Filter (Projekt- oder Anwendungsrelease); Board und Liste folgen dann der Release-Reihenfolge.
  const [selectedReleaseId, setSelectedReleaseId] = useState<string | null>(
    typeof savedFilters.selectedReleaseId === 'string' ? savedFilters.selectedReleaseId : null
  );
  const [releaseOptions, setReleaseOptions] = useState<TaskReleaseOption[]>([]);
  const [editingThread, setEditingThread] = useState<{ projectId: string; thread: ProjectThread } | null>(null);
  const [showWontDo, setShowWontDo] = useState(false);
  const [groupByThread, setGroupByThread] = useState<boolean>(() => {
    try {
      return appLocalStorage.getItem('tw_tasks_group_by_thread') === '1';
    } catch {
      return false;
    }
  });
  const [showThreadLines, setShowThreadLines] = useState<boolean>(() => {
    try {
      const raw = appLocalStorage.getItem('tw_tasks_thread_lines');
      return raw === null ? true : raw === '1';
    } catch {
      return true;
    }
  });
  const [onlyActiveThreads, setOnlyActiveThreads] = useState<boolean>(() => {
    try {
      return appLocalStorage.getItem('tw_tasks_only_active_threads') === '1';
    } catch {
      return false;
    }
  });
  // „Abgeschlossen“: geschlossene Tasks und abgeschlossene Threads erst auf Wunsch zeigen
  const [showClosed, setShowClosed] = useState<boolean>(() => {
    try {
      return appLocalStorage.getItem('tw_tasks_show_closed') === '1';
    } catch {
      return false;
    }
  });
  const [hoveredTaskId, setHoveredTaskId] = useState<string | null>(null);
  const [draggedTaskId, setDraggedTaskId] = useState<string | null>(null);
  const [dragOverColumnKey, setDragOverColumnKey] = useState<string | null>(null);
  const [duplicateTaskTarget, setDuplicateTaskTarget] = useState<Task | null>(null);
  const [pendingReviewGuardTask, setPendingReviewGuardTask] = useState<Task | null>(null);
  const [pendingInProgressGuardTask, setPendingInProgressGuardTask] = useState<Task | null>(null);
  const [inProgressCanStart, setInProgressCanStart] = useState<boolean | null>(null);
  const boardContainerRef = useRef<HTMLDivElement | null>(null);
  const [visibleBoardColumns, setVisibleBoardColumns] = useState<BoardColumnStatus[]>(() => {
    try {
      // v2: Standard ohne Spalte „Geschlossen“ (ältere gespeicherte Auswahl wird einmalig zurückgesetzt)
      const raw = appLocalStorage.getItem(VISIBLE_COLUMNS_KEY);
      if (raw) {
        const parsed = JSON.parse(raw) as BoardColumnStatus[];
        if (Array.isArray(parsed)) return parsed;
      }
    } catch {
      // ignore
    }
    return DEFAULT_VISIBLE_COLUMNS;
  });

  useEffect(() => {
    try {
      appLocalStorage.setItem(VISIBLE_COLUMNS_KEY, JSON.stringify(visibleBoardColumns));
      appLocalStorage.setItem('tw_tasks_show_closed', showClosed ? '1' : '0');
      appLocalStorage.setItem('tw_tasks_group_by_thread', groupByThread ? '1' : '0');
      appLocalStorage.setItem('tw_tasks_thread_lines', showThreadLines ? '1' : '0');
      appLocalStorage.setItem('tw_tasks_only_active_threads', onlyActiveThreads ? '1' : '0');
    } catch {
      // ignore
    }
  }, [visibleBoardColumns, groupByThread, showThreadLines, onlyActiveThreads, showClosed]);

  // Modals state
  const [isTaskDialogVisible, setIsTaskDialogVisible] = useState(false);
  const [currentTask, setCurrentTask] = useState<Task | null>(null);

  const [isYamlModalVisible, setIsYamlModalVisible] = useState(false);
  const [yamlTaskId, setYamlTaskId] = useState<string>('');

  const [isAiModalVisible, setIsAiModalVisible] = useState(false);
  const [aiTask, setAiTask] = useState<Task | null>(null);

  const [isLogModalVisible, setIsLogModalVisible] = useState(false);
  const [logTask, setLogTask] = useState<Task | null>(null);

  const [expandedRows, setExpandedRows] = useState<any>(null);
  const [taskDetailsById, setTaskDetailsById] = useState<Record<string, Task>>({});

  const loadTaskDetail = (taskId: string) => {
    api
      .getTask(taskId)
      .then((detail) => setTaskDetailsById((prev) => ({ ...prev, [taskId]: detail })))
      .catch(() => null);
  };

  const tqlHelpRef = useRef<OverlayPanel | null>(null);

  const loadTasks = async () => {
    setLoading(true);
    try {
      const trimmedFilter = globalFilter.trim();
      const singleProjectId = selectedProjectIds.length === 1 ? selectedProjectIds[0] : undefined;
      const [tasksData, statsData] = await Promise.all([
        api.getTasks({
          // Release gewählt: ohne Projektfilter laden, damit projektlose Anwendungstasks dabei sind
          project_id: selectedReleaseId ? undefined : singleProjectId,
          release_id: selectedReleaseId || undefined,
          category: selectedCategory || undefined,
          status: selectedStatus || undefined,
          search: trimmedFilter && !isTqlQuery(trimmedFilter) ? trimmedFilter : undefined,
        }),
        api.getBurndownStats({
          project_id: singleProjectId,
        }),
      ]);
      setTasks(tasksData);
      setBurndownStats(statsData);
    } catch (err) {
      console.error('Failed to load tasks or burndown stats', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    api.getProjects().then(setProjects).catch(() => null).finally(() => setProjectsLoaded(true));
    api.getTaskReleaseOptions().then(setReleaseOptions).catch(() => null);
  }, []);
  useEffect(() => {
    if (!projectsLoaded) return;
    const resolved = resolveThreadDeepLink(`${location.pathname}${location.search}`, projects);
    if (!resolved) return;
    if (resolved.thread) {
      const project = projects.find((item) => item.threads?.some((thread) => thread.id === resolved.thread?.id));
      if (project) setEditingThread({ projectId: project.id, thread: resolved.thread });
    } else if (resolved.notFound) {
      notify.error('Thread nicht gefunden');
    }
    navigate(`${resolved.pathname}${resolved.search}`, { replace: true });
  }, [location.pathname, location.search, projects, projectsLoaded, navigate, notify]);


  useEffect(() => {
    setSelectedProjectIds(activeProjectId ? [activeProjectId] : []);
  }, [activeProjectId]);

  useEffect(() => {
    try {
      appLocalStorage.setItem(
        'tw_tasks_filters',
        JSON.stringify({
          globalFilter,
          selectedProjectIds,
          selectedType,
          selectedCategory,
          selectedStatus,
          selectedUiPhase,
          onlyAiRunning,
          onlyAiDone,
          selectedReleaseId,
        })
      );
    } catch {
      // ignore storage errors
    }
  }, [globalFilter, selectedProjectIds, selectedType, selectedCategory, selectedStatus, selectedUiPhase, onlyAiRunning, onlyAiDone, selectedReleaseId]);

  useEffect(() => {
    loadTasks();
  }, [selectedProjectIds, selectedCategory, selectedStatus, selectedReleaseId]);

  useEffect(() => {
    // F-18: Vorbefüllter State aus Deep-Link
    if (location.state?.origin_ticket_id) {
      setDeepLinkBanner(`🔗 Geöffnet über Deep-Link aus Service-Desk-Ticket: ${location.state.origin_ticket_id}`);
      if (location.state.prefilled?.search_term) {
        setGlobalFilter(location.state.prefilled.search_term);
      }
    }
  }, [location.state]);

  useEffect(() => {
    const params = new URLSearchParams(location.search);
    const stateHighlightId = (location.state as { highlight_task_id?: string } | null)?.highlight_task_id || null;
    const taskId = params.get('task') || params.get('taskId') || stateHighlightId;
    if (!taskId) return;
    const match = tasks.find((t) => t.id === taskId);
    if (match) {
      setCurrentTask(match);
      setIsTaskDialogVisible(true);
      return;
    }
    if (!loading) {
      api
        .getTask(taskId)
        .then((fetched) => {
          setCurrentTask(fetched);
          setIsTaskDialogVisible(true);
        })
        .catch(() => null);
    }
  }, [location.search, location.state, tasks, loading]);

  const searchParams = new URLSearchParams(location.search);
  const returnTo = searchParams.get('returnTo');
  const returnLabel = searchParams.get('returnLabel');

  const closeTaskDialog = () => {
    setIsTaskDialogVisible(false);
    if (returnTo) {
      navigate(returnTo);
    } else if (
      searchParams.get('task') ||
      searchParams.get('taskId') ||
      (location.state as { highlight_task_id?: string } | null)?.highlight_task_id
    ) {
      navigate('/tasks', { replace: true, state: null });
    }
  };

  const handleSaveTask = async (taskData: Partial<Task>, pendingFiles?: File[]) => {
    try {
      const saved = await runWithRelease({ taskId: currentTask?.id, draft: taskData }, (releaseId) => {
        const payload = releaseId ? { ...taskData, release_id: releaseId } : taskData;
        return currentTask ? api.updateTask(currentTask.id, payload) : api.createTask(payload);
      });
      if (!saved) return false;
      const savedTaskId = saved.id;
      const { unsentFiles, reason } = await uploadTaskFiles(savedTaskId, pendingFiles);
      if (unsentFiles.length > 0) {
        notify.error(unsentFilesMessage(saved.task_key, reason));
        // Ab jetzt zeigt der Dialog den gespeicherten Task, erneutes Speichern legt also keinen zweiten an
        setCurrentTask(saved);
        await loadTasks();
        return { taskId: savedTaskId, unsentFiles };
      }
      if (!currentTask) notify.success(taskCreatedMessage(saved));
      await loadTasks();
      if (returnTo) {
        navigate(returnTo);
      }
      return true;
    } catch (err: any) {
      notify.error(`Speichern fehlgeschlagen, deine Eingaben sind noch im Dialog: ${err.message || 'unbekannter Fehler'}`);
      return false;
    }
  };

  const handleDeleteTask = (task: Task) => {
    confirmDialog({
      message: `Möchtest du den Task "${task.title}" wirklich löschen? Alle verknüpften YAML-Snippets werden ebenfalls entfernt.`,
      header: 'Task löschen',
      icon: 'pi pi-exclamation-triangle',
      acceptClassName: 'p-button-danger',
      acceptLabel: 'Löschen',
      rejectLabel: 'Abbrechen',
      accept: async () => {
        try {
          await api.deleteTask(task.id);
          loadTasks();
        } catch (err: any) {
          notify.error(err.message || 'Fehler beim Löschen');
        }
      },
    });
  };

  // Row Expansion Template (Detailed Snippets)
  const rowExpansionTemplate = (row: Task) => {
    const data = taskDetailsById[row.id] || row;
    return (
      <div className="p-3 surface-50 border-round flex flex-column gap-3">
        {data.description && (
          <div className="surface-card p-3 border-round border-1 surface-border shadow-1">
            <div className="font-semibold text-xs text-500 uppercase mb-2">
              Beschreibung / Fehlertext
            </div>
            <div
              className="text-sm text-800 line-height-3"
              style={{ whiteSpace: 'pre-wrap', maxHeight: '16rem', overflowY: 'auto' }}
            >
              {data.description}
            </div>
          </div>
        )}

        <div className="flex justify-content-between align-items-center">
          <span className="font-semibold text-sm text-800">
            Verknüpfte YAML & Code Snippets für "{data.title}"
          </span>
          <Button
            label="Neues Snippet"
            icon="pi pi-plus"
            size="small"
            className="p-button-outlined p-button-sm"
            onClick={() => {
              setYamlTaskId(data.id);
              setIsYamlModalVisible(true);
            }}
          />
        </div>

        {data.snippets && data.snippets.length > 0 ? (
          <div className="flex flex-column gap-3">
            {data.snippets.map((snip: CodeSnippet) => (
              <div key={snip.id} className="surface-card p-3 border-round border-1 surface-border shadow-1">
                <div className="flex justify-content-between align-items-center mb-2">
                  <div className="flex align-items-center gap-2">
                    <span className="font-semibold text-sm">{snip.title}</span>
                    <span className="text-xs bg-gray-100 text-600 px-2 py-0.5 border-round font-medium">
                      {snip.snippet_type}
                    </span>
                    {['HA_AUTOMATION', 'HA_SCRIPT', 'ESPHOME_YAML', 'K8S_MANIFEST', 'OPENAPI_SPEC', 'GENERIC_YAML'].includes(snip.snippet_type) ? (
                      snip.is_valid_yaml ? (
                        <Tag severity="success" value="Valides YAML" icon="pi pi-check" />
                      ) : (
                        <Tag severity="danger" value="Syntax-Fehler" icon="pi pi-exclamation-triangle" />
                      )
                    ) : (
                      <Tag severity="info" value="Code-Entwurf" icon="pi pi-code" />
                    )}
                  </div>
                </div>
                <pre className="p-3 surface-900 text-purple-300 border-round text-xs overflow-x-auto m-0">
                  <code>{snip.code_content}</code>
                </pre>
              </div>
            ))}
          </div>
        ) : (
          <div className="text-500 text-xs py-2">
            Noch keine Code-Snippets hinterlegt. Erstelle eines manuell oder lass den lokalen KI-Assistenten eins generieren.
          </div>
        )}

        {/* Diskussions- & @Mentions-Stream */}
        <div className="mt-3">
          <CommentStream taskId={data.id} title={data.title} />
        </div>
      </div>
    );
  };

  const handleToggleTaskPause = async (task: Task) => {
    try {
      await api.toggleTaskPause(task.id);
      loadTasks();
    } catch (err: any) {
      notify.error(`Fehler beim Ändern des Pausen-Status: ${err.message}`);
    }
  };

  const handleSyncForgejo = async (task: Task) => {
    try {
      await api.syncTaskToForgejo(task.id);
      loadTasks();
    } catch (err: any) {
      notify.error(`Forgejo-Übergabe fehlgeschlagen: ${err.message}`);
    }
  };

  const getThreadDocsHint = (task: Task): { threadKey?: string } | null => {
    if (task.status !== 'APPROVED' || !task.thread_id) return null;
    for (const p of projects) {
      const th = (p.threads || []).find((t) => t.id === task.thread_id);
      if (th) {
        const hasDocs =
          Boolean((th.documentation_markdown || '').trim()) &&
          Boolean((th.runbook_markdown || '').trim());
        return hasDocs ? null : { threadKey: th.thread_key };
      }
    }
    return null;
  };

  const actionBodyTemplate = (rowData: Task) => {
    const aiState = getAiImplementState(rowData);
    return (
      <div className="flex align-items-center gap-1 justify-content-end">
        {!rowData.forgejo_issue_number && rowData.project_id && (
          <Button
            icon="pi pi-external-link"
            tooltip="An Forgejo als Issue übergeben"
            aria-label="An Forgejo als Issue übergeben"
            tooltipOptions={{ position: 'top' }}
            className="p-button-rounded p-button-text p-button-info"
            onClick={() => handleSyncForgejo(rowData)}
          />
        )}
        {/* Not-Aus / Pause Button */}
        <Button
          icon={rowData.is_paused ? 'pi pi-play' : 'pi pi-pause'}
          tooltip={rowData.is_paused ? 'Task fortsetzen (Not-Aus aufheben)' : 'Not-Aus: Task pausieren'}
          aria-label={rowData.is_paused ? 'Task fortsetzen' : 'Task pausieren'}
          tooltipOptions={{ position: 'top' }}
          className={`p-button-rounded p-button-text ${rowData.is_paused ? 'p-button-success' : 'p-button-warning'}`}
          onClick={() => handleToggleTaskPause(rowData)}
        />
        <Button
          icon="pi pi-history"
          tooltip="KI-Ausführungsprotokoll & Timeline"
          aria-label="KI-Ausführungsprotokoll"
          tooltipOptions={{ position: 'top' }}
          className="p-button-rounded p-button-text p-button-help"
          onClick={() => {
            setLogTask(rowData);
            setIsLogModalVisible(true);
          }}
        />
        {rowData.has_active_ai_run ? (
          <span title={aiState.tooltip}>
            <Button
              icon="pi pi-spin pi-spinner"
              disabled
              aria-label="KI-Lauf aktiv"
              className="p-button-rounded p-button-text p-button-primary"
            />
          </span>
        ) : aiState.canStart ? (
          <Button
            icon={aiState.icon}
            aria-label={aiState.label}
            tooltip={aiState.tooltip}
            tooltipOptions={{ position: 'top' }}
            className="p-button-rounded p-button-text p-button-primary"
            onClick={() => {
              setAiTask(rowData);
              setIsAiModalVisible(true);
            }}
          />
        ) : null}
        <Button
          icon="pi pi-code"
          tooltip="YAML Snippet"
          aria-label="YAML Snippet"
          tooltipOptions={{ position: 'top' }}
          className="p-button-rounded p-button-text p-button-secondary"
          onClick={() => {
            setYamlTaskId(rowData.id);
            setIsYamlModalVisible(true);
          }}
        />
        <Button
          icon="pi pi-copy"
          tooltip="Task duplizieren (auch in anderes Projekt)"
          aria-label="Task duplizieren"
          tooltipOptions={{ position: 'top' }}
          className="p-button-rounded p-button-text p-button-secondary"
          onClick={() => setDuplicateTaskTarget(rowData)}
        />
        <Button
          icon="pi pi-pencil"
          tooltip="Bearbeiten"
          aria-label="Bearbeiten"
          tooltipOptions={{ position: 'top' }}
          className="p-button-rounded p-button-text p-button-info"
          onClick={() => {
            setCurrentTask(rowData);
            setIsTaskDialogVisible(true);
          }}
        />
        <Button
          icon="pi pi-trash"
          tooltip="Löschen"
          aria-label="Löschen"
          tooltipOptions={{ position: 'top' }}
          className="p-button-rounded p-button-text p-button-danger"
          onClick={() => handleDeleteTask(rowData)}
        />
      </div>
    );
  };

  const statusOptions = [
    { label: 'Alle Status', value: null },
    ...TASK_STATUS_OPTIONS,
  ];

  const typeOptions = [
    { label: 'Alle Typen', value: null },
    { label: '🐞 Bugs & Incidents', value: 'BUG' },
    { label: '💡 Brainstorming & Konzepte', value: 'BRAINSTORM' },
    { label: '⚙️ Features & Aufgaben', value: 'FEATURE' },
  ];

  const isBugTask = (t: Task) => {
    const tagsLower = (t.tags || []).map((x) => x.toLowerCase());
    return (
      t.title.includes('🐞') ||
      tagsLower.some((tag) => tag.includes('bug') || tag.includes('incident') || tag === 'service-desk')
    );
  };

  const isBrainstormTask = (t: Task) => {
    const titleLower = t.title.toLowerCase();
    const tagsLower = (t.tags || []).map((x) => x.toLowerCase());
    return (
      tagsLower.some((tag) => tag.includes('brainstorm')) ||
      titleLower.includes('brainstorming') ||
      titleLower.includes('konzept')
    );
  };

  const wontDoCount = tasks.filter((t) => t.status === 'WONT_DO').length;

  const availableTags = Array.from(
    tasks.reduce((map, t) => {
      for (const raw of t.tags || []) {
        const trimmed = raw.trim();
        if (trimmed && !map.has(trimmed.toLowerCase())) {
          map.set(trimmed.toLowerCase(), trimmed);
        }
      }
      return map;
    }, new Map<string, string>()).values()
  ).sort((a, b) => a.localeCompare(b, 'de', { sensitivity: 'base' }));

  const getTaskHoldReason = (task: Task): string | null => {
    if (task.status !== 'DONE' && task.status !== 'CLOSED') return null;
    const hasOpenThreadSibling =
      Boolean(task.thread_id) &&
      (tasks.some(
        (other) =>
          other.id !== task.id &&
          other.thread_id === task.thread_id &&
          other.status !== 'DONE' &&
          other.status !== 'CLOSED' &&
          other.status !== 'WONT_DO'
      ) ||
        (Boolean(task.thread_status) && task.thread_status !== 'COMPLETED'));

    const hasOpenDependency = (task.links || []).some(
      (lnk) => !['DONE', 'CLOSED', 'WONT_DO'].includes(lnk.related_task_status)
    );

    if (hasOpenThreadSibling && hasOpenDependency) return 'Wartet auf Thread & Abhängigkeit';
    if (hasOpenThreadSibling) return `Wartet auf ${task.thread_key || 'Thread'}`;
    if (hasOpenDependency) return 'Wartet auf Abhängigkeit';
    return null;
  };

  const availableThreads = Array.from(
    projects
      .filter((p) => selectedProjectIds.length === 0 || selectedProjectIds.includes(p.id))
      .flatMap((p) => p.threads || [])
      // Ein gewählter Punkt bleibt sichtbar, damit nie ein unsichtbarer Filter wirkt
      .filter((th) => showClosed || !isClosedThread(th) || th.id === selectedThreadId)
      .reduce((map, th) => {
        if (!map.has(th.id)) {
          map.set(th.id, {
            id: th.id,
            label: `${th.thread_key ? `${th.thread_key} · ` : ''}${th.title}`,
          });
        }
        return map;
      }, new Map<string, { id: string; label: string }>())
      .values()
  ).sort((a, b) => compareThreadLabels(a.label, b.label));

  const tqlActive = isTqlQuery(globalFilter);
  const tqlParseResult = useMemo(
    () => (tqlActive ? parseTql(globalFilter) : null),
    [tqlActive, globalFilter]
  );

  const aiRunningCount = tasks.filter((t) => t.has_active_ai_run).length;
  const aiDoneCount = tasks.filter(isAiDoneAwaitingRelease).length;

  const filteredTasks = tasks.filter((t) => {
    if (selectedReleaseId && t.release_id !== selectedReleaseId) return false;
    if (
      !selectedReleaseId &&
      selectedProjectIds.length > 0 &&
      (!t.project_id || !selectedProjectIds.includes(t.project_id))
    ) {
      return false;
    }
    if (onlyAiRunning && !t.has_active_ai_run) return false;
    if (onlyAiDone && !isAiDoneAwaitingRelease(t)) return false;
    if (!showWontDo && selectedStatus !== 'WONT_DO' && t.status === 'WONT_DO') return false;
    if (!showClosed && selectedStatus !== 'CLOSED' && t.status === 'CLOSED') return false;
    if (
      !showClosed &&
      t.thread_status === 'COMPLETED' &&
      t.thread_id !== selectedThreadId &&
      (t.status === 'DONE' || t.status === 'CLOSED')
    ) {
      return false;
    }
    if (scopeTab === 'STORIES' && t.is_for_developer) return false;
    if (scopeTab === 'SPECS' && !t.is_for_developer) return false;
    if (selectedUiPhase && (t.ui_phase || '') !== selectedUiPhase) return false;
    if (selectedThreadId === '__NONE__' && t.thread_id) return false;
    if (selectedThreadId && selectedThreadId !== '__NONE__' && t.thread_id !== selectedThreadId) return false;
    if (onlyActiveThreads && (t.status === 'DONE' || t.status === 'CLOSED') && !getTaskHoldReason(t)) return false;
    if (
      selectedTag &&
      !(t.tags || []).some((tag) => tag.trim().toLowerCase() === selectedTag.toLowerCase())
    ) {
      return false;
    }
    if (tqlActive) {
      if (tqlParseResult?.ok) {
        if (!evaluateTql(tqlParseResult.ast, t, { isTaskHeld: (task) => Boolean(getTaskHoldReason(task)) })) {
          return false;
        }
      }
    } else if (globalFilter.trim()) {
      if (!matchesPlainSearch(t, globalFilter)) return false;
    }
    if (!selectedType) return true;
    if (selectedType === 'BUG') return isBugTask(t);
    if (selectedType === 'BRAINSTORM') return isBrainstormTask(t);
    return !isBugTask(t) && !isBrainstormTask(t);
  });

  // Konzept-Tag gewählt: in Umsetzungsreihenfolge (Schritt aus dem Plan) statt nach Anlagedatum
  if (selectedTag?.toLowerCase().startsWith('konzept-')) {
    filteredTasks.sort((a, b) => (a.plan_step ?? Number.MAX_SAFE_INTEGER) - (b.plan_step ?? Number.MAX_SAFE_INTEGER));
  }
  // TW-341: Release gewählt: gemeinsame Release-Reihenfolge (Spalten bleiben nach Status getrennt)
  if (selectedReleaseId) {
    filteredTasks.splice(0, filteredTasks.length, ...sortByReleaseOrder(filteredTasks));
  }

  const handleShowClosedChange = (checked: boolean) => {
    setShowClosed(checked);
    if (checked) return;
    const release = releaseOptions.find((option) => option.id === selectedReleaseId);
    if (release && isClosedRelease(release)) setSelectedReleaseId(null);
    const thread = projects.flatMap((p) => p.threads || []).find((th) => th.id === selectedThreadId);
    if (thread && isClosedThread(thread)) setSelectedThreadId(null);
  };

  const blockedTasks = filteredTasks.filter((t) => t.status === 'BLOCKED');

  const reviewOrPausedCount = tasks.filter((t) => t.status === 'REVIEW' || t.is_paused).length;

  const commitStatusMove = async (
    task: Task,
    nextStatus: Task['status'],
    openAiAfterMove = false
  ) => {
    try {
      const updated = await runWithRelease({ taskId: task.id }, (releaseId) =>
        api.updateTask(task.id, { status: nextStatus, ...(releaseId && { release_id: releaseId }) })
      );
      if (!updated) return;
      await loadTasks();
      if (nextStatus === 'IN_PROGRESS' && updated.start_pending && updated.status !== 'IN_PROGRESS') {
        // Der Server hat die Analyse gestartet und den Wechsel gemerkt (HTTP 202)
        notify.info(
          'Überschneidungsprüfung gestartet. Ohne Konflikt wechselt der Task selbst nach „In Bearbeitung“, sonst bleibt er stehen und nennt den Grund.',
        );
        return;
      }
      if (openAiAfterMove) {
        setAiTask(updated);
        setIsAiModalVisible(true);
      }
    } catch (err: any) {
      console.error('Status update failed', err);
      notify.error(`Verschieben nicht möglich: ${err.message || 'unbekannter Fehler'}`);
    }
  };

  const handleQuickMoveStatus = async (task: Task, nextStatus: Task['status']) => {
    if (
      nextStatus === 'IN_PROGRESS' &&
      task.status !== 'IN_PROGRESS' &&
      !task.is_for_developer &&
      !task.is_paused
    ) {
      setPendingInProgressGuardTask(task);
      return;
    }
    if (nextStatus === 'IN_PROGRESS' && task.status !== 'IN_PROGRESS' && task.is_for_developer && !task.is_paused) {
      // Auch Entwickler-Tasks dürfen nicht unbemerkt parallel an derselben Stelle arbeiten
      const overlap = await api.getTaskOverlap(task.id).catch(() => null);
      if (overlap && !overlap.can_start) {
        setPendingInProgressGuardTask(task);
        return;
      }
    }
    await commitStatusMove(task, nextStatus, false);
  };

  const handleBoardDrop = (
    taskId: string | null,
    targetStatus: BoardColumnStatus,
    targetLaneKey = '__ALL__',
    targetLaneLabel?: string
  ) => {
    setDraggedTaskId(null);
    setDragOverColumnKey(null);
    if (!taskId) return;
    const task = tasks.find((t) => t.id === taskId);
    if (!task) return;

    const currentThreadKey = task.thread_id || '__NONE__';
    const threadChanged = targetLaneKey !== '__ALL__' && currentThreadKey !== targetLaneKey;
    const statusChanged = task.status !== targetStatus;

    if (!threadChanged && !statusChanged) return;

    if (threadChanged) {
      if (targetLaneKey !== '__NONE__') {
        const targetProj = projects.find((p) =>
          (p.threads || []).some((th) => th.id === targetLaneKey)
        );
        if (targetProj && task.project_id && targetProj.id !== task.project_id) {
          notify.warn(
            'Tasks können nicht in ein anderes Projekt verschoben werden. Nutze stattdessen „Duplizieren“.'
          );
          return;
        }
      }
      const fromLabel = task.thread_title
        ? `${task.thread_key ? `${task.thread_key} · ` : ''}${task.thread_title}`
        : 'Ohne Feature-Thread';
      const toLabel = targetLaneLabel || 'Ohne Feature-Thread';
      const statusNote = statusChanged ? ` (inkl. Statuswechsel auf ${targetStatus})` : '';

      confirmDialog({
        header: 'Warnung: Task in anderen Thread verschieben?',
        message: `${task.task_key ? `[${task.task_key}] ` : ''}${task.title} wirklich von „${fromLabel}“ nach „${toLabel}“ verschieben${statusNote}?`,
        icon: 'pi pi-exclamation-triangle',
        acceptClassName: 'p-button-warning',
        acceptLabel: 'Ja, Thread wechseln',
        rejectLabel: 'Abbrechen',
        accept: async () => {
          try {
            const nextThreadId = targetLaneKey === '__NONE__' ? null : targetLaneKey;
            const updated = await runWithRelease({ taskId: task.id }, (releaseId) =>
              api.updateTask(task.id, {
                thread_id: nextThreadId,
                ...(statusChanged ? { status: targetStatus } : {}),
                ...(releaseId && { release_id: releaseId }),
              })
            );
            if (!updated) return;
            await loadTasks();
            notify.info(`Thread-Zuordnung auf „${toLabel}“ geändert.`);
            if (statusChanged && targetStatus === 'IN_PROGRESS' && !task.is_for_developer && !task.is_paused) {
              setAiTask(updated);
              setIsAiModalVisible(true);
            }
          } catch (err) {
            console.error('Thread/status update failed', err);
            notify.error('Verschieben in anderen Thread fehlgeschlagen.');
          }
        },
      });
      return;
    }

    if (
      task.status === 'IN_PROGRESS' &&
      targetStatus === 'REVIEW' &&
      !task.is_for_developer &&
      !task.is_paused &&
      (task.prompt_count ?? 0) === 0
    ) {
      setPendingReviewGuardTask(task);
      return;
    }

    if (targetStatus === 'APPROVED' || targetStatus === 'DONE' || targetStatus === 'CLOSED') {
      void confirmFinalMove(task, targetStatus);
      return;
    }

    void handleQuickMoveStatus(task, targetStatus);
  };

  /**
   * Freigegeben/Erledigt/Geschlossen: KI-Änderungen laufen über einen Pull-Request.
   * Freigeben legt den PR an (noch nicht in main), Erledigt/Geschlossen mergt ihn – erst dann ist der Task „Geschlossen“.
   */
  const confirmFinalMove = async (task: Task, targetStatus: Task['status']) => {
    const label = targetStatus === 'APPROVED' ? 'FREIGEGEBEN' : targetStatus === 'CLOSED' ? 'GESCHLOSSEN' : 'ERLEDIGT';
    const taskLabel = `${task.task_key ? `[${task.task_key}] ` : ''}${task.title}`;
    const hasOpenPr = Boolean(task.forgejo_pr_number) && !task.forgejo_pr_merged;

    if (hasOpenPr && targetStatus !== 'APPROVED') {
      confirmDialog({
        header: 'Pull-Request mergen?',
        message: `${taskLabel}: PR #${task.forgejo_pr_number} jetzt in main mergen? Danach ist der Task „Geschlossen“.`,
        icon: 'pi pi-code-branch',
        acceptLabel: 'PR mergen & schließen',
        rejectLabel: 'Abbrechen',
        accept: () => void mergePullRequest(task, false),
      });
      return;
    }

    if (task.task_kind === 'PRUEFUNG') {
      // Eine Prüfaufgabe ändert nichts im Repository: Es gibt keinen Zweig zu prüfen und nichts zu mergen.
      confirmDialog({
        header: 'Prüfaufgabe abschließen?',
        message: `${taskLabel} wirklich in "${label}" verschieben? Eine Prüfaufgabe hat keinen Pull-Request. Ihr Ergebnis steht als Kommentar am Task und im KI-Lauf.`,
        icon: 'pi pi-search',
        acceptLabel: 'Ja, verschieben',
        rejectLabel: 'Abbrechen',
        accept: () => {
          void handleQuickMoveStatus(task, targetStatus);
        },
      });
      return;
    }

    const wt = task.is_for_developer ? null : await api.getTaskWorktree(task.id).catch(() => null);
    if (wt && wt.supported && wt.exists && wt.has_changes) {
      const n = wt.changed_files?.length ?? 0;
      confirmDialog({
        header: 'Freigeben per Pull-Request?',
        message: `${taskLabel}: Die KI-Umsetzung hat ${n} geänderte Datei${n === 1 ? '' : 'en'}. Freigeben legt einen Pull-Request auf Forgejo an, die CI prüft ihn. In main ist der Code erst nach „PR mergen“.`,
        icon: 'pi pi-code-branch',
        acceptLabel: 'Freigeben & PR erstellen',
        rejectLabel: 'Abbrechen',
        accept: async () => {
          try {
            const res = await api.approveTaskWorktree(task.id, undefined, (message) => notify.info(message));
            if (res.waiting_for_ci) {
              notify.info(res.message);
              await loadTasks();
              return;
            }
            if (!res.success) {
              notify.error(`Freigabe fehlgeschlagen, Task bleibt in seiner Spalte: ${res.message}`);
              return;
            }
            notify.success(res.message);
            await loadTasks();
          } catch (err: any) {
            notify.error(`Freigabe fehlgeschlagen, Task bleibt in seiner Spalte: ${err.message || 'unbekannter Fehler'}`);
          }
        },
      });
      return;
    }

    // Ohne PR verschieben: klar sagen, warum kein Merge nötig ist bzw. dass nicht geprüft werden konnte
    const aiTouched = !task.is_for_developer && (task.prompt_count ?? 0) > 0;
    let codeNote = '';
    if (aiTouched && wt && wt.supported && wt.exists) {
      codeNote = ` Der Task-Zweig ${wt.branch || ''} hat keine Code-Änderungen gegenüber ${wt.base_branch || 'main'}, es gibt also nichts zu mergen.`;
    } else if (aiTouched && !(wt && wt.supported)) {
      codeNote = ' Achtung: Der Task-Zweig auf dem Worker konnte nicht geprüft werden. Falls die KI Code erzeugt hat, erst „Mit KI umsetzen“ öffnen und per Pull-Request freigeben.';
    }
    confirmDialog({
      header: targetStatus === 'APPROVED' ? 'Task ohne Pull-Request freigeben?' : 'Task ohne Pull-Request abschließen?',
      message: `${taskLabel} wirklich in "${label}" verschieben?${codeNote}${
        targetStatus === 'CLOSED' ? ' „Geschlossen“ heißt: nichts mehr offen, Code (falls vorhanden) ist in main.' : ''
      }`,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: aiTouched ? 'Ja, ohne PR verschieben' : 'Ja, verschieben',
      rejectLabel: 'Abbrechen',
      accept: () => {
        void handleQuickMoveStatus(task, targetStatus);
      },
    });
  };

  const mergePullRequest = async (task: Task, allowPendingCi: boolean) => {
    try {
      const res = await mergeWithWorktreeConfirmation(task.id, allowPendingCi);
      if (!res) return;
      notify.success(res.message);
      await loadTasks();
    } catch (err: any) {
      const msg: string = err.message || 'unbekannter Fehler';
      if (/CI-Prüfung läuft noch/i.test(msg)) {
        confirmDialog({
          header: 'CI läuft noch',
          message: `Die CI-Prüfung für PR #${task.forgejo_pr_number} ist noch nicht fertig. Warten (empfohlen) oder trotzdem mergen?`,
          icon: 'pi pi-clock',
          acceptClassName: 'p-button-warning',
          acceptLabel: 'Trotzdem mergen',
          rejectLabel: 'Warten',
          accept: () => void mergePullRequest(task, true),
        });
      } else if (/Konflikt/i.test(msg)) {
        offerSyncWithBase(task, 'main', msg);
      } else if (/Prüfnachweis|Prüflauf/i.test(msg)) {
        notify.error(`Merge nicht möglich: ${msg} Den Prüflauf starten Sie im Dialog „Mit KI umsetzen“ am Pull-Request.`);
      } else {
        notify.error(`Merge nicht möglich: ${msg}`);
      }
    }
  };

  const offerSyncWithBase = (task: Task, base: string, reason: string) => {
    confirmDialog({
      header: 'Merge-Konflikt',
      message: `${reason} – Soll Git den Task-Zweig jetzt mit ${base} abgleichen? Bei Konflikten übernimmt die KI. Danach aktualisiert „Freigeben“ den PR. Der neue Stand braucht eine grüne PR-CI. Ohne CI gelten die Prüfnachweise des Projekts.`,
      icon: 'pi pi-exclamation-triangle',
      acceptClassName: 'p-button-warning',
      acceptLabel: `Mit ${base} abgleichen`,
      rejectLabel: 'Später',
      accept: async () => {
        try {
          const started = await runWithRelease({ taskId: task.id, assignBeforeRetry: true },
            () => api.syncTaskWorktree(task.id)
          );
          if (!started) return;
          notify.info(`Abgleich mit ${base} gestartet. Den Fortschritt siehst du unter KI-Läufe.`);
          await loadTasks();
        } catch (err: any) {
          notify.error(`Abgleich konnte nicht gestartet werden: ${err.message || 'unbekannter Fehler'}`);
        }
      },
    });
  };

  const categoryOptions = [
    { label: 'Alle Kategorien', value: null },
    { label: '🏛️ Backend Service & API', value: 'BACKEND_SERVICE' },
    { label: '💻 Web UI & Frontend', value: 'FRONTEND_UI' },
    { label: '☸️ OpenShift / K8s', value: 'KUBERNETES_DEVOPS' },
    { label: '🗄️ DB & Schnittstellen (GIS/SAP)', value: 'DATABASE_MIGRATION' },
    { label: '🛡️ DSGVO & Security', value: 'SECURITY_COMPLIANCE' },
    { label: '📋 Allgemein', value: 'GENERAL' },
  ];

  return (
    <div className="p-2 sm:p-4 max-w-7xl mx-auto flex flex-column gap-3">
      <ConfirmDialog />
      <Dialog
        header="Backlog-Grooming"
        visible={groomingVisible && selectedProjectIds.length === 1}
        style={{ width: '760px', maxWidth: '96vw' }}
        onHide={() => setGroomingVisible(false)}
        dismissableMask
      >
        {groomingVisible && selectedProjectIds.length === 1 && (
          <BacklogGroomingPanel
            projectId={selectedProjectIds[0]}
            projectName={tasks.find((t) => t.project_id === selectedProjectIds[0])?.project_name || 'diesem Projekt'}
            onTasksChanged={loadTasks}
          />
        )}
      </Dialog>

      {/* Deep Link Info Banner */}
      {deepLinkBanner && (
        <div className="p-3 border-round bg-purple-50 border-1 border-purple-200 text-purple-900 text-sm flex justify-content-between align-items-center shadow-1">
          <div className="flex align-items-center gap-2">
            <i className="pi pi-link text-purple-600 font-bold" />
            <span className="font-semibold">{deepLinkBanner}</span>
          </div>
          <Button icon="pi pi-times" className="p-button-text p-button-sm text-purple-800" aria-label="Hinweis schließen" onClick={() => setDeepLinkBanner(null)} />
        </div>
      )}

      {/* Header and Filter Bar */}
      <div className="flex flex-column md:flex-row justify-content-between align-items-start md:align-items-center gap-3">
        <div>
          <div className="text-xs font-bold text-500 tracking-wider">ARBEIT</div>
          <h2 className="text-2xl font-bold text-900 m-0">Aufgabenboard</h2>
          <span className="text-xs text-600">
            Offene Tasks, Reviews und KI-Umsetzung nach Status im Überblick.
          </span>
        </div>
        <div className="flex flex-wrap align-items-center gap-2">
          <div className="tw-toggle-bar border-1 surface-border border-round bg-white p-1 gap-1">
            <Button
              type="button"
              size="small"
              text={viewMode !== 'board'}
              icon="pi pi-th-large"
              label="Board"
              onClick={() => setViewMode('board')}
            />
            <Button
              type="button"
              size="small"
              text={viewMode !== 'table'}
              icon="pi pi-table"
              label="Tabelle"
              onClick={() => setViewMode('table')}
            />
          </div>
          <Button
            type="button"
            label="Backlog-Grooming"
            icon="pi pi-sparkles"
            size="small"
            outlined
            disabled={selectedProjectIds.length !== 1}
            tooltip={
              selectedProjectIds.length === 1
                ? 'Die KI sieht den offenen Backlog durch und schlägt vor; Sie entscheiden jeden Vorschlag einzeln'
                : 'Bitte genau ein Projekt im Filter wählen'
            }
            tooltipOptions={{ position: 'bottom', showOnDisabled: true }}
            onClick={() => setGroomingVisible(true)}
          />
          <Button
            label="Neuer Task"
            icon="pi pi-plus"
            size="small"
            onClick={() => {
              setCurrentTask(null);
              setIsTaskDialogVisible(true);
            }}
          />
        </div>
      </div>

      {/* Stories / Specs Tabs */}
      <div className="flex flex-wrap align-items-center gap-2 border-bottom-1 surface-border pb-2">
        {(
          [
            ['ALL', `Alle (${tasks.length})`],
            ['STORIES', `Stories · Fachlich (${tasks.filter((t) => !t.is_for_developer).length})`],
            ['SPECS', `Specs & Code · Dev (${tasks.filter((t) => t.is_for_developer).length})`],
          ] as const
        ).map(([tab, label]) => (
          <Button
            key={tab}
            type="button"
            size="small"
            text={scopeTab !== tab}
            outlined={scopeTab === tab}
            severity={scopeTab === tab ? undefined : 'secondary'}
            label={label}
            onClick={() => setScopeTab(tab)}
          />
        ))}
      </div>

      {/* Guided Next-Step Banner */}
      {activeProjectId && projects.find((p) => p.id === activeProjectId)?.repo_path && (
        <RepoHealthBanner projectId={activeProjectId} />
      )}

      {!guideBannerDismissed && reviewOrPausedCount > 0 && (
        <div className="bg-white border-1 surface-border border-round px-3 py-2 flex flex-wrap align-items-center justify-content-between gap-2">
          <div className="flex align-items-center gap-2 text-sm text-800">
            <i className="pi pi-sparkles text-purple-600" />
            <span>
              <strong>Nächster Schritt:</strong> {reviewOrPausedCount} Task(s) warten aktuell auf Review oder Freigabe.
            </span>
          </div>
          <div className="flex align-items-center gap-2">
            <Button
              type="button"
              size="small"
              label="Posteingang öffnen"
              icon="pi pi-inbox"
              outlined
              onClick={() => navigate('/inbox')}
            />
            <Button
              type="button"
              size="small"
              text
              rounded
              icon="pi pi-times"
              severity="secondary"
              aria-label="Hinweis schließen"
              onClick={() => setGuideBannerDismissed(true)}
            />
          </div>
        </div>
      )}

      {/* Agile Backlog & Burndown Status Widget */}
      <BurndownWidget stats={burndownStats} loading={loading} />

      {/* Filters Card */}
      <Card className="shadow-1 border-1 surface-border p-0">
        <div className="flex flex-column gap-2 p-2">
          {/* Zeile 1: Suche (Freitext & TQL) & Basisfilter */}
          <div className="flex flex-wrap align-items-center gap-2">
            <div
              className="flex align-items-center gap-1 w-full sm:w-auto sm:flex-1"
              style={{ minWidth: 'min(100%, 18rem)' }}
            >
              <IconField iconPosition="left" className="flex-1 min-w-0">
                <InputIcon className="pi pi-search" />
                <InputText
                  value={globalFilter}
                  onChange={(e) => setGlobalFilter(e.target.value)}
                  placeholder="Suche oder TQL (z. B. status != DONE AND priority >= HIGH)..."
                  className={`w-full p-inputtext-sm ${
                    tqlActive && tqlParseResult && !tqlParseResult.ok ? 'p-invalid' : ''
                  }`}
                  onKeyDown={(e) => e.key === 'Enter' && loadTasks()}
                />
              </IconField>
              {tqlActive && (
                <Tag
                  value={tqlParseResult?.ok ? 'TQL' : 'TQL ?'}
                  severity={tqlParseResult?.ok ? 'info' : 'danger'}
                  className="text-xs px-2 py-1"
                  title={
                    tqlParseResult?.ok
                      ? 'Experten-Abfrage (TQL) aktiv'
                      : tqlParseResult?.error || 'Syntaxfehler'
                  }
                />
              )}
              {globalFilter.trim() && (
                <Button
                  type="button"
                  icon="pi pi-times"
                  text
                  size="small"
                  severity="secondary"
                  aria-label="Suche leeren"
                  tooltip="Suche leeren"
                  onClick={() => setGlobalFilter('')}
                />
              )}
              <Button
                type="button"
                icon="pi pi-question-circle"
                text
                size="small"
                severity="secondary"
                aria-label="TQL Abfragesprache Hilfe"
                tooltip="TQL Abfragesprache (Experten-Filter) anzeigen"
                onClick={(e) => tqlHelpRef.current?.toggle(e)}
              />
              <OverlayPanel ref={tqlHelpRef} style={{ maxWidth: '34rem' }}>
                <div className="flex flex-column gap-3 p-1 text-sm">
                  <div className="flex align-items-center justify-content-between gap-2">
                    <span className="font-bold text-900">
                      <i className="pi pi-code mr-2 text-purple-600" />
                      KIKokon Query Language (TQL)
                    </span>
                    <Tag value="Expertenmodus" severity="info" className="text-xs" />
                  </div>
                  <p className="m-0 text-xs text-600 line-height-3">
                    Normale Wörter filtern wie gewohnt per Freitext. Mit Operatoren (
                    <code>=</code>, <code>!=</code>, <code>~</code>, <code>!~</code>,{' '}
                    <code>&gt;=</code>, <code>IN</code>, <code>IS EMPTY</code>),{' '}
                    <code>AND</code> / <code>OR</code> / <code>NOT</code> und Flags wie{' '}
                    <code>is:held</code> aktivierst du automatisch TQL.
                  </p>
                  <div className="flex flex-column gap-1">
                    <span className="text-xs font-semibold text-700 uppercase">
                      Beispiele (klicken zum Übernehmen)
                    </span>
                    <div className="flex flex-wrap gap-1">
                      {TQL_EXAMPLES.map((ex) => (
                        <button
                          key={ex.query}
                          type="button"
                          className="text-left bg-purple-50 hover:bg-purple-100 border-1 border-purple-200 border-round px-2 py-1 text-xs cursor-pointer text-900"
                          title={ex.label}
                          onClick={() => {
                            setGlobalFilter(ex.query);
                            tqlHelpRef.current?.hide();
                          }}
                        >
                          <span className="font-semibold text-purple-800">{ex.label}:</span>{' '}
                          <code>{ex.query}</code>
                        </button>
                      ))}
                    </div>
                  </div>
                  <div className="flex flex-column gap-1 border-top-1 surface-border pt-2">
                    <span className="text-xs font-semibold text-700 uppercase">
                      Verfügbare Felder &amp; Flags
                    </span>
                    <div className="grid text-xs m-0">
                      {TQL_FIELD_HINTS.map((hint) => (
                        <div key={hint.name} className="col-12 md:col-6 py-1 px-1">
                          <code className="font-bold text-900">{hint.name}</code>
                          <div className="text-600">{hint.example}</div>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              </OverlayPanel>
            </div>
            <MultiSelect
              value={selectedProjectIds}
              options={projectFilterOptions(projects)}
              onChange={(e) => setSelectedProjectIds(e.value || [])}
              placeholder="Alle Projekte"
              filter
              showClear
              maxSelectedLabels={1}
              selectedItemsLabel="{0} Projekte"
              className="p-inputtext-sm"
              style={{ minWidth: '12rem' }}
            />
            <Dropdown
              value={selectedType}
              options={typeOptions}
              optionLabel="label"
              optionValue="value"
              onChange={(e) => setSelectedType(e.value ?? null)}
              placeholder="Typ filtern"
              showClear
              className="p-inputtext-sm"
            />
            <Dropdown
              value={selectedCategory}
              options={categoryOptions}
              optionLabel="label"
              optionValue="value"
              onChange={(e) => setSelectedCategory(e.value ?? null)}
              placeholder="Kategorie"
              className="p-inputtext-sm"
            />
            <Dropdown
              value={selectedStatus}
              options={statusOptions}
              optionLabel="label"
              optionValue="value"
              onChange={(e) => setSelectedStatus(e.value ?? null)}
              placeholder="Status"
              className="p-inputtext-sm"
            />
            <Button
              type="button"
              size="small"
              icon="pi pi-bolt"
              label={`KI läuft${aiRunningCount > 0 ? ` (${aiRunningCount})` : ''}`}
              outlined={!onlyAiRunning}
              severity={onlyAiRunning ? 'info' : 'secondary'}
              aria-pressed={onlyAiRunning}
              tooltip={
                onlyAiRunning
                  ? 'Filter aus: wieder alle Tasks zeigen'
                  : 'Nur Tasks zeigen, an denen gerade eine KI-Umsetzung läuft'
              }
              tooltipOptions={{ position: 'top' }}
              onClick={() => setOnlyAiRunning((prev) => !prev)}
            />
            <Button
              type="button"
              size="small"
              icon="pi pi-check-circle"
              label={`KI fertig${aiDoneCount > 0 ? ` (${aiDoneCount})` : ''}`}
              outlined={!onlyAiDone}
              severity={onlyAiDone ? 'success' : aiDoneCount > 0 ? 'success' : 'secondary'}
              aria-pressed={onlyAiDone}
              tooltip={
                onlyAiDone
                  ? 'Filter aus: wieder alle Tasks zeigen'
                  : 'Nur Tasks zeigen, deren KI-Umsetzung fertig ist und die auf Ihre Freigabe warten'
              }
              tooltipOptions={{ position: 'top' }}
              onClick={() => setOnlyAiDone((prev) => !prev)}
            />
            {availableTags.length > 0 && (
              <Dropdown
                optionValue="value"
                value={selectedTag}
                options={[
                  { label: 'Alle Tags', value: null },
                  ...availableTags.map((tag) => ({ label: `#${tag}`, value: tag })),
                ]}
                optionLabel="label"
                onChange={(e) => setSelectedTag(e.value ?? null)}
                placeholder="Tag filtern"
                filter
                showClear
                className="p-inputtext-sm"
              />
            )}
            <Button
              icon="pi pi-refresh"
              className="p-button-text p-button-sm"
              onClick={loadTasks}
              tooltip="Neu laden"
              aria-label="Neu laden"
            />
          </div>

          {tqlActive && tqlParseResult && !tqlParseResult.ok && (
            <div className="text-xs text-red-600 flex align-items-center gap-2 px-1">
              <i className="pi pi-exclamation-triangle" />
              <span>TQL-Syntaxfehler: {tqlParseResult.error}</span>
            </div>
          )}

          {/* Zeile 2: KIKokon- & Ansichtsfilter (immer in zweiter Zeile für Board & Tabelle) */}
          <div className="flex flex-wrap align-items-center gap-2 pt-2 border-top-1 surface-border">
            <Dropdown
              optionValue="value"
              value={selectedReleaseId}
              options={releaseFilterOptions(releaseOptions, showClosed, selectedReleaseId)}
              optionLabel="label"
              ariaLabel="Release filtern"
              onChange={(e) => setSelectedReleaseId(e.value ?? null)}
              placeholder="Release filtern"
              tooltip={selectedReleaseId ? 'Board und Tabelle zeigen die Reihenfolge aus dem Releaseplan' : undefined}
              filter
              showClear
              className="p-inputtext-sm"
            />
            <Dropdown
              optionValue="value"
              value={selectedThreadId}
              options={[
                { label: 'Alle Threads', value: null },
                { label: 'Ohne Thread', value: '__NONE__' },
                ...availableThreads.map((th) => ({ label: th.label, value: th.id })),
              ]}
              optionLabel="label"
              onChange={(e) => setSelectedThreadId(e.value ?? null)}
              placeholder="Thread filtern"
              filter
              showClear
              className="p-inputtext-sm"
            />
            <Dropdown
              optionValue="value"
              value={selectedUiPhase}
              options={[
                { label: 'Alle Phasen', value: null },
                ...TASK_UI_PHASE_FILTER_OPTIONS,
              ]}
              optionLabel="label"
              ariaLabel="Phase filtern"
              onChange={(e) => setSelectedUiPhase(e.value ?? null)}
              placeholder="Phase filtern"
              showClear
              className="p-inputtext-sm"
            />
            {viewMode === 'board' && (
              <MultiSelect
                value={visibleBoardColumns}
                options={BOARD_COLUMNS.map((c) => ({ label: c.label, value: c.status }))}
                onChange={(e) => setVisibleBoardColumns(e.value || [])}
                placeholder="Spalten"
                maxSelectedLabels={2}
                selectedItemsLabel="{0} Spalten"
                className="p-inputtext-sm"
                style={{ minWidth: '11rem' }}
              />
            )}
            {viewMode === 'board' && (
              <Button
                type="button"
                size="small"
                outlined={!showThreadLines}
                severity={showThreadLines ? 'info' : 'secondary'}
                icon="pi pi-sitemap"
                label="Fäden"
                tooltip="Verbindungslinien über Threads & Task-Beziehungen ein-/ausblenden"
                onClick={() => setShowThreadLines((prev) => !prev)}
              />
            )}
            <Button
              type="button"
              size="small"
              outlined={!groupByThread}
              severity={groupByThread ? 'info' : 'secondary'}
              icon="pi pi-align-justify"
              label="Gruppiert"
              tooltip="Tasks nach Feature-Thread gruppieren (Board & Tabelle)"
              onClick={() => setGroupByThread((prev) => !prev)}
            />
            <Button
              type="button"
              size="small"
              outlined={!onlyActiveThreads}
              severity={onlyActiveThreads ? 'warning' : 'secondary'}
              icon="pi pi-filter"
              label="Nur aktive Fäden"
              tooltip="Erledigte Tasks erst ausblenden, wenn der gesamte Thread & alle Abhängigkeiten gelöst sind"
              onClick={() => setOnlyActiveThreads((prev) => !prev)}
            />
            <div className="flex align-items-center gap-1">
              <Checkbox
                inputId="tw-show-closed"
                checked={showClosed}
                onChange={(e) => handleShowClosedChange(Boolean(e.checked))}
              />
              <label htmlFor="tw-show-closed" className="text-sm cursor-pointer">
                Abgeschlossen
              </label>
            </div>
            {wontDoCount > 0 && (
              <Button
                type="button"
                size="small"
                outlined={!showWontDo}
                severity="secondary"
                icon={showWontDo ? 'pi pi-eye' : 'pi pi-eye-slash'}
                label={`Verworfene (${wontDoCount})`}
                onClick={() => setShowWontDo((prev) => !prev)}
              />
            )}
          </div>
        </div>
      </Card>

      {/* Main Board or DataTable */}
      {viewMode === 'board' ? (
        <div className="flex flex-column gap-3">
          {blockedTasks.length > 0 && (
            <div className="surface-card p-3 border-round border-1 border-orange-300 bg-orange-50 flex flex-column gap-2">
              <div className="flex align-items-center justify-content-between">
                <span className="text-xs font-bold text-orange-900 uppercase tracking-wider">
                  <i className="pi pi-ban mr-2" />
                  Blockierte Tasks ({blockedTasks.length})
                </span>
              </div>
              <div className="flex flex-wrap gap-2">
                {blockedTasks.map((bt) => (
                  <div
                    key={bt.id}
                    className="bg-white border-1 border-orange-200 border-round px-3 py-2 flex align-items-center gap-2 text-xs"
                  >
                    <button
                      type="button"
                      className="tw-touch-target bg-transparent border-none p-0 cursor-pointer font-semibold text-900 hover:text-purple-700"
                      onClick={() => {
                        setCurrentTask(bt);
                        setIsTaskDialogVisible(true);
                      }}
                    >
                      {bt.title}
                    </button>
                    <Button
                      type="button"
                      size="small"
                      outlined
                      label="Entblocken"
                      onClick={() => handleQuickMoveStatus(bt, 'TODO')}
                    />
                  </div>
                ))}
              </div>
            </div>
          )}
        {visibleBoardColumns.length === 0 ? (
          <div className="bg-white border-1 surface-border border-round p-4 text-center text-sm text-600 flex flex-column align-items-center gap-2">
            <span>Aktuell sind alle Board-Spalten ausgeblendet.</span>
            <Button
              type="button"
              size="small"
              outlined
              label="Alle Spalten einblenden"
              icon="pi pi-eye"
              onClick={() => setVisibleBoardColumns(BOARD_COLUMNS.map((c) => c.status))}
            />
          </div>
        ) : (
        <div ref={boardContainerRef} className="relative">
          <BoardThreadOverlay
            containerRef={boardContainerRef}
            tasks={filteredTasks}
            enabled={showThreadLines}
            hoveredTaskId={hoveredTaskId}
            focusedThreadId={selectedThreadId && selectedThreadId !== '__NONE__' ? selectedThreadId : null}
            triggerKey={`${filteredTasks.length}-${visibleBoardColumns.join(',')}-${groupByThread}-${onlyActiveThreads}-${selectedThreadId || ''}`}
          />
          {(() => {
            const visibleCols = BOARD_COLUMNS.filter((col) => visibleBoardColumns.includes(col.status));

            const renderTaskCard = (task: Task) => {
              const holdReason = getTaskHoldReason(task);
              const hoveredTask = hoveredTaskId ? filteredTasks.find((t) => t.id === hoveredTaskId) : null;
              const isRelatedToHovered = Boolean(
                hoveredTaskId &&
                  (hoveredTaskId === task.id ||
                    (hoveredTask?.thread_id && task.thread_id === hoveredTask.thread_id) ||
                    (hoveredTask?.links || []).some((l) => l.related_task_id === task.id))
              );

              return (
                <div
                  key={task.id}
                  data-task-id={task.id}
                  draggable
                  onDragStart={(e) => {
                    setDraggedTaskId(task.id);
                    e.dataTransfer.setData('text/plain', task.id);
                    e.dataTransfer.effectAllowed = 'move';
                  }}
                  onDragEnd={() => {
                    setDraggedTaskId(null);
                    setDragOverColumnKey(null);
                  }}
                  onMouseEnter={() => setHoveredTaskId(task.id)}
                  onMouseLeave={() => setHoveredTaskId(null)}
                  className={`bg-white border-1 border-round p-3 flex flex-column gap-2 transition-duration-150 relative cursor-grab ${
                    draggedTaskId === task.id
                      ? 'opacity-60 border-primary'
                      : isRelatedToHovered
                        ? 'border-purple-500 shadow-2'
                        : 'surface-border hover:shadow-1'
                  }`}
                  style={{ zIndex: isRelatedToHovered ? 3 : 1 }}
                >
                  <div className="flex align-items-center justify-content-between gap-2 text-xs text-500">
                    <div className="flex align-items-center gap-1 min-w-0">
                      {task.task_key && (
                        <span className="font-mono font-bold text-purple-700 bg-purple-50 border-1 border-purple-200 px-1.5 py-0.5 border-round flex-shrink-0">
                          {task.task_key}
                        </span>
                      )}
                      {selectedReleaseId && <ReleasePositionBadge task={task} />}
                      <PlanStepBadge task={task} />
                      <span className="font-semibold white-space-nowrap overflow-hidden text-overflow-ellipsis">
                        {task.project_name || 'Workspace'}
                      </span>
                    </div>
                    {task.forgejo_issue_number ? (
                      <a
                        href={task.forgejo_issue_url}
                        target="_blank"
                        rel="noreferrer"
                        className="tw-touch-target inline-flex align-items-center text-xs font-semibold text-purple-700 no-underline hover:underline flex-shrink-0"
                      >
                        Forgejo #{task.forgejo_issue_number}
                      </a>
                    ) : (
                      <span className="flex-shrink-0">{task.story_points} SP</span>
                    )}
                  </div>

                  <button
                    type="button"
                    className="tw-touch-target text-left bg-transparent border-none p-0 cursor-pointer text-sm font-bold text-900 hover:text-purple-700 line-height-3"
                    onClick={() => {
                      setCurrentTask(task);
                      setIsTaskDialogVisible(true);
                    }}
                  >
                    {task.title}
                  </button>

                  <div className="flex flex-wrap align-items-center gap-1">
                    {(() => {
                      const phaseBadge = taskPhaseBadge(task.ui_phase);
                      return phaseBadge ? (
                        <Tag value={phaseBadge.label} icon={phaseBadge.icon} severity={phaseBadge.severity} />
                      ) : null;
                    })()}
                    {task.ui_phase && <Tag value={taskPhaseStatusLabel(task.ui_phase, task.status, task.status, task.forgejo_pr_merged)} severity="secondary" />}
                    {typeof task.dummy_state?.round === 'number' && task.dummy_state.round > 1 && (
                      <Tag value={`Runde ${task.dummy_state.round}`} severity="secondary" />
                    )}
                    {task.is_for_developer && <Tag value="Spec / Dev" severity="info" />}
                    {task.task_kind === 'PRUEFUNG' && (
                      <Tag value="Prüfaufgabe" icon="pi pi-search" severity="secondary" title="Liest nur und liefert einen Bericht. Kein Pull-Request." />
                    )}
                    {task.is_paused && <Tag value="Pausiert" severity="danger" />}
                    {task.start_pending && (
                      <Tag
                        value="Start nach Prüfung"
                        icon="pi pi-clock"
                        severity="info"
                        title="Die Überschneidungsprüfung läuft. Ohne Konflikt wechselt der Task selbst nach „In Bearbeitung“."
                      />
                    )}
                    {task.application_name && (
                      <Tag value={task.application_name} icon="pi pi-box" severity="secondary" title="Anwendung (Reparatur ohne Projekt möglich)" />
                    )}
                    {task.has_active_ai_run && (
                      <Tag value="KI läuft…" icon="pi pi-spin pi-spinner" severity="info" />
                    )}
                    {isAiDoneAwaitingRelease(task) && (
                      <Tag value={AI_DONE_LABEL} icon="pi pi-check-circle" severity="success" title={AI_DONE_HINT} />
                    )}
                    {task.forgejo_pr_url && !task.forgejo_pr_merged && (
                      <Tag value={task.forgejo_pr_number ? `PR #${task.forgejo_pr_number} offen` : "PR offen"} severity="warning" />
                    )}
                    {holdReason && (
                      <span
                        className="text-xs bg-indigo-50 text-indigo-800 border-1 border-indigo-200 px-1.5 py-0.5 border-round font-medium"
                        title="Bleibt auf dem Board, bis der Thread bzw. alle Abhängigkeiten erledigt sind"
                      >
                        ⏳ {holdReason}
                      </span>
                    )}
                    {(task.links || []).length > 0 && (
                      <span
                        className="text-xs bg-orange-50 text-orange-800 border-1 border-orange-200 px-1.5 py-0.5 border-round font-mono"
                        title={(task.links || []).map((l) => `${l.relation_label}: ${l.related_task_title}`).join('\n')}
                      >
                        <i className="pi pi-link mr-1 text-xs" />
                        {task.links!.length}
                      </span>
                    )}
                    {(task.tags || []).map((tag) => (
                      <span
                        key={tag}
                        className="text-xs bg-gray-100 text-700 border-1 surface-border px-1.5 py-0.5 border-round font-mono"
                      >
                        #{tag}
                      </span>
                    ))}
                    {!groupByThread && task.thread_title && (
                      <span className="text-xs text-500 white-space-nowrap overflow-hidden text-overflow-ellipsis max-w-full">
                        {task.thread_key ? `${task.thread_key} · ` : ''}
                        {task.thread_title}
                      </span>
                    )}
                  </div>

                  {(() => {
                    const docsHint = getThreadDocsHint(task);
                    if (!docsHint) return null;
                    return (
                      <button
                        type="button"
                        onClick={() => navigate('/docs')}
                        className="w-full text-left bg-amber-50 hover:bg-amber-100 border-1 border-amber-200 text-amber-800 border-round px-2 py-1 text-xs cursor-pointer flex align-items-center justify-content-between gap-1"
                        title="Technische Doku & Runbook am Feature-Thread prüfen oder generieren"
                      >
                        <span>
                          <i className="pi pi-book mr-1" />
                          Doku {docsHint.threadKey ? `(${docsHint.threadKey})` : 'am Thread'} prüfen
                        </span>
                        <i className="pi pi-arrow-right text-xs" />
                      </button>
                    );
                  })()}
                </div>
              );
            };

            const renderColumns = (laneTasks: Task[], laneKey = '__ALL__', laneLabel?: string) => (
              <div className="flex gap-3 overflow-x-auto pb-2">
                {visibleCols.map((col) => {
                  const colTasks = laneTasks.filter((t) => t.status === col.status);
                  const dropKey = `${laneKey}:${col.status}`;
                  const isDropTarget = dragOverColumnKey === dropKey;
                  return (
                    <div
                      key={col.status}
                      style={{ minWidth: '240px', flex: '1 1 0' }}
                      onDragOver={(e) => {
                        if (!draggedTaskId) return;
                        e.preventDefault();
                        e.dataTransfer.dropEffect = 'move';
                        if (dragOverColumnKey !== dropKey) setDragOverColumnKey(dropKey);
                      }}
                      onDragLeave={() => {
                        if (dragOverColumnKey === dropKey) setDragOverColumnKey(null);
                      }}
                      onDrop={(e) => {
                        e.preventDefault();
                        const droppedId = draggedTaskId || e.dataTransfer.getData('text/plain') || null;
                        handleBoardDrop(droppedId, col.status, laneKey, laneLabel);
                      }}
                    >
                      <div
                        className={`border-round p-2 h-full flex flex-column gap-2 transition-duration-150 ${
                          isDropTarget
                            ? 'bg-purple-50 border-2 border-purple-400'
                            : 'bg-gray-100 border-1 surface-border'
                        }`}
                      >
                        <div className="flex align-items-center justify-content-between px-1 py-1">
                          <span className="flex align-items-center gap-2 text-xs font-bold text-700 tracking-wider">
                            <span
                              className="inline-block border-circle"
                              style={{ width: '8px', height: '8px', backgroundColor: col.dot }}
                            />
                            {col.label}
                          </span>
                          <Badge value={String(colTasks.length)} severity="secondary" />
                        </div>
                        <div className="flex flex-column gap-2">
                          {colTasks.length === 0 && (
                            <div className="text-xs text-500 text-center p-3 border-1 border-dashed surface-border border-round bg-white">
                              Keine Einträge
                            </div>
                          )}
                          {colTasks.map((task) => renderTaskCard(task))}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            );

            if (!groupByThread) {
              return renderColumns(filteredTasks);
            }

            const laneMap = new Map<
              string,
              { key: string; title: string; threadKey: string; tasks: Task[] }
            >();
            for (const t of filteredTasks) {
              const laneId = t.thread_id || '__NONE__';
              const existing = laneMap.get(laneId);
              if (existing) {
                existing.tasks.push(t);
              } else {
                laneMap.set(laneId, {
                  key: laneId,
                  threadKey: t.thread_key || '',
                  title: t.thread_title || 'Ohne Feature-Thread',
                  tasks: [t],
                });
              }
            }
            const lanes = Array.from(laneMap.values()).sort((a, b) => {
              if (a.key === '__NONE__') return 1;
              if (b.key === '__NONE__') return -1;
              return compareThreadLabels(`${a.threadKey} ${a.title}`, `${b.threadKey} ${b.title}`);
            });

            if (lanes.length === 0) {
              return (
                <div className="bg-white border-1 surface-border border-round p-4 text-center text-sm text-500">
                  Keine passenden Tasks gefunden.
                </div>
              );
            }

            return (
              <div className="flex flex-column gap-4">
                {lanes.map((lane) => {
                  const openCount = lane.tasks.filter(
                    (t) => t.status !== 'DONE' && t.status !== 'CLOSED' && t.status !== 'WONT_DO'
                  ).length;
                  return (
                    <div
                      key={lane.key}
                      className="bg-white border-1 surface-border border-round p-3 flex flex-column gap-2"
                    >
                      <div className="flex flex-wrap align-items-center justify-content-between gap-2 pb-1 border-bottom-1 surface-border">
                        <div className="flex align-items-center gap-2">
                          <i className="pi pi-sitemap text-purple-600" />
                          {lane.threadKey && (
                            <span className="font-mono text-xs font-bold text-indigo-700 bg-indigo-50 border-1 border-indigo-200 px-1.5 py-0.5 border-round">
                              {lane.threadKey}
                            </span>
                          )}
                          <span className="font-bold text-sm text-900">{lane.title}</span>
                          {lane.key !== '__NONE__' && (() => {
                            const owner = projects.find((project) => project.threads?.some((thread) => thread.id === lane.key));
                            const thread = owner?.threads?.find((item) => item.id === lane.key);
                            return thread && owner ? <Button type="button" icon="pi pi-pencil" text rounded size="small" aria-label="Thread bearbeiten" tooltip="Thread bearbeiten" onClick={() => setEditingThread({ projectId: owner.id, thread })} /> : null;
                          })()}
                        </div>
                        <div className="flex align-items-center gap-2 text-xs text-600">
                          <span>{openCount} offen</span>
                          <span>·</span>
                          <span>{lane.tasks.length} gesamt</span>
                        </div>
                      </div>
                      {renderColumns(
                        lane.tasks,
                        lane.key,
                        lane.threadKey ? `${lane.threadKey} · ${lane.title}` : lane.title
                      )}
                    </div>
                  );
                })}
              </div>
            );
          })()}
        </div>
        )}
        </div>
      ) : (
        <Card className="shadow-1 border-1 surface-border p-0 overflow-hidden">
          <div className="overflow-x-auto w-full">
          {(() => {
            type TableTaskRow = Task & { thread_group_key: string; thread_group_label: string };
            const tableRows: TableTaskRow[] = filteredTasks.map((t) => ({
              ...t,
              thread_group_key: t.thread_id || '__NONE__',
              thread_group_label: t.thread_title
                ? `${t.thread_key ? `${t.thread_key} · ` : ''}${t.thread_title}`
                : 'Ohne Feature-Thread',
            }));
            // TW-341: Mit Release-Filter globale Release-Reihenfolge über alle Threads und Status (ohne Gruppierung)
            const groupTable = groupByThread && !selectedReleaseId;
            if (groupTable) {
              tableRows.sort((a, b) => {
                if (a.thread_group_key === '__NONE__' && b.thread_group_key !== '__NONE__') return 1;
                if (b.thread_group_key === '__NONE__' && a.thread_group_key !== '__NONE__') return -1;
                return compareThreadLabels(a.thread_group_label, b.thread_group_label);
              });
            }

            return (
          <DataTable
            value={tableRows}
            loading={loading}
            expandedRows={expandedRows}
            onRowToggle={(e) => setExpandedRows(e.data)}
            onRowExpand={(e) => loadTaskDetail((e.data as Task).id)}
            rowExpansionTemplate={rowExpansionTemplate}
            rowGroupMode={groupTable ? 'subheader' : undefined}
            groupRowsBy={groupTable ? 'thread_group_key' : undefined}
            rowGroupHeaderTemplate={(data: TableTaskRow) => {
              const groupTasks = tableRows.filter(
                (r) => r.thread_group_key === data.thread_group_key
              );
              const openCount = groupTasks.filter(
                (r) => r.status !== 'DONE' && r.status !== 'CLOSED' && r.status !== 'WONT_DO'
              ).length;
              return (
                <div className="flex flex-wrap align-items-center justify-content-between gap-2 py-1">
                  <div className="flex align-items-center gap-2">
                    <i className="pi pi-sitemap text-purple-600" />
                    {data.thread_key && (
                      <span className="font-mono text-xs font-bold text-indigo-700 bg-indigo-50 border-1 border-indigo-200 px-1.5 py-0.5 border-round">
                        {data.thread_key}
                      </span>
                    )}
                    <span className="font-bold text-sm text-900">
                      {data.thread_title || 'Ohne Feature-Thread'}
                    </span>
                  </div>
                  <span className="text-xs text-600">
                    {openCount} offen · {groupTasks.length} gesamt
                  </span>
                </div>
              );
            }}
            dataKey="id"
            responsiveLayout="scroll"
            emptyMessage="Keine Aufgaben gefunden."
            className="p-datatable-sm"
            style={{ minWidth: '760px' }}
          >
          <Column expander style={{ width: '2.5rem' }} />
          <Column
            field="title"
            header="Task &amp; Kontext"
            body={(row: Task) => (
              <div className="flex flex-column gap-1 py-1">
                <div className="flex flex-wrap align-items-center gap-2">
                  <button
                    type="button"
                    className={`tw-touch-target bg-transparent border-none p-0 text-left cursor-pointer font-semibold hover:text-purple-700 ${
                      row.is_paused || row.status === 'WONT_DO' ? 'text-500 line-through' : 'text-900'
                    }`}
                    onClick={() => {
                      setCurrentTask(row);
                      setIsTaskDialogVisible(true);
                    }}
                  >
                    {row.task_key && (
                      <span className="font-mono text-xs font-bold text-purple-700 bg-purple-50 border-1 border-purple-200 px-1.5 py-0.5 border-round mr-2">
                        {row.task_key}
                      </span>
                    )}
                    {selectedReleaseId && <ReleasePositionBadge task={row} className="mr-2" />}
                    <PlanStepBadge task={row} className="mr-2" />
                    {row.title}
                  </button>
                  {row.is_for_developer && (
                    <span className="text-xxs bg-orange-50 text-orange-700 border-1 border-orange-200 px-1 border-round font-medium">
                      Dev
                    </span>
                  )}
                  {row.task_kind === 'PRUEFUNG' && (
                    <span className="text-xxs surface-100 text-700 border-1 surface-border px-1 border-round font-medium" title="Liest nur und liefert einen Bericht. Kein Pull-Request.">
                      Prüfaufgabe
                    </span>
                  )}
                  {(() => {
                    const phaseBadge = taskPhaseBadge(row.ui_phase);
                    return phaseBadge ? (
                      <Tag value={phaseBadge.label} icon={phaseBadge.icon} severity={phaseBadge.severity} className="text-xxs" />
                    ) : null;
                  })()}
                  {row.is_paused && (
                    <span className="text-xxs bg-red-50 text-red-700 border-1 border-red-200 px-1 border-round font-semibold">
                      Pausiert
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap align-items-center gap-1 text-xs">
                  <span className="bg-gray-100 text-700 px-1.5 py-0.5 border-round font-semibold">
                    {row.story_points || 1} SP
                  </span>
                  <span className="bg-gray-100 text-600 px-1.5 py-0.5 border-round">
                    {row.category}
                  </span>
                  {(row.snippet_count || 0) > 0 && (
                    <span className="bg-gray-100 text-600 px-1.5 py-0.5 border-round">
                      {row.snippet_count} Snippets
                    </span>
                  )}
                  {row.project_name && (
                    <span className="bg-indigo-50 text-indigo-700 px-1.5 py-0.5 border-round font-medium">
                      <i className="pi pi-folder mr-1" />
                      {row.project_name}
                    </span>
                  )}
                  {row.application_name && (
                    <span
                      className="bg-yellow-50 text-yellow-900 border-1 border-yellow-200 px-1.5 py-0.5 border-round font-medium"
                      title="Ziel-Anwendung / Repository"
                    >
                      <i className="pi pi-sitemap mr-1" />
                      {row.application_name}
                    </span>
                  )}
                  {row.thread_title && (
                    <span className="bg-purple-50 text-purple-800 px-1.5 py-0.5 border-round font-medium">
                      {row.thread_key ? `${row.thread_key} · ` : ''}
                      {row.thread_title}
                    </span>
                  )}
                  {row.required_skill && row.required_skill !== 'none' && (
                    <span className="bg-purple-50 text-purple-700 px-1.5 py-0.5 border-round font-mono">
                      <i className="pi pi-bolt mr-1" />
                      {row.required_skill}
                    </span>
                  )}
                  {row.device_target && (
                    <span className="text-purple-700 font-mono bg-purple-50 px-1.5 py-0.5 border-round">
                      {row.device_target}
                    </span>
                  )}
                  {row.release_version && (
                    <span className="bg-blue-50 text-blue-700 px-1.5 py-0.5 border-round font-mono font-semibold">
                      {row.release_version}
                    </span>
                  )}
                  {row.forgejo_issue_number && (
                    <a
                      href={row.forgejo_issue_url || '#'}
                      target="_blank"
                      rel="noreferrer"
                      className="bg-orange-50 text-orange-700 px-1.5 py-0.5 border-round font-mono no-underline"
                    >
                      #{row.forgejo_issue_number} ↗
                    </a>
                  )}
                  {row.forgejo_pr_url && (
                    <a
                      href={row.forgejo_pr_url}
                      target="_blank"
                      rel="noreferrer"
                      className="bg-cyan-50 text-cyan-800 px-1.5 py-0.5 border-round font-mono no-underline"
                    >
                      PR ↗
                    </a>
                  )}
                  {row.forgejo_pr_merged && row.status !== 'DONE' && row.status !== 'CLOSED' && (
                    <span className="bg-green-50 text-green-700 px-1.5 py-0.5 border-round font-semibold">
                      PR gemergt
                    </span>
                  )}
                  {(row.tags || []).map((tag) => (
                    <span
                      key={tag}
                      className="bg-gray-100 text-700 border-1 surface-border px-1.5 py-0.5 border-round font-mono"
                    >
                      #{tag}
                    </span>
                  ))}
                </div>
              </div>
            )}
          />
          <Column
            header="Faden &amp; Beziehungen"
            body={(row: Task) => {
              const holdReason = getTaskHoldReason(row);
              const links = row.links || [];
              if (!row.thread_title && links.length === 0 && !holdReason) {
                return <span className="text-xs text-400">—</span>;
              }
              return (
                <div className="flex flex-column gap-1 text-xs">
                  {row.thread_title && (
                    <div className="flex align-items-center gap-1 w-fit">
                    <button
                      type="button"
                      onClick={() => setSelectedThreadId((prev) => toggleSelectedThread(prev, row.thread_id || null))}
                      className="text-left bg-indigo-50 hover:bg-indigo-100 text-indigo-800 border-1 border-indigo-200 border-round px-1.5 py-0.5 cursor-pointer flex align-items-center gap-1"
                      title="Nach diesem Thread filtern"
                    >
                      <i className="pi pi-sitemap text-xs" />
                      {row.thread_key && <span className="font-mono font-bold">{row.thread_key}</span>}
                      <span className="white-space-nowrap overflow-hidden text-overflow-ellipsis" style={{ maxWidth: '160px' }}>
                        {row.thread_title}
                      </span>
                    </button>
                    <Button type="button" icon="pi pi-pencil" text rounded size="small" aria-label="Thread bearbeiten" tooltip="Thread bearbeiten" onClick={(event) => { event.stopPropagation(); const owner = projects.find((project) => project.threads?.some((thread) => thread.id === row.thread_id)); const thread = owner?.threads?.find((item) => item.id === row.thread_id); if (owner && thread) setEditingThread({ projectId: owner.id, thread }); }} />
                    </div>
                  )}
                  {links.map((lnk) => {
                    const target = tasks.find((t) => t.id === lnk.related_task_id);
                    return (
                      <button
                        key={lnk.id}
                        type="button"
                        onClick={() => {
                          if (target) {
                            setCurrentTask(target);
                            setIsTaskDialogVisible(true);
                          }
                        }}
                        className="text-left bg-orange-50 hover:bg-orange-100 text-orange-800 border-1 border-orange-200 border-round px-1.5 py-0.5 cursor-pointer flex align-items-center gap-1 w-fit"
                        title={`${lnk.relation_label}: ${lnk.related_task_title} (${lnk.related_task_status})`}
                      >
                        <i className="pi pi-link text-xs" />
                        <span className="font-semibold">{lnk.relation_label}:</span>
                        <span className="font-mono font-bold">
                          {target?.task_key || lnk.related_task_title.slice(0, 18)}
                        </span>
                      </button>
                    );
                  })}
                  {holdReason && (
                    <span className="bg-amber-50 text-amber-800 border-1 border-amber-200 px-1.5 py-0.5 border-round w-fit font-medium">
                      ⏳ {holdReason}
                    </span>
                  )}
                </div>
              );
            }}
            style={{ minWidth: '200px', maxWidth: '260px' }}
          />
          <Column
            field="status"
            header="Status &amp; Prio"
            body={(row: Task) => (
              <div className="flex flex-column align-items-start gap-1">
                {isAiDoneAwaitingRelease(row) && (
                  <Tag value={AI_DONE_LABEL} icon="pi pi-check-circle" severity="success" title={AI_DONE_HINT} />
                )}
                <Tag
                  value={taskPhaseStatusLabel(row.ui_phase, row.status, taskStatusLabel(row.status), row.forgejo_pr_merged)}
                  severity={
                    row.status === 'DONE' || row.status === 'CLOSED' || row.status === 'APPROVED'
                      ? 'success'
                      : row.status === 'IN_PROGRESS' || row.status === 'REFINEMENT'
                      ? 'info'
                      : row.status === 'REVIEW' || row.status === 'BLOCKED'
                      ? 'warning'
                      : 'secondary'
                  }
                />
                <Tag
                  value={row.priority}
                  severity={
                    row.priority === 'CRITICAL'
                      ? 'danger'
                      : row.priority === 'HIGH'
                      ? 'warning'
                      : row.priority === 'MEDIUM'
                      ? 'info'
                      : 'secondary'
                  }
                />
              </div>
            )}
            style={{ width: '140px' }}
          />
          <Column
            header="Geändert"
            body={(row: Task) => (
              <span
                className="text-xs text-600 white-space-nowrap"
                title={`Erzeugt: ${formatDateTime(row.created_at)}\nGeändert: ${formatDateTime(row.updated_at)}`}
              >
                {formatDateTime(row.updated_at)}
              </span>
            )}
            style={{ width: '120px' }}
          />
          <Column body={actionBodyTemplate} style={{ width: '175px' }} />
        </DataTable>
            );
          })()}
          </div>
      </Card>
      )}

      {/* Task Create / Edit Dialog */}
      <TaskDialog
        visible={isTaskDialogVisible}
        onHide={closeTaskDialog}
        onSave={handleSaveTask}
        onDelete={handleDeleteTask}
        onSnippetsSaved={loadTasks}
        onSaved={() => { loadTasks(); api.getProjects().then(setProjects).catch(() => null); }}
        onSelectTask={(nextTask) => setCurrentTask(nextTask)}
        onAiRunFinished={loadTasks}
        onOpenRunLogs={(t) => {
          setLogTask(t);
          setIsLogModalVisible(true);
        }}
        onOpenAiImplement={(t) => {
          setAiTask(t);
          setIsAiModalVisible(true);
        }}
        task={currentTask}
        breadcrumbLabel={returnLabel || undefined}
        onBackToBreadcrumb={returnTo ? closeTaskDialog : undefined}
      />
      <ThreadDialog
        visible={Boolean(editingThread)}
        projectId={editingThread?.projectId || ''}
        thread={editingThread?.thread}
        onClose={() => setEditingThread(null)}
        onSaved={() => { loadTasks(); api.getProjects().then(setProjects).catch(() => null); }}
      />

      {/* YAML Editor Modal */}
      <YamlEditorModal
        visible={isYamlModalVisible}
        onHide={() => setIsYamlModalVisible(false)}
        taskId={yamlTaskId}
        onSnippetSaved={() => {
          loadTasks();
          if (yamlTaskId) loadTaskDetail(yamlTaskId);
        }}
      />

      {/* AI Assistant Modal */}
      {aiTask && (
        <AiAssistantModal
          visible={isAiModalVisible}
          onHide={() => {
            setIsAiModalVisible(false);
            setAiTask(null);
          }}
          taskId={aiTask.id}
          taskKey={aiTask.task_key || (aiTask.task_number ? `TW-${aiTask.task_number}` : undefined)}
          taskTitle={aiTask.title}
          taskDescription={aiTask.description}
          taskCategory={aiTask.category}
          taskSkill={aiTask.required_skill}
          taskKind={aiTask.task_kind}
          taskStatus={aiTask.status}
          taskPaused={aiTask.is_paused}
          taskForDeveloper={aiTask.is_for_developer}
          projectId={aiTask.project_id || undefined}
          projectName={
            aiTask.application_name && aiTask.project_name && aiTask.application_name !== aiTask.project_name
              ? `${aiTask.project_name} → ${aiTask.application_name}`
              : aiTask.application_name || aiTask.project_name || undefined
          }
          threadKey={aiTask.thread_key}
          threadTitle={aiTask.thread_title}
          threadStatus={aiTask.thread_status}
          hasRepoPath={aiTask.has_repo ?? Boolean(projects.find((p) => p.id === aiTask.project_id)?.repo_path)}
          deviceTarget={aiTask.device_target}
          onSnippetAppended={() => {
            loadTasks();
            loadTaskDetail(aiTask.id);
          }}
        />
      )}

      {/* Agent Run Log Modal */}
      <AgentRunLogModal
        visible={isLogModalVisible}
        onHide={() => {
          setIsLogModalVisible(false);
          setLogTask(null);
        }}
        taskId={logTask?.id}
        taskTitle={logTask?.title}
      />

      <DuplicateTaskDialog
        visible={Boolean(duplicateTaskTarget)}
        task={duplicateTaskTarget}
        onHide={() => setDuplicateTaskTarget(null)}
        onDuplicated={loadTasks}
      />

      <Dialog
        header="In Arbeit verschieben – mit KI umsetzen?"
        visible={Boolean(pendingInProgressGuardTask)}
        style={{ width: '540px', maxWidth: '94vw' }}
        modal
        onHide={() => setPendingInProgressGuardTask(null)}
        footer={
          <div className="flex flex-wrap justify-content-end gap-2">
            <Button
              type="button"
              label="Abbrechen"
              text
              onClick={() => setPendingInProgressGuardTask(null)}
            />
            <Button
              type="button"
              label="Manuell verschieben (ohne KI)"
              outlined
              severity="secondary"
              icon="pi pi-arrow-right"
              disabled={inProgressCanStart !== true}
              onClick={() => {
                if (!pendingInProgressGuardTask) return;
                const target = pendingInProgressGuardTask;
                setPendingInProgressGuardTask(null);
                void commitStatusMove(target, 'IN_PROGRESS', false);
              }}
            />
            {!pendingInProgressGuardTask?.is_for_developer && (
              <Button
                type="button"
                label="Mit KI umsetzen"
                severity="info"
                icon="pi pi-sparkles"
                disabled={inProgressCanStart !== true}
                onClick={() => {
                  if (!pendingInProgressGuardTask) return;
                  const target = pendingInProgressGuardTask;
                  setPendingInProgressGuardTask(null);
                  void commitStatusMove(target, 'IN_PROGRESS', true);
                }}
              />
            )}
          </div>
        }
      >
        <p className="m-0 text-sm text-700 line-height-3">
          Möchtest du{' '}
          <strong>
            {pendingInProgressGuardTask?.task_key ? `[${pendingInProgressGuardTask.task_key}] ` : ''}
            {pendingInProgressGuardTask?.title}
          </strong>{' '}
          direkt <strong>mit KI umsetzen</strong> oder <strong>manuell ohne KI</strong> in{' '}
          <strong>IN ARBEIT</strong> verschieben? Bei <em>Abbrechen</em> bleibt der Task in seiner
          bisherigen Spalte.
        </p>
        {pendingInProgressGuardTask && (
          <OverlapCheckPanel
            task={pendingInProgressGuardTask}
            onCanStartChange={setInProgressCanStart}
            onResolvedWithoutStart={() => {
              setPendingInProgressGuardTask(null);
              void loadTasks();
            }}
          />
        )}
      </Dialog>

      <Dialog
        header="Ohne KI-Umsetzung ins Review verschieben?"
        visible={Boolean(pendingReviewGuardTask)}
        style={{ width: '520px', maxWidth: '94vw' }}
        modal
        onHide={() => setPendingReviewGuardTask(null)}
        footer={
          <div className="flex flex-wrap justify-content-end gap-2">
            <Button
              type="button"
              label="Abbrechen"
              text
              onClick={() => setPendingReviewGuardTask(null)}
            />
            <Button
              type="button"
              label="Trotzdem ins Review"
              outlined
              severity="warning"
              icon="pi pi-arrow-right"
              onClick={() => {
                if (!pendingReviewGuardTask) return;
                const target = pendingReviewGuardTask;
                setPendingReviewGuardTask(null);
                void handleQuickMoveStatus(target, 'REVIEW');
              }}
            />
            <Button
              type="button"
              label="KI-Umsetzung starten"
              severity="info"
              icon="pi pi-sparkles"
              onClick={() => {
                if (!pendingReviewGuardTask) return;
                const target = pendingReviewGuardTask;
                setPendingReviewGuardTask(null);
                setAiTask(target);
                setIsAiModalVisible(true);
              }}
            />
          </div>
        }
      >
        <p className="m-0 text-sm text-700 line-height-3">
          Für{' '}
          <strong>
            {pendingReviewGuardTask?.task_key ? `[${pendingReviewGuardTask.task_key}] ` : ''}
            {pendingReviewGuardTask?.title}
          </strong>{' '}
          wurde noch keine <strong>KI-Umsetzung</strong> gestartet. Möchtest du den Task trotzdem
          in <strong>REVIEW / TEST</strong> verschieben oder zuerst die KI-Umsetzung starten?
        </p>
      </Dialog>
    </div>
  );
};
