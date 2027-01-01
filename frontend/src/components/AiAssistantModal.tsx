import { PreviewSharesButton } from './PreviewSharesButton';
import { CiStatusDetails } from './CiStatusDetails';
import React, { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Dialog } from 'primereact/dialog';
import { InputTextarea } from 'primereact/inputtextarea';
import { Button } from 'primereact/button';
import { Dropdown } from 'primereact/dropdown';
import { ProgressBar } from 'primereact/progressbar';
import { Tag } from 'primereact/tag';
import { Checkbox } from 'primereact/checkbox';
import { confirmDialog } from 'primereact/confirmdialog';
import { Message } from 'primereact/message';
import { api, WorktreePreviewStatus } from '../api/client';
import { useSettings } from '../context/SettingsContext';
import { isQuotaPause, isTimeoutRun, runPhase, runTimeoutMessage } from '../utils/runDisplay';
import { useReleaseGate } from '../context/ReleaseGateContext';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { canMergePullRequest } from '../utils/permissions';
import { mergeWithWorktreeConfirmation } from '../utils/mergeWithWorktreeConfirmation';
import { MicButton } from './MicButton';
import { ExecutionStep, Project, SnippetType, SuperpowersSkill, TaskCategory, TaskKind, TaskMergeCheckState, TaskPullRequest, TaskRequiredSkill, TaskStatus } from '../types';
import { MarkdownViewer } from './MarkdownViewer';
import { VerifyEvidencePanel } from './VerifyEvidencePanel';
import { ProfileQuotaHint } from './QuotaInfo';
import {
  describeAiStop,
  describeExistingAiCode,
  findFollowupStep,
  parseAiStop,
  shouldOfferSnippetSave,
  getAiDialogStartBlock,
} from '../utils/aiImplementState';

type ExecutionMode = 'IMPLEMENT_REPO' | 'PROPOSE_PATCH' | 'TECH_PLAN';

const FALLBACK_SKILLS: SuperpowersSkill[] = [
  { id: 'test-driven-development', name: 'Test-Driven Development (TDD)', phase: 'IMPLEMENTATION', is_implementation_default: true, token_weight: '~120 tokens', instruction: '' },
  { id: 'systematic-debugging', name: 'Systematic Debugging', phase: 'IMPLEMENTATION', is_implementation_default: false, token_weight: '~130 tokens', instruction: '' },
  { id: 'refactoring-clean-code', name: 'Refactoring & Clean Code', phase: 'IMPLEMENTATION', is_implementation_default: false, token_weight: '~110 tokens', instruction: '' },
  { id: 'verification-audit', name: 'Verification & Safety Audit', phase: 'REVIEW', is_implementation_default: false, token_weight: '~140 tokens', instruction: '' },
  { id: 'grill-me', name: 'Grill Me (Anforderungen schärfen)', phase: 'REFINEMENT', is_implementation_default: false, token_weight: '~140 tokens', instruction: '' },
  { id: 'brainstorming-design', name: 'Architecture & Brainstorming', phase: 'REFINEMENT', is_implementation_default: false, token_weight: '~110 tokens', instruction: '' },
];

export function resolveSkillForImplementation(
  taskSkill: TaskRequiredSkill | string | undefined,
  skills: SuperpowersSkill[]
): { effectiveSkill: string; guardMessage: string | null } {
  const catalog = skills.length > 0 ? skills : FALLBACK_SKILLS;
  const defaultImpl =
    catalog.find((s) => s.is_implementation_default) ||
    catalog.find((s) => s.phase === 'IMPLEMENTATION') ||
    FALLBACK_SKILLS[0];

  const raw = (taskSkill || '').trim();
  if (!raw || raw === 'none') {
    return {
      effectiveSkill: defaultImpl.id,
      guardMessage: `Kein Umsetzungs-Skill hinterlegt – automatisch auf „${defaultImpl.name}“ vorausgewählt. Bei Bedarf rechts anpassen.`,
    };
  }

  const matched = catalog.find((s) => s.id === raw);
  if (matched && matched.phase === 'REFINEMENT') {
    return {
      effectiveSkill: defaultImpl.id,
      guardMessage: `Skill automatisch von „${matched.name}“ auf „${defaultImpl.name}“ (Umsetzung) umgestellt. Bei Bedarf rechts anpassen.`,
    };
  }

  return { effectiveSkill: raw, guardMessage: null };
}

interface AiAssistantModalProps {
  visible: boolean;
  onHide: () => void;
  taskId: string;
  taskKey?: string;
  taskTitle: string;
  taskDescription?: string;
  taskCategory?: TaskCategory;
  taskSkill?: TaskRequiredSkill;
  /** Prüfaufgabe: Die KI liest nur, es gibt keinen Worktree und keinen Pull-Request. */
  taskKind?: TaskKind;
  projectId?: string;
  projectName?: string;
  threadKey?: string;
  threadTitle?: string | null;
  threadStatus?: string;
  hasRepoPath?: boolean;
  deviceTarget?: string;
  /** Status des Tasks: Eine Umsetzung startet nur in „In Bearbeitung“ – die Sperre ist schon vor dem Klick sichtbar. */
  taskStatus?: TaskStatus;
  taskPaused?: boolean;
  taskForDeveloper?: boolean;
  onSnippetAppended: () => void;
}

const deriveSnippetType = (category?: TaskCategory): SnippetType => {
  switch (category) {
    case 'FRONTEND_UI':
      return 'FRONTEND_CODE';
    case 'KUBERNETES_DEVOPS':
      return 'K8S_MANIFEST';
    case 'DATABASE_MIGRATION':
      return 'SQL_MIGRATION';
    case 'HOME_ASSISTANT':
      return 'HA_AUTOMATION';
    case 'ESPHOME':
      return 'ESPHOME_YAML';
    default:
      return 'BACKEND_CODE';
  }
};

const estimateTokens = (text?: string | null) => {
  if (!text) return 0;
  return Math.max(50, Math.round(text.length / 3.8));
};

const formatK = (tokens: number) => `${(tokens / 1000).toFixed(1)}k`;

export const AiAssistantModal: React.FC<AiAssistantModalProps> = ({
  visible,
  onHide,
  taskId,
  taskKey,
  taskTitle,
  taskDescription,
  taskCategory,
  taskSkill,
  taskKind,
  projectId,
  projectName,
  threadKey,
  threadTitle,
  threadStatus,
  hasRepoPath = false,
  deviceTarget,
  taskStatus,
  taskPaused = false,
  taskForDeveloper = false,
  onSnippetAppended,
}) => {
  const { currentUser } = useUser();
  const allowMergePr = canMergePullRequest(currentUser.role);
  const { settings } = useSettings();
  const [selectedCli, setSelectedCli] = useState<string>('worker-agy');
  const [useRepoContext, setUseRepoContext] = useState<boolean>(hasRepoPath);
  // TW-513: Kommentare nur auf ausdrücklichen Wunsch; der Wert wird bewusst nicht gemerkt.
  const [includeComments, setIncludeComments] = useState<boolean>(false);
  const [includeObjective, setIncludeObjective] = useState<boolean>(true);
  const [includeRules, setIncludeRules] = useState<boolean>(true);
  const [projectMeta, setProjectMeta] = useState<Project | null>(null);
  const [instruction, setInstruction] = useState('');
  const [executionMode, setExecutionMode] = useState<ExecutionMode>(
    hasRepoPath ? 'IMPLEMENT_REPO' : 'PROPOSE_PATCH'
  );
  const [runChecks, setRunChecks] = useState<boolean>(true);
  const [skillsCatalog, setSkillsCatalog] = useState<SuperpowersSkill[]>(FALLBACK_SKILLS);
  const [selectedSkill, setSelectedSkill] = useState<string>(() =>
    resolveSkillForImplementation(taskSkill, FALLBACK_SKILLS).effectiveSkill
  );
  const [skillGuardNotice, setSkillGuardNotice] = useState<string | null>(() =>
    resolveSkillForImplementation(taskSkill, FALLBACK_SKILLS).guardMessage
  );
  const [useIsolatedWorktree, setUseIsolatedWorktree] = useState<boolean>(true);
  const isCheckTask = taskKind === 'PRUEFUNG';
  const [worktreeStatus, setWorktreeStatus] = useState<{
    supported: boolean;
    exists: boolean;
    branch: string;
    base_branch: string;
    worktree_path: string;
    has_changes: boolean;
    changed_files: string[];
    diff_stat: string;
    diff: string;
    diff_truncated: boolean;
    message: string;
  } | null>(null);
  const [worktreeBusy, setWorktreeBusy] = useState(false);
  const existingCodeHint = describeExistingAiCode(worktreeStatus);
  const [mergeConflict, setMergeConflict] = useState('');
  const [pullRequest, setPullRequest] = useState<TaskPullRequest | null>(null);
  // PR schon in main → Task abgeschlossen, kein neuer KI-Lauf mehr auf diesem Zweig
  const prMerged = Boolean(pullRequest?.merged);
  const afterSync = pullRequest?.sync_ci_required || pullRequest?.after_sync;
  const syncBlocksMerge = afterSync && pullRequest.ci_state !== 'none' &&
    (pullRequest.ci_state !== 'success' || (pullRequest.sync_ci_required && !pullRequest.approved));
  const [mergeCheck, setMergeCheck] = useState<TaskMergeCheckState | null>(null);
  const [showMergeOverride, setShowMergeOverride] = useState(false);
  const [mergeOverrideReason, setMergeOverrideReason] = useState('');
  const [prBusy, setPrBusy] = useState(false);
  const [apexPreviewBusy, setApexPreviewBusy] = useState(false);
  const prPreview = pullRequest?.preview;
  const pollPrPreview = prPreview?.status === 'queued' || prPreview?.status === 'running' || prPreview?.status === 'ready';
  const apexPreview = pullRequest?.apex_preview;
  const apexPreviewPending = apexPreview?.status === 'queued' || apexPreview?.status === 'running';
  const apexPreviewShareable = Boolean(
    pullRequest?.apex_preview_available && apexPreview?.status === 'ready' && apexPreview.url,
  );
  const [previewStatus, setPreviewStatus] = useState<WorktreePreviewStatus | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [freshnessStatus, setFreshnessStatus] = useState<{
    stale: boolean;
    changed_files: string[];
    since_commit: string;
    main_commit: string;
    message: string;
  } | null>(null);
  const [isGenerating, setIsGenerating] = useState(false);
  const [isAppending, setIsAppending] = useState(false);
  const [previewMode, setPreviewMode] = useState<'markdown' | 'raw'>('markdown');
  const navigate = useNavigate();
  const [cliError, setCliError] = useState<{ message: string; searchHint: string } | null>(null);
  const [elapsedSec, setElapsedSec] = useState<number>(0);
  const [runSteps, setRunSteps] = useState<ExecutionStep[]>([]);
  const [runWaiting, setRunWaiting] = useState(false);
  const [workerName, setWorkerName] = useState('');
  // Kontingent erschöpft: kein Fehler des Auftrags, derselbe Lauf klappt später.
  const [quotaPause, setQuotaPause] = useState<string | null>(null);
  const [timeoutNotice, setTimeoutNotice] = useState<{ message: string; hasChanges: boolean | null } | null>(null);
  const [activeTimeoutSec, setActiveTimeoutSec] = useState<number | null>(null);
  const timeoutMinutes = Math.max(5, Math.min(120, Math.round(settings.automation_run_timeout_minutes ?? 20)));
  const timeoutSec = timeoutMinutes * 60;
  const formatLimitClock = (sec: number) => {
    const clamped = Math.max(60, Math.round(sec));
    return `${String(Math.floor(clamped / 60)).padStart(2, '0')}:${String(clamped % 60).padStart(2, '0')}`;
  };
  const activeTimeoutClock = formatLimitClock(activeTimeoutSec ?? timeoutSec);
  const followupStep = findFollowupStep(runSteps as unknown as Array<{ type?: string; step_type?: string; title?: string; detail?: string }>);

  const [result, setResult] = useState<{
    model: string;
    extractedCode: string;
    durationMs: number;
  } | null>(null);
  const aiStop = parseAiStop(result?.extractedCode);
  const [durationSummary, setDurationSummary] = useState<string>('wird geladen...');

  useEffect(() => {
    if (visible) setIncludeComments(false);
  }, [visible]);

  useEffect(() => {
    if (!visible) return;
    if (currentUser.role !== 'ADMIN') {
      setDurationSummary('nur für Administratoren');
      return;
    }
    api
      .searchPromptLogs({ limit: 20 })
      .then((res) => {
        const durations = res.items.map((i) => i.duration_ms).filter((d) => d > 0);
        if (durations.length === 0) {
          setDurationSummary('noch keine Messwerte');
          return;
        }
        const avgSec = Math.round(durations.reduce((a, b) => a + b, 0) / durations.length / 1000);
        const formatted =
          avgSec >= 60
            ? `Ø ~${(avgSec / 60).toFixed(1).replace('.', ',')} Min.`
            : `Ø ~${avgSec} Sek.`;
        setDurationSummary(`${formatted} (aus ${durations.length} Läufen)`);
      })
      .catch(() => setDurationSummary('noch keine Messwerte'));
  }, [visible, currentUser.role]);

  useEffect(() => {
    if (!visible) return;
    api
      .getSuperpowersSkills()
      .then((list: SuperpowersSkill[]) => {
        if (Array.isArray(list) && list.length > 0) {
          setSkillsCatalog(list);
          const resolved = resolveSkillForImplementation(taskSkill, list);
          setSelectedSkill(resolved.effectiveSkill);
          setSkillGuardNotice(resolved.guardMessage);
        }
      })
      .catch(() => {
        const resolved = resolveSkillForImplementation(taskSkill, FALLBACK_SKILLS);
        setSelectedSkill(resolved.effectiveSkill);
        setSkillGuardNotice(resolved.guardMessage);
      });
  }, [visible, taskId, taskSkill]);

  useEffect(() => {
    if (!isGenerating) return;
    const timer = setInterval(() => {
      setElapsedSec((prev) => prev + 1);
    }, 1000);
    return () => clearInterval(timer);
  }, [isGenerating]);

  const pollExecutionRun = async (
    runId: string,
    cancelledRef?: { current: boolean },
    startedAtMs?: number,
    pollLimitSec?: number
  ) => {
    const deadline = Date.now() + ((pollLimitSec ?? timeoutSec) + 300) * 1000;
    if (pollLimitSec && pollLimitSec > 0) {
      setActiveTimeoutSec(pollLimitSec);
    }
    if (startedAtMs) {
      setElapsedSec(Math.max(0, Math.floor((Date.now() - startedAtMs) / 1000)));
    }
    let finalRun = await api.getExecutionRun(runId);
    if (finalRun?.timeout_sec && finalRun.timeout_sec > 0) {
      setActiveTimeoutSec(finalRun.timeout_sec);
    }
    setRunSteps(finalRun.steps || []);
    setRunWaiting(runPhase(finalRun) === 'WARTET');
    setWorkerName(finalRun.worker_name || '');
    let tick = 0;
    while (finalRun.status === 'PENDING' && Date.now() < deadline) {
      if (cancelledRef?.current) return;
      await new Promise((resolve) => setTimeout(resolve, 2500));
      if (cancelledRef?.current) return;
      finalRun = await api.getExecutionRun(runId);
      if (finalRun?.timeout_sec && finalRun.timeout_sec > 0) {
        setActiveTimeoutSec(finalRun.timeout_sec);
      }
      setRunSteps(finalRun.steps || []);
      setRunWaiting(runPhase(finalRun) === 'WARTET');
      setWorkerName(finalRun.worker_name || '');
      tick += 1;
      if (taskId && tick % 2 === 0) {
        api
          .getTaskWorktree(taskId)
          .then((wt) => {
            if (!cancelledRef?.current) setWorktreeStatus(wt);
          })
          .catch(() => null);
      }
    }
    if (cancelledRef?.current) return;
    if (taskId) {
      const nextWt = await api.getTaskWorktree(taskId).catch(() => null);
      if (nextWt && !cancelledRef?.current) setWorktreeStatus(nextWt);
    }
    if (isQuotaPause(finalRun)) {
      const msg = (finalRun.summary || 'Das Kontingent des gewählten Worker-Profils ist erschöpft.').split('\n\n')[0];
      setQuotaPause(msg);
      notify.warn('Kontingentpause: Der Lauf wurde nicht ausgeführt. Task und Worktree sind unverändert.');
      return;
    }
    if (isTimeoutRun(finalRun)) {
      const msg = runTimeoutMessage(finalRun);
      const hasChanges = finalRun.worktree_has_changes ?? null;
      setTimeoutNotice({ message: msg, hasChanges });
      notify.warn(msg, 'Zeitlimit erreicht');
      if (hasChanges) {
        setResult({
          model: finalRun.model_name,
          extractedCode: finalRun.summary,
          durationMs: finalRun.total_duration_ms,
        });
        onSnippetAppended();
      }
      return;
    }
    if (finalRun.status === 'CANCELLED') {
      notify.info(finalRun.summary || 'Der KI-Lauf wurde abgebrochen. Worktree und Task-Status bleiben unverändert.');
      return;
    }
    if (finalRun.status === 'FAILED' || finalRun.status === 'PENDING') {
      const msg =
        finalRun.status === 'PENDING'
          ? 'Zeitüberschreitung beim Warten auf den Worker.'
          : finalRun.summary || 'Fehler bei der CLI-Ausführung';
      setCliError({
        message: msg,
        searchHint: taskKey || selectedCli || 'CLI',
      });
      notify.error(msg);
      return;
    }
    setResult({
      model: finalRun.model_name,
      extractedCode: finalRun.summary,
      durationMs: finalRun.total_duration_ms,
    });
    const stop = parseAiStop(finalRun.summary);
    if (stop) {
      const hint = describeAiStop(stop);
      notify.warn(hint.text, hint.title);
    }
    onSnippetAppended();
  };

  useEffect(() => {
    if (!visible || !taskId) {
      setWorktreeStatus(null);
      setPreviewStatus(null);
      return;
    }
    const cancelledRef = { current: false };
    api
      .getTaskWorktree(taskId)
      .then((wt) => {
        if (!cancelledRef.current) setWorktreeStatus(wt);
      })
      .catch(() => {
        if (!cancelledRef.current) setWorktreeStatus(null);
      });
    api
      .getTaskWorktreePreview(taskId)
      .then((pv) => {
        if (!cancelledRef.current) setPreviewStatus(pv);
      })
      .catch(() => {
        if (!cancelledRef.current) setPreviewStatus(null);
      });

    api
      .getExecutionRuns(taskId)
      .then((runs) => {
        if (cancelledRef.current) return;
        const cutoff = Date.now() - (timeoutMinutes + 5) * 60 * 1000;
        const activePending = runs.find(
          (r) =>
            r.status === 'PENDING' &&
            (new Date(r.started_at || r.created_at).getTime() >= cutoff || !r.started_at)
        );
        if (activePending) {
          const pendingIsRefinement =
            skillsCatalog.some((s) => s.id === activePending.skill_used && s.phase === 'REFINEMENT') ||
            FALLBACK_SKILLS.some((s) => s.id === activePending.skill_used && s.phase === 'REFINEMENT');
          const pendingLimitSec =
            activePending.timeout_sec && activePending.timeout_sec > 0
              ? activePending.timeout_sec
              : pendingIsRefinement
                ? 900
                : timeoutSec;
          setCliError(null);
          setQuotaPause(null);
          setTimeoutNotice(null);
          setActiveTimeoutSec(pendingLimitSec);
          setIsGenerating(true);
          void pollExecutionRun(
            activePending.id,
            cancelledRef,
            new Date(activePending.started_at || activePending.created_at).getTime(),
            pendingLimitSec
          ).finally(() => {
            if (!cancelledRef.current) {
              setIsGenerating(false);
              setActiveTimeoutSec(null);
            }
          });
        } else if (runs[0] && isTimeoutRun(runs[0])) {
          setTimeoutNotice({
            message: runTimeoutMessage(runs[0]),
            hasChanges: runs[0].worktree_has_changes ?? null,
          });
        } else {
          setTimeoutNotice(null);
        }
      })
      .catch(() => {
        // ignore run lookup errors
      });

    api
      .getTaskFreshness(taskId)
      .then((fresh) => {
        if (!cancelledRef.current) setFreshnessStatus(fresh);
      })
      .catch(() => {
        if (!cancelledRef.current) setFreshnessStatus(null);
      });

    return () => {
      cancelledRef.current = true;
    };
  }, [visible, taskId]);

  useEffect(() => {
    if (!visible || !projectId) {
      setProjectMeta(null);
      return;
    }
    api
      .getProjects()
      .then((list) => {
        const match = list.find((p) => p.id === projectId) || null;
        setProjectMeta(match);
      })
      .catch(() => null);
  }, [visible, projectId]);

  useEffect(() => {
    const defaultProfile = settings.ai_worker_routes?.IMPLEMENTATION;
    if (defaultProfile) setSelectedCli(defaultProfile);
  }, [settings.ai_worker_routes?.IMPLEMENTATION]);

  const configuredCliProfiles = (settings.ai_worker_profiles ?? []).filter((profile) => profile.kind === 'CLI' && profile.enabled);
  const cliOptions = configuredCliProfiles.length > 0
    ? configuredCliProfiles.map((profile) => ({ label: `${profile.name} (${profile.target})`, value: profile.id }))
    : [
        { label: 'Google Antigravity CLI (Worker)', value: 'agy' },
        { label: 'Claude Code CLI (Worker)', value: 'claude' },
      ];

  const executionModeOptions: Array<{ label: string; value: ExecutionMode }> = [
    { label: 'Direkt im Repo umsetzen', value: 'IMPLEMENT_REPO' },
    { label: 'Code-Vorschlag & Diff', value: 'PROPOSE_PATCH' },
    { label: 'Technischer Umsetzungsplan', value: 'TECH_PLAN' },
  ];

  const notify = useNotify();
  const runWithRelease = useReleaseGate();

  const budget = useMemo(() => {
    const maxBudget = settings.max_context_tokens || 60000;
    const storyTokens = estimateTokens(`${taskTitle}\n${taskDescription || ''}`);
    const rulesTokens = projectMeta?.architectural_rules
      ? estimateTokens(projectMeta.architectural_rules)
      : 0;
    const objectiveTokens = projectMeta?.target_objective
      ? estimateTokens(projectMeta.target_objective)
      : 0;
    const instructionTokens = instruction.trim() ? estimateTokens(instruction) : 0;

    const requiredTokens = storyTokens + (includeRules ? rulesTokens : 0);
    const optionalTokens = (includeObjective ? objectiveTokens : 0) + instructionTokens;
    const totalTokens = requiredTokens + optionalTokens;
    const headroom = Math.max(0, maxBudget - totalTokens);
    const pct = Math.min(100, Math.round((totalTokens / maxBudget) * 100));
    const costPer1k = settings.cost_per_1k_tokens_eur ?? 0.012;
    const estCostEur = Number(((totalTokens / 1000) * costPer1k).toFixed(2));

    return {
      maxBudget,
      storyTokens,
      rulesTokens,
      objectiveTokens,
      requiredTokens,
      optionalTokens,
      totalTokens,
      headroom,
      pct,
      estCostEur,
    };
  }, [taskTitle, taskDescription, projectMeta, includeRules, includeObjective, instruction, settings.max_context_tokens, settings.cost_per_1k_tokens_eur]);

  const selectedSkillMeta = useMemo(
    () => skillsCatalog.find((s) => s.id === selectedSkill) || null,
    [skillsCatalog, selectedSkill]
  );
  const isSelectedSkillRefinement = selectedSkillMeta?.phase === 'REFINEMENT';
  // Ein lesender Schärfungslauf (ohne Worktree) darf in jedem Status starten; eine Umsetzung nur in „In Bearbeitung“.
  const readOnlyRefinementRun = isSelectedSkillRefinement && !useIsolatedWorktree;
  const startBlockReason = getAiDialogStartBlock(
    taskStatus ? { status: taskStatus, is_paused: taskPaused, is_for_developer: taskForDeveloper } : null,
    readOnlyRefinementRun,
  );

  const handleGenerate = async () => {
    setIsGenerating(true);
    setResult(null);
    try {
      const effectiveInstruction =
        instruction.trim() ||
        `Setze den Task "${taskTitle}" technisch sauber um und liefere den konkreten Code bzw. Fix.`;

      const modeInstruction =
        executionMode === 'IMPLEMENT_REPO'
          ? 'Arbeitsmodus: Direkt im Repository umsetzen (Dateien gezielt anpassen, keine unnötigen Umbauten).'
          : executionMode === 'PROPOSE_PATCH'
            ? 'Arbeitsmodus: Konkreten Code-Vorschlag und Diff liefern, ohne Dateien direkt zu verändern.'
            : 'Arbeitsmodus: Strukturierten technischen Umsetzungsplan mit betroffenen Dateien und Schritten erstellen.';

      const checksInstruction = runChecks
        ? 'Qualitäts-Checks: Relevante Tests und Lint-Checks ausführen bzw. benötigte Testfälle ergänzen.'
        : 'Qualitäts-Checks: Keine automatischen Testläufe anstoßen.';

      const prompt = [
        projectName ? `Projekt: ${projectName}` : '',
        threadTitle || threadKey
          ? `Feature-Thread: ${[threadKey, threadTitle].filter(Boolean).join(' · ')}${threadStatus ? ` (${threadStatus})` : ''}`
          : '',
        includeObjective && projectMeta?.target_objective
          ? `Projekt-Zielbild:\n${projectMeta.target_objective}`
          : '',
        includeRules && projectMeta?.architectural_rules
          ? `Verbindliche Guardrails & Architekturregeln:\n${projectMeta.architectural_rules}`
          : '',
        `Task: ${taskKey ? `[${taskKey}] ` : ''}${taskTitle}`,
        taskDescription ? `Task-Beschreibung / Fehlerdetails:\n${taskDescription}` : '',
        deviceTarget ? `Zielsystem / Kontext: ${deviceTarget}` : '',
        modeInstruction,
        checksInstruction,
        `Anweisung:\n${effectiveInstruction}`,
      ]
        .filter(Boolean)
        .join('\n\n');

      setCliError(null);
      setQuotaPause(null);
      setTimeoutNotice(null);
      setElapsedSec(0);
      setRunSteps([]);
      const runLimitSec = isSelectedSkillRefinement && !useIsolatedWorktree && !isCheckTask ? 900 : timeoutSec;
      setActiveTimeoutSec(runLimitSec);
      const payload = {
        cli: selectedCli,
        prompt,
        task_id: taskId,
        project_id: projectId,
        use_repo_context: useRepoContext && hasRepoPath,
        use_isolated_worktree: isCheckTask ? false : useIsolatedWorktree,
        agent_skill: selectedSkill,
        allow_refinement_skill: isSelectedSkillRefinement,
        include_comments: includeComments,
        auto_wake: true,
        async_mode: true,
      };
      const res = await runWithRelease({ taskId, assignBeforeRetry: true }, () => api.executeWorkerCli(payload));
      if (!res) return;
      if (res.worktree) {
        setWorktreeStatus(res.worktree);
      }
      if (!res.success) {
        const msg = res.skill_guard_warning || res.error || 'Fehler bei der CLI-Ausführung';
        setCliError({
          message: msg,
          searchHint: taskKey || selectedCli || 'CLI',
        });
        notify.error(msg);
        return;
      }

      if (res.run_id && res.status === 'PENDING') {
        await pollExecutionRun(res.run_id, undefined, undefined, runLimitSec);
        return;
      }

      setResult({
        model: res.model,
        extractedCode: res.output,
        durationMs: res.duration_ms,
      });
      onSnippetAppended();
    } catch (err: any) {
      const msg = err.message || 'Fehler bei der KI-Umsetzung';
      setCliError({
        message: msg,
        searchHint: taskKey || selectedCli || 'CLI',
      });
      notify.error(msg);
    } finally {
      setIsGenerating(false);
      setActiveTimeoutSec(null);
    }
  };

  const handleRefineStaleDescription = async () => {
    if (!taskId || isGenerating) return;
    setSelectedSkill('grill-me');
    setSkillGuardNotice(null);
    setExecutionMode('TECH_PLAN');
    setActiveTimeoutSec(900);
    setIsGenerating(true);
    setResult(null);
    try {
      const changedList = (freshnessStatus?.changed_files || []).map((f) => `- ${f}`).join('\n');
      const prompt = [
        projectName ? `Projekt: ${projectName}` : '',
        `Task: ${taskKey ? `[${taskKey}] ` : ''}${taskTitle}`,
        taskDescription ? `Bisherige Task-Beschreibung:\n${taskDescription}` : '',
        changedList
          ? `Seit dem Schärfen (${(freshnessStatus?.since_commit || '').slice(0, 7)}) wurden auf main folgende betroffene Dateien geändert:\n${changedList}`
          : '',
        'Auftrag (Nachschärfung): Prüfe die bisherige Task-Beschreibung gegen den aktuellen Code im Repository (nur lesend, keine Dateien ändern!). Benenne konkrete Abweichungen oder Widersprüche und liefere eine aktualisierte, umsetzungsreife Task-Beschreibung.',
      ]
        .filter(Boolean)
        .join('\n\n');

      setCliError(null);
      setQuotaPause(null);
      setTimeoutNotice(null);
      setElapsedSec(0);
      setRunSteps([]);
      const res = await api.executeWorkerCli({
        cli: selectedCli,
        prompt,
        timeout_sec: 900,
        task_id: taskId,
        project_id: projectId,
        use_repo_context: Boolean(hasRepoPath),
        use_isolated_worktree: false,
        agent_skill: 'grill-me',
        allow_refinement_skill: true,
        auto_wake: true,
        async_mode: true,
      });
      if (!res.success) {
        const msg = res.error || 'Fehler beim Starten des Schärfungslaufs';
        setCliError({ message: msg, searchHint: taskKey || selectedCli || 'CLI' });
        notify.error(msg);
        return;
      }
      if (res.run_id && res.status === 'PENDING') {
        await pollExecutionRun(res.run_id, undefined, undefined, 900);
        return;
      }
      setResult({
        model: res.model,
        extractedCode: res.output,
        durationMs: res.duration_ms,
      });
    } catch (err: any) {
      const msg = err.message || 'Fehler beim Nachschärfen';
      setCliError({ message: msg, searchHint: taskKey || selectedCli || 'CLI' });
      notify.error(msg);
    } finally {
      setIsGenerating(false);
      setActiveTimeoutSec(null);
    }
  };

  const handleSyncWorktree = async () => {
    if (!taskId) return;
    setWorktreeBusy(true);
    try {
      const started = await runWithRelease({ taskId, assignBeforeRetry: true },
        () => api.syncTaskWorktree(taskId)
      );
      if (!started) return;
      setMergeConflict('');
      notify.info('Git gleicht den Zweig im Hintergrund ab. Bei Konflikten übernimmt die KI. Den Fortschritt siehst du unter KI-Läufe.');
    } catch (err: any) {
      notify.error(err.message || 'Abgleich konnte nicht gestartet werden');
    } finally {
      setWorktreeBusy(false);
    }
  };

  const handleApproveWorktree = async () => {
    if (!taskId) return;
    setWorktreeBusy(true);
    try {
      const res = await api.approveTaskWorktree(taskId, undefined, (message) => notify.info(message));
      if (!res.success && !res.waiting_for_ci) {
        if (/konflikt/i.test(res.message || '')) {
          setMergeConflict(res.message || 'Merge-Konflikt');
        }
        notify.error(res.message || 'Übernahme fehlgeschlagen');
        return;
      }
      setMergeConflict('');
      if (res.waiting_for_ci) notify.info(res.message);
      else notify.success(res.message);
      const next = await api.getTaskWorktree(taskId).catch(() => null);
      setWorktreeStatus(next);
      await loadPullRequest();
      onSnippetAppended();
    } catch (err: any) {
      notify.error(err.message || 'Fehler beim Freigeben');
    } finally {
      setWorktreeBusy(false);
    }
  };

  const loadPullRequest = async () => {
    if (!taskId) return;
    const pr = await api.getTaskPullRequest(taskId).catch(() => null);
    setPullRequest(pr);
    if (pr?.exists && !pr.merged && pr.state === 'open') {
      const check = await api.getTaskMergeCheck(taskId).catch(() => null);
      setMergeCheck(check);
      if (!check || check.ok_to_merge || !check.allow_override) {
        setShowMergeOverride(false);
      }
    } else {
      setMergeCheck(null);
      setShowMergeOverride(false);
    }
  };

  const startApexPreview = async () => {
    if (!taskId) return;
    setApexPreviewBusy(true);
    try {
      const preview = await api.startApexPrPreview(taskId);
      setPullRequest(current => current ? { ...current, apex_preview: preview } : current);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'APEX-Vorschau konnte nicht gestartet werden.');
    } finally {
      setApexPreviewBusy(false);
    }
  };

  const handleMergePullRequest = async (
    allowPendingCi: boolean,
    overrideStage3 = false,
    overrideReason = '',
    noEvidenceReason = ''
  ) => {
    if (!taskId) return;
    setPrBusy(true);
    try {
      const res = await mergeWithWorktreeConfirmation(
        taskId,
        allowPendingCi,
        overrideStage3 || noEvidenceReason
          ? { overrideStage3, overrideReason, acceptNoEvidence: Boolean(noEvidenceReason), noEvidenceReason }
          : undefined
      );
      if (!res) return;
      notify.success(res.message);
      setShowMergeOverride(false);
      setMergeOverrideReason('');
      await loadPullRequest();
      setWorktreeStatus(await api.getTaskWorktree(taskId).catch(() => null));
      onSnippetAppended();
    } catch (err: any) {
      const msg: string = err.message || 'Merge fehlgeschlagen';
      if (/Konflikt/i.test(msg)) setMergeConflict(msg);
      notify.error(msg);
      await loadPullRequest();
    } finally {
      setPrBusy(false);
    }
  };

  useEffect(() => {
    if (visible && taskId) {
      setShowMergeOverride(false);
      setMergeOverrideReason('');
      void loadPullRequest();
    } else {
      setPullRequest(null);
      setMergeCheck(null);
      setShowMergeOverride(false);
      setMergeOverrideReason('');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible, taskId]);

  useEffect(() => {
    if (!visible || !taskId || !pollPrPreview) return;
    let active = true;
    const interval = window.setInterval(() => {
      void api.getTaskPullRequest(taskId).then(pr => {
        if (active) setPullRequest(current => current?.number === pr.number ? { ...current, preview: pr.preview } : current);
      }).catch(() => undefined);
    }, 10000);
    return () => {
      active = false;
      window.clearInterval(interval);
    };
  }, [visible, taskId, pollPrPreview]);

  const handleDiscardWorktree = async () => {
    if (!taskId) return;
    setWorktreeBusy(true);
    try {
      const res = await api.discardTaskWorktree(taskId);
      if (!res.success) {
        notify.error(res.message || 'Verwerfen fehlgeschlagen');
        return;
      }
      notify.info(res.message);
      const next = await api.getTaskWorktree(taskId).catch(() => null);
      setWorktreeStatus(next);
    } catch (err: any) {
      notify.error(err.message || 'Fehler beim Verwerfen des Worktrees');
    } finally {
      setWorktreeBusy(false);
    }
  };

  const askDiscardWorktree = () => {
    const count = worktreeStatus?.changed_files.length ?? 0;
    const changes = count === 1 ? '1 geänderte Datei' : `${count} geänderte Dateien`;
    confirmDialog({
      header: 'Worktree verwerfen?',
      message: `Der Worktree ${worktreeStatus?.branch ?? ''} wird gelöscht. Verloren gehen: ${count ? `${changes}, ` : ''}nicht veröffentlichte Commits und ignorierte Dateien wie .env. Das lässt sich nicht rückgängig machen.`,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Worktree verwerfen',
      rejectLabel: 'Abbrechen',
      acceptClassName: 'p-button-danger',
      accept: () => void handleDiscardWorktree(),
    });
  };

  const handleStartPreview = async (mode?: 'auto' | 'static' | 'backend' | 'device_sim') => {
    if (!taskId) return;
    setPreviewBusy(true);
    try {
      const res = await api.startTaskWorktreePreview(taskId, mode);
      setPreviewStatus(res);
      if (!res.success) {
        notify.error(res.message || 'Start der Test-Preview fehlgeschlagen');
        return;
      }
      notify.success(res.message || 'Test-Preview gestartet');
    } catch (err: any) {
      notify.error(err.message || 'Fehler beim Starten der Test-Preview');
    } finally {
      setPreviewBusy(false);
    }
  };

  const handleStopPreview = async () => {
    if (!taskId) return;
    setPreviewBusy(true);
    try {
      const res = await api.stopTaskWorktreePreview(taskId);
      setPreviewStatus(res);
      if (!res.success) {
        notify.error(res.message || 'Stoppen der Test-Preview fehlgeschlagen');
        return;
      }
      notify.info(res.message || 'Test-Preview gestoppt');
    } catch (err: any) {
      notify.error(err.message || 'Fehler beim Stoppen der Test-Preview');
    } finally {
      setPreviewBusy(false);
    }
  };

  const workerHost = (settings.worker_host || '').trim().replace(/\/+$/, '');
  const fallbackPreviewUrl = workerHost
    ? /^https?:\/\//i.test(workerHost)
      ? workerHost
      : `http://${workerHost}:3090`
    : '';
  const previewUrl = (previewStatus?.preview_url || '').trim() || fallbackPreviewUrl;
  const previewRunning = Boolean(previewStatus?.running);
  const previewActiveForTask = Boolean(previewRunning && previewStatus?.active_for_task);
  const previewCapacity = previewStatus?.capacity;

  const handleAppendToTask = async () => {
    if (!result) return;
    setIsAppending(true);
    try {
      await api.addSnippet(taskId, {
        title: `KI-Umsetzung: ${taskTitle} (${result.model})`,
        snippet_type: deriveSnippetType(taskCategory),
        code_content: result.extractedCode,
      });
      onSnippetAppended();
      onHide();
    } catch (err: any) {
      notify.error(err.message || 'Fehler beim Hinzufügen');
    } finally {
      setIsAppending(false);
    }
  };

  return (
    <Dialog
      header={existingCodeHint ? 'KI-Nachbesserung' : 'KI-Umsetzung starten'}
      visible={visible}
      style={{ width: '92vw', maxWidth: '1600px' }}
      maximizable
      modal
      onHide={onHide}
      footer={
        <div className="flex justify-content-between align-items-center w-full">
          <div className="flex align-items-center gap-2">
            {result && (
              <span className="text-xs text-500">
                Latenz: {result.durationMs} ms • Ausführer: {result.model}
              </span>
            )}
          </div>
          <div className="flex gap-2">
            <Button
              label={
                isGenerating
                  ? 'Im Hintergrund weiterlaufen lassen'
                  : result
                    ? 'Schließen'
                    : 'Abbrechen'
              }
              icon={isGenerating ? 'pi pi-external-link' : undefined}
              outlined={isGenerating}
              severity={isGenerating ? 'info' : undefined}
              className={isGenerating ? '' : 'p-button-text'}
              onClick={onHide}
            />
            {shouldOfferSnippetSave({
              hasResult: Boolean(result),
              worktreeMode: useIsolatedWorktree && useRepoContext && hasRepoPath,
              worktreeExists: Boolean(worktreeStatus?.exists),
            }) && (
              <Button
                label="Ergebnis als Snippet speichern"
                icon="pi pi-save"
                className="p-button-success"
                tooltip="Speichert nur den Ausgabetext der KI als Snippet an dieser Aufgabe (z. B. YAML/Befehle). Am Code im Repository ändert das nichts."
                tooltipOptions={{ position: 'top' }}
                onClick={handleAppendToTask}
                loading={isAppending}
              />
            )}
          </div>
        </div>
      }
    >
      <div className="grid mt-1">
        {/* Linke Spalte: Ziel, Pflicht-Kontext, Optionaler Kontext, Anweisung */}
        <div className="col-12 lg:col-7 flex flex-column gap-3">
          {/* Ziel */}
          <div className="border-1 surface-border border-round p-3 bg-white">
            <div className="flex align-items-center justify-content-between mb-2 gap-2 flex-wrap">
              <span className="text-xs font-bold text-500 uppercase">Ziel</span>
              <div className="flex align-items-center gap-2">
                {selectedSkillMeta && (
                  <Tag
                    value={selectedSkillMeta.name}
                    severity={isSelectedSkillRefinement ? 'warning' : 'info'}
                    icon="pi pi-bolt"
                    className="text-xs"
                  />
                )}
                <Tag value="BEREIT" severity="success" />
              </div>
            </div>
            {skillGuardNotice && !isSelectedSkillRefinement && (
              <Message
                severity="info"
                text={skillGuardNotice}
                className="w-full mb-2 text-xs"
              />
            )}
            {isSelectedSkillRefinement && (
              <div className="mb-2 flex align-items-center justify-content-between gap-2 p-2 border-round bg-orange-50 border-1 border-orange-200 text-xs text-orange-900">
                <span>
                  <i className="pi pi-exclamation-triangle mr-1" />
                  Achtung: „{selectedSkillMeta?.name}“ ist ein Planungs-/Schärfungs-Skill.
                </span>
                <Button
                  type="button"
                  size="small"
                  outlined
                  severity="info"
                  label="Auf TDD umstellen"
                  className="py-1 px-2 text-xs flex-shrink-0"
                  onClick={() => {
                    const fallback = resolveSkillForImplementation('none', skillsCatalog);
                    setSelectedSkill(fallback.effectiveSkill);
                    setSkillGuardNotice(null);
                  }}
                />
              </div>
            )}
            <div className="flex align-items-center gap-2 flex-wrap">
              {taskKey && (
                <Tag value={taskKey} severity="secondary" className="font-mono text-xs" />
              )}
              <span className="text-sm font-bold text-900">{taskTitle}</span>
            </div>
            <div className="text-xs text-500 mt-1">
              {projectName || 'Arbeitsbereich'} {deviceTarget ? `· Ziel: ${deviceTarget}` : ''}
            </div>
            {(threadTitle || threadKey) && (
              <div className="flex align-items-center gap-2 flex-wrap mt-2 pt-2 border-top-1 surface-border text-xs">
                <i className="pi pi-sitemap text-purple-600" />
                <span className="text-600 font-medium">Thread:</span>
                {threadKey && (
                  <Tag value={threadKey} severity="info" className="font-mono text-xs" />
                )}
                {threadTitle && <span className="font-semibold text-800">{threadTitle}</span>}
                {threadStatus && (
                  <Tag value={threadStatus} severity="secondary" className="text-xs" />
                )}
              </div>
            )}
          </div>

          {/* Pflicht-Kontext */}
          <div className="border-1 surface-border border-round p-3 bg-white">
            <div className="flex align-items-center justify-content-between mb-2">
              <span className="text-xs font-bold text-500 uppercase">Pflicht-Kontext</span>
              <Tag value="Vollständig" severity="info" />
            </div>
            <div className="flex flex-column gap-2 text-xs">
              <div className="flex align-items-center justify-content-between p-2 bg-gray-50 border-round">
                <span className="font-semibold text-800">
                  <i className="pi pi-file-edit mr-2 text-purple-600" />
                  Story / Task-Spezifikation
                </span>
                <span className="text-500">fixiert · {formatK(budget.storyTokens)}</span>
              </div>
              <div className="flex align-items-center justify-content-between p-2 bg-gray-50 border-round">
                <span className="flex align-items-center gap-2 font-semibold text-800">
                  <Checkbox
                    inputId="ctxRules"
                    checked={includeRules}
                    disabled={!projectMeta?.architectural_rules}
                    onChange={(e) => setIncludeRules(Boolean(e.checked))}
                  />
                  <label htmlFor="ctxRules" className="cursor-pointer">
                    Leitplanken &amp; Architekturregeln
                  </label>
                </span>
                <span className="text-500">
                  {projectMeta?.architectural_rules
                    ? `enthalten · ${formatK(budget.rulesTokens)}`
                    : 'keine hinterlegt'}
                </span>
              </div>
            </div>
          </div>

          {/* Optionaler Kontext */}
          <div className="border-1 surface-border border-round p-3 bg-white">
            <div className="flex align-items-center justify-content-between mb-2">
              <span className="text-xs font-bold text-500 uppercase">Optionaler Kontext</span>
              <span className="text-xs text-500">auswählbar</span>
            </div>
            <div className="flex flex-column gap-2 text-xs">
              <div className="flex align-items-center justify-content-between p-2 bg-gray-50 border-round">
                <span className="flex align-items-center gap-2 text-800">
                  <Checkbox
                    inputId="ctxObj"
                    checked={includeObjective && Boolean(projectMeta?.target_objective)}
                    disabled={!projectMeta?.target_objective}
                    onChange={(e) => setIncludeObjective(Boolean(e.checked))}
                  />
                  <label htmlFor="ctxObj" className="cursor-pointer font-medium">
                    Projekt-Zielbild
                  </label>
                </span>
                <span className="text-500">
                  {projectMeta?.target_objective
                    ? formatK(budget.objectiveTokens)
                    : 'nicht hinterlegt (unter Projekte → Bearbeiten pflegbar)'}
                </span>
              </div>

              <div className="flex align-items-center justify-content-between p-2 bg-gray-50 border-round">
                <span className="flex align-items-center gap-2 text-800">
                  <Checkbox
                    inputId="modalRepoCtx"
                    checked={useRepoContext && hasRepoPath}
                    disabled={!hasRepoPath}
                    onChange={(e) => setUseRepoContext(Boolean(e.checked))}
                  />
                  <label htmlFor="modalRepoCtx" className="cursor-pointer font-medium">
                    Repository-Code (repo_path)
                  </label>
                </span>
                <span className="text-500">
                  {hasRepoPath ? (useRepoContext ? 'wird beim Lauf gelesen' : 'verfügbar') : 'nicht gesetzt'}
                </span>
              </div>

              {taskId && (
                <div className="flex align-items-center justify-content-between p-2 bg-gray-50 border-round">
                  <span className="flex align-items-center gap-2 text-800">
                    <Checkbox
                      inputId="modalIncludeComments"
                      checked={includeComments}
                      onChange={(e) => setIncludeComments(Boolean(e.checked))}
                    />
                    <label htmlFor="modalIncludeComments" className="cursor-pointer font-medium">
                      Kommentare als Prompt-Kontext mitgeben
                    </label>
                  </span>
                </div>
              )}

              {isCheckTask && (
                <Message
                  severity="info"
                  className="w-full"
                  data-testid="check-task-note"
                  text="Prüfaufgabe: Die KI liest nur und ändert nichts. Der Bericht wird als Kommentar am Task gespeichert. Es gibt keinen Worktree und keinen Pull-Request."
                />
              )}
              <div
                className="flex flex-wrap align-items-center justify-content-between gap-2 p-2 bg-purple-50 border-1 border-purple-100 border-round"
                style={isCheckTask ? { display: 'none' } : undefined}
              >
                <span className="flex align-items-center gap-2 text-900">
                  <Checkbox
                    inputId="modalIsolatedWt"
                    checked={useIsolatedWorktree && useRepoContext && hasRepoPath}
                    disabled={!hasRepoPath || !useRepoContext}
                    onChange={(e) => setUseIsolatedWorktree(Boolean(e.checked))}
                  />
                  <label htmlFor="modalIsolatedWt" className="cursor-pointer font-medium">
                    Geschützter Git-Worktree (erst nach Freigabe in main)
                  </label>
                </span>
                <span className="text-xs text-purple-800 font-mono" style={{ overflowWrap: 'anywhere' }}>
                  {worktreeStatus?.branch || (hasRepoPath ? 'ai/tw-...' : '—')}
                </span>
              </div>
            </div>
          </div>

          {/* Zusätzliche Anweisung */}
          <div className="border-1 surface-border border-round p-3 bg-white">
            <label className="block font-bold text-xs text-500 uppercase mb-2">
              Zusätzliche Anweisung (optional)
            </label>
            <InputTextarea
              value={instruction}
              onChange={(e) => setInstruction(e.target.value)}
              rows={3}
              className="w-full text-sm"
              placeholder="Optional: Spezifische Vorgaben ergänzen (Task-Titel, Beschreibung & Leitplanken werden automatisch mitgegeben)..."
            />
            <MicButton value={instruction} onChange={setInstruction} />
          </div>
        </div>

        {/* Rechte Spalte: Lauf-Vorschau & Kontext-Budget */}
        <div className="col-12 lg:col-5 flex flex-column gap-3">
          <div className="border-1 surface-border border-round p-3 bg-white flex flex-column gap-3">
            <div>
              <div className="text-xs font-bold text-500 uppercase">Lauf-Vorschau</div>
              <div className="text-xs text-600">Ausführungs-Worker</div>
            </div>

            <div className="flex flex-column gap-2 text-xs">
              <div>
                <label className="block font-semibold text-700 mb-1" htmlFor={`ai-worker-${taskId}`}>Ausführer</label>
                <Dropdown
                  inputId={`ai-worker-${taskId}`}
                  value={selectedCli}
                  options={cliOptions}
                  onChange={(e) => setSelectedCli(e.value)}
                  className="w-full p-inputtext-sm"
                />
                <div className="mt-1"><ProfileQuotaHint profileId={selectedCli} purpose="CUSTOM" /></div>
              </div>
              <div>
                <label className="block font-semibold text-700 mb-1">Agent-Skill</label>
                <Dropdown
                  value={selectedSkill}
                  options={skillsCatalog
                    .filter((s) => s.phase !== 'ANY')
                    .map((s) => ({
                      label: `${s.name}${s.phase === 'REFINEMENT' ? ' · Schärfung' : s.phase === 'REVIEW' ? ' · Review' : ' · Umsetzung'}`,
                      value: s.id,
                    }))}
                  onChange={(e) => {
                    setSelectedSkill(e.value);
                    setSkillGuardNotice(null);
                  }}
                  className="w-full p-inputtext-sm"
                />
              </div>
              <div>
                <label className="block font-semibold text-700 mb-1">Arbeitsmodus</label>
                <Dropdown
                  value={executionMode}
                  options={executionModeOptions}
                  onChange={(e) => setExecutionMode(e.value)}
                  className="w-full p-inputtext-sm"
                />
              </div>
              <div className="flex align-items-center gap-2 pt-1">
                <Checkbox
                  inputId="aiRunChecks"
                  checked={runChecks}
                  onChange={(e) => setRunChecks(Boolean(e.checked))}
                />
                <label htmlFor="aiRunChecks" className="cursor-pointer text-700 font-medium">
                  Tests &amp; Lint mit ausführen
                </label>
              </div>
            </div>

            <div className="border-top-1 surface-border pt-2 flex flex-column gap-1 text-xs">
              <div className="flex justify-content-between">
                <span className="text-500">Modell-Richtlinie</span>
                <span className="font-semibold text-800">CLI-Abo (Worker)</span>
              </div>
              <div className="flex justify-content-between">
                <span className="text-500">API-Kosten</span>
                <span className="font-semibold text-800" title={`Token-Referenzwert: ~€${budget.estCostEur.toFixed(2)}`}>
                  0,00 € (über Abo)
                </span>
              </div>
              <div className="flex justify-content-between">
                <span className="text-500">Geschätzte Dauer</span>
                <span className="font-semibold text-800">{durationSummary}</span>
              </div>
              <div className="flex justify-content-between" data-testid="ai-timeout-limit">
                <span className="text-500">Zeitlimit</span>
                <span className="font-semibold text-800">{timeoutMinutes} Min.</span>
              </div>
            </div>

            {freshnessStatus?.stale && !isGenerating && (
              <Message
                severity="warn"
                className="w-full justify-content-start align-items-start text-xs"
                content={
                  <div className="flex flex-column gap-2 w-full">
                    <div className="font-semibold">
                      <i className="pi pi-exclamation-triangle mr-1" />
                      Beschreibung evtl. veraltet – seit dem Schärfen wurden{' '}
                      {freshnessStatus.changed_files.length} betroffene{' '}
                      {freshnessStatus.changed_files.length === 1 ? 'Datei' : 'Dateien'} geändert
                    </div>
                    <ul className="m-0 pl-3 font-mono text-xs" style={{ overflowWrap: 'anywhere' }}>
                      {freshnessStatus.changed_files.slice(0, 8).map((file) => (
                        <li key={file} style={{ overflowWrap: 'anywhere' }}>{file}</li>
                      ))}
                      {freshnessStatus.changed_files.length > 8 && (
                        <li>+{freshnessStatus.changed_files.length - 8} weitere</li>
                      )}
                    </ul>
                    <div>
                      <Button
                        type="button"
                        size="small"
                        outlined
                        severity="warning"
                        icon="pi pi-bolt"
                        label="Mit KI nachschärfen"
                        className="py-1 px-2 text-xs"
                        onClick={handleRefineStaleDescription}
                      />
                    </div>
                  </div>
                }
              />
            )}
            {prMerged && !isGenerating && (
              <Message
                severity="success"
                className="w-full justify-content-start text-xs"
                text={`PR #${pullRequest?.number ?? ''} ist in main gemergt – dieser Task ist abgeschlossen. Für Nacharbeit bitte einen Folgetask anlegen.`}
              />
            )}
            {existingCodeHint && !isGenerating && !prMerged && (
              <Message
                severity="info"
                className="w-full justify-content-start text-xs"
                text={existingCodeHint}
              />
            )}
            <Button
              label={
                isGenerating
                  ? 'KI-Umsetzung läuft im Hintergrund…'
                  : existingCodeHint
                    ? 'Weiter umsetzen / nachbessern'
                    : 'KI-Umsetzung starten'
              }
              icon={isGenerating ? 'pi pi-spin pi-spinner' : existingCodeHint ? 'pi pi-wrench' : 'pi pi-play'}
              className="w-full"
              onClick={handleGenerate}
              disabled={isGenerating || prMerged || Boolean(startBlockReason)}
              loading={isGenerating}
            />
            {startBlockReason && !isGenerating && (
              <small className="text-600 flex align-items-center gap-1" data-testid="ai-start-blocked">
                <i className="pi pi-lock" />
                {startBlockReason}
              </small>
            )}
            {isGenerating && (
              <div className="p-2.5 border-round bg-purple-50 border-1 border-purple-200 flex flex-column gap-2">
                <div className="flex justify-content-between align-items-center text-xs text-purple-900 font-semibold">
                  <span>
                    <i className="pi pi-spin pi-spinner mr-1" />
                    {runWaiting ? 'Wartet in der Warteschlange' : 'Läuft auf Worker'}{!runWaiting && workerName && ` ${workerName}`}
                  </span>
                  <span className="font-mono">
                    {String(Math.floor(elapsedSec / 60)).padStart(2, '0')}:
                    {String(elapsedSec % 60).padStart(2, '0')} / {activeTimeoutClock}
                  </span>
                </div>
                <ProgressBar mode="indeterminate" style={{ height: '6px' }} />
                {runSteps.length > 0 && (
                  <div className="text-xs text-purple-800">
                    {runSteps[runSteps.length - 1].title}
                  </div>
                )}
                {worktreeStatus && worktreeStatus.changed_files.length > 0 && (
                  <div className="text-xs text-purple-900">
                    <strong>{worktreeStatus.changed_files.length} Datei(en)</strong> bereits geändert (Live)
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="border-1 surface-border border-round p-3 bg-white flex flex-column gap-2">
            <div className="flex justify-content-between align-items-center text-xs">
              <span className="font-bold text-500 uppercase">Kontext-Budget</span>
              <span className="font-bold text-900">
                {formatK(budget.totalTokens)} / {formatK(budget.maxBudget)}
              </span>
            </div>
            <ProgressBar value={budget.pct} showValue={false} style={{ height: '8px' }} />
            <div className="flex justify-content-between text-xs text-500">
              <span>Pflicht {formatK(budget.requiredTokens)}</span>
              <span>Optional {formatK(budget.optionalTokens)}</span>
              <span>Reserve {formatK(budget.headroom)}</span>
            </div>
          </div>
        </div>

        {timeoutNotice && !isGenerating && (
          <div className="col-12 mt-2" data-testid="timeout-notice">
            <div
              className={
                timeoutNotice.hasChanges === false
                  ? 'border-1 border-red-300 border-round p-3 bg-red-50 flex align-items-start gap-2'
                  : 'border-1 border-orange-300 border-round p-3 bg-orange-50 flex align-items-start gap-2'
              }
            >
              <i
                className={
                  timeoutNotice.hasChanges === false
                    ? 'pi pi-clock text-red-600 mt-1 flex-shrink-0'
                    : 'pi pi-clock text-orange-600 mt-1 flex-shrink-0'
                }
              />
              <div className="min-w-0">
                <div
                  className={
                    timeoutNotice.hasChanges === false
                      ? 'text-xs font-bold text-red-900'
                      : 'text-xs font-bold text-orange-900'
                  }
                >
                  Zeitlimit erreicht
                </div>
                <div
                  className={
                    timeoutNotice.hasChanges === false
                      ? 'text-xs text-red-900 mt-1'
                      : 'text-xs text-orange-900 mt-1'
                  }
                  style={{ overflowWrap: 'anywhere' }}
                >
                  {timeoutNotice.message}
                </div>
              </div>
            </div>
          </div>
        )}

        {quotaPause && !isGenerating && (
          <div className="col-12 mt-2" data-testid="quota-pause">
            <div className="border-1 border-orange-300 border-round p-3 bg-orange-50 flex align-items-center justify-content-between gap-3 flex-wrap">
              <div className="flex align-items-start gap-2 min-w-0">
                <i className="pi pi-pause-circle text-orange-600 mt-1 flex-shrink-0" />
                <div className="min-w-0">
                  <div className="text-xs font-bold text-orange-900">Kontingentpause</div>
                  <div className="text-xs text-orange-900 mt-1" style={{ overflowWrap: 'anywhere' }}>{quotaPause}</div>
                </div>
              </div>
              <Button
                type="button"
                size="small"
                icon="pi pi-refresh"
                label="Erneut versuchen"
                onClick={handleGenerate}
                disabled={prMerged || Boolean(startBlockReason)}
              />
            </div>
          </div>
        )}

        {/* Klickbarer CLI-Fehler mit Direktlink ins gefilterte System-Log */}
        {cliError && (
          <div className="col-12 mt-2">
            <button
              type="button"
              onClick={() => {
                const params = new URLSearchParams({
                  level: 'ERROR',
                  search: cliError.searchHint,
                });
                onHide();
                navigate(`/logs?${params.toString()}`);
              }}
              className="w-full text-left border-1 border-red-300 border-round p-3 bg-red-50 hover:bg-red-100 cursor-pointer flex flex-wrap align-items-center justify-content-between gap-3 transition-duration-150"
            >
              <div className="flex align-items-start gap-2 min-w-0">
                <i className="pi pi-times-circle text-red-600 mt-1 flex-shrink-0" />
                <div className="min-w-0">
                  <div className="text-xs font-bold text-red-900">CLI-Fehler bei der Ausführung</div>
                  <div className="text-xs text-red-800 mt-1" style={{ overflowWrap: 'anywhere' }}>{cliError.message}</div>
                </div>
              </div>
              <span className="text-xs font-semibold text-red-800 white-space-nowrap flex align-items-center gap-1 flex-shrink-0">
                <i className="pi pi-external-link" />
                Im Log öffnen
              </span>
            </button>
          </div>
        )}

        {pullRequest?.exists && (
          <div className="col-12 mt-2">
            <div className="border-1 border-teal-200 border-round p-3 bg-teal-50 flex flex-column gap-2">
              <div className="flex flex-wrap align-items-center justify-content-between gap-2">
                <div className="flex flex-wrap align-items-center gap-2 text-sm">
                  <i className="pi pi-code-branch text-teal-700" />
                  <a href={pullRequest.url} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center font-semibold text-teal-900">
                    Pull-Request #{pullRequest.number} ↗
                  </a>
                  <Tag
                    value={pullRequest.merged ? 'in main (geschlossen)' : pullRequest.state === 'open' ? 'offen – noch nicht in main' : pullRequest.state || 'unbekannt'}
                    severity={pullRequest.merged ? 'success' : 'warning'}
                  />
                  {!pullRequest.merged && pullRequest.state === 'open' && (
                    <>
                      <Tag
                        value={
                          pullRequest.ci_state === 'success'
                            ? 'CI grün'
                            : pullRequest.ci_state === 'failure'
                              ? 'CI rot'
                              : pullRequest.ci_state === 'pending'
                                ? 'CI läuft'
                                : 'keine CI-Meldung'
                        }
                        severity={pullRequest.ci_state === 'success' ? 'success' : pullRequest.ci_state === 'failure' ? 'danger' : 'info'}
                        title={pullRequest.ci_description}
                      />
                      {pullRequest.mergeable === false && <Tag value="Konflikt mit main" severity="danger" />}
                    </>
                  )}
                  {pullRequest.message && <span className="text-xs text-700">{pullRequest.message}</span>}
                  {syncBlocksMerge && pullRequest.state === 'open' && (
                    <span className="text-xs text-700">
                      {pullRequest.ci_state === 'success' ? 'Aktuellen PR-Stand freigeben.' : 'Nach grüner PR-CI freigeben.'}
                    </span>
                  )}
                </div>
                {!pullRequest.merged && pullRequest.state === 'open' && (
                  <div className="flex gap-2">
                    <Button type="button" size="small" text icon="pi pi-refresh" aria-label="PR-Status & Stufe-3-Prüfung neu laden" tooltip="PR-Status & Stufe-3-Prüfung neu laden" onClick={() => void loadPullRequest()} />
                    {allowMergePr && (
                      <Button
                        type="button"
                        size="small"
                        severity={pullRequest.ci_state === 'pending' ? 'warning' : 'success'}
                        icon="pi pi-check"
                        label={pullRequest.ci_state === 'pending' && !afterSync ? 'Trotzdem mergen (CI läuft)' : 'PR mergen & schließen'}
                        disabled={
                          syncBlocksMerge ||
                          pullRequest.mergeable === false ||
                          pullRequest.ci_state === 'failure' ||
                          Boolean(mergeCheck && !mergeCheck.ok_to_merge) ||
                          Boolean(pullRequest.verify?.required && pullRequest.verify.state !== 'passed')
                        }
                        loading={prBusy}
                        onClick={() => void handleMergePullRequest(pullRequest.ci_state === 'pending')}
                      />
                    )}
                  </div>
                )}
              </div>

              {!pullRequest.merged && pullRequest.state === 'open' && pullRequest.ci_details && (
                <CiStatusDetails
                  details={pullRequest.ci_details}
                  emphasis={pullRequest.ci_state === 'failure' ? 'failure' : 'neutral'}
                />
              )}

              {taskId && prPreview && !pullRequest.merged && pullRequest.state === 'open' && (
                <div className="flex align-items-center gap-2 flex-wrap">
                  <a
                    className={`p-button p-component p-button-sm p-button-outlined${prPreview.status === 'ready' ? '' : ' p-disabled'}`}
                    href={prPreview.status === 'ready' ? api.taskPrPreviewUrl(taskId) : undefined}
                    aria-disabled={prPreview.status !== 'ready'}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <span className="p-button-icon p-button-icon-left pi pi-eye" aria-hidden="true" />
                    <span className="p-button-label">Oberfläche ansehen</span>
                  </a>
                  <PreviewSharesButton kind="pr" targetId={taskId} canCreate={prPreview.status === 'ready' || apexPreviewShareable} />
                  {prPreview.status === 'queued' && <span role="status">{prPreview.message || 'Vorschau wartet auf den Worker.'}</span>}
                  {prPreview.status === 'running' && <span role="status">Die Vorschau wird gebaut.</span>}
                  {prPreview.status === 'expired' && <span role="status">Der Vorschauplatz ist abgelaufen oder wurde neu vergeben.</span>}
                  {prPreview.status === 'failed' && <span role="alert">{prPreview.message || 'Die Vorschau konnte nicht gebaut werden.'}</span>}
                </div>
              )}
              {pullRequest.apex_preview_available && !pullRequest.merged && pullRequest.state === 'open' && (
                <div className="flex align-items-center gap-2 flex-wrap">
                  <Button
                    type="button" size="small" outlined icon="pi pi-eye"
                    label={apexPreview ? 'APEX-Vorschau aktualisieren' : 'APEX-Vorschau erstellen'}
                    disabled={apexPreviewPending} loading={apexPreviewBusy}
                    onClick={() => void startApexPreview()}
                  />
                  {apexPreviewPending && <span role="status">APEX-Vorschau wird importiert.</span>}
                  {apexPreview?.status === 'stale' && <span>Für den aktuellen PR-Stand ist ein neuer Import nötig.</span>}
                  {apexPreview?.status === 'failed' && <span role="alert">{apexPreview.message || 'APEX-Import fehlgeschlagen.'}</span>}
                  {apexPreview?.status === 'ready' && (
                    apexPreview.url
                      ? <a href={apexPreview.url} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center">Vorschau-App {apexPreview.app_id} öffnen ↗</a>
                      : <span>Vorschau-App {apexPreview.app_id} ist bereit.</span>
                  )}
                  {taskId && !prPreview && (
                    <PreviewSharesButton kind="pr" targetId={taskId} canCreate={apexPreviewShareable} />
                  )}
                </div>
              )}
              {taskId && !pullRequest.merged && pullRequest.state === 'open' && pullRequest.verify && (
                <VerifyEvidencePanel
                  taskId={taskId}
                  evidence={pullRequest.verify}
                  busy={prBusy}
                  onChanged={() => void loadPullRequest()}
                  onMergeWithoutEvidence={
                    mergeCheck && !mergeCheck.ok_to_merge
                      ? undefined
                      : (reason) => void handleMergePullRequest(false, false, '', reason)
                  }
                />
              )}

              {!pullRequest.merged && pullRequest.state === 'open' && mergeCheck?.hard_block_reason && (
                <Message
                  severity="warn"
                  className="w-full"
                  text={`${mergeCheck.hard_block_reason} Prüfe unter „Projekte“ im Releaseplan die Reihenfolge und den Status der Releases.`}
                />
              )}

              {!pullRequest.merged && pullRequest.state === 'open' && mergeCheck && !mergeCheck.ok_to_merge && !mergeCheck.hard_block_reason && (
                <div className="p-2 border-round bg-orange-50 border-1 border-orange-200 flex flex-column gap-2 text-sm">
                  <Message
                    severity="warn"
                    className="w-full"
                    text={`Übernahme-Prüfung (Stufe 3): ${mergeCheck.reasons.join(' ')}`}
                  />

                  {mergeCheck.earlier_open_releases.length > 0 && (
                    <div className="text-xs text-800">
                      <strong>Frühere offene Releases im Projekt:</strong>{' '}
                      {mergeCheck.earlier_open_releases
                        .map(
                          (r) =>
                            `${r.version} · ${r.title}${r.target_date ? ` (Ziel: ${r.target_date})` : ''}${
                              r.tasks_open > 0 ? ` [${r.tasks_open} offen]` : ''
                            }`
                        )
                        .join(', ')}
                    </div>
                  )}

                  {mergeCheck.merged_overlaps.length > 0 && (
                    <div className="text-xs text-800">
                      <strong>Inzwischen in main übernommene Tasks mit gleicher Berührungsfläche:</strong>{' '}
                      {mergeCheck.merged_overlaps
                        .map((o) => `${o.task_key || o.title} (${o.files.slice(0, 3).join(', ')})`)
                        .join('; ')}
                    </div>
                  )}

                  <div className="flex flex-wrap align-items-center gap-2">
                    {mergeCheck.merged_overlaps.length > 0 && worktreeStatus?.exists && (
                      <Button
                        type="button"
                        size="small"
                        outlined
                        icon="pi pi-sync"
                        label={`Zuerst mit ${worktreeStatus.base_branch || 'main'} abgleichen`}
                        loading={worktreeBusy}
                        onClick={handleSyncWorktree}
                      />
                    )}
                    {mergeCheck.allow_override ? (
                      !showMergeOverride && (
                        <Button
                          type="button"
                          size="small"
                          severity="warning"
                          outlined
                          icon="pi pi-unlock"
                          label="Bewusst vorziehen / PO-Freigabe…"
                          disabled={syncBlocksMerge || pullRequest.mergeable === false || pullRequest.ci_state === 'failure'}
                          onClick={() => setShowMergeOverride(true)}
                        />
                      )
                    ) : (
                      <span className="text-xs text-700">
                        Vorzeitige Übernahme (PO-Freigabe) ist in den Systemeinstellungen deaktiviert.
                      </span>
                    )}
                  </div>

                  {showMergeOverride && mergeCheck.allow_override && (
                    <div className="flex flex-column gap-2 pt-1 border-top-1 border-orange-200">
                      <label htmlFor="stage3-override-reason" className="text-xs font-semibold text-900">
                        Begründung für die bewusste Übernahme nach main (mind. 10 Zeichen, wird am Task protokolliert):
                      </label>
                      <InputTextarea
                        id="stage3-override-reason"
                        value={mergeOverrideReason}
                        onChange={(e) => setMergeOverrideReason(e.target.value)}
                        rows={2}
                        autoResize
                        placeholder="z. B. dringender Hotfix unabhängig vom früheren Release / Änderungen bereits geprüft"
                      />
                      <div className="flex flex-wrap gap-2">
                        <Button
                          type="button"
                          size="small"
                          severity="warning"
                          icon="pi pi-check"
                          label={
                            pullRequest.ci_state === 'pending'
                              ? 'Mit PO-Begründung mergen (CI läuft)'
                              : 'Mit PO-Begründung in main mergen'
                          }
                          disabled={
                            mergeOverrideReason.trim().length < 10 ||
                            syncBlocksMerge ||
                            pullRequest.mergeable === false ||
                            pullRequest.ci_state === 'failure'
                          }
                          loading={prBusy}
                          onClick={() =>
                            void handleMergePullRequest(
                              pullRequest.ci_state === 'pending',
                              true,
                              mergeOverrideReason.trim()
                            )
                          }
                        />
                        <Button
                          type="button"
                          size="small"
                          text
                          label="Abbrechen"
                          onClick={() => setShowMergeOverride(false)}
                        />
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        )}

        {/* Worktree Review & Freigabe-Gate */}
        {worktreeStatus?.exists && (
          <div className="col-12 mt-2">
            <div className="border-1 border-purple-200 border-round p-3 bg-purple-50 flex flex-column gap-2">
              <div className="flex justify-content-between align-items-center flex-wrap gap-2">
                <div className="flex align-items-center gap-2">
                  <i className="pi pi-shield text-purple-700" />
                  <span className="text-xs font-bold uppercase text-purple-900">
                    Geschützter Worktree ({worktreeStatus.branch} → {worktreeStatus.base_branch})
                  </span>
                  <Tag
                    value={
                      worktreeStatus.has_changes
                        ? `${worktreeStatus.changed_files.length} Datei(en) geändert`
                        : 'Keine Änderungen'
                    }
                    severity={worktreeStatus.has_changes ? 'warning' : 'info'}
                    className="text-xs"
                  />
                </div>
                <div className="flex align-items-center gap-2">
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="danger"
                    icon="pi pi-trash"
                    label="Verwerfen"
                    loading={worktreeBusy}
                    onClick={askDiscardWorktree}
                  />
                  <Button
                    type="button"
                    size="small"
                    outlined
                    icon="pi pi-sync"
                    label={`Mit ${worktreeStatus.base_branch || 'main'} abgleichen`}
                    tooltip="Git gleicht den Zweig lokal ab. Bei Konflikten übernimmt die KI."
                    loading={worktreeBusy}
                    onClick={handleSyncWorktree}
                  />
                  <Button
                    type="button"
                    size="small"
                    severity="success"
                    icon="pi pi-check"
                    label={pullRequest?.exists && pullRequest.state === 'open' ? 'Freigeben (PR aktualisieren)' : 'Freigeben (Pull-Request)'}
                    tooltip="Pusht den Task-Zweig und legt einen Pull-Request an. In main ist der Code erst nach „PR mergen“."
                    disabled={!worktreeStatus.has_changes}
                    loading={worktreeBusy}
                    onClick={handleApproveWorktree}
                  />
                </div>
              </div>

              <div className="text-xs text-700">{worktreeStatus.message}</div>
              {!worktreeStatus.has_changes && (
                <Message
                  severity="info"
                  className="w-full"
                  data-testid="worktree-no-changes"
                  text={`„Freigeben (Pull-Request)“ ist gesperrt, weil der Zweig ${worktreeStatus.branch || ''} keine Code-Änderungen gegenüber ${worktreeStatus.base_branch || 'main'} hat (z. B. Spike oder reine Prüfung, Ergebnis steht im KI-Lauf). Dann gibt es nichts zu mergen; der Task kann ohne PR abgeschlossen werden.`}
                />
              )}
              {mergeConflict && (
                <Message
                  severity="warn"
                  className="w-full"
                  text={`${mergeConflict} – „Mit ${worktreeStatus.base_branch || 'main'} abgleichen“ startet Git. Bei Konflikten übernimmt die KI. Danach den PR aktualisieren. Ohne CI gilt der Prüfnachweis für den neuen Stand.`}
                />
              )}

              {/* Test-Stage Previews (Multi-Slot auf dem Worker) */}
              <div className="flex flex-column gap-1">
                <div className="flex align-items-center flex-wrap gap-2">
                  {!previewActiveForTask ? (
                    <>
                      <Button
                        type="button"
                        size="small"
                        outlined
                        icon="pi pi-desktop"
                        label="Auf Test-Stage testen (Preview)"
                        loading={previewBusy}
                        disabled={previewStatus?.supported === false && !previewRunning}
                        tooltip="Baut das Frontend statisch (TW_DUMMY_FLAGS=*) auf einem freien Vorschau-Platz (verdrängt sonst den am längsten ungenutzten)"
                        tooltipOptions={{ position: 'top' }}
                        onClick={() => void handleStartPreview('static')}
                      />
                      <Button
                        type="button"
                        size="small"
                        outlined
                        severity="secondary"
                        icon="pi pi-sliders-h"
                        label="Mit Gerätesimulator testen"
                        loading={previewBusy}
                        disabled={previewStatus?.supported === false && !previewRunning}
                        tooltip="Startet das Frontend zusammen mit dem Gerätesimulator (.kikokon/simulator/*.yml) bzw. der Home-Assistant-Demo-Instanz"
                        tooltipOptions={{ position: 'top' }}
                        onClick={() => void handleStartPreview('device_sim')}
                      />
                      {(previewCapacity?.backend_max ?? 1) > 0 && (
                        <Button
                          type="button"
                          size="small"
                          outlined
                          severity="secondary"
                          icon="pi pi-server"
                          label="Mit Backend testen"
                          loading={previewBusy}
                          disabled={previewStatus?.supported === false && !previewRunning}
                          tooltip="Startet diesen Worktree inkl. isoliertem Backend auf dem Backend-Vorschau-Platz"
                          tooltipOptions={{ position: 'top' }}
                          onClick={() => void handleStartPreview('backend')}
                        />
                      )}
                    </>
                  ) : null}
                  {previewActiveForTask && (
                    <>
                      {previewUrl && (
                        <a
                          href={previewUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="p-button p-button-sm p-button-success no-underline"
                        >
                          Preview öffnen ({previewUrl}) ↗
                        </a>
                      )}
                      <Tag
                        value={
                          previewStatus?.mode === 'backend'
                            ? 'Mit Backend'
                            : previewStatus?.mode === 'device_sim'
                              ? (previewStatus.simulator_kind === 'home_assistant' ? 'Home-Assistant-Demo' : 'Gerätesimulator')
                              : 'Statisch'
                        }
                        severity={previewStatus?.mode === 'backend' || previewStatus?.mode === 'device_sim' ? 'info' : 'success'}
                        className="text-xs"
                      />
                      <Button
                        type="button"
                        size="small"
                        outlined
                        severity="secondary"
                        icon="pi pi-stop-circle"
                        label="Preview stoppen"
                        loading={previewBusy}
                        onClick={handleStopPreview}
                      />
                    </>
                  )}
                  {previewStatus?.message && (
                    <span className="text-xs text-600">{previewStatus.message}</span>
                  )}
                </div>
                {previewCapacity && (
                  <span className="text-xs text-500">
                    Vorschau-Plätze — Statisch: {previewCapacity.static_used}/{previewCapacity.static_max} ({previewCapacity.static_ttl_hours} h) · Backend: {previewCapacity.backend_used}/{previewCapacity.backend_max} ({previewCapacity.backend_ttl_hours} h)
                  </span>
                )}
              </div>

              {worktreeStatus.changed_files.length > 0 && (
                <div className="flex flex-wrap gap-1">
                  {worktreeStatus.changed_files.map((file) => (
                    <Tag
                      key={file}
                      value={file}
                      severity="secondary"
                      className="text-xs font-mono"
                      style={{ overflowWrap: 'anywhere', maxWidth: '100%' }}
                    />
                  ))}
                </div>
              )}

              {worktreeStatus.diff && (
                <pre
                  className="m-0 p-2 border-round surface-900 text-100 text-xs overflow-auto"
                  style={{ maxHeight: '16rem', fontFamily: 'Consolas, monospace' }}
                >
                  {worktreeStatus.diff}
                  {worktreeStatus.diff_truncated ? '\n... (Diff gekürzt)' : ''}
                </pre>
              )}
            </div>
          </div>
        )}

        {/* KI hat ohne Änderung gestoppt: Beschreibung veraltet (NEEDS_REDESIGN) oder gibt es schon (ALREADY_DONE) */}
        {/* Bei der Umsetzung entstandene Folgetasks (Status „To Do“, nicht gestartet) */}
        {result && followupStep && (
          <div className="col-12">
            <Message
              severity="info"
              className="w-full justify-content-start white-space-pre-line"
              text={`📌 ${followupStep.title} – Status „To Do“, nichts davon wird automatisch gestartet:\n${followupStep.detail}`}
            />
          </div>
        )}

        {result && aiStop && (
          <div className="col-12">
            <Message
              severity={aiStop.kind === 'ALREADY_DONE' ? 'info' : 'warn'}
              className="w-full justify-content-start"
              text={`${describeAiStop(aiStop).title} – ${describeAiStop(aiStop).text}`}
            />
          </div>
        )}

        {/* Output area */}
        {result && (
          <div className="col-12 flex flex-column gap-2 mt-2">
            <div className="flex justify-content-between align-items-center gap-2 flex-wrap">
              <span className="text-xs font-semibold text-700">Ergebnis ({result.model})</span>
              <div className="flex flex-wrap align-items-center gap-2 max-w-full">
                <div className="tw-toggle-bar border-1 surface-border border-round overflow-hidden">
                  <Button
                    type="button"
                    label="Vorschau"
                    icon="pi pi-eye"
                    size="small"
                    text={previewMode !== 'markdown'}
                    severity={previewMode === 'markdown' ? 'info' : 'secondary'}
                    className="border-noround py-1 px-2 text-xs"
                    onClick={() => setPreviewMode('markdown')}
                  />
                  <Button
                    type="button"
                    label="Roh-Text"
                    icon="pi pi-code"
                    size="small"
                    text={previewMode !== 'raw'}
                    severity={previewMode === 'raw' ? 'info' : 'secondary'}
                    className="border-noround py-1 px-2 text-xs"
                    onClick={() => setPreviewMode('raw')}
                  />
                </div>
                <Tag severity="success" value="Abgeschlossen" icon="pi pi-check" />
              </div>
            </div>

            {previewMode === 'markdown' ? (
              <div className="border-1 surface-border border-round p-3 bg-white">
                <MarkdownViewer content={result.extractedCode} maxHeight="24rem" />
              </div>
            ) : (
              <textarea
                value={result.extractedCode}
                onChange={(e) => setResult({ ...result, extractedCode: e.target.value })}
                rows={12}
                className="w-full p-3 font-monospace text-xs surface-900 text-purple-300 border-round border-none"
                style={{ fontFamily: 'Consolas, monospace', resize: 'vertical' }}
                spellCheck={false}
              />
            )}
          </div>
        )}
      </div>
    </Dialog>
  );
};
