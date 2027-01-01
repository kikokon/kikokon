import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { Card } from 'primereact/card';
import { InputTextarea } from 'primereact/inputtextarea';
import { InputText } from 'primereact/inputtext';
import { IconField } from 'primereact/iconfield';
import { InputIcon } from 'primereact/inputicon';
import { Button } from 'primereact/button';
import { Dropdown } from 'primereact/dropdown';
import { Tag } from 'primereact/tag';
import { DataTable } from 'primereact/datatable';
import { Column } from 'primereact/column';
import { Checkbox } from 'primereact/checkbox';
import { Dialog } from 'primereact/dialog';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import { MarkdownViewer } from '../components/MarkdownViewer';
import { ConceptWorkspace } from '../components/ConceptWorkspace';
import { SkillsManager } from '../components/SkillsManager';
import { AutomationOverviewPanel } from '../components/AutomationOverviewPanel';
import { TaskIncidentNotices } from '../components/RunIncidentNotice';
import { useActiveProject } from '../context/ProjectContext';
import { useSettings } from '../context/SettingsContext';
import { isTimeoutRun, runPhaseLabel, runTimeoutMessage } from '../utils/runDisplay';
import { useNotify } from '../context/ToastContext';
import { MicButton } from '../components/MicButton';
import { taskCreatedMessage } from '../utils/taskCreated';
import { useUser } from '../context/UserContext';
import { useBrainstormSessions } from '../hooks/useBrainstormSessions';
import { useCodeAudit } from '../hooks/useCodeAudit';
import { AgentExecutionRun, BuildRun, Project, PromptLog, PromptLogSummary, Task, TaskCategory } from '../types';
import { normalizeSort, type SortOrderValue } from '../utils/tableSort';
import { MobileTableSortBar, type MobileSortOption } from '../components/MobileTableSortBar';
import { appLocalStorage, openAppChannel, storageKey } from '../utils/appStorage';
import { openAppWindow } from '../utils/basePath';

const RUNS_SORT_OPTIONS: MobileSortOption[] = [
  { label: 'Lauf', value: 'runCode' },
  { label: 'Zeitpunkt', value: 'startedAtSortValue' },
  { label: 'Aktivität', value: 'activity' },
  { label: 'Ziel', value: 'target' },
  { label: 'Ausführung', value: 'executor' },
  { label: 'Status', value: 'state' },
  { label: 'Dauer', value: 'elapsedSortValue' },
  { label: 'Kosten', value: 'cost' },
];

const HISTORY_SORT_OPTIONS: MobileSortOption[] = [
  { label: 'Zweck', value: 'prompt_purpose' },
  { label: 'Modell / Prüfer', value: 'model_name' },
  { label: 'Dauer', value: 'duration_ms' },
  { label: 'Zeitpunkt', value: 'created_at' },
];

export interface AiStudioPageProps {
  embeddedTab?: 'runs' | 'history';
  embeddedProjectId?: string;
}

export const AiStudioPage: React.FC<AiStudioPageProps> = ({ embeddedTab, embeddedProjectId }) => {
  const navigate = useNavigate();
  const location = useLocation();
  const { activeProjectId } = useActiveProject();
  const { settings } = useSettings();
  const notify = useNotify();
  const { currentUser } = useUser();
  const isAdmin = currentUser.role === 'ADMIN';
  const isEmbedded = Boolean(embeddedTab);
  const isStandalone = new URLSearchParams(location.search).get('standalone') === '1';
  const [studioTab, setStudioTab] = useState<'runs' | 'studio' | 'concepts' | 'audit' | 'history' | 'skills' | 'help'>(() => {
    if (embeddedTab) return embeddedTab;
    const initialTab = new URLSearchParams(location.search).get('tab');
    if (initialTab === 'concepts') return 'concepts';
    if (initialTab === 'skills') return 'skills';
    if (initialTab === 'audit') return 'audit';
    if (initialTab === 'incidents') return 'history';
    return initialTab === 'help' ? 'help' : 'runs';
  });
  // TW-496: Unter KI-Läufe zwischen einzelnen KI-Ausführungen und den übergeordneten Automatikläufen wechseln
  const [runsView, setRunsView] = useState<'executions' | 'automation'>(() =>
    new URLSearchParams(location.search).get('tab') === 'automation' ? 'automation' : 'executions',
  );
  const [historyView, setHistoryView] = useState<'prompts' | 'incidents'>(() =>
    new URLSearchParams(location.search).get('tab') === 'incidents' ? 'incidents' : 'prompts',
  );
  const [runFilter, setRunFilter] = useState<'ALL' | 'INTERACTIVE' | 'EXTERNAL' | 'AWAITING_ME'>('ALL');
  const [runStatusFilter, setRunStatusFilter] = useState<string>('');
  const [buildRuns, setBuildRuns] = useState<BuildRun[]>([]);
  const [executionRuns, setExecutionRuns] = useState<AgentExecutionRun[]>([]);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [selectedRunPrompt, setSelectedRunPrompt] = useState<{ runCode: string; log: PromptLog } | null>(null);
  const [auditTaskId, setAuditTaskId] = useState<string>('');
  const auditTaskRef = useRef({ id: '', projectId: '' });
  const [auditUseRepo, setAuditUseRepo] = useState<boolean>(false);

  const [projects, setProjects] = useState<Project[]>([]);
  const [selectedProjectId, setSelectedProjectId] = useState<string>('');
  const [selectedThreadId, setSelectedThreadId] = useState<string>('');
  const [selectedCli, setSelectedCli] = useState<string>('worker-agy');
  useEffect(() => {
    const defaultProfile = settings.ai_worker_routes?.IMPLEMENTATION;
    if (defaultProfile) setSelectedCli(defaultProfile);
  }, [settings.ai_worker_routes?.IMPLEMENTATION]);
  const snippetType = 'BRAINSTORM_CONCEPT';
  const [useRepoContext, setUseRepoContext] = useState<boolean>(false);
  const [instruction, setInstruction] = useState('');
  const [studioImages, setStudioImages] = useState<Array<{ name: string; data_url: string }>>([]);
  const [studioDocs, setStudioDocs] = useState<Array<{ name: string; content: string; chars: number }>>([]);
  const [uploadingStudioDoc, setUploadingStudioDoc] = useState(false);
  const [dialogHistory, setDialogHistory] = useState<
    Array<{
      role: 'user' | 'assistant';
      text: string;
      images?: Array<{ name: string; data_url: string }>;
      docNames?: string[];
      model?: string;
      durationMs?: number;
    }>
  >([]);
  const [previewMode, setPreviewMode] = useState<'markdown' | 'raw'>('markdown');
  const [isGenerating, setIsGenerating] = useState(false);
  const [generationResult, setGenerationResult] = useState<any>(null);
  const [taskTitleInput, setTaskTitleInput] = useState('');
  const [isCreatingTask, setIsCreatingTask] = useState(false);
  const [createdTaskNotice, setCreatedTaskNotice] = useState<string | null>(null);

  // AI Security & Quality Audit State
  const [auditTarget, setAuditTarget] = useState('');
  const [auditCode, setAuditCode] = useState('');
  const [auditTaskHint, setAuditTaskHint] = useState<{ type: 'info' | 'warn'; text: string } | null>(null);
  const [isAuditing, setIsAuditing] = useState(false);
  const [auditActionNotice, setAuditActionNotice] = useState<string | null>(null);
  const [isSavingAuditAction, setIsSavingAuditAction] = useState(false);

  const [promptLogs, setPromptLogs] = useState<PromptLog[]>([]);
  const [loadingLogs, setLoadingLogs] = useState(true);
  const [historyItems, setHistoryItems] = useState<PromptLogSummary[]>([]);
  const [historyTotal, setHistoryTotal] = useState(0);

  // KIKokon Help Chat (per user, KIKokon context + live page tracking)
  interface HelpChatEntry {
    id: string;
    role: 'user' | 'assistant';
    text: string;
    images?: Array<{ name: string; data_url: string }>;
    model?: string;
    durationMs?: number;
    createdAt: string;
  }
  const helpStorageKey = `tw_help_chat_${currentUser.username || 'default'}`;
  const [helpMessages, setHelpMessages] = useState<HelpChatEntry[]>(() => {
    try {
      const raw = appLocalStorage.getItem(`tw_help_chat_${currentUser.username || 'default'}`);
      return raw ? (JSON.parse(raw) as HelpChatEntry[]) : [];
    } catch {
      return [];
    }
  });
  const [helpModel, setHelpModel] = useState<string>('agy');
  const [helpInput, setHelpInput] = useState<string>('');
  const [helpImages, setHelpImages] = useState<Array<{ name: string; data_url: string }>>([]);
  const [helpSending, setHelpSending] = useState<boolean>(false);
  const [helpIncludePageContext, setHelpIncludePageContext] = useState<boolean>(true);
  const [livePageContext, setLivePageContext] = useState<{
    route: string;
    pageTitle: string;
    projectName: string;
    activeDialogTitle?: string | null;
  }>(() => {
    try {
      const raw = appLocalStorage.getItem('tw_last_active_context');
      if (raw) return JSON.parse(raw);
    } catch {
      // ignore
    }
    return { route: '/tasks', pageTitle: 'Aufgabenboard', projectName: 'KIKokon' };
  });
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyQuery, setHistoryQuery] = useState('');
  const [historyPurpose, setHistoryPurpose] = useState<string>('');
  const [historyModel, setHistoryModel] = useState<string>('');
  const [historyProjectId, setHistoryProjectId] = useState<string>(embeddedProjectId ?? activeProjectId ?? '');
  const [runsProjectId, setRunsProjectId] = useState<string>(embeddedProjectId ?? activeProjectId ?? '');
  const [runsSortField, setRunsSortField] = useState<string | undefined>(undefined);
  const [runsSortOrder, setRunsSortOrder] = useState<SortOrderValue>(0);
  const [historyOffset, setHistoryOffset] = useState(0);
  const [historySortField, setHistorySortField] = useState<string>('created_at');
  const [historySortOrder, setHistorySortOrder] = useState<1 | -1 | 0 | null | undefined>(-1);
  const [historyModels, setHistoryModels] = useState<string[]>([]);
  const [historyPurposes, setHistoryPurposes] = useState<string[]>([]);
  const [cleaningHistory, setCleaningHistory] = useState(false);
  const [pauseToggling, setPauseToggling] = useState(false);

  const loadHistoryPage = async (offsetOverride?: number) => {
    if (!isAdmin) return;
    setHistoryLoading(true);
    try {
      const off = offsetOverride !== undefined ? offsetOverride : historyOffset;
      const res = await api.searchPromptLogs({
        q: historyQuery.trim() || undefined,
        purpose: historyPurpose || undefined,
        model_name: historyModel || undefined,
        project_id: historyProjectId || undefined,
        sort_by: historySortOrder ? historySortField : undefined,
        sort_order: historySortOrder === 1 ? 'asc' : historySortOrder === -1 ? 'desc' : undefined,
        limit: 15,
        offset: off,
      });
      setHistoryItems(res.items);
      setHistoryTotal(res.total);
      setHistoryModels(res.available_models);
      setHistoryPurposes(res.available_purposes);
    } catch {
      setHistoryItems([]);
    } finally {
      setHistoryLoading(false);
    }
  };

  useEffect(() => {
    if (embeddedProjectId !== undefined) return;
    setHistoryProjectId(activeProjectId || '');
    setRunsProjectId(activeProjectId || '');
    setHistoryOffset(0);
  }, [activeProjectId, embeddedProjectId]);

  useEffect(() => {
    if (embeddedTab) setStudioTab(embeddedTab);
    if (embeddedProjectId !== undefined) {
      setRunsProjectId(embeddedProjectId);
      setHistoryProjectId(embeddedProjectId);
      setHistoryOffset(0);
    }
  }, [embeddedTab, embeddedProjectId]);

  useEffect(() => {
    loadHistoryPage();
  }, [historyOffset, historyPurpose, historyModel, historyProjectId, historySortField, historySortOrder, isAdmin]);

  const handleOpenHistoryDetail = async (summaryRow: PromptLogSummary, rowIndex: number) => {
    try {
      const fullLog = await api.getPromptLogDetail(summaryRow.id);
      setSelectedRunPrompt({
        runCode: `LOG-${historyOffset + rowIndex + 1}`,
        log: fullLog,
      });
    } catch (err: any) {
      notify.error(err?.message || 'Prompt-Details konnten nicht geladen werden');
    }
  };

  const handleCleanupOldPrompts = async () => {
    setCleaningHistory(true);
    try {
      const res = await api.cleanupOldPromptLogs();
      notify.info(
        res.retention_days <= 0
          ? 'Aufbewahrung steht auf unbegrenzt (0 Tage) – keine Logs gelöscht.'
          : `${res.deleted_count} Eintrag/Einträge älter als ${res.retention_days} Tage bereinigt.`
      );
      setHistoryOffset(0);
      await loadHistoryPage(0);
    } catch (err: any) {
      notify.error(err?.message || 'Bereinigung fehlgeschlagen');
    } finally {
      setCleaningHistory(false);
    }
  };

  const loadStatusAndLogs = async () => {
    try {
      const projList = await api.getProjects();
      setProjects(projList);
      if (projList.length > 0) {
        setSelectedProjectId((prev) => prev || projList[0].id);
      }
    } catch (e) {
      console.warn('Failed to load projects', e);
    }

    setLoadingLogs(true);
    try {
      const effectiveRunsProject = runsProjectId || undefined;
      const [logs, builds, execRuns, taskList] = await Promise.all([
        isAdmin ? api.getPromptLogs(effectiveRunsProject ? { project_id: effectiveRunsProject } : undefined).catch(() => [] as PromptLog[]) : [],
        api.getBuildRuns().catch(() => [] as BuildRun[]),
        api.getExecutionRuns(effectiveRunsProject ? { project_id: effectiveRunsProject } : undefined).catch(() => [] as AgentExecutionRun[]),
        api.getTasks(effectiveRunsProject ? { project_id: effectiveRunsProject } : undefined).catch(() => [] as Task[]),
      ]);
      setPromptLogs(logs);
      setBuildRuns(builds);
      setExecutionRuns(execRuns);
      setTasks(taskList);
    } catch (e) {
      console.warn('Failed to load prompt logs', e);
    } finally {
      setLoadingLogs(false);
    }
  };

  useEffect(() => {
    loadStatusAndLogs();
  }, [runsProjectId, isAdmin]);

  useEffect(() => {
    const params = new URLSearchParams(location.search);
    const tabParam = params.get('tab');
    if (tabParam === 'help' || tabParam === 'runs' || tabParam === 'history' || tabParam === 'studio' || tabParam === 'concepts') {
      setStudioTab(tabParam);
    }
    if (tabParam === 'automation') {
      setStudioTab('runs');
      setRunsView('automation');
    }
    if (tabParam === 'incidents') {
      setStudioTab('history');
      setHistoryView('incidents');
    }
    const projectParam = params.get('project_id');
    if (projectParam) {
      setRunsProjectId(projectParam);
      setHistoryProjectId(projectParam);
      setSelectedProjectId(projectParam);
      setHistoryOffset(0);
    }
    const promptId = params.get('prompt');
    if (!promptId) return;
    setStudioTab('history');
    setHistoryView('prompts');
    const idx = promptLogs.findIndex((p) => p.id === promptId);
    if (idx >= 0) {
      setSelectedRunPrompt({ runCode: `LOG-${idx + 1}`, log: promptLogs[idx] });
    }
  }, [location.search, promptLogs]);

  useEffect(() => {
    try {
      const raw = appLocalStorage.getItem(helpStorageKey);
      setHelpMessages(raw ? (JSON.parse(raw) as HelpChatEntry[]) : []);
    } catch {
      setHelpMessages([]);
    }
  }, [helpStorageKey]);

  useEffect(() => {
    try {
      appLocalStorage.setItem(helpStorageKey, JSON.stringify(helpMessages.slice(-40)));
    } catch {
      // ignore storage errors
    }
  }, [helpMessages, helpStorageKey]);

  useEffect(() => {
    const channel = openAppChannel('kikokon-help-context');
    if (channel) {
      channel.onmessage = (event) => {
        if (event.data && typeof event.data.route === 'string') {
          setLivePageContext(event.data);
        }
      };
    }
    const onStorage = (e: StorageEvent) => {
      if (e.key === storageKey('tw_last_active_context') && e.newValue) {
        try {
          setLivePageContext(JSON.parse(e.newValue));
        } catch {
          // ignore
        }
      }
    };
    window.addEventListener('storage', onStorage);
    return () => {
      channel?.close();
      window.removeEventListener('storage', onStorage);
    };
  }, []);

  const readImageFiles = (
    files: FileList | File[],
    setter: React.Dispatch<React.SetStateAction<Array<{ name: string; data_url: string }>>>
  ) => {
    const arr = Array.from(files).filter((f) => f.type.startsWith('image/'));
    for (const file of arr.slice(0, 4)) {
      const reader = new FileReader();
      reader.onload = () => {
        if (typeof reader.result === 'string') {
          setter((prev) => [
            ...prev.slice(-3),
            { name: file.name || 'screenshot.png', data_url: reader.result as string },
          ]);
        }
      };
      reader.readAsDataURL(file);
    }
  };

  const appendHelpImageFiles = (files: FileList | File[]) => readImageFiles(files, setHelpImages);
  const appendStudioImageFiles = (files: FileList | File[]) => readImageFiles(files, setStudioImages);

  const handleUploadStudioDocs = async (files: FileList | File[]) => {
    const arr = Array.from(files);
    if (arr.length === 0) return;
    setUploadingStudioDoc(true);
    try {
      for (const file of arr.slice(0, 4)) {
        const res = await api.extractDocumentText(file);
        setStudioDocs((prev) => [
          ...prev.slice(-3),
          { name: res.filename, content: res.content, chars: res.chars },
        ]);
      }
    } catch (err: any) {
      notify.error(err?.message || 'Dokument konnte nicht gelesen werden');
    } finally {
      setUploadingStudioDoc(false);
    }
  };

  const handleSendHelpMessage = async (overrideText?: string) => {
    const rawText = (overrideText ?? helpInput).trim();
    const text = rawText || (helpImages.length > 0 ? 'Bitte schau dir den angehängten Screenshot an.' : '');
    if (!text || helpSending) return;

    const attachedImages = overrideText ? [] : helpImages;
    const userMsg: HelpChatEntry = {
      id: `u-${Date.now()}`,
      role: 'user',
      text,
      images: attachedImages.length > 0 ? attachedImages : undefined,
      createdAt: new Date().toISOString(),
    };
    const nextHistory = [...helpMessages, userMsg];
    setHelpMessages(nextHistory);
    if (!overrideText) {
      setHelpInput('');
      setHelpImages([]);
    }
    setHelpSending(true);

    try {
      const res = await api.helpChat({
        message: text,
        username: currentUser.display_name || currentUser.username,
        model_target: helpModel,
        current_route: helpIncludePageContext ? livePageContext.route : '',
        current_page_title: helpIncludePageContext ? livePageContext.pageTitle : '',
        current_dialog: helpIncludePageContext ? livePageContext.activeDialogTitle || '' : '',
        history: helpMessages.slice(-6).map((m) => ({ role: m.role, text: m.text })),
        images: attachedImages,
      });
      setHelpMessages((prev) => [
        ...prev,
        {
          id: `a-${Date.now()}`,
          role: 'assistant',
          text: res.reply,
          model: res.model,
          durationMs: res.duration_ms,
          createdAt: new Date().toISOString(),
        },
      ]);
    } catch (err: any) {
      const errMsg = err?.message || 'Hilfe-Anfrage fehlgeschlagen';
      notify.error(errMsg);
      setHelpMessages((prev) => [
        ...prev,
        {
          id: `a-err-${Date.now()}`,
          role: 'assistant',
          text: `⚠️ **Fehler bei der Anfrage:** ${errMsg}`,
          model: 'System',
          createdAt: new Date().toISOString(),
        },
      ]);
    } finally {
      setHelpSending(false);
    }
  };

  useEffect(() => {
    if (activeProjectId) {
      setSelectedProjectId(activeProjectId);
    }
  }, [activeProjectId]);

  interface ActivityRunRow {
    id: string;
    runCode: string;
    activity: string;
    target: string;
    executor: string;
    mode: 'INTERACTIVE' | 'EXTERNAL';
    state: 'RUNNING' | 'IN_DEV' | 'AWAITING_ME' | 'COMPLETED' | 'FAILED' | 'CANCELLED';
    cliOutcome?: string;
    statusHint?: string;
    elapsed: string;
    elapsedSortValue: number;
    cost: string;
    route: string;
    promptLog?: PromptLog;
    /** Zeitpunkt des Laufs (ISO), für Anzeige und Sortierung */
    startedAt: string;
    startedAtSortValue: number;
  }

  const ts = (iso?: string | null) => {
    const v = iso ? new Date(iso).getTime() : 0;
    return Number.isFinite(v) ? v : 0;
  };

  const activityRuns = useMemo<ActivityRunRow[]>(() => {
    const rows: ActivityRunRow[] = [];

    // 0. Agent Execution Runs (inkl. laufender Worker-Hintergrund-Jobs)
    executionRuns.forEach((run) => {
      const mappedState: ActivityRunRow['state'] =
        run.status === 'PENDING'
          ? 'RUNNING'
          : run.status === 'CANCELLED'
          ? 'CANCELLED'
          : run.status === 'FAILED'
          ? 'FAILED'
          : run.status === 'WARNING'
          ? 'AWAITING_ME'
          : 'COMPLETED';
      const secsNum = run.total_duration_ms
        ? Math.max(1, Math.round(run.total_duration_ms / 1000))
        : run.status === 'PENDING'
        ? Math.max(1, Math.round((Date.now() - new Date(run.created_at).getTime()) / 1000))
        : 0;
      const secs = run.total_duration_ms
        ? `${secsNum}s`
        : run.status === 'PENDING'
        ? runPhaseLabel(run)
        : '—';
      rows.push({
        id: `exec-${run.id}`,
        runCode: `JOB-${run.id.slice(0, 6).toUpperCase()}`,
        activity: run.skill_used && run.skill_used !== 'none' ? `Worker (${run.skill_used})` : 'Worker-Ausführung',
        target: run.title,
        executor: run.worker_name ? `${run.model_name} · läuft auf Worker ${run.worker_name}` : run.model_name || 'Worker',
        mode: 'INTERACTIVE',
        state: mappedState,
        cliOutcome: run.cli_outcome || undefined,
        statusHint: isTimeoutRun(run) ? runTimeoutMessage(run) : undefined,
        elapsed: secs,
        elapsedSortValue: secsNum,
        cost: '—',
        route: run.task_id ? `/tasks?task=${run.task_id}` : '/ai',
        startedAt: run.created_at,
        startedAtSortValue: ts(run.created_at),
      });
    });

    // 1. Prompt Logs (Interactive AI Runs)
    promptLogs.forEach((p, idx) => {
      const secs = Math.max(1, Math.round((p.duration_ms || 0) / 1000));
      rows.push({
        id: `prompt-${p.id}`,
        runCode: `RUN-${200 + idx}`,
        activity: p.prompt_purpose === 'CONCEPT' ? 'Konzept-Thread' : p.prompt_purpose || 'AI Generation',
        target: p.thread_title || p.model_name || 'Prompt',
        executor: p.model_name || 'Worker-CLI',
        mode: 'INTERACTIVE',
        state: 'COMPLETED',
        elapsed: `${secs}s`,
        elapsedSortValue: secs,
        cost: '€0.08',
        route: p.prompt_purpose === 'CONCEPT' ? '/ai?tab=concepts' : '/ai',
        promptLog: p,
        startedAt: p.created_at,
        startedAtSortValue: ts(p.created_at),
      });
    });

    // 2. Tasks in IN_PROGRESS / REVIEW / PR hand-offs
    tasks.forEach((t, idx) => {
      if (t.status === 'IN_PROGRESS' || t.status === 'REVIEW' || t.forgejo_pr_url) {
        const isAwaiting = t.status === 'REVIEW' || t.is_paused;
        const isExternal = Boolean(t.forgejo_pr_url || t.is_for_developer);
        rows.push({
          id: `task-${t.id}`,
          runCode: t.forgejo_issue_number ? `FJ-${t.forgejo_issue_number}` : `TSK-${100 + idx}`,
          activity: t.is_for_developer ? 'Implement spec' : 'Refine story',
          target: t.title,
          executor: t.forgejo_pr_url ? 'Forgejo PR / Dev' : 'KIKokon Agent',
          mode: isExternal ? 'EXTERNAL' : 'INTERACTIVE',
          state: isAwaiting ? 'AWAITING_ME' : t.status === 'DONE' ? 'COMPLETED' : 'IN_DEV',
          elapsed: `${t.story_points || 1} SP`,
          elapsedSortValue: (t.story_points || 1) * 1000,
          cost: '—',
          route: isAwaiting ? '/inbox' : `/tasks?task=${t.id}`,
          startedAt: t.updated_at,
          startedAtSortValue: ts(t.updated_at),
        });
      }
    });

    // 3. CI/CD Build Runs (External Hand-offs)
    buildRuns.forEach((b, idx) => {
      rows.push({
        id: `build-${b.id}`,
        runCode: `CI-${b.commit_sha.slice(0, 6) || idx}`,
        activity: 'Build & Deploy (Forgejo)',
        target: b.branch || 'main',
        executor: 'Worker Forgejo Runner',
        mode: 'EXTERNAL',
        state: b.status === 'IN_PROGRESS' ? 'RUNNING' : 'COMPLETED',
        elapsed: b.duration_seconds ? `${b.duration_seconds}s` : '—',
        elapsedSortValue: b.duration_seconds || 0,
        cost: '—',
        route: '/',
        startedAt: b.created_at,
        startedAtSortValue: ts(b.created_at),
      });
    });

    return rows.sort((a, b) => b.startedAtSortValue - a.startedAtSortValue);
  }, [executionRuns, promptLogs, tasks, buildRuns]);

  const runCounts = useMemo(() => {
    return {
      running: activityRuns.filter((r) => r.state === 'RUNNING' || r.state === 'IN_DEV').length,
      awaiting: activityRuns.filter((r) => r.state === 'AWAITING_ME').length,
      external: activityRuns.filter((r) => r.mode === 'EXTERNAL').length,
      completed: activityRuns.filter((r) => r.state === 'COMPLETED').length,
    };
  }, [activityRuns]);

  const filteredRuns = useMemo(() => {
    return activityRuns.filter((r) => {
      if (runFilter === 'AWAITING_ME' && r.state !== 'AWAITING_ME') return false;
      if ((runFilter === 'INTERACTIVE' || runFilter === 'EXTERNAL') && r.mode !== runFilter) return false;
      if (runStatusFilter && r.state !== runStatusFilter) return false;
      return true;
    });
  }, [activityRuns, runFilter, runStatusFilter]);

  const selectedProject = projects.find((p) => p.id === selectedProjectId) || null;
  const pauseTargetProject =
    projects.find((p) => p.id === (activeProjectId || runsProjectId || historyProjectId || selectedProjectId)) ||
    projects[0] ||
    null;

  const handleToggleProjectPause = async () => {
    if (!pauseTargetProject) return;
    setPauseToggling(true);
    try {
      const res = await api.toggleProjectPause(pauseTargetProject.id);
      setProjects((prev) =>
        prev.map((p) => (p.id === pauseTargetProject.id ? { ...p, is_paused: res.is_paused } : p))
      );
      if (res.is_paused) {
        notify.warn(`KI-Not-Aus (Pause) für „${pauseTargetProject.name}“ aktiviert.`);
      } else {
        notify.info(`KI-Läufe für „${pauseTargetProject.name}“ wieder fortgesetzt.`);
      }
    } catch (err: any) {
      notify.error(err.message || 'Stop/Pause konnte nicht umgeschaltet werden.');
    } finally {
      setPauseToggling(false);
    }
  };
  const availableThreads = selectedProject?.threads || [];

  // Brainstorming als gespeicherte Sitzung (TW-96): Verlauf und Stand kommen vom Server
  const codeAudit = useCodeAudit(studioTab === 'audit', () => void loadStatusAndLogs());
  const auditResult = codeAudit.audit?.state === 'DONE' ? codeAudit.audit : null;
  const auditRisk = auditResult?.risk_score ? `${auditResult.risk_score}/5` : 'nicht angegeben';
  const auditHeading = auditResult
    ? `Vier-Augen-Audit (${auditResult.verdict_label}, Risiko ${auditRisk}, Prüfer: ${auditResult.auditor || 'unbekannt'})`
    : '';
  const auditBody = auditResult
    ? [auditResult.reason, auditResult.raw_response || auditResult.summary].filter((text, i, all) => text && all.indexOf(text) === i).join('\n\n')
    : '';
  const brainstorm = useBrainstormSessions(studioTab === 'studio', (message) => notify.error(message));
  const brainstormSession = brainstorm.session;

  useEffect(() => {
    if (!brainstormSession) {
      if (!brainstorm.activeId) setDialogHistory([]);
      return;
    }
    setDialogHistory(
      brainstormSession.messages.map((m) => ({
        role: m.role,
        text: m.text,
        model: m.model || undefined,
        durationMs: m.role === 'assistant' ? m.duration_ms : undefined,
        docNames: [...(m.doc_names ?? []), ...(m.image_names ?? [])],
      })),
    );
  }, [brainstormSession, brainstorm.activeId]);

  // Die jüngste KI-Antwort der Sitzung ist der „aktuelle Entwurf“ für die Ableitung eines Tasks
  const lastBrainstormAnswer = useMemo(
    () => [...(brainstormSession?.messages ?? [])].reverse().find((m) => m.role === 'assistant') ?? null,
    [brainstormSession],
  );
  const lastBrainstormAnswerKey = lastBrainstormAnswer
    ? `${brainstormSession?.id}:${lastBrainstormAnswer.at ?? ''}:${lastBrainstormAnswer.text.length}`
    : `${brainstorm.activeId}:leer`;
  useEffect(() => {
    if (!lastBrainstormAnswer) {
      setGenerationResult(null);
      return;
    }
    setGenerationResult({
      model: lastBrainstormAnswer.model || '',
      duration_ms: lastBrainstormAnswer.duration_ms ?? 0,
      extracted_yaml: lastBrainstormAnswer.text,
      is_valid_yaml: true,
    });
    const firstHeading = lastBrainstormAnswer.text
      .split('\n')
      .map((l) => l.replace(/^#+\s*/, '').trim())
      .find((l) => l.length > 3);
    setTaskTitleInput(firstHeading ? firstHeading.slice(0, 120) : '');
    setAuditCode(lastBrainstormAnswer.text);
    void loadStatusAndLogs();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- nur bei neuer Antwort oder Sitzungswechsel
  }, [lastBrainstormAnswerKey]);

  const startNewBrainstormSession = () => {
    brainstorm.setActiveId('');
    setDialogHistory([]);
    setGenerationResult(null);
    setCreatedTaskNotice(null);
  };

  const handleGenerate = async () => {
    const text = instruction.trim();
    if (!text && studioDocs.length === 0 && studioImages.length === 0) return;
    setIsGenerating(true);
    setCreatedTaskNotice(null);
    try {
      const projectId = selectedProjectId || null;
      const threadId = selectedThreadId || null;
      let sessionId = brainstormSession?.id || '';
      if (!sessionId) {
        sessionId = (await brainstorm.create({ project_id: projectId, thread_id: threadId })).id;
      } else if (brainstormSession && (brainstormSession.project_id !== projectId || brainstormSession.thread_id !== threadId)) {
        // Der Kontext der Runde ist immer die aktuelle Auswahl von Projekt und Thread
        await api.updateBrainstormSession(sessionId, { project_id: projectId, thread_id: threadId });
      }
      await brainstorm.sendTurn(sessionId, {
        text,
        cli: selectedCli,
        use_repo_context: useRepoContext && Boolean(selectedProject?.repo_path),
        docs: studioDocs.map((d) => ({ name: d.name, content: d.content.slice(0, 60000) })),
        image_names: studioImages.map((i) => i.name),
      });
      // Die Antwort kommt im Hintergrund; die Eingabe ist jetzt Teil der Sitzung
      setInstruction('');
      setStudioImages([]);
      setStudioDocs([]);
    } catch (err: any) {
      notify.error(err.message || 'Die KI-Runde konnte nicht gestartet werden.');
    } finally {
      setIsGenerating(false);
    }
  };

  const mapSnippetToCategory = (type: string): TaskCategory => {
    if (type === 'BACKEND_CODE' || type === 'OPENAPI_SPEC') return 'BACKEND_SERVICE';
    if (type === 'FRONTEND_CODE') return 'FRONTEND_UI';
    if (type === 'K8S_MANIFEST') return 'KUBERNETES_DEVOPS';
    if (type === 'SQL_MIGRATION') return 'DATABASE_MIGRATION';
    return 'GENERAL';
  };

  const handleCreateBacklogTask = async () => {
    if (!generationResult?.extracted_yaml) return;
    const title = taskTitleInput.trim() || 'KI-Brainstorming Entwurf';
    setIsCreatingTask(true);
    setCreatedTaskNotice(null);
    try {
      const created = await api.createTask({
        title,
        description: generationResult.extracted_yaml,
        status: 'TODO',
        priority: 'MEDIUM',
        category: mapSnippetToCategory(snippetType),
        project_id: selectedProjectId || undefined,
        thread_id: selectedThreadId || undefined,
        tags: ['AI-Studio', snippetType === 'BRAINSTORM_CONCEPT' ? 'Brainstorming' : 'KI-Entwurf'],
        is_for_developer: true,
      });
      setCreatedTaskNotice(`${created.task_key ? `${created.task_key} ` : 'Task '}"${created.title}" im Backlog (Status: TODO) angelegt!`);
      notify.success(taskCreatedMessage(created));
    } catch (err: any) {
      notify.error(err.message || 'Fehler beim Anlegen des Tasks');
    } finally {
      setIsCreatingTask(false);
    }
  };

  const handleSelectAuditTask = async (taskId: string) => {
    const taskProjectId = tasks.find((t) => t.id === taskId)?.project_id || '';
    auditTaskRef.current = { id: taskId, projectId: taskProjectId };
    setAuditTaskId(taskId);
    setAuditTaskHint(null);
    if (taskProjectId && taskProjectId !== selectedProjectId) {
      setSelectedProjectId(taskProjectId);
      setSelectedThreadId('');
    }
    if (!taskId) {
      setAuditTarget('');
      setAuditCode('');
      return;
    }
    try {
      const detail = await api.getTask(taskId);
      if (auditTaskRef.current.id !== taskId) return;
      setAuditTarget(detail.title);
      const snippets = detail.snippets || [];
      if (snippets.length > 0) {
        const snippetsText = snippets
          .map((s) => `// ${s.title} (${s.snippet_type})\n${s.code_content}`)
          .join('\n\n');
        setAuditCode(snippetsText);
        setAuditTaskHint({
          type: 'info',
          text: `${snippets.length} Code-Snippet(s) aus Task „${detail.title}“ geladen.`,
        });
      } else {
        setAuditCode('');
        setAuditTaskHint({
          type: 'warn',
          text: `Task „${detail.title}“ enthält noch keine Code-Snippets. Bitte unten eine Repo-Datei / Komponente angeben und die Repository-Prüfung aktivieren, oder Code/Diff direkt einfügen.`,
        });
      }
    } catch {
      if (auditTaskRef.current.id !== taskId) return;
      const fallback = tasks.find((t) => t.id === taskId);
      if (fallback) {
        setAuditTarget(fallback.title);
        setAuditCode('');
        setAuditTaskHint({
          type: 'warn',
          text: `Snippets konnten nicht geladen werden. Bitte Repo-Datei angeben oder Code einfügen.`,
        });
      }
    }
  };

  // Task und Projekt gehören zusammen: Sonst käme die Datei aus dem einen und der Folgetask landete im anderen Projekt.
  useEffect(() => {
    const { projectId } = auditTaskRef.current;
    if (projectId && projectId !== selectedProjectId) void handleSelectAuditTask('');
  }, [selectedProjectId]);

  const handleSaveAuditAsComment = async () => {
    if (!auditResult?.task_id) return;
    setIsSavingAuditAction(true);
    setAuditActionNotice(null);
    try {
      await api.postComment({
        task_id: auditResult.task_id,
        author_name: settings.default_username || currentUser.display_name || currentUser.username || 'System',
        // Befund einer lesenden Prüfung: Kontext für die Umsetzung, kein Auftrag
        kind: 'VORPRUEFUNG',
        content: `🛡️ **${auditHeading}**\n\n${auditBody}`,
      });
      setAuditActionNotice('Audit-Befund als Kommentar am geprüften Task gespeichert.');
    } catch (err: any) {
      notify.error(err.message || 'Kommentar konnte nicht gespeichert werden');
    } finally {
      setIsSavingAuditAction(false);
    }
  };

  const handleCreateTaskFromAudit = async () => {
    if (!auditResult) return;
    setIsSavingAuditAction(true);
    setAuditActionNotice(null);
    try {
      const created = await api.createTask({
        title: `Audit-Befund: ${auditResult.target_name || 'Code-Prüfung'}`,
        description: `${auditHeading}\n\n${auditBody}`,
        status: 'TODO',
        priority: (auditResult.risk_score ?? 0) >= 4 || auditResult.verdict === 'BLOCKED' ? 'HIGH' : 'MEDIUM',
        category: (settings.default_task_category as TaskCategory) || 'GENERAL',
        project_id: auditResult.project_id || selectedProjectId || undefined,
        tags: ['AI-Studio', 'Vier-Augen-Audit'],
        is_for_developer: true,
      });
      setAuditActionNotice(`Follow-up-Task ${created.task_key ? `${created.task_key} ` : ''}„${created.title}“ im Backlog angelegt.`);
      notify.success(taskCreatedMessage(created));
      loadStatusAndLogs();
    } catch (err: any) {
      notify.error(err.message || 'Follow-up-Task konnte nicht angelegt werden');
    } finally {
      setIsSavingAuditAction(false);
    }
  };

  const handleCopyAuditResult = async () => {
    if (!auditResult) return;
    try {
      await navigator.clipboard.writeText(`${auditHeading}\n\n${auditBody}`);
      setAuditActionNotice('Audit-Befund in die Zwischenablage kopiert.');
    } catch {
      setAuditActionNotice('Kopieren nicht möglich (Browser-Berechtigung).');
    }
  };

  const handleRunClaudeAudit = async () => {
    const canUseRepo = auditUseRepo && Boolean(selectedProject?.repo_path);
    if (!auditCode.trim() && !canUseRepo) {
      notify.warn('Bitte füge Code ein, wähle einen Task aus oder aktiviere die Repo-Prüfung.');
      return;
    }
    if (canUseRepo && !auditTarget.trim()) {
      notify.warn('Bitte gib mindestens einen Dateipfad im Repository an.');
      return;
    }
    setIsAuditing(true);
    setAuditActionNotice(null);
    try {
      await codeAudit.start({
        target_name: auditTarget || 'Unbenannte Komponente',
        code_content: auditCode,
        context_description: 'Self-Destruction Guard & ARM64 Compatibility Check',
        files: canUseRepo ? auditTarget.split(/[,;\n]/).map((path) => path.trim()).filter(Boolean) : [],
        task_id: auditTaskId || undefined,
        project_id: selectedProjectId || undefined,
        preferred_cli: settings.ai_worker_routes?.CODE_REVIEW || selectedCli,
      });
    } catch (err: any) {
      notify.error(err.message || 'Fehler beim Vier-Augen-Audit');
    } finally {
      setIsAuditing(false);
    }
  };

  const runsViewSwitch = (
    <div className="tw-toggle-bar border-1 surface-border border-round bg-white p-1 gap-1 align-self-start">
      <Button
        type="button"
        size="small"
        text={runsView !== 'executions'}
        icon="pi pi-list"
        label="Einzelne KI-Läufe"
        onClick={() => setRunsView('executions')}
      />
      <Button
        type="button"
        size="small"
        text={runsView !== 'automation'}
        icon="pi pi-sync"
        label="Automatikläufe"
        onClick={() => setRunsView('automation')}
      />
    </div>
  );

  const historyViewSwitch = (
    <div className="tw-toggle-bar border-1 surface-border border-round bg-white p-1 gap-1 align-self-start">
      <Button
        type="button"
        size="small"
        text={historyView !== 'prompts'}
        icon="pi pi-list"
        label="Prompts & Audits"
        onClick={() => setHistoryView('prompts')}
      />
      <Button
        type="button"
        size="small"
        text={historyView !== 'incidents'}
        icon="pi pi-shield"
        label="Zwischenfälle"
        onClick={() => setHistoryView('incidents')}
      />
    </div>
  );

  const historyProjectFilter = (
    <Dropdown
      optionValue="value"
      value={historyProjectId}
      options={[
        { label: 'Alle Projekte', value: '' },
        ...projects.map((p) => ({ label: p.name, value: p.id })),
      ]}
      optionLabel="label"
      onChange={(e) => {
        setHistoryOffset(0);
        setHistoryProjectId(e.value || '');
      }}
      placeholder="Projekt filtern"
      className="p-inputtext-sm"
    />
  );

  return (
    <div className={isEmbedded ? 'flex flex-column gap-3' : 'p-2 sm:p-4 max-w-7xl mx-auto flex flex-column gap-3 sm:gap-4'}>
      {/* Header */}
      {!isStandalone && !isEmbedded && (
      <div className="flex flex-column md:flex-row justify-content-between align-items-start md:align-items-center gap-3">
        <div>
          <div className="text-xs font-bold text-500 tracking-wider">ARBEIT</div>
          <h2 className="text-2xl font-bold text-900 m-0">KI-Studio</h2>
          <p className="text-xs text-600 m-0 mt-1">
            Laufende KI-Aktivitäten, mehrstufiges Brainstorming, Vier-Augen-Prüfinstanz und Prompt-Historie.
          </p>
        </div>
        <div className="flex flex-wrap align-items-center gap-2 min-w-0 max-w-full">
          <div className="tw-toggle-bar border-1 surface-border border-round bg-white p-1 gap-1">
            <Button
              type="button"
              size="small"
              text={studioTab !== 'runs'}
              icon="pi pi-play-circle"
              label={`KI-Läufe (${activityRuns.length})`}
              onClick={() => setStudioTab('runs')}
            />
            <Button
              type="button"
              size="small"
              text={studioTab !== 'studio'}
              icon="pi pi-sparkles"
              label="Brainstorming & Entwurf"
              onClick={() => setStudioTab('studio')}
            />
            <Button
              type="button"
              size="small"
              text={studioTab !== 'concepts'}
              icon="pi pi-sitemap"
              label="Konzept-Threads"
              onClick={() => setStudioTab('concepts')}
            />
            <Button
              type="button"
              size="small"
              text={studioTab !== 'audit'}
              icon="pi pi-shield"
              label="Audit"
              onClick={() => setStudioTab('audit')}
            />
            <Button
              type="button"
              size="small"
              text={studioTab !== 'history'}
              icon="pi pi-history"
              label={isAdmin ? `Prompt-Historie (${historyTotal || promptLogs.length})` : 'Zwischenfälle'}
              onClick={() => setStudioTab('history')}
            />
            <Button
              type="button"
              size="small"
              text={studioTab !== 'skills'}
              icon="pi pi-book"
              label="Skills"
              onClick={() => setStudioTab('skills')}
            />
            <Button
              type="button"
              size="small"
              text={studioTab !== 'help'}
              icon="pi pi-question-circle"
              label="Hilfe"
              onClick={() => setStudioTab('help')}
            />
          </div>
          {pauseTargetProject && (
            <Button
              type="button"
              size="small"
              icon={pauseTargetProject.is_paused ? 'pi pi-play' : 'pi pi-pause'}
              label={pauseTargetProject.is_paused ? 'KI fortsetzen' : 'Stop / Pause'}
              severity={pauseTargetProject.is_paused ? 'success' : 'danger'}
              outlined={!pauseTargetProject.is_paused}
              loading={pauseToggling}
              tooltip={`Stoppt oder reaktiviert alle KI-Läufe für Projekt „${pauseTargetProject.name}“`}
              onClick={handleToggleProjectPause}
            />
          )}
          <Button
            type="button"
            size="small"
            outlined
            severity="secondary"
            icon="pi pi-refresh"
            loading={loadingLogs}
            onClick={loadStatusAndLogs}
            aria-label="Aktualisieren"
            tooltip="Aktualisieren"
          />
        </div>
      </div>
      )}

      {!isStandalone && !isEmbedded && pauseTargetProject?.is_paused && (
        <div className="flex align-items-center justify-content-between gap-2 p-2.5 border-round bg-red-50 border-1 border-red-200 text-xs text-red-900">
          <span>
            <strong>🛑 Not-Aus / Pause aktiv</strong> für Projekt <strong>{pauseTargetProject.name}</strong> – automatische KI-Läufe sind gestoppt.
          </span>
          <Button
            type="button"
            size="small"
            severity="success"
            icon="pi pi-play"
            label="Fortsetzen"
            loading={pauseToggling}
            onClick={handleToggleProjectPause}
          />
        </div>
      )}

      {studioTab === 'runs' && runsView === 'automation' ? (
        <div className="flex flex-column gap-3">
          {runsViewSwitch}
          <AutomationOverviewPanel projects={projects} />
        </div>
      ) : studioTab === 'runs' ? (
        <div className="flex flex-column gap-3">
          {runsViewSwitch}
          {/* 4 KPI Cards */}
          <div className="grid">
            <div className="col-6 lg:col-3">
              <div className="bg-white border-1 surface-border border-round p-3">
                <div className="text-xs font-bold text-500">LAUFEND / IN ARBEIT</div>
                <div className="text-2xl font-bold text-900 mt-1">{runCounts.running}</div>
                <div className="text-xs text-600 mt-1">Aktive Läufe &amp; Tasks</div>
              </div>
            </div>
            <div className="col-6 lg:col-3">
              <div className="bg-white border-1 surface-border border-round p-3">
                <div className="text-xs font-bold text-500">WARTEN AUF MICH</div>
                <div className="text-2xl font-bold text-900 mt-1">{runCounts.awaiting}</div>
                <div className="text-xs text-600 mt-1">Gate oder Freigabe offen</div>
              </div>
            </div>
            <div className="col-6 lg:col-3">
              <div className="bg-white border-1 surface-border border-round p-3">
                <div className="text-xs font-bold text-500">EXTERNE HAND-OFFS</div>
                <div className="text-2xl font-bold text-900 mt-1">{runCounts.external}</div>
                <div className="text-xs text-600 mt-1">Forgejo / Runner / Dev</div>
              </div>
            </div>
            <div className="col-6 lg:col-3">
              <div className="bg-white border-1 surface-border border-round p-3">
                <div className="text-xs font-bold text-500">ABGESCHLOSSEN</div>
                <div className="text-2xl font-bold text-900 mt-1">{runCounts.completed}</div>
                <div className="text-xs text-600 mt-1">Abgeschlossene Läufe</div>
              </div>
            </div>
          </div>

          {/* Filter Pills */}
          <div className="flex flex-wrap gap-2">
            {(
              [
                ['ALL', `Alle (${activityRuns.length})`],
                ['INTERACTIVE', 'Interaktiv'],
                ['EXTERNAL', 'Extern'],
                ['AWAITING_ME', `Warten auf mich (${runCounts.awaiting})`],
              ] as const
            ).map(([key, label]) => (
                <Button
                key={key}
                type="button"
                size="small"
                rounded
                outlined={runFilter !== key}
                severity={runFilter === key ? undefined : 'secondary'}
                label={label}
                onClick={() => setRunFilter(key)}
              />
            ))}
            <div className="flex flex-wrap align-items-center gap-2 ml-auto">
              <Dropdown
                optionValue="value"
                value={runStatusFilter}
                options={[
                  { label: 'Alle Status', value: '' },
                  { label: 'Läuft (RUNNING)', value: 'RUNNING' },
                  { label: 'In Arbeit (IN_DEV)', value: 'IN_DEV' },
                  { label: 'Warten auf mich (AWAITING_ME)', value: 'AWAITING_ME' },
                  { label: 'Abgeschlossen (COMPLETED)', value: 'COMPLETED' },
                  { label: 'Abgebrochen (CANCELLED)', value: 'CANCELLED' },
                  { label: 'Fehlgeschlagen (FAILED)', value: 'FAILED' },
                ]}
                optionLabel="label"
                onChange={(e) => setRunStatusFilter(e.value || '')}
                placeholder="Status filtern"
                className="p-inputtext-sm"
              />
              <Dropdown
                optionValue="value"
                value={runsProjectId}
                options={[
                  { label: 'Alle Projekte', value: '' },
                  ...projects.map((p) => ({ label: p.name, value: p.id })),
                ]}
                optionLabel="label"
                onChange={(e) => setRunsProjectId(e.value || '')}
                placeholder="Projekt filtern"
                className="p-inputtext-sm"
              />
            </div>
          </div>

          {/* Runs Table */}
          <Card className="shadow-1 border-1 surface-border p-0">
            <MobileTableSortBar
              options={RUNS_SORT_OPTIONS}
              sortField={runsSortField}
              sortOrder={runsSortOrder}
              ariaLabel="Sortierung: KI-Läufe"
              onChange={(next) => {
                setRunsSortField(next.field);
                setRunsSortOrder(next.order);
              }}
            />
            <DataTable
              value={filteredRuns}
              loading={loadingLogs}
              paginator
              rows={10}
              removableSort
              sortField={runsSortField}
              sortOrder={runsSortOrder}
              onSort={(e) => {
                const next = normalizeSort(e.sortField, e.sortOrder);
                setRunsSortField(next.field);
                setRunsSortOrder(next.order);
              }}
              responsiveLayout="stack"
              breakpoint="575.98px"
              emptyMessage="Keine KI-Läufe gefunden."
              className="p-datatable-sm"
            >
              <Column
                field="runCode"
                header="LAUF"
                sortable
                body={(r: ActivityRunRow) => <span className="font-mono text-xs font-bold text-700">{r.runCode}</span>}
                style={{ width: '110px' }}
              />
              <Column
                field="startedAt"
                sortField="startedAtSortValue"
                header="ZEITPUNKT"
                sortable
                body={(r: ActivityRunRow) => (
                  <span className="text-xs text-700 white-space-nowrap">
                    {r.startedAt ? new Date(r.startedAt).toLocaleString('de-AT', { dateStyle: 'short', timeStyle: 'short' }) : '—'}
                  </span>
                )}
                style={{ width: '130px' }}
              />
              <Column field="activity" header="AKTIVITÄT" sortable />
              <Column
                field="target"
                header="ZIEL"
                sortable
                body={(r: ActivityRunRow) => (
                  <span className="font-semibold text-xs text-900">{r.target}</span>
                )}
              />
              <Column
                field="executor"
                header="AUSFÜHRUNG"
                sortable
                body={(r: ActivityRunRow) => <span className="text-xs text-700">{r.executor}</span>}
              />
              <Column
                field="state"
                header="STATUS"
                sortable
                body={(r: ActivityRunRow) => (
                  <div className="flex flex-column gap-1">
                    <Tag
                      value={
                        r.cliOutcome === 'ZEITLIMIT'
                          ? 'Zeitlimit erreicht'
                          : r.state === 'CANCELLED'
                          ? 'Abgebrochen'
                          : r.state.replace('_', ' ')
                      }
                      severity={
                        r.cliOutcome === 'ZEITLIMIT'
                          ? r.state === 'FAILED'
                            ? 'danger'
                            : 'warning'
                          : r.state === 'COMPLETED'
                          ? 'success'
                          : r.state === 'FAILED'
                          ? 'danger'
                          : r.state === 'AWAITING_ME'
                          ? 'warning'
                          : r.state === 'RUNNING'
                          ? 'info'
                          : 'secondary'
                      }
                    />
                    {r.statusHint && (
                      <span className="text-xs text-700" style={{ overflowWrap: 'anywhere' }}>
                        {r.statusHint}
                      </span>
                    )}
                  </div>
                )}
              />
              <Column field="elapsed" sortField="elapsedSortValue" header="DAUER" sortable style={{ width: '130px' }} />
              <Column field="cost" header="KOSTEN" sortable style={{ width: '90px' }} />
              <Column
                header=""
                body={(r: ActivityRunRow) => (
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="secondary"
                    label={r.state === 'AWAITING_ME' ? 'Review' : 'Öffnen'}
                    onClick={() => {
                      if (r.promptLog) {
                        setSelectedRunPrompt({ runCode: r.runCode, log: r.promptLog });
                      } else {
                        navigate(r.route);
                      }
                    }}
                  />
                )}
                style={{ width: '100px' }}
              />
            </DataTable>
          </Card>
        </div>
      ) : studioTab === 'skills' ? (
        <Card title="KI-Skills verwalten" className="shadow-1 border-1 surface-border">
          <SkillsManager />
        </Card>
      ) : studioTab === 'concepts' ? (
        <ConceptWorkspace initialProjectId={activeProjectId || undefined} />
      ) : studioTab === 'studio' ? (
        <>
      {/* Main Studio Grid: Jira-Style 2-Column Multi-Turn Brainstorming & Generation */}
      <Card
        title="Mehrstufiges Brainstorming für Tasks"
        className="shadow-1 border-1 surface-border"
      >
        <div className="grid">
          {/* Linke Hauptspalte: Schreibfeld + Dialog-Verlauf + Abschluss-Gate */}
          <div className="col-12 lg:col-8 flex flex-column gap-3">
            <div className="flex flex-wrap align-items-center gap-2" data-testid="brainstorm-sessions">
              <Dropdown
                inputId="brainstorm-session"
                aria-label="Brainstorming-Sitzung"
                value={brainstorm.activeId}
                options={[
                  { label: 'Neue Sitzung (noch nicht gespeichert)', value: '' },
                  ...brainstorm.sessions.map((s) => ({
                    label: `${s.title} · ${s.rounds} Runde(n)${s.state === 'RUNNING' ? ' · KI arbeitet' : s.state === 'FAILED' ? ' · Fehler' : ''}`,
                    value: s.id,
                  })),
                ]}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => (e.value ? brainstorm.setActiveId(e.value) : startNewBrainstormSession())}
                className="flex-1 p-inputtext-sm"
                style={{ minWidth: '16rem' }}
              />
              <Button
                type="button"
                size="small"
                outlined
                icon="pi pi-plus"
                label="Neue Sitzung"
                onClick={startNewBrainstormSession}
              />
              {brainstormSession && (
                <Button
                  type="button"
                  size="small"
                  text
                  severity="danger"
                  icon="pi pi-trash"
                  aria-label="Sitzung löschen"
                  tooltip="Diese Sitzung mit ihrem Verlauf löschen"
                  tooltipOptions={{ position: 'top' }}
                  disabled={brainstorm.running}
                  onClick={() =>
                    void brainstorm
                      .remove(brainstormSession.id)
                      .then(() => notify.info('Sitzung gelöscht.'))
                      .catch((err: any) => notify.error(err.message || 'Sitzung konnte nicht gelöscht werden.'))
                  }
                />
              )}
            </div>
            {brainstorm.running && (
              <div className="flex flex-wrap align-items-center gap-2">
                <Message
                  severity="info"
                  className="flex-1 justify-content-start"
                  text="Die KI arbeitet im Hintergrund. Sie können die Seite wechseln oder eine andere Sitzung öffnen; die Antwort bleibt in dieser Sitzung gespeichert."
                />
                <Button
                  type="button"
                  size="small"
                  text
                  severity="secondary"
                  label="Runde abbrechen"
                  onClick={() => void brainstorm.cancel().catch((err: any) => notify.error(err.message || 'Abbrechen fehlgeschlagen.'))}
                />
              </div>
            )}
            {brainstormSession?.state === 'FAILED' && (
              <div className="flex flex-wrap align-items-center gap-2">
                <Message
                  severity="error"
                  className="flex-1 justify-content-start"
                  text={`Die letzte Runde ist fehlgeschlagen: ${brainstormSession.error || 'ohne Meldung'} Ihre Eingabe ist gespeichert.`}
                />
                <Button
                  type="button"
                  size="small"
                  icon="pi pi-refresh"
                  label="Erneut senden"
                  onClick={() =>
                    void brainstorm
                      .retry(selectedCli, useRepoContext && Boolean(selectedProject?.repo_path))
                      .catch((err: any) => notify.error(err.message || 'Erneutes Senden fehlgeschlagen.'))
                  }
                />
              </div>
            )}
            {dialogHistory.length > 0 && (
              <div
                className="flex flex-column gap-2 p-3 bg-gray-50 border-1 surface-border border-round"
                style={{ maxHeight: '340px', overflowY: 'auto' }}
              >
                <div className="flex align-items-center justify-content-between">
                  <span className="text-xs font-bold text-500 uppercase">
                    Dialog-Verlauf ({Math.ceil(dialogHistory.length / 2)} Runde(n))
                  </span>
                  <Button
                    type="button"
                    size="small"
                    text
                    severity="secondary"
                    icon="pi pi-plus"
                    label="Neue Sitzung"
                    onClick={startNewBrainstormSession}
                  />
                </div>
                {dialogHistory.map((msg, idx) => (
                  <div
                    key={idx}
                    className={`p-2 border-round border-1 text-xs ${
                      msg.role === 'user'
                        ? 'bg-purple-50 border-purple-200 text-900'
                        : 'bg-white surface-border text-800'
                    }`}
                  >
                    <div className="flex justify-content-between font-bold mb-1">
                      <span>{msg.role === 'user' ? 'Du' : `KI (${msg.model || 'Worker'})`}</span>
                      {msg.durationMs !== undefined && (
                        <span className="text-500 font-normal">{msg.durationMs} ms</span>
                      )}
                    </div>
                    {msg.role === 'assistant' ? (
                      <MarkdownViewer content={msg.text} maxHeight="280px" />
                    ) : (
                      <div className="flex flex-column gap-2">
                        <div className="white-space-pre-wrap line-height-3">{msg.text}</div>
                        {msg.docNames && msg.docNames.length > 0 && (
                          <div className="flex flex-wrap gap-1">
                            {msg.docNames.map((dName, i) => (
                              <Tag key={`studio-msg-${idx}-doc-${i}`} value={dName} icon="pi pi-file" severity="info" />
                            ))}
                          </div>
                        )}
                        {msg.images && msg.images.length > 0 && (
                          <div className="flex flex-wrap gap-2">
                            {msg.images.map((img, i) => (
                              <img
                                key={`studio-msg-${idx}-img-${i}`}
                                src={img.data_url}
                                alt={img.name}
                                className="border-round border-1 surface-border"
                                style={{ maxHeight: '120px', maxWidth: '200px', objectFit: 'cover' }}
                              />
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}

            {(studioImages.length > 0 || studioDocs.length > 0) && (
              <div className="flex flex-wrap align-items-center gap-2 p-2 bg-gray-50 border-1 surface-border border-round">
                {studioDocs.map((doc, idx) => (
                  <div
                    key={`${doc.name}-${idx}`}
                    className="flex align-items-center gap-2 bg-white border-1 surface-border border-round px-2 py-1 text-xs"
                  >
                    <i className="pi pi-file text-purple-600" />
                    <span className="font-semibold text-800">{doc.name}</span>
                    <span className="text-500">({Math.round(doc.chars / 1000 * 10) / 10}k Z.)</span>
                    <button
                      type="button"
                      aria-label="Dokument entfernen"
                      onClick={() => setStudioDocs((prev) => prev.filter((_, i) => i !== idx))}
                      className="bg-transparent border-none text-red-500 cursor-pointer font-bold p-0"
                    >
                      ×
                    </button>
                  </div>
                ))}
                {studioImages.map((img, idx) => (
                  <div key={`${img.name}-${idx}`} className="relative border-1 surface-border border-round bg-white p-1">
                    <img
                      src={img.data_url}
                      alt={img.name}
                      style={{ height: '56px', maxWidth: '120px', objectFit: 'cover' }}
                    />
                    <button
                      type="button"
                      aria-label="Bild entfernen"
                      onClick={() => setStudioImages((prev) => prev.filter((_, i) => i !== idx))}
                      className="bg-red-500 text-white border-none border-circle cursor-pointer text-xs flex align-items-center justify-content-center"
                      style={{ position: 'absolute', top: '-6px', right: '-6px', width: '18px', height: '18px' }}
                    >
                      ×
                    </button>
                  </div>
                ))}
              </div>
            )}

            <div className="p-fluid">
              <label className="block font-bold text-xs text-600 uppercase mb-1">
                {dialogHistory.length === 0
                  ? 'Idee / Anweisung / Spezifikation *'
                  : 'Rückfrage, Korrektur oder Verfeinerung (nächste Runde)'}
              </label>
              <InputTextarea
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
                rows={6}
                autoResize
                onPaste={(e) => {
                  const files = e.clipboardData?.files;
                  if (files && files.length > 0) {
                    const hasImg = Array.from(files).some((f) => f.type.startsWith('image/'));
                    if (hasImg) {
                      e.preventDefault();
                      appendStudioImageFiles(files);
                    }
                  }
                }}
                placeholder={
                  dialogHistory.length === 0
                    ? 'z. B. Brainstorming für ein neues Feature (Screenshot einfach mit Strg+V einfügen)...'
                    : 'z. B. Schärfe Punkt 2 noch nach, ergänze OIDC-Rollenprüfung und formuliere 3 konkrete Akzeptanzkriterien...'
                }
              />
              <MicButton value={instruction} onChange={setInstruction} disabled={brainstorm.running} />
            </div>

            <div className="flex flex-wrap align-items-center gap-2">
              <label
                className="p-button p-component p-button-outlined p-button-secondary p-button-sm cursor-pointer flex align-items-center gap-1"
                title="Screenshot oder Bild anhängen"
              >
                <i className="pi pi-plus" />
                <span>Bild / Screenshot</span>
                <input
                  type="file"
                  accept="image/*"
                  multiple
                  className="hidden"
                  onChange={(e) => {
                    if (e.target.files) appendStudioImageFiles(e.target.files);
                    e.target.value = '';
                  }}
                />
              </label>
              <label
                className="p-button p-component p-button-outlined p-button-secondary p-button-sm cursor-pointer flex align-items-center gap-1"
                title="Dokument hochladen (PDF, DOCX, TXT, MD, YAML, JSON)"
              >
                <i className={`pi ${uploadingStudioDoc ? 'pi-spin pi-spinner' : 'pi-file-import'}`} />
                <span>Dokument</span>
                <input
                  type="file"
                  accept=".pdf,.docx,.txt,.md,.yaml,.yml,.json,.csv,.xml,.log"
                  multiple
                  className="hidden"
                  onChange={(e) => {
                    if (e.target.files) handleUploadStudioDocs(e.target.files);
                    e.target.value = '';
                  }}
                />
              </label>
              <Button
                label={
                  dialogHistory.length === 0
                    ? 'Brainstorming / Entwurf starten'
                    : 'Nachschärfen / Weiterführen'
                }
                icon="pi pi-sparkles"
                onClick={handleGenerate}
                loading={isGenerating || brainstorm.running}
                disabled={
                  (!instruction.trim() && studioImages.length === 0 && studioDocs.length === 0) ||
                  uploadingStudioDoc ||
                  brainstorm.running
                }
              />
            </div>

            {/* Abschluss-Gate: Entwurf prüfen/editieren & als Task ableiten */}
            {generationResult && (
              <div className="border-top-1 surface-border pt-3 flex flex-column gap-2">
                <div className="flex flex-wrap justify-content-between align-items-center gap-2">
                  <span className="text-xs font-bold text-600 uppercase">
                    Aktueller Entwurf
                  </span>
                  <div className="flex flex-wrap align-items-center gap-2 max-w-full">
                    <div className="tw-toggle-bar border-1 surface-border border-round bg-white p-1 gap-1">
                      <Button
                        type="button"
                        size="small"
                        text={previewMode !== 'markdown'}
                        label="Vorschau"
                        icon="pi pi-eye"
                        onClick={() => setPreviewMode('markdown')}
                      />
                      <Button
                        type="button"
                        size="small"
                        text={previewMode !== 'raw'}
                        label="Bearbeiten"
                        icon="pi pi-code"
                        onClick={() => setPreviewMode('raw')}
                      />
                    </div>
                    <Tag severity="success" value="Bereit für Ableitung" icon="pi pi-check" />
                  </div>
                </div>

                {previewMode === 'markdown' ? (
                  <div className="p-3 bg-white border-1 surface-border border-round">
                    <MarkdownViewer content={generationResult.extracted_yaml} maxHeight="320px" />
                  </div>
                ) : (
                  <textarea
                    value={generationResult.extracted_yaml}
                    onChange={(e) =>
                      setGenerationResult({ ...generationResult, extracted_yaml: e.target.value })
                    }
                    rows={10}
                    className="w-full p-3 font-monospace text-xs surface-900 text-purple-300 border-round border-none"
                    style={{ fontFamily: 'Consolas, monospace', resize: 'vertical' }}
                  />
                )}

                <div className="flex flex-column gap-2 pt-2">
                  <label className="font-semibold text-xs text-700">Task-Titel für Backlog</label>
                  <InputText
                    value={taskTitleInput}
                    onChange={(e) => setTaskTitleInput(e.target.value)}
                    placeholder="Titel für den neuen Backlog-Task..."
                    className="p-inputtext-sm"
                  />
                  <div className="flex flex-wrap gap-2">
                    <Button
                      label="Als Task ins Backlog übernehmen"
                      icon="pi pi-plus-circle"
                      severity="success"
                      size="small"
                      loading={isCreatingTask}
                      onClick={handleCreateBacklogTask}
                    />
                    <Button
                      label="An Auditor zur 4-Augen-Prüfung senden"
                      icon="pi pi-shield"
                      className="p-button-outlined p-button-sm"
                      onClick={() => {
                        setAuditCode(generationResult.extracted_yaml);
                        setAuditTarget(taskTitleInput || `Generierter Entwurf (${snippetType})`);
                        setStudioTab('audit');
                      }}
                    />
                  </div>
                  {createdTaskNotice && (
                    <span className="text-xs font-semibold text-green-600">{createdTaskNotice}</span>
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Rechte Jira-Sidebar: Projekt, Thread, Executor & Format */}
          <div className="col-12 lg:col-4">
            <div className="bg-gray-50 border-1 surface-border border-round p-3 p-fluid flex flex-column gap-3 text-xs">
              <div className="font-bold text-500 uppercase">Kontext &amp; Einstellungen</div>

              <div className="field m-0">
                <label className="font-semibold">Projekt-Kontext</label>
                <Dropdown
                  value={selectedProjectId}
                  options={projects.map((p) => ({ label: p.name, value: p.id }))}
                  placeholder="Projekt wählen..."
                  className="p-inputtext-sm"
                  onChange={(e) => {
                    setSelectedProjectId(e.value);
                    setSelectedThreadId('');
                  }}
                />
              </div>

              <div className="field m-0">
                <label className="font-semibold">Thread / Epic (Optional)</label>
                <Dropdown
                  optionValue="value"
                  value={selectedThreadId}
                  options={[
                    { label: '— Kein bestimmter Thread —', value: '' },
                    ...availableThreads.map((t) => ({ label: t.title, value: t.id })),
                  ]}
                  optionLabel="label"
                  className="p-inputtext-sm"
                  onChange={(e) => setSelectedThreadId(e.value ?? '')}
                />
              </div>

              <div className="field m-0">
                <label className="font-semibold">KI-Umsetzer (Worker)</label>
                <Dropdown
                  value={selectedCli}
                  options={(settings.ai_worker_profiles ?? [])
                    .filter((profile) => profile.kind === 'CLI' && profile.enabled)
                    .map((profile) => ({ label: `${profile.name} (${profile.target})`, value: profile.id }))}
                  className="p-inputtext-sm"
                  onChange={(e) => setSelectedCli(e.value)}
                />
              </div>

              <div className="flex align-items-start gap-2 bg-white border-1 surface-border border-round p-2">
                <Checkbox
                  inputId="useRepoCtx"
                  checked={useRepoContext && Boolean(selectedProject?.repo_path)}
                  disabled={!selectedProject?.repo_path}
                  onChange={(e) => setUseRepoContext(Boolean(e.checked))}
                />
                <label htmlFor="useRepoCtx" className="text-xs text-700 cursor-pointer">
                  <span className="font-semibold">Repo-Code auf Worker mitlesen</span>
                  <span className="block text-500">
                    {selectedProject?.repo_path
                      ? selectedProject.repo_path
                      : 'Kein repo_path hinterlegt'}
                  </span>
                </label>
              </div>
            </div>
          </div>
        </div>
      </Card>
        </>
      ) : studioTab === 'audit' ? (
        <>
      {/* Claude Code Prüfinstanz Section */}
      <Card title="Sicherheits- & Architektur-Audit" className="shadow-1 border-1 surface-border">
        <div className="grid">
          <div className="col-12 lg:col-7 p-fluid flex flex-column gap-3">
            <div className="grid">
              <div className="col-12 md:col-6 field m-0">
                <label className="font-semibold text-xs">Projekt (für Repo-Zugriff)</label>
                <Dropdown
                  value={selectedProjectId}
                  options={projects.map((p) => ({ label: p.name, value: p.id }))}
                  placeholder="Projekt wählen..."
                  className="p-inputtext-sm"
                  onChange={(e) => setSelectedProjectId(e.value)}
                />
              </div>
              <div className="col-12 md:col-6 field m-0">
                <label className="font-semibold text-xs">Code-Snippets aus Task laden (optional)</label>
                <Dropdown
                  optionValue="value"
                  value={auditTaskId}
                  options={[
                    { label: '— Manuell eingeben / Repo prüfen —', value: '' },
                    ...tasks.map((t) => ({ label: t.title, value: t.id })),
                  ]}
                  optionLabel="label"
                  filter
                  className="p-inputtext-sm"
                  onChange={(e) => handleSelectAuditTask(e.value ?? '')}
                />
              </div>
            </div>

            {auditTaskHint && (
              <div
                className={`p-2 border-round border-1 text-xs ${
                  auditTaskHint.type === 'warn'
                    ? 'bg-orange-50 border-orange-200 text-orange-900'
                    : 'bg-blue-50 border-blue-200 text-blue-900'
                }`}
              >
                <i
                  className={`mr-2 ${
                    auditTaskHint.type === 'warn' ? 'pi pi-info-circle' : 'pi pi-code'
                  }`}
                />
                {auditTaskHint.text}
              </div>
            )}

            <div className="field m-0">
              <label htmlFor="auditTarget" className="font-semibold text-xs">
                {auditUseRepo && selectedProject?.repo_path ? 'Dateipfade im Repository, durch Komma getrennt *' : 'Zu prüfende Komponente *'}
              </label>
              <InputText
                id="auditTarget"
                value={auditTarget}
                onChange={(e) => setAuditTarget(e.target.value)}
                placeholder="z. B. frontend/src/pages/InboxPage.tsx"
              />
            </div>

            <div className="flex align-items-start gap-2 bg-gray-50 border-1 surface-border border-round p-2">
              <Checkbox
                inputId="auditUseRepo"
                checked={auditUseRepo && Boolean(selectedProject?.repo_path)}
                disabled={!selectedProject?.repo_path}
                onChange={(e) => setAuditUseRepo(Boolean(e.checked))}
              />
              <label htmlFor="auditUseRepo" className="text-xs text-700 cursor-pointer">
                <span className="font-semibold">Direkt im Repository prüfen (ohne Copy-Paste)</span>
                <span className="block text-500">
                  {selectedProject?.repo_path
                    ? `Repo: ${selectedProject.repo_path} – oben die Dateien angeben. Geprüft wird der zuletzt geholte Stand auf dem Worker.`
                    : 'Kein repo_path am gewählten Projekt hinterlegt.'}
                </span>
              </label>
            </div>

            <div className="field m-0">
              <label className="font-semibold text-xs">
                Code / Konfiguration zum Auditieren {auditUseRepo && selectedProject?.repo_path ? '(optional bei Repo-Prüfung)' : ''}
              </label>
              <textarea
                value={auditCode}
                onChange={(e) => setAuditCode(e.target.value)}
                rows={8}
                placeholder="Füge hier YAML, Python-/TypeScript-Code ein oder wähle oben einen Task bzw. die Repo-Prüfung..."
                className="w-full p-3 font-monospace text-xs surface-900 text-green-300 border-round border-none"
                style={{ fontFamily: 'Consolas, monospace', resize: 'vertical' }}
              />
            </div>
            <Button
              label="Sicherheits- & Architektur-Audit durchführen"
              icon="pi pi-shield"
              className="p-button-help"
              onClick={handleRunClaudeAudit}
              loading={isAuditing || codeAudit.running}
            />
          </div>

          <div className="col-12 lg:col-5">
            <div className="p-3 surface-50 border-round border-1 surface-border h-full flex flex-column justify-content-between">
              <div>
                <span className="font-bold text-sm block mb-2 text-900">
                  <i className="pi pi-verified text-purple-600 mr-2"></i>
                  Audit-Ergebnis der Prüfinstanz
                </span>
                {auditResult ? (
                  <div className="flex flex-column gap-2 text-xs">
                    <div className="flex justify-content-between align-items-center gap-2">
                      <span className="text-500 font-medium">Geprüft:</span>
                      <span className="text-700 text-right" style={{ overflowWrap: 'anywhere' }}>{auditResult.target_name}</span>
                    </div>
                    <div className="flex justify-content-between align-items-center">
                      <span className="text-500 font-medium">Urteil:</span>
                      <Tag
                        value={auditResult.verdict_label}
                        severity={
                          auditResult.verdict === 'APPROVED'
                            ? 'success'
                            : auditResult.verdict === 'BLOCKED'
                            ? 'danger'
                            : 'warning'
                        }
                      />
                    </div>
                    {auditResult.reason && <Message severity="warn" text={auditResult.reason} className="justify-content-start" />}
                    <div className="flex justify-content-between align-items-center">
                      <span className="text-500 font-medium">Risiko-Score:</span>
                      <span className="font-bold text-700">{auditRisk}</span>
                    </div>
                    <div className="flex justify-content-between align-items-center">
                      <span className="text-500 font-medium">Prüfer:</span>
                      <span className="text-600">{auditResult.auditor}</span>
                    </div>
                    {auditResult.context && (
                      <div className="border-top-1 surface-border pt-2 mt-2">
                        <span className="font-semibold text-700 block mb-1">
                          Mitgeschickte Dateien{auditResult.context.commit ? ` (Stand ${auditResult.context.commit.slice(0, 12)})` : ''}:
                        </span>
                        {auditResult.context.files.length === 0 && <span className="text-600">Keine</span>}
                        <ul className="m-0 pl-3">
                          {auditResult.context.files.map((file) => (
                            <li key={`${file.path}-${file.named}`} style={{ overflowWrap: 'anywhere' }}>
                              <code>{file.path}</code>{' '}
                              {file.complete
                                ? `vollständig, ${file.sent_bytes} Byte`
                                : file.named
                                ? `gekürzt, ${file.sent_bytes} von ${file.bytes ?? '?'} Byte`
                                : `Auszug, ${file.sent_bytes} Byte`}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}

                    <div className="border-top-1 surface-border pt-2 mt-2">
                      <span className="font-semibold text-700 block mb-1">Befunde:</span>
                      <div className="p-3 bg-white border-1 surface-border border-round">
                        <MarkdownViewer
                          content={auditResult.raw_response || auditResult.summary || 'Keine Antwort.'}
                          maxHeight="24rem"
                        />
                      </div>
                    </div>

                    <div className="border-top-1 surface-border pt-3 mt-2 flex flex-wrap gap-2">
                      {auditResult.task_id && (
                        <Button
                          type="button"
                          size="small"
                          icon="pi pi-comment"
                          label="Als Kommentar am Task"
                          className="p-button-outlined"
                          loading={isSavingAuditAction}
                          onClick={handleSaveAuditAsComment}
                        />
                      )}
                      <Button
                        type="button"
                        size="small"
                        icon="pi pi-plus-circle"
                        label="Follow-up-Task anlegen"
                        loading={isSavingAuditAction}
                        onClick={handleCreateTaskFromAudit}
                      />
                      <Button
                        type="button"
                        size="small"
                        icon="pi pi-copy"
                        label="Befund kopieren"
                        className="p-button-text"
                        onClick={handleCopyAuditResult}
                      />
                    </div>

                    {auditActionNotice && (
                      <div className="p-2 border-round bg-green-50 border-1 border-green-200 text-green-900 text-xs flex justify-content-between align-items-center">
                        <span>{auditActionNotice}</span>
                        <Button
                          type="button"
                          label="Zum Board"
                          className="p-button-text p-button-sm"
                          onClick={() => navigate('/tasks')}
                        />
                      </div>
                    )}
                  </div>
                ) : codeAudit.running ? (
                  <div className="text-700 text-xs py-4 text-center" role="status">
                    <i className="pi pi-spin pi-spinner mr-2" />
                    {codeAudit.audit?.waiting ? 'Der Audit wartet auf einen freien Worker' : 'Der Audit läuft'}
                    {codeAudit.audit?.target_name ? `: ${codeAudit.audit.target_name}` : ''}. Du kannst die Seite verlassen.
                  </div>
                ) : (
                  <div className="text-500 text-xs py-4 text-center">
                    Wähle einen Task, prüfe eine Repo-Datei direkt auf dem Worker oder füge Code ein, um das unabhängige Audit zu starten.
                  </div>
                )}
              </div>
              <div className="text-xs text-400 mt-2">
                Referenziert Vorgaben aus <code className="text-700">CLAUDE.md</code>
              </div>
            </div>
          </div>
        </div>
      </Card>
        </>
      ) : studioTab === 'history' && (!isAdmin || historyView === 'incidents') ? (
        <div className="flex flex-column gap-3">
          {isAdmin && historyViewSwitch}
          <Card title="Zwischenfälle aus KI-Läufen" className="shadow-1 border-1 surface-border">
            <div className="flex flex-column gap-2 align-items-start">
              {historyProjectFilter}
              {/* key: Beim Projektwechsel beginnen Seite und Filter von vorn */}
              <div className="w-full">
                <TaskIncidentNotices key={historyProjectId} projectId={historyProjectId || undefined} showAll />
              </div>
            </div>
          </Card>
        </div>
      ) : studioTab === 'history' ? (
        <div className="flex flex-column gap-3">
          {historyViewSwitch}
      {/* Prompt Logs Table */}
      <Card title="Prompt- & Audit-Historie" className="shadow-1 border-1 surface-border p-0">
        <div className="flex flex-wrap align-items-center justify-content-between gap-2 p-3 border-bottom-1 surface-border">
          <div className="flex flex-wrap align-items-center gap-2 flex-1">
            <IconField iconPosition="left" className="w-full md:w-18rem">
              <InputIcon className="pi pi-search" />
              <InputText
                value={historyQuery}
                onChange={(e) => setHistoryQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    setHistoryOffset(0);
                    loadHistoryPage(0);
                  }
                }}
                placeholder="Prompt, Modell oder Zweck suchen..."
                className="w-full p-inputtext-sm"
              />
            </IconField>
            {historyProjectFilter}
            <Dropdown
              optionValue="value"
              value={historyPurpose}
              options={[
                { label: 'Alle Zwecke', value: '' },
                ...historyPurposes.map((p) => ({ label: p, value: p })),
              ]}
              optionLabel="label"
              onChange={(e) => {
                setHistoryOffset(0);
                setHistoryPurpose(e.value ?? '');
              }}
              className="p-inputtext-sm"
            />
            <Dropdown
              optionValue="value"
              value={historyModel}
              options={[
                { label: 'Alle Modelle', value: '' },
                ...historyModels.map((m) => ({ label: m, value: m })),
              ]}
              optionLabel="label"
              onChange={(e) => {
                setHistoryOffset(0);
                setHistoryModel(e.value ?? '');
              }}
              className="p-inputtext-sm"
            />
            <Button
              type="button"
              size="small"
              icon="pi pi-search"
              label="Suchen"
              outlined
              onClick={() => {
                setHistoryOffset(0);
                loadHistoryPage(0);
              }}
            />
          </div>
          <Button
            type="button"
            size="small"
            icon="pi pi-trash"
            label={`Logs > ${settings.prompt_retention_days ?? 90}d bereinigen`}
            severity="secondary"
            outlined
            loading={cleaningHistory}
            onClick={handleCleanupOldPrompts}
          />
        </div>

        <MobileTableSortBar
          options={HISTORY_SORT_OPTIONS}
          sortField={historySortField || undefined}
          sortOrder={historySortOrder === 1 || historySortOrder === -1 ? historySortOrder : 0}
          ariaLabel="Sortierung: Prompt-Historie"
          onChange={(next) => {
            setHistorySortField(next.field ?? '');
            setHistorySortOrder(next.order);
            setHistoryOffset(0);
          }}
        />
        <DataTable
          value={historyItems}
          loading={historyLoading}
          dataKey="id"
          lazy
          paginator
          rows={15}
          first={historyOffset}
          totalRecords={historyTotal}
          onPage={(e) => setHistoryOffset(e.first)}
          removableSort
          sortField={historySortField || undefined}
          sortOrder={historySortOrder}
          onSort={(e) => {
            const next = normalizeSort(e.sortField, e.sortOrder);
            setHistorySortField(next.field ?? '');
            setHistorySortOrder(next.order);
            setHistoryOffset(0);
          }}
          responsiveLayout="stack"
          breakpoint="575.98px"
          emptyMessage="Keine passenden Audits oder Prompts gefunden."
          className="p-datatable-sm"
        >
          <Column
            field="prompt_purpose"
            header="Zweck"
            sortable
            style={{ width: '160px' }}
            body={(r: PromptLogSummary) =>
              r.prompt_purpose === 'CONCEPT' ? (
                <span className="text-xs">
                  Konzept-Thread
                  {r.thread_title && <span className="block text-500">{r.thread_title}</span>}
                </span>
              ) : (
                r.prompt_purpose
              )
            }
          />
          <Column field="model_name" header="Modell / Prüfer" sortable style={{ width: '180px' }} />
          <Column
            field="prompt_preview"
            header="Geprüfter Inhalt / Anweisung"
            body={(row: PromptLogSummary) => (
              <span className="text-xs line-clamp-1">{row.prompt_preview}</span>
            )}
          />
          <Column
            field="duration_ms"
            header="Dauer"
            sortable
            body={(row: PromptLogSummary) => `${row.duration_ms} ms`}
            style={{ width: '100px' }}
          />
          <Column
            field="created_at"
            header="Zeitpunkt"
            sortable
            body={(row: PromptLogSummary) => new Date(row.created_at).toLocaleString('de-AT')}
            style={{ width: '170px' }}
          />
          <Column
            header=""
            body={(row: PromptLogSummary, opts) => (
              <Button
                type="button"
                size="small"
                outlined
                severity="secondary"
                label="Öffnen"
                onClick={() => handleOpenHistoryDetail(row, opts.rowIndex)}
              />
            )}
            style={{ width: '100px' }}
          />
        </DataTable>
      </Card>
        </div>
      ) : (
        /* Hilfe-Tab: Interaktiver KIKokon-Assistent pro User */
        <Card className="shadow-1 border-1 surface-border">
          <div className="flex flex-column gap-3">
            {/* Top Bar: KIKokon-Kontext, Modellauswahl, Pop-out */}
            <div className="flex flex-wrap align-items-center justify-content-between gap-2 pb-2 border-bottom-1 surface-border">
              <div className="flex flex-wrap align-items-center gap-2">
                <span className="font-bold text-base text-900 flex align-items-center gap-2">
                  <i className="pi pi-question-circle text-purple-600" />
                  KIKokon Hilfe-Chat ({currentUser.display_name || currentUser.username})
                </span>
                <Tag value="Projekt: KIKokon" severity="info" />
                <Tag value="Skill: Produkthilfe" severity="secondary" className="font-mono text-xs" />
              </div>
              <div className="flex flex-wrap align-items-center gap-2">
                <Dropdown
                  value={helpModel}
                  options={[
                    { label: 'Google Antigravity CLI (Worker)', value: 'agy' },
                    { label: 'Claude Code (Worker, Pro-Abo)', value: 'claude' },
                    { label: 'Codex CLI (Worker, ChatGPT-Abo)', value: 'codex' },
                    { label: 'Ollama (Lokal)', value: 'ollama' },
                    { label: 'LiteLLM Gateway', value: 'litellm' },
                  ]}
                  onChange={(e) => setHelpModel(e.value)}
                  className="p-inputtext-sm"
                />
                {!isStandalone && (
                  <Button
                    type="button"
                    size="small"
                    outlined
                    icon="pi pi-external-link"
                    label="Eigenes Fenster"
                    tooltip="Hilfe-Chat in separatem Fenster neben KIKokon öffnen"
                    onClick={() =>
                      openAppWindow(
                        '/ai?tab=help&standalone=1',
                        'kikokon-help',
                        'width=560,height=800,resizable=yes,scrollbars=yes'
                      )
                    }
                  />
                )}
                {helpMessages.length > 0 && (
                  <Button
                    type="button"
                    size="small"
                    text
                    severity="secondary"
                    icon="pi pi-trash"
                    label="Verlauf leeren"
                    onClick={() => setHelpMessages([])}
                  />
                )}
              </div>
            </div>

            {/* Live Page Context Bar */}
            <div className="flex flex-wrap align-items-center justify-content-between gap-2 bg-gray-50 border-1 surface-border border-round px-3 py-2 text-xs">
              <div className="flex align-items-center gap-2 text-700">
                <Checkbox
                  inputId="helpPageCtx"
                  checked={helpIncludePageContext}
                  onChange={(e) => setHelpIncludePageContext(Boolean(e.checked))}
                />
                <label htmlFor="helpPageCtx" className="cursor-pointer">
                  Aktuelle Ansicht mitgeben:{' '}
                  <strong className="text-900">{livePageContext.pageTitle}</strong>{' '}
                  <span className="font-mono text-500">({livePageContext.route})</span>
                  {livePageContext.activeDialogTitle && (
                    <Tag
                      value={`Dialog: ${livePageContext.activeDialogTitle}`}
                      severity="info"
                      className="ml-2 text-xs"
                    />
                  )}
                </label>
              </div>
              <span className="text-500">Synchronisiert automatisch mit geöffneten KIKokon-Tabs</span>
            </div>

            {/* Chat History */}
            <div
              className="flex flex-column gap-3 p-3 bg-gray-50 border-1 surface-border border-round overflow-y-auto"
              style={{ minHeight: isStandalone ? '55vh' : '360px', maxHeight: isStandalone ? '65vh' : '520px' }}
            >
              {helpMessages.length === 0 ? (
                <div className="text-center py-5 text-500 flex flex-column align-items-center gap-3">
                  <i className="pi pi-comments text-4xl text-purple-600" />
                  <div className="text-sm font-medium text-700">
                    Frag mich alles zu Bedienung, Workflows, Shortcuts oder Deployment in KIKokon.
                  </div>
                  <div className="flex flex-wrap justify-content-center gap-2">
                    {[
                      'Wie funktioniert der 6-Spalten-Workflow auf dem Board?',
                      'Wie übernehme ich KI-Antworten und YAML-Snippets?',
                      'Wie funktioniert das Deployment auf den Raspberry Pi?',
                    ].map((sample) => (
                      <Button
                        key={sample}
                        type="button"
                        size="small"
                        outlined
                        severity="secondary"
                        label={sample}
                        onClick={() => handleSendHelpMessage(sample)}
                      />
                    ))}
                  </div>
                </div>
              ) : (
                helpMessages.map((msg) => (
                  <div
                    key={msg.id}
                    className={`flex flex-column gap-1 ${
                      msg.role === 'user' ? 'align-items-end' : 'align-items-start'
                    }`}
                  >
                    <div
                      className={`p-3 border-round border-1 max-w-full ${
                        msg.role === 'user'
                          ? 'bg-purple-600 text-white border-purple-600'
                          : 'bg-white text-900 surface-border w-full'
                      }`}
                      style={msg.role === 'user' ? { maxWidth: '85%' } : undefined}
                    >
                      {msg.role === 'user' ? (
                        <div className="flex flex-column gap-2">
                          <div className="text-sm white-space-pre-wrap">{msg.text}</div>
                          {msg.images && msg.images.length > 0 && (
                            <div className="flex flex-wrap gap-2">
                              {msg.images.map((img, i) => (
                                <img
                                  key={`${msg.id}-img-${i}`}
                                  src={img.data_url}
                                  alt={img.name}
                                  className="border-round border-1 border-white"
                                  style={{ maxHeight: '120px', maxWidth: '200px', objectFit: 'cover' }}
                                />
                              ))}
                            </div>
                          )}
                        </div>
                      ) : (
                        <MarkdownViewer content={msg.text} />
                      )}
                    </div>
                    <span className="text-xs text-500 px-1">
                      {msg.role === 'user' ? currentUser.display_name || currentUser.username : msg.model || 'Assistent'}
                      {msg.durationMs ? ` · ${msg.durationMs} ms` : ''}
                      {' · '}
                      {new Date(msg.createdAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                    </span>
                  </div>
                ))
              )}
              {helpSending && (
                <div className="flex align-items-center gap-2 text-xs text-600 px-2">
                  <i className="pi pi-spin pi-spinner text-purple-600" />
                  <span>Antwort wird erstellt...</span>
                </div>
              )}
            </div>

            {/* Attached Help Images Preview */}
            {helpImages.length > 0 && (
              <div className="flex flex-wrap gap-2 p-2 bg-gray-50 border-1 surface-border border-round">
                {helpImages.map((img, idx) => (
                  <div key={`${img.name}-${idx}`} className="relative border-1 surface-border border-round bg-white p-1">
                    <img
                      src={img.data_url}
                      alt={img.name}
                      style={{ height: '56px', maxWidth: '120px', objectFit: 'cover' }}
                    />
                    <button
                      type="button"
                      aria-label="Bild entfernen"
                      onClick={() => setHelpImages((prev) => prev.filter((_, i) => i !== idx))}
                      className="bg-red-500 text-white border-none border-circle cursor-pointer text-xs flex align-items-center justify-content-center"
                      style={{ position: 'absolute', top: '-6px', right: '-6px', width: '18px', height: '18px' }}
                    >
                      ×
                    </button>
                  </div>
                ))}
              </div>
            )}

            {/* Input Area */}
            <div className="flex flex-column sm:flex-row gap-2 align-items-stretch sm:align-items-end">
              <label
                className="p-button p-component p-button-outlined p-button-secondary p-button-sm cursor-pointer flex align-items-center justify-content-center"
                title="Screenshot oder Bild anhängen"
              >
                <i className="pi pi-plus" />
                <input
                  type="file"
                  accept="image/*"
                  multiple
                  className="hidden"
                  onChange={(e) => {
                    if (e.target.files) appendHelpImageFiles(e.target.files);
                    e.target.value = '';
                  }}
                />
              </label>
              <InputTextarea
                value={helpInput}
                onChange={(e) => setHelpInput(e.target.value)}
                rows={2}
                autoResize
                placeholder="Frage stellen oder Screenshot mit Strg+V einfügen (Strg+Enter zum Senden)..."
                className="flex-1 text-sm"
                onPaste={(e) => {
                  const files = e.clipboardData?.files;
                  if (files && files.length > 0) {
                    const hasImg = Array.from(files).some((f) => f.type.startsWith('image/'));
                    if (hasImg) {
                      e.preventDefault();
                      appendHelpImageFiles(files);
                    }
                  }
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                    e.preventDefault();
                    handleSendHelpMessage();
                  }
                }}
              />
              <Button
                type="button"
                label="Senden"
                icon="pi pi-send"
                loading={helpSending}
                disabled={!helpInput.trim() && helpImages.length === 0}
                onClick={() => handleSendHelpMessage()}
              />
            </div>
          </div>
        </Card>
      )}

      {/* Run Detail Modal for Prompt Logs */}
      <Dialog
        header={
          selectedRunPrompt
            ? `${selectedRunPrompt.runCode} · ${selectedRunPrompt.log.model_name || 'AI Run'}`
            : 'Run Details'
        }
        visible={Boolean(selectedRunPrompt)}
        onHide={() => {
          setSelectedRunPrompt(null);
          const rt = new URLSearchParams(location.search).get('returnTo');
          if (rt) navigate(rt);
        }}
        style={{ width: '820px', maxWidth: '95vw' }}
        footer={
          <div className="flex justify-content-between align-items-center w-full">
            <span className="text-xs text-500">
              {selectedRunPrompt &&
                `${selectedRunPrompt.log.duration_ms} ms · ${new Date(
                  selectedRunPrompt.log.created_at
                ).toLocaleString('de-AT')}`}
            </span>
            <div className="flex gap-2">
              <Button
                label="Schließen"
                text
                onClick={() => {
                  setSelectedRunPrompt(null);
                  const rt = new URLSearchParams(location.search).get('returnTo');
                  if (rt) navigate(rt);
                }}
              />
              {selectedRunPrompt && (
                <Button
                  label="Im Brainstorming weiterführen"
                  icon="pi pi-sparkles"
                  onClick={() => {
                    const log = selectedRunPrompt.log;
                    void brainstorm
                      .create({
                        project_id: selectedProjectId || null,
                        seed: {
                          user_text: log.user_prompt,
                          assistant_text: log.response_text,
                          model: log.model_name,
                          duration_ms: log.duration_ms,
                        },
                      })
                      .catch((err: any) => notify.error(err.message || 'Sitzung konnte nicht angelegt werden.'));
                    setSelectedRunPrompt(null);
                    setStudioTab('studio');
                  }}
                />
              )}
            </div>
          </div>
        }
      >
        {new URLSearchParams(location.search).get('returnTo') && (
          <div className="flex align-items-center gap-2 text-xs text-600 mb-3 pb-2 border-bottom-1 surface-border">
            <button
              type="button"
              className="bg-transparent border-none p-0 cursor-pointer text-purple-700 font-semibold hover:underline flex align-items-center gap-1"
              onClick={() => {
                const rt = new URLSearchParams(location.search).get('returnTo');
                setSelectedRunPrompt(null);
                if (rt) navigate(rt);
              }}
            >
              <i className="pi pi-arrow-left text-xs" />
              <span>{new URLSearchParams(location.search).get('returnLabel') || 'Übersicht'}</span>
            </button>
            <i className="pi pi-angle-right text-400" />
            <span className="font-semibold text-800">{selectedRunPrompt?.runCode}</span>
          </div>
        )}
        {selectedRunPrompt && (
          <div className="flex flex-column gap-3 mt-1">
            <div>
              <div className="text-xs font-bold text-500 uppercase mb-1">Prompt</div>
              <div
                className="p-2 bg-gray-50 border-1 surface-border border-round text-xs text-800 white-space-pre-wrap overflow-y-auto"
                style={{ maxHeight: '24rem', resize: 'vertical' }}
              >
                {selectedRunPrompt.log.user_prompt}
              </div>
            </div>
            <div>
              <div className="text-xs font-bold text-500 uppercase mb-1">Antwort / Ergebnis</div>
              <div className="p-3 bg-white border-1 surface-border border-round">
                <MarkdownViewer content={selectedRunPrompt.log.response_text} maxHeight="24rem" />
              </div>
            </div>
          </div>
        )}
      </Dialog>
    </div>
  );
};
