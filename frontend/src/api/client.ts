import { HEADERS, readStored, STORAGE_KEYS } from '../utils/legacyNames';
import {
  Task,
  CodeSnippet,
  PromptLog,
  TeamPulseFeedback,
  OllamaStatus,
  BuildRun,
  PipelineStatus,
  MainBuildStatus,
  MainBuildRestartResult,
  Project,
  ProjectStage,
  ProjectIn,
  ProjectStageIn,
  StageDeployResult,
  TaskOverlapState,
  OverlapAction,
} from '../types';
import { apiErrorDetailText } from '../utils/apiErrorDetail';
import { attachmentTooLargeMessage, attachmentUploadErrorMessage, noteUploadStatus } from '../utils/attachmentUpload';
import { appFetch, withBase } from '../utils/basePath';
import { blockedRequestText, isForeignAnswer, isHtmlPage, isNginxPage, REQUEST_BLOCKED, unclearServerText } from '../utils/blockedRequest';
import { csrfHeaders } from '../utils/csrf';
import { PROXY_LOGIN_EXPIRED, PROXY_LOGIN_EXPIRED_TEXT, proxyLoginState } from '../utils/proxyLogin';

const API_BASE = '/api/v1';

export class ApiError extends Error {
  status: number;
  detail: string;
  declare readonly code?: string;
  declare readonly data?: Record<string, unknown>;

  constructor(status: number, detail: string, code?: string, data?: Record<string, unknown>) {
    super(`API Fehler (${status}): ${detail}`);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
    if (code !== undefined) this.code = code;
    if (data !== undefined) this.data = data;
  }
}

/**
 * Schreibschutz (7.1): Lehnt der Server einen schreibenden Aufruf mit 401 ab, fragt dieser Handler
 * nach dem Schreib-Passwort. Meldet er Erfolg, wird der Aufruf genau einmal wiederholt.
 */
let authHandler: (() => Promise<boolean>) | null = null;
let sessionExpiredHandler: ((accessDenied?: string) => void) | null = null;

export function setSessionExpiredHandler(handler: ((accessDenied?: string) => void) | null): void {
  sessionExpiredHandler = handler;
}
/**
 * Nur bei Anmeldung über einen Proxy gesetzt (TW-797): Läuft sie ab, antwortet der Proxy mit einer Weiterleitung oder
 * einer HTML-Seite. Die Seite bleibt dann samt Eingaben stehen, statt der Passwort-Anmeldung Platz zu machen.
 */
let proxyExpiredHandler: (() => void) | null = null;

export function setProxyExpiredHandler(handler: (() => void) | null): void {
  proxyExpiredHandler = handler;
}
export function setAuthHandler(handler: (() => Promise<boolean>) | null): void {
  authHandler = handler;
}

async function request<T>(endpoint: string, options: RequestInit = {}, retried = false, csrfRetried = false): Promise<T> {
  const url = `${API_BASE}${endpoint}`;
  const method = (options.method || 'GET').toUpperCase();
  const write = !['GET', 'HEAD', 'OPTIONS', 'TRACE'].includes(method);
  let userHeader: Record<string, string> = {};
  try {
    const saved = readStored(STORAGE_KEYS.currentUser);
    if (saved) {
      const parsed = JSON.parse(saved);
      if (parsed?.username) userHeader[HEADERS.user] = parsed.username;
      if (parsed?.role) userHeader[HEADERS.role] = parsed.role;
    }
    // Persönlicher Token für das KI-Gateway (im Firmenfork setzt ihn der OIDC-Proxy)
    const aiToken = readStored(STORAGE_KEYS.aiGatewayToken);
    if (aiToken) userHeader[HEADERS.aiToken] = aiToken;
    const apiToken = readStored(STORAGE_KEYS.apiToken);
    if (apiToken) {
      userHeader['Authorization'] = `Bearer ${apiToken}`;
    }
  } catch {
    // ignore storage read errors
  }

  const headers = {
    // Datei-Uploads (FormData) bringen ihren eigenen Content-Type mit Trennzeichen mit
    ...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
    ...userHeader,
    ...(write ? csrfHeaders() : {}),
    ...(options.headers || {}),
  };

  const onExpired = sessionExpiredHandler;
  const onProxyExpired = proxyExpiredHandler;
  const throwIfProxyExpired = async () => {
    if (!onProxyExpired || !['signed-out', 'intercepted'].includes(await proxyLoginState())) return;
    onProxyExpired();
    throw new ApiError(401, PROXY_LOGIN_EXPIRED_TEXT, PROXY_LOGIN_EXPIRED);
  };
  let response: Response;
  try {
    response = await appFetch(url, { ...options, headers });
  } catch (err: unknown) {
    if (!(err instanceof Error && err.name === 'AbortError')) await throwIfProxyExpired();
    throw err;
  }
  if (onProxyExpired) {
    const json = (response.headers.get('content-type') || '').includes('json');
    if (response.status === 401 || (!json && response.status !== 204 && response.status < 500)) await throwIfProxyExpired();
  }
  if (!onProxyExpired && response.status === 401 && !write && endpoint !== '/auth/status' && endpoint !== '/health') {
    onExpired?.();
  }
  if (response.status === 401 && write && !retried && authHandler && !endpoint.startsWith('/auth/')) {
    if (await authHandler()) return request<T>(endpoint, options, true, csrfRetried);
  }
  // Manche Filter senden ihre Sperrseite mit HTTP 200
  const blockedPage = response.ok && (response.headers?.get('content-type') || '').includes('html');
  if (!response.ok || blockedPage) {
    const errorText = await response.text();
    if (isForeignAnswer(response.status, errorText)) {
      throw new ApiError(response.status, blockedRequestText(response.status, write), REQUEST_BLOCKED);
    }
    let cleanMsg = errorText.trim();
    let code: string | undefined;
    let parsedData: Record<string, unknown> | undefined;
    if (isNginxPage(cleanMsg)) {
      cleanMsg = unclearServerText(response.status, write);
    } else if (isHtmlPage(cleanMsg)) {
      cleanMsg = 'Interner Server- oder Proxy-Fehler. Details siehe Einstellungen → Fehler- & System-Logs.';
    } else if (cleanMsg.startsWith('{')) {
      try {
        const parsed = JSON.parse(cleanMsg);
        if (parsed && typeof parsed === 'object') parsedData = parsed as Record<string, unknown>;
        if (typeof parsed.code === 'string') code = parsed.code;
        cleanMsg = apiErrorDetailText(parsed.detail) || apiErrorDetailText(parsed.message) || cleanMsg;
      } catch {
        // keep raw text
      }
    }
    if (response.status === 429 && (endpoint === '/auth/login' || endpoint === '/auth/setup')) {
      const seconds = Number(response.headers.get('Retry-After'));
      if (Number.isInteger(seconds) && seconds > 0) {
        cleanMsg = `Zu viele Versuche. Bitte in ${seconds} ${seconds === 1 ? 'Sekunde' : 'Sekunden'} erneut versuchen.`;
      }
    }
    if (!write && response.status === 403 && code === 'proxy_access_denied') onExpired?.(cleanMsg);
    if (write && response.status === 403 && code === 'csrf_failed' && !csrfRetried) {
      await request('/auth/status');
      return request<T>(endpoint, options, retried, true);
    }
    throw new ApiError(response.status, cleanMsg, code, parsedData);
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}

const releasesPath = ({ kind, id }: import('../types').ReleaseOwner) =>
  `/projects/${kind === 'application' ? 'applications/' : ''}${id}/releases`;

function sbomBasePath(kind: 'project' | 'application', ownerId: string): string {
  const id = encodeURIComponent(ownerId);
  return kind === 'application' ? `/projects/applications/${id}` : `/projects/${id}`;
}

export interface WorktreePreviewSlot {
  slug: string;
  branch: string;
  mode: string;
  fe_port: number;
  be_port?: number | null;
  sim_port?: number | null;
  preview_url: string;
  backend_url: string;
  simulator_kind?: string;
  simulator_url?: string;
  simulator_scenarios?: string[];
  dummy_flags?: string;
  created_at?: number | null;
  last_accessed_at?: number | null;
  expires_at?: number | null;
}

export interface WorktreePreviewCapacity {
  static_used: number;
  static_max: number;
  static_ttl_hours: number;
  backend_used: number;
  backend_max: number;
  backend_ttl_hours: number;
}

/** Status der isolierten Worktree-Test-Previews auf dem Worker (Multi-Slot). */
export interface WorktreePreviewStatus {
  supported: boolean;
  success: boolean;
  running: boolean;
  active_for_task: boolean;
  slug: string;
  branch: string;
  mode?: string;
  preview_url: string;
  backend_url: string;
  simulator_kind?: string;
  simulator_url?: string;
  simulator_scenarios?: string[];
  message: string;
  evicted_slugs?: string[];
  slots?: WorktreePreviewSlot[];
  capacity?: WorktreePreviewCapacity | null;
}

export type PreviewShareKind = 'stage' | 'pr';

export interface PreviewShare {
  id: string;
  customer_label: string;
  expires_at: string;
  revoked_at: string | null;
}

function buildScopeQuery(target?: { applicationId?: string; projectId?: string }, branch?: string): string {
  const params = new URLSearchParams();
  if (branch) params.set('branch', branch);
  if (target?.applicationId) params.set('application_id', target.applicationId);
  else if (target?.projectId) params.set('project_id', target.projectId);
  const query = params.toString();
  return query ? `?${query}` : '';
}

export const api = {
  listPreviewShares: (kind: PreviewShareKind, id: string) =>
    request<PreviewShare[]>(`/preview-shares/${kind}/${encodeURIComponent(id)}`),
  createPreviewShare: (
    kind: PreviewShareKind, id: string, data: { customer_label: string; expires_at: string },
  ) => request<PreviewShare & { url: string }>(`/preview-shares/${kind}/${encodeURIComponent(id)}`, {
    method: 'POST', body: JSON.stringify(data),
  }),
  revokePreviewShare: (id: string) =>
    request<{ revoked: boolean; revoked_at: string }>(`/preview-shares/${encodeURIComponent(id)}/revoke`, { method: 'POST' }),
  assignPreviewFeedback: (feedbackId: number, taskId?: string, taskIds?: string[]) =>
    request<{
      feedback_id: number;
      task_id: string;
      task_key: string;
      comment_id: string;
      attachment_id: string | null;
      assigned_task_ids?: string[];
      assigned_task_keys?: string[];
    }>(`/preview-shares/feedback/${feedbackId}/assign`, {
      method: 'POST',
      body: JSON.stringify({
        ...(taskId ? { task_id: taskId } : {}),
        ...(taskIds && taskIds.length > 0 ? { task_ids: taskIds } : {}),
      }),
    }),
  createTaskFromPreviewFeedback: (feedbackId: number, title?: string) =>
    request<{
      feedback_id: number;
      task_id: string;
      task_key: string;
      task_title: string;
      attachment_id: string | null;
    }>(`/preview-shares/feedback/${feedbackId}/create-task`, {
      method: 'POST',
      body: JSON.stringify({ title: title ?? '' }),
    }),
  retryPreviewFeedbackSuggestion: (feedbackId: number) =>
    request<{
      feedback_id: number;
      ai_status: string;
      run_id: string | null;
      reason: string;
    }>(`/preview-shares/feedback/${feedbackId}/suggest`, {
      method: 'POST',
    }),

  // Tasks
  /** TW-341: Projekt- und Anwendungsreleases als Filteroptionen für Board und Liste. */
  getTaskReleaseOptions: () => request<import('../types').TaskReleaseOption[]>('/tasks/release-options'),
  getTasks: (params?: { status?: string; category?: string; search?: string; project_id?: string; application_id?: string; release_id?: string; limit?: number; offset?: number }) => {
    const cleanParams: Record<string, string> = {};
    if (params?.release_id) cleanParams.release_id = params.release_id;
    if (params?.status) cleanParams.status = params.status;
    if (params?.category) cleanParams.category = params.category;
    if (params?.search) cleanParams.search = params.search;
    if (params?.project_id) cleanParams.project_id = params.project_id;
    if (params?.application_id) cleanParams.application_id = params.application_id;
    if (params?.limit !== undefined) cleanParams.limit = String(params.limit);
    if (params?.offset !== undefined) cleanParams.offset = String(params.offset);
    const query = new URLSearchParams(cleanParams).toString();
    return request<Task[]>(`/tasks${query ? `?${query}` : ''}`);
  },
  getTasksPaged: (params?: { status?: string; category?: string; search?: string; project_id?: string; application_id?: string; release_id?: string; limit?: number; offset?: number }) => {
    const cleanParams: Record<string, string> = {};
    if (params?.release_id) cleanParams.release_id = params.release_id;
    if (params?.status) cleanParams.status = params.status;
    if (params?.category) cleanParams.category = params.category;
    if (params?.search) cleanParams.search = params.search;
    if (params?.project_id) cleanParams.project_id = params.project_id;
    if (params?.application_id) cleanParams.application_id = params.application_id;
    if (params?.limit !== undefined) cleanParams.limit = String(params.limit);
    if (params?.offset !== undefined) cleanParams.offset = String(params.offset);
    const query = new URLSearchParams(cleanParams).toString();
    return request<{ total: number; limit: number; offset: number; items: Task[] }>(
      `/tasks/paged${query ? `?${query}` : ''}`
    );
  },
  getTask: (id: string) => request<Task>(`/tasks/${id}`),
  createTask: (data: Partial<Task>) => request<Task>('/tasks', {
    method: 'POST',
    body: JSON.stringify(data),
  }),
  updateTask: (id: string, data: Partial<Task>) => request<Task>(`/tasks/${id}`, {
    method: 'PUT',
    body: JSON.stringify(data),
  }),
  changeDummyPhase: (id: string, action: 'approve' | 'return') =>
    request<Task>(`/tasks/${id}/dummy/${action}`, { method: 'POST' }),
  applyDummySummary: (id: string, text: string, base_description?: string) =>
    request<Task>(`/tasks/${id}/dummy/summary/apply`, {
      method: 'POST',
      body: JSON.stringify(base_description !== undefined ? { text, base_description } : { text }),
    }),
  retryDummySummary: (id: string) =>
    request<Task>(`/tasks/${id}/dummy/summary/retry`, { method: 'POST' }),
  discardDummySummary: (id: string) =>
    request<Task>(`/tasks/${id}/dummy/summary`, { method: 'DELETE' }),
  duplicateTask: (
    id: string,
    data: { target_project_id?: string | null; target_thread_id?: string | null; include_snippets?: boolean; title?: string }
  ) =>
    request<Task>(`/tasks/${id}/duplicate`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  deleteTask: (id: string) => request<{ success: boolean; message: string }>(`/tasks/${id}`, {
    method: 'DELETE',
  }),
  getTaskLinks: (taskId: string) =>
    request<import('../types').TaskLink[]>(`/tasks/${taskId}/links`),
  createTaskLink: (taskId: string, target_task_id: string, link_type: import('../types').TaskLinkType) =>
    request<import('../types').TaskLink>(`/tasks/${taskId}/links`, {
      method: 'POST',
      body: JSON.stringify({ target_task_id, link_type }),
    }),
  deleteTaskLink: (taskId: string, linkId: string) =>
    request<{ success: boolean }>(`/tasks/${taskId}/links/${linkId}`, {
      method: 'DELETE',
    }),
  getTaskFreshness: (taskId: string) =>
    request<import('../types').TaskFreshness>(`/tasks/${taskId}/freshness`),
  getAttachments: (params: { task_id?: string; thread_id?: string; ticket_id?: string }) => {
    const clean: Record<string, string> = {};
    if (params.task_id) clean.task_id = params.task_id;
    if (params.thread_id) clean.thread_id = params.thread_id;
    if (params.ticket_id) clean.ticket_id = params.ticket_id;
    const q = new URLSearchParams(clean).toString();
    return request<import('../types').TaskAttachment[]>(`/tasks/attachments${q ? `?${q}` : ''}`);
  },
  uploadAttachment: async (
    file: File,
    target: { task_id?: string; thread_id?: string; ticket_id?: string }
  ): Promise<import('../types').TaskAttachment> => {
    const tooLarge = attachmentTooLargeMessage(file.size);
    if (tooLarge) throw new Error(tooLarge);
    const formData = new FormData();
    formData.append('file', file, file.name || 'screenshot.png');
    if (target.task_id) formData.append('task_id', target.task_id);
    if (target.thread_id) formData.append('thread_id', target.thread_id);
    if (target.ticket_id) formData.append('ticket_id', target.ticket_id);

    try {
      return await request('/tasks/attachments', { method: 'POST', body: formData });
    } catch (error) {
      // Zu groß bleibt zu groß, auch wenn ein Server davor ablehnt
      const readable = error instanceof ApiError && (error.code !== REQUEST_BLOCKED || error.status === 413)
        ? new Error(attachmentUploadErrorMessage(error.status, error.detail)) : error;
      noteUploadStatus(readable, error instanceof ApiError ? error.status : undefined);
      throw readable;
    }
  },
  deleteAttachment: (attachmentId: string) =>
    request<{ success: boolean }>(`/tasks/attachments/${attachmentId}`, {
      method: 'DELETE',
    }),
  toggleTaskPause: (id: string) => request<{ success: boolean; task_id: string; is_paused: boolean }>(`/tasks/${id}/toggle-pause`, {
    method: 'POST',
  }),
  getBurndownStats: (params?: { project_id?: string; thread_id?: string }) => {
    const cleanParams: Record<string, string> = {};
    if (params?.project_id) cleanParams.project_id = params.project_id;
    if (params?.thread_id) cleanParams.thread_id = params.thread_id;
    const q = new URLSearchParams(cleanParams).toString();
    return request<import('../types').BurndownStats>(`/tasks/burndown/stats${q ? `?${q}` : ''}`);
  },
  syncTaskToForgejo: (taskId: string) =>
    request<Task>(`/tasks/${taskId}/sync-forgejo`, {
      method: 'POST',
    }),

  // Snippets
  addSnippet: (taskId: string, data: { title: string; snippet_type: string; code_content: string }) =>
    request<CodeSnippet>(`/tasks/${taskId}/snippets`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  validateYaml: (code_content: string, snippet_type = 'GENERIC_YAML') =>
    request<{ is_valid: boolean; errors: string[]; parsed_keys: string[] }>('/tasks/validate-yaml', {
      method: 'POST',
      body: JSON.stringify({ code_content, snippet_type }),
    }),

  // AI & Ollama
  getSuperpowersSkills: () =>
    request<import('../types').SuperpowersSkill[]>('/ai/skills'),
  getOllamaStatus: () => request<OllamaStatus>('/ai/status'),
  /** Wartung für ganz KIKokon (TW-826). `withRunning` nennt laufende Arbeit auch ohne Wartung. */
  getMaintenance: (withRunning = false) =>
    request<import('../types').MaintenanceStatus>(`/maintenance${withRunning ? '?running=true' : ''}`),
  beginMaintenance: (reason: string) =>
    request<import('../types').MaintenanceStatus>('/maintenance', { method: 'POST', body: JSON.stringify({ reason }) }),
  endMaintenance: () => request<import('../types').MaintenanceStatus>('/maintenance/end', { method: 'POST', body: '{}' }),
  getWorkerStatus: () => request<import('../types').WorkerStatus>('/ai/worker/status'),
  listWorkers: () => request<import('../types').ManagedWorker[]>('/workers'),
  setupWorkerRepo: (workerId: number, projectId: string) =>
    request<import('../types').WorkerRepoSetup>(`/workers/${workerId}/repos/${projectId}`, {
      method: 'POST', body: '{}',
    }),
  getWorkerRepoSetup: (workerId: number, projectId: string) =>
    request<import('../types').WorkerRepoSetup>(`/workers/${workerId}/repos/${projectId}`),
  orderWorkers: (worker_ids: number[]) => request<import('../types').ManagedWorker[]>('/workers/order', {
    method: 'PUT', body: JSON.stringify({ worker_ids }),
  }),
  saveWorker: (id: number | null, data: Partial<import('../types').WorkerSettingsInput>) =>
    request<import('../types').ManagedWorker>(id === null ? '/workers' : `/workers/${id}`, {
      method: id === null ? 'POST' : 'PATCH', body: JSON.stringify(data),
    }),
  deleteWorker: (id: number) => request<void>(`/workers/${id}`, { method: 'DELETE' }),
  getWorkerScaling: () => request<import('../types').WorkerScalingOverview>('/worker-scaling/overview'),
  setWorkerState: (id: number, operating_state: import('../types').WorkerOperatingState) =>
    request<import('../types').ManagedWorker>(`/workers/${id}/state`, {
      method: 'PUT', body: JSON.stringify({ operating_state }),
    }),
  // TW-571: CLI-Adapter für Worker-Profile (einzige Liste im Backend: config/cli_adapters.py)
  getWorkerAdapters: () => request<import('../types').WorkerAdapter[]>('/ai/worker/adapters'),
  getWorkerQuota: (profileId: string, purpose: string) =>
    request<import('../types').WorkerQuota[]>(
      `/ai/worker/quota?profile_id=${encodeURIComponent(profileId)}&purpose=${encodeURIComponent(purpose)}`,
    ),
  getWorkerModels: (cli: string, refresh = false) =>
    request<import('../types').WorkerModels>(`/ai/worker/models?cli=${encodeURIComponent(cli)}${refresh ? '&refresh=true' : ''}`),
  testWorkerProfile: (profileId: string) =>
    request<{ success: boolean; run_id?: string | null; error?: string | null }>(
      `/ai/worker/profiles/${encodeURIComponent(profileId)}/test`,
      { method: 'POST' }
    ),
  wakeWorker: (waitForOnline = true) =>
    request<import('../types').WorkerActionResult>(`/ai/worker/wake?wait_for_online=${waitForOnline}`, {
      method: 'POST',
    }),
  sleepWorker: () =>
    request<import('../types').WorkerActionResult>('/ai/worker/sleep', {
      method: 'POST',
    }),
  executeWorkerCli: (data: {
    cli: string;
    prompt: string;
    timeout_sec?: number;
    auto_wake?: boolean;
    async_mode?: boolean;
    task_id?: string;
    project_id?: string;
    use_repo_context?: boolean;
    use_isolated_worktree?: boolean;
    agent_skill?: string;
    allow_refinement_skill?: boolean;
    /** TW-513: Kommentare des Tasks als Prompt-Kontext (fehlt → nein). */
    include_comments?: boolean;
  }) =>
    request<{
      success: boolean;
      cli: string;
      model: string;
      output: string;
      duration_ms: number;
      error?: string;
      effective_skill?: string;
      skill_guard_warning?: string;
      run_id?: string | null;
      status?: string | null;
      worktree?: {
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
      };
    }>('/ai/worker/execute', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  /** TW-411: Daten der Dashboard-Statuskarten; ohne Projekt gelten alle Projekte. */
  getDashboardOverview: (projectId?: string | null) =>
    request<import('../types').DashboardOverview>(
      `/dashboard/overview${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`,
    ),
  /** TW-496: Alle Automatikläufe projektübergreifend, mit Last-Sicht und Warteschlange. */
  getAutomationOverview: (
    params: {
      state?: string; kind?: string; project_id?: string; application_id?: string; release_id?: string;
      triggered_by?: string; limit?: number; offset?: number;
    } = {},
  ) => {
    const query = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null && value !== '') query.set(key, String(value));
    });
    const qs = query.toString();
    return request<import('../types').AutomationOverview>(`/automation/overview${qs ? `?${qs}` : ''}`);
  },
  /** Pausieren (nur Release), Fortsetzen oder Abbrechen aus der Übersicht (nur ADMIN). */
  actFromAutomationOverview: (kind: string, runId: string, action: string, haltRef = '') =>
    request<import('../types').AutomationOverviewItem>(`/automation/overview/${kind}/${runId}/action`, {
      method: 'POST',
      body: JSON.stringify({ action, halt_ref: haltRef }),
    }),
  /** Nimmt einen wartenden KI-Lauf aus der Warteschlange (nur ADMIN). */
  cancelQueuedExecution: (runId: string) =>
    request<import('../types').AutomationQueueEntry>(`/automation/overview/queue/${runId}/cancel`, { method: 'POST' }),
  restartOnWorker: (runId: string) =>
    request<{ worker_id: number; head_sha: string }>(`/ai/runs/${runId}/restart-on-worker`, { method: 'POST' }),
  cleanupRetiredWorktree: (id: number, confirmation = '') =>
    request<import('../types').RetiredWorktreeAnswer>(`/ai/worker/worktree/cleanup/${id}`, {
      method: 'POST', body: JSON.stringify({ confirmation }),
    }),
  /** Streicht den Auftrag, ohne den Worker anzusprechen (nur ADMIN). */
  forgetRetiredWorktree: (id: number, confirmation = '') =>
    request<import('../types').RetiredWorktreeAnswer>(`/ai/worker/worktree/cleanup/${id}/forget`, {
      method: 'POST', body: JSON.stringify({ confirmation }),
    }),
  /** Automatiklauf des Tasks (offener, sonst letzter) und ob ein neuer starten kann. */
  getTaskAutomation: (taskId: string) =>
    request<import('../types').AutomationTaskState>(`/automation/tasks/${taskId}`),
  startTaskAutomation: (
    taskId: string,
    data: { profile_id?: string; only_profile?: boolean; instruction?: string; confirm_parallel?: boolean } = {},
  ) =>
    request<import('../types').AutomationRun>(`/automation/tasks/${taskId}/start`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  /** Beantwortet einen Halt des Automatiklaufs. `haltRef` nennt den angezeigten Halt; ein anderer ergibt HTTP 409. */
  actOnAutomationRun: (runId: string, action: string, haltRef = '') =>
    request<import('../types').AutomationRun>(`/automation/runs/${runId}/action`, {
      method: 'POST',
      body: JSON.stringify({ action, halt_ref: haltRef }),
    }),
  /** „Automatiklauf vorbereiten“ am Konzept: Reihenfolge, Ziel-Release, Profil, Freigabepunkte, laufender Lauf. */
  getConceptAutomation: (threadId: string) =>
    request<import('../types').ConceptAutomationPreview>(`/automation/concepts/${threadId}`),
  startConceptAutomation: (
    threadId: string,
    data: { profile_id?: string; only_profile?: boolean; confirm_parallel?: boolean } = {},
  ) =>
    request<import('../types').ConceptAutomationPreview>(`/automation/concepts/${threadId}/start`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  /** Beantwortet einen Halt des Konzept-Laufs; mit `profile` wechselt dabei das Worker-Profil ('' = Route „Umsetzung“). */
  actOnConceptAutomation: (runId: string, action: string, profile?: { profile_id: string; only_profile: boolean }) =>
    request<import('../types').ConceptAutomationPreview>(`/automation/concept-runs/${runId}/action`, {
      method: 'POST',
      body: JSON.stringify({ action, ...(profile ?? {}) }),
    }),
  /** Release-Automatiklauf (TW-349): Reihenfolge, Zustand je Task und aktueller Lauf – nur lesen. */
  getReleaseAutomation: (releaseId: string) =>
    request<import('../types').ReleaseAutomationStatus>(`/automation/releases/${releaseId}`),
  startReleaseAutomation: (
    releaseId: string,
    data: {
      profile_id?: string;
      only_profile?: boolean;
      target_task_id?: string | null;
      merge_rule?: import('../types').ReleaseAutomationMergeRule;
      confirm_parallel?: boolean;
    } = {},
  ) =>
    request<import('../types').ReleaseAutomationStatus>(`/automation/releases/${releaseId}/start`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  /** Anhalten nach dem laufenden Task. */
  pauseReleaseAutomation: (runId: string) =>
    request<import('../types').ReleaseAutomationStatus>(`/automation/release-runs/${runId}/pause`, { method: 'POST' }),
  /** Beantwortet einen Halt; optional mit Profilwechsel und neuer Laufgrenze (target_task_id '' = ganzes Release). */
  actOnReleaseAutomation: (
    runId: string,
    action: string,
    options: { profile_id?: string; only_profile?: boolean; target_task_id?: string; halt_ref?: string } = {},
  ) =>
    request<import('../types').ReleaseAutomationStatus>(`/automation/release-runs/${runId}/action`, {
      method: 'POST',
      body: JSON.stringify({ action, ...options }),
    }),
  /** Beantwortet eine Rückfrage der KI. Nur die erste Antwort zählt; sie startet höchstens einen Folgelauf. */
  answerAgentQuestion: (questionId: string, answer: string) =>
    request<{ question: import('../types').AgentQuestion; followup_run_id?: string | null; note: string }>(
      `/automation/questions/${questionId}/answer`,
      { method: 'POST', body: JSON.stringify({ answer }) },
    ),
  // Anmeldung, Ersteinrichtung, Benutzerkonten und Schreibschutz (7.1 / TW-565 / TW-566)
  getAuthStatus: () => request<import('../types').AuthStatus>('/auth/status'),
  completeInitialSetup: (data: { username: string; password: string; setup_code?: string }) =>
    request<import('../types').AuthStatus>('/auth/setup', { method: 'POST', body: JSON.stringify(data) }),
  login: (data: { username: string; password: string }) =>
    request<import('../types').AuthStatus>('/auth/login', { method: 'POST', body: JSON.stringify(data) }),
  logout: async () => {
    const status = await request<import('../types').AuthStatus>('/auth/logout', { method: 'POST' });
    if (!status.authenticated) sessionExpiredHandler?.();
    return status;
  },
  setWriteProtection: (data: { enabled: boolean }) =>
    request<import('../types').AuthStatus>('/auth/protection', { method: 'POST', body: JSON.stringify(data) }),
  listAccounts: () => request<import('../types').AccountInfo[]>('/auth/accounts'),
  createAccount: (data: {
    username: string;
    password: string;
    role: import('../types').ApiTokenRole;
    display_name?: string;
  }) => request<import('../types').AccountInfo>('/auth/accounts', { method: 'POST', body: JSON.stringify(data) }),
  updateAccount: (
    accountId: number,
    data: { role?: import('../types').ApiTokenRole; is_active?: boolean; display_name?: string; password?: string; proxy_subject?: string },
  ) =>
    request<import('../types').AccountInfo>(`/auth/accounts/${accountId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  listApiTokens: () => request<import('../types').ApiTokenInfo[]>('/auth/tokens'),
  createApiToken: (name: string, role: import('../types').ApiTokenRole = 'DEVELOPER') =>
    request<import('../types').ApiTokenInfo>('/auth/tokens', { method: 'POST', body: JSON.stringify({ name, role }) }),
  revokeApiToken: (tokenId: string) => request<{ success: boolean }>(`/auth/tokens/${tokenId}`, { method: 'DELETE' }),
  // Benachrichtigungen (TW-416): Kanäle, Testnachricht (Hintergrund + Polling), Zustellprotokoll
  listNotificationChannelTypes: () =>
    request<import('../types').NotificationChannelType[]>('/settings/notifications/types'),
  listNotificationChannels: () => request<import('../types').NotificationChannel[]>('/settings/notifications/'),
  createNotificationChannel: (data: import('../types').NotificationChannelInput) =>
    request<import('../types').NotificationChannel>('/settings/notifications/', { method: 'POST', body: JSON.stringify(data) }),
  updateNotificationChannel: (id: string, data: import('../types').NotificationChannelInput) =>
    request<import('../types').NotificationChannel>(`/settings/notifications/${encodeURIComponent(id)}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  deleteNotificationChannel: (id: string) =>
    request<{ success: boolean }>(`/settings/notifications/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  startNotificationTest: (id: string) =>
    request<import('../types').NotificationTestState>(`/settings/notifications/${encodeURIComponent(id)}/test`, { method: 'POST' }),
  getNotificationTest: (id: string) =>
    request<import('../types').NotificationTestState>(`/settings/notifications/${encodeURIComponent(id)}/test`),
  listNotificationDeliveries: (id: string) =>
    request<import('../types').NotificationDeliveryRow[]>(`/settings/notifications/${encodeURIComponent(id)}/deliveries`),
  // Web-Push (TW-417): eigene Geräte des angemeldeten Benutzers
  getWebPushConfig: () => request<import('../types').WebPushConfig>('/settings/notifications/webpush/config'),
  listWebPushDevices: () => request<import('../types').WebPushDevice[]>('/settings/notifications/webpush/devices'),
  subscribeWebPushDevice: (data: import('../types').WebPushSubscribeInput) =>
    request<import('../types').WebPushDevice>('/settings/notifications/webpush/devices', { method: 'POST', body: JSON.stringify(data) }),
  getWebPushDevice: (id: string) =>
    request<import('../types').WebPushDevice>(`/settings/notifications/webpush/devices/${encodeURIComponent(id)}`),
  updateWebPushDevice: (id: string, data: import('../types').WebPushDeviceInput) =>
    request<import('../types').WebPushDevice>(`/settings/notifications/webpush/devices/${encodeURIComponent(id)}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  deleteWebPushDevice: (id: string) =>
    request<{ success: boolean }>(`/settings/notifications/webpush/devices/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  testWebPushDevice: (id: string) =>
    request<import('../types').WebPushDevice>(`/settings/notifications/webpush/devices/${encodeURIComponent(id)}/test`, { method: 'POST' }),
  /** Auslieferung: gemergt, auf Test bestätigt, auf Prod bestätigt – aus Nachweisen. */
  getTaskDelivery: (taskId: string) => request<import('../types').TaskDelivery>(`/tasks/${taskId}/delivery`),
  getTaskOverlap: (taskId: string) => request<TaskOverlapState>(`/tasks/${taskId}/overlap`),
  /** Startet die KI-Analyse der Berührungsfläche (Hintergrund, Warteschlange); ohne Profil gilt die Route aus den Einstellungen. */
  analyzeTaskOverlap: (taskId: string, profile?: string, fixed = false, thenStart = false) => {
    const params = new URLSearchParams();
    if (profile) params.set('profile', profile);
    if (fixed) params.set('fixed', 'true');
    if (thenStart) params.set('then_start', 'true');
    const qs = params.toString();
    return request<TaskOverlapState>(`/tasks/${taskId}/overlap/analyze${qs ? `?${qs}` : ''}`, { method: 'POST' });
  },
  decideTaskOverlap: (taskId: string, action: OverlapAction, task_ids: string[], reason = '') =>
    request<TaskOverlapState>(`/tasks/${taskId}/overlap/decision`, {
      method: 'POST',
      body: JSON.stringify({ action, task_ids, reason }),
    }),
  getTaskWorktree: (taskId: string) =>
    request<{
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
    }>(`/ai/worker/worktree/${taskId}`),
  /** Freigeben: Task-Zweig pushen und Pull-Request auf Forgejo anlegen (noch nicht in main). */
  approveTaskWorktree: async (taskId: string, commit_message?: string, onBuildStart?: (message: string) => void) => {
    const approve = (build_check = '') => request<{
      success: boolean;
      message: string;
      pushed?: boolean;
      waiting_for_ci?: boolean;
      pr_number?: number | null;
      pr_url?: string | null;
      branch?: string;
      base_branch?: string;
      build_check?: string;
    }>(`/ai/worker/worktree/${taskId}/approve`, {
      method: 'POST',
      body: JSON.stringify({ commit_message, build_check }),
    });
    let result = await approve();
    if (result.build_check) onBuildStart?.(result.message);
    while (result.build_check) {
      await new Promise((resolve) => setTimeout(resolve, 5000));
      result = await approve(result.build_check);
    }
    return result;
  },
  getTaskPullRequest: (taskId: string) =>
    request<import('../types').TaskPullRequest>(`/ai/worker/worktree/${taskId}/pr`),
  taskPrPreviewUrl: (taskId: string) => withBase(`${API_BASE}/ai/worker/worktree/${encodeURIComponent(taskId)}/pr/preview`),
  startApexPrPreview: (taskId: string) =>
    request<import('../types').ApexPrPreview>(`/ai/worker/worktree/${taskId}/pr/apex-preview`, { method: 'POST' }),
  getTaskMergeCheck: (taskId: string) =>
    request<import('../types').TaskMergeCheckState>(`/ai/worker/worktree/${taskId}/pr/merge-check`),
  /** Mergt den PR auf Forgejo; danach ist der Task „Geschlossen“ (in main). */
  mergeTaskPullRequest: (
    taskId: string,
    allowPendingCi = false,
    overrideOpts?: {
      overrideStage3?: boolean;
      overrideReason?: string;
      acceptNoEvidence?: boolean;
      noEvidenceReason?: string;
      worktreeConfirmation?: string;
    }
  ) =>
    request<{ success: boolean; message: string; pr_number?: number | null; pr_url?: string | null; worktree_confirmation?: string }>(
      `/ai/worker/worktree/${taskId}/pr/merge${allowPendingCi ? '?allow_pending_ci=true' : ''}`,
      overrideOpts?.overrideStage3 || overrideOpts?.acceptNoEvidence || overrideOpts?.worktreeConfirmation
        ? {
            method: 'POST',
            body: JSON.stringify({
              allow_pending_ci: allowPendingCi,
              override_stage3: Boolean(overrideOpts.overrideStage3),
              override_reason: overrideOpts.overrideReason || '',
              accept_no_evidence: Boolean(overrideOpts.acceptNoEvidence),
              no_evidence_reason: overrideOpts.noEvidenceReason || '',
              worktree_confirmation: overrideOpts.worktreeConfirmation || '',
            }),
          }
        : { method: 'POST' },
    ),
  // KI-Skills pflegen (TW-11)
  listManagedSkills: () => request<import('../types').ManagedSkill[]>('/skills'),
  getSkillLimits: () => request<{ max_instruction_chars: number; min_instruction_chars: number }>('/skills/limits'),
  createSkill: (data: { id: string; name: string; phase: string; instruction: string }) =>
    request<import('../types').ManagedSkill>('/skills', { method: 'POST', body: JSON.stringify(data) }),
  updateSkill: (id: string, data: { name?: string; phase?: string; instruction?: string; is_enabled?: boolean }) =>
    request<import('../types').ManagedSkill>(`/skills/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify(data) }),
  resetSkill: (id: string) =>
    request<import('../types').ManagedSkill>(`/skills/${encodeURIComponent(id)}/reset`, { method: 'POST' }),
  deleteSkill: (id: string) =>
    request<{ success: boolean; tasks_reset: number }>(`/skills/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  importSkill: (data: { markdown: string; filename?: string; phase?: string; overwrite?: boolean }) =>
    request<import('../types').ManagedSkill>('/skills/import', { method: 'POST', body: JSON.stringify(data) }),
  // Backlog-Grooming (TW-165): die KI schlägt vor, jeder Vorschlag wird einzeln entschieden
  listGroomingSessions: (projectId: string) =>
    request<import('../types').GroomingSession[]>(`/grooming/sessions?project_id=${encodeURIComponent(projectId)}`),
  getGroomingSession: (id: string) => request<import('../types').GroomingSession>(`/grooming/sessions/${id}`),
  createGroomingSession: (data: { project_id: string; application_id?: string | null; note?: string }) =>
    request<import('../types').GroomingSession>('/grooming/sessions', { method: 'POST', body: JSON.stringify(data) }),
  postGroomingMessage: (id: string, content: string) =>
    request<import('../types').GroomingSession>(`/grooming/sessions/${id}/messages`, { method: 'POST', body: JSON.stringify({ content }) }),
  decideGroomingSuggestion: (id: string, suggestionId: string, action: 'apply' | 'reject') =>
    request<import('../types').GroomingSession>(`/grooming/sessions/${id}/suggestions/${suggestionId}/${action}`, { method: 'POST' }),
  closeGroomingSession: (id: string) =>
    request<import('../types').GroomingSession>(`/grooming/sessions/${id}/close`, { method: 'POST' }),
  // Prozessdiagramm am Release: Vorschlag der KI (läuft im Hintergrund, übernommen wird nichts von selbst)
  /** TW-418: Bericht und Diagramm eines Releases nachträglich per KI erzeugen (Stand abfragen / starten) */
  getReleaseHistoryArtifacts: (projectId: string, releaseId: string) =>
    request<import('../types').ReleaseHistoryArtifacts>(`/projects/${projectId}/releases/${releaseId}/history-artifacts`),
  generateReleaseHistoryArtifacts: (projectId: string, releaseId: string, overwrite = false) =>
    request<import('../types').ReleaseHistoryArtifacts>(`/projects/${projectId}/releases/${releaseId}/history-artifacts`, {
      method: 'POST',
      body: JSON.stringify({ overwrite }),
    }),
  getApplicationReleaseHistoryArtifacts: (applicationId: string, releaseId: string) =>
    request<import('../types').ReleaseHistoryArtifacts>(
      `/projects/applications/${applicationId}/releases/${releaseId}/history-artifacts`,
    ),
  generateApplicationReleaseHistoryArtifacts: (applicationId: string, releaseId: string, overwrite = false) =>
    request<import('../types').ReleaseHistoryArtifacts>(
      `/projects/applications/${applicationId}/releases/${releaseId}/history-artifacts`,
      { method: 'POST', body: JSON.stringify({ overwrite }) },
    ),
  getReleaseDiagramSuggestion: (projectId: string, releaseId: string) =>
    request<import('../types').DiagramSuggestion>(`/projects/${projectId}/releases/${releaseId}/diagram-suggestion`),
  startReleaseDiagramSuggestion: (projectId: string, releaseId: string) =>
    request<import('../types').DiagramSuggestion>(`/projects/${projectId}/releases/${releaseId}/diagram-suggestion`, { method: 'POST' }),
  discardReleaseDiagramSuggestion: (projectId: string, releaseId: string) =>
    request<import('../types').DiagramSuggestion>(`/projects/${projectId}/releases/${releaseId}/diagram-suggestion`, { method: 'DELETE' }),
  // Whiteboard (TW-108)
  listWhiteboards: (projectId?: string | null) =>
    request<import('../types').Whiteboard[]>(`/whiteboards${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`),
  createWhiteboard: (data: { project_id: string; title: string; release_id?: string | null; thread_id?: string | null }) =>
    request<import('../types').Whiteboard>('/whiteboards', { method: 'POST', body: JSON.stringify(data) }),
  updateWhiteboard: (
    id: string,
    data: { title?: string; release_id?: string | null; thread_id?: string | null; clear_release?: boolean; clear_thread?: boolean },
  ) => request<import('../types').Whiteboard>(`/whiteboards/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  deleteWhiteboard: (id: string) => request<{ success: boolean }>(`/whiteboards/${id}`, { method: 'DELETE' }),
  getWhiteboardScene: (id: string) =>
    request<{ id: string; version: number; scene: import('../utils/whiteboard').WhiteboardScene }>(`/whiteboards/${id}/scene`),
  /** Speichert die Zeichnung als Datei (große Zeichnungen sprengen das Limit gewöhnlicher JSON-Anfragen). */
  saveWhiteboardScene: (id: string, scene: import('../utils/whiteboard').WhiteboardScene, expectedVersion: number) => {
    const form = new FormData();
    form.append('file', new Blob([JSON.stringify(scene)], { type: 'application/json' }), 'scene.json');
    form.append('expected_version', String(expectedVersion));
    return request<import('../types').Whiteboard>(`/whiteboards/${id}/scene`, { method: 'POST', body: form });
  },
  // Brainstorming für Tasks als gespeicherte Sitzungen (TW-96)
  listBrainstormSessions: (projectId?: string) =>
    request<import('../types').BrainstormSessionSummary[]>(
      `/brainstorm/sessions${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`,
    ),
  getBrainstormSession: (id: string) => request<import('../types').BrainstormSession>(`/brainstorm/sessions/${id}`),
  createBrainstormSession: (data: {
    title?: string;
    project_id?: string | null;
    thread_id?: string | null;
    seed?: { user_text: string; assistant_text: string; model?: string; duration_ms?: number };
  }) => request<import('../types').BrainstormSession>('/brainstorm/sessions', { method: 'POST', body: JSON.stringify(data) }),
  updateBrainstormSession: (id: string, data: { title?: string; project_id?: string | null; thread_id?: string | null; is_archived?: boolean }) =>
    request<import('../types').BrainstormSession>(`/brainstorm/sessions/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteBrainstormSession: (id: string) =>
    request<{ success: boolean }>(`/brainstorm/sessions/${id}`, { method: 'DELETE' }),
  /** Neue Eingabe an die KI; die Antwort kommt im Hintergrund, der Stand der Sitzung zeigt sie. */
  postBrainstormTurn: (
    id: string,
    data: { text: string; cli: string; use_repo_context?: boolean; docs?: Array<{ name: string; content: string }>; image_names?: string[] },
  ) => request<import('../types').BrainstormSession>(`/brainstorm/sessions/${id}/turns`, { method: 'POST', body: JSON.stringify(data) }),
  retryBrainstormTurn: (id: string, cli: string, useRepoContext = false) =>
    request<import('../types').BrainstormSession>(
      `/brainstorm/sessions/${id}/retry?cli=${encodeURIComponent(cli)}&use_repo_context=${useRepoContext ? 'true' : 'false'}`,
      { method: 'POST' },
    ),
  cancelBrainstormTurn: (id: string) =>
    request<import('../types').BrainstormSession>(`/brainstorm/sessions/${id}/cancel`, { method: 'POST' }),
  /** Nachweis vor dem Merge bei Repos ohne CI: Stand des Prüflaufs für den aktuellen Pull-Request. */
  getTaskVerify: (taskId: string) =>
    request<import('../types').VerifyEvidence>(`/ai/worker/worktree/${taskId}/verify`),
  /** Startet den Prüflauf (Prüfbefehle des Projekts im Worktree); das Ergebnis kommt per Abfrage. */
  startTaskVerify: (taskId: string) =>
    request<import('../types').VerifyEvidence>(`/ai/worker/worktree/${taskId}/verify`, { method: 'POST' }),
  getRepoHealth: (projectId: string) =>
    request<import('../types').RepoHealth>(`/ai/worker/repo-health?project_id=${encodeURIComponent(projectId)}`),
  /** Lokaler Git-Abgleich in der Warteschlange, bei Konflikten mit KI. */
  syncTaskWorktree: (taskId: string, cli?: 'agy' | 'claude') =>
    request<{ success: boolean; run_id?: string; status?: string; cli: string }>(
      `/ai/worker/worktree/${taskId}/sync${cli ? `?cli=${cli}` : ''}`,
      { method: 'POST' },
    ),
  discardTaskWorktree: (taskId: string) =>
    request<{
      success: boolean;
      message: string;
      branch?: string;
    }>(`/ai/worker/worktree/${taskId}/discard`, {
      method: 'POST',
    }),
  getTaskWorktreePreview: (taskId: string) =>
    request<WorktreePreviewStatus>(`/ai/worker/worktree/${taskId}/preview`),
  startTaskWorktreePreview: (taskId: string, mode?: 'auto' | 'static' | 'backend' | 'device_sim') =>
    request<WorktreePreviewStatus>(
      `/ai/worker/worktree/${taskId}/preview${mode ? `?mode=${encodeURIComponent(mode)}` : ''}`,
      {
        method: 'POST',
      },
    ),
  stopTaskWorktreePreview: (taskId: string) =>
    request<WorktreePreviewStatus>(`/ai/worker/worktree/${taskId}/preview/stop`, {
      method: 'POST',
    }),
  extractDocumentText: async (
    file: File
  ): Promise<{ filename: string; content: string; chars: number; truncated: boolean }> => {
    const formData = new FormData();
    formData.append('file', file, file.name || 'dokument.txt');

    try {
      return await request('/ai/extract-document', { method: 'POST', body: formData });
    } catch (error) {
      if (error instanceof ApiError) throw new Error(`Dokument-Upload fehlgeschlagen (${error.status}): ${error.detail}`);
      throw error;
    }
  },
  helpChat: (data: {
    message: string;
    username: string;
    model_target: string;
    current_route?: string;
    current_page_title?: string;
    current_dialog?: string;
    history?: Array<{ role: 'user' | 'assistant'; text: string }>;
    images?: Array<{ name: string; data_url: string }>;
  }) =>
    request<{ reply: string; model: string; duration_ms: number; project_name: string }>('/ai/help-chat', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  generateYamlWithAi: (data: { task_id?: string; instruction: string; snippet_type: string; device_context?: string }) =>
    request<{
      log_id: string;
      model: string;
      raw_response: string;
      extracted_yaml: string;
      is_valid_yaml: boolean;
      validation_errors: string[];
      duration_ms: number;
    }>('/ai/generate-yaml', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  getPromptLogs: (params?: string | { task_id?: string; project_id?: string }) => {
    const clean: Record<string, string> = {};
    if (typeof params === 'string' && params) {
      clean.task_id = params;
    } else if (params && typeof params === 'object') {
      if (params.task_id) clean.task_id = params.task_id;
      if (params.project_id) clean.project_id = params.project_id;
    }
    const qs = new URLSearchParams(clean).toString();
    return request<PromptLog[]>(`/ai/prompts${qs ? `?${qs}` : ''}`);
  },
  searchPromptLogs: (params?: { q?: string; purpose?: string; model_name?: string; project_id?: string; sort_by?: string; sort_order?: 'asc' | 'desc'; limit?: number; offset?: number }) => {
    const clean: Record<string, string> = {};
    if (params?.q) clean.q = params.q;
    if (params?.purpose) clean.purpose = params.purpose;
    if (params?.model_name) clean.model_name = params.model_name;
    if (params?.project_id) clean.project_id = params.project_id;
    if (params?.sort_by) clean.sort_by = params.sort_by;
    if (params?.sort_order) clean.sort_order = params.sort_order;
    if (params?.limit !== undefined) clean.limit = String(params.limit);
    if (params?.offset !== undefined) clean.offset = String(params.offset);
    const qs = new URLSearchParams(clean).toString();
    return request<import('../types').PromptLogPagedResponse>(`/ai/prompts/search${qs ? `?${qs}` : ''}`);
  },
  getPromptLogDetail: (promptId: string) =>
    request<PromptLog>(`/ai/prompts/${promptId}`),
  cleanupOldPromptLogs: () =>
    request<{ deleted_count: number; retention_days: number }>('/ai/prompts/cleanup', {
      method: 'POST',
    }),
  getExecutionRuns: (params?: string | { task_id?: string; project_id?: string; open_incidents?: boolean }) => {
    const clean: Record<string, string> = {};
    if (typeof params === 'string' && params) {
      clean.task_id = params;
    } else if (params && typeof params === 'object') {
      if (params.task_id) clean.task_id = params.task_id;
      if (params.project_id) clean.project_id = params.project_id;
      if (params.open_incidents) clean.open_incidents = 'true';
    }
    const qs = new URLSearchParams(clean).toString();
    return request<import('../types').AgentExecutionRun[]>(`/ai/runs${qs ? `?${qs}` : ''}`);
  },
  getIncidentTasks: (projectId?: string) =>
    request<{ id: string; label: string }[]>(`/ai/incidents/tasks${projectId ? `?project_id=${projectId}` : ''}`),
  getIncidents: (params: { task_id?: string; release_id?: string; project_id?: string; open_only: boolean; offset: number; limit: number }) => {
    const query = new URLSearchParams({
      open_only: String(params.open_only),
      offset: String(params.offset),
      limit: String(params.limit),
    });
    if (params.task_id) query.set('task_id', params.task_id);
    if (params.release_id) query.set('release_id', params.release_id);
    if (params.project_id) query.set('project_id', params.project_id);
    return request<{ items: import('../types').IncidentListItem[]; total: number }>(`/ai/incidents?${query}`);
  },
  acknowledgeIncidents: (runIds: string[]) =>
    request<{ acknowledged: number }>('/ai/incidents/acknowledge', {
      method: 'POST',
      body: JSON.stringify({ run_ids: runIds }),
    }),
  getExecutionRun: (runId: string) =>
    request<import('../types').AgentExecutionRun>(`/ai/runs/${runId}`),
  cancelExecutionRun: (runId: string) =>
    request<import('../types').AgentRunCancelResponse>(`/ai/runs/${runId}/cancel`, { method: 'POST' }),
  /** Zwischenfälle eines Laufs als gesehen bestätigen; ein daran haltender Automatiklauf geht weiter (TW-507). */
  acknowledgeRunIncidents: (runId: string) =>
    request<import('../types').AgentExecutionRun>(`/ai/runs/${runId}/incidents/acknowledge`, { method: 'POST' }),
  createIncidentFollowup: (runId: string, data: { title: string; description: string; task_kind?: Task['task_kind'] }) =>
    request<{ task_id: string; task_key: string; title: string }>(`/ai/runs/${runId}/incidents/followup`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  getProjectAiUsage: (projectId: string) =>
    request<import('../types').ProjectAiUsage>(`/ai/projects/${projectId}/usage`),
  /** Startet einen Audit im Hintergrund; den Stand liefert getClaudeAudit (TW-828). */
  runClaudeAudit: (data: {
    target_name: string; code_content: string; context_description?: string; files?: string[]; task_id?: string; project_id?: string;
    preferred_cli?: string;
  }) =>
    request<import('../types').ClaudeAuditResult>('/ai/claude-audit', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  getClaudeAudit: (runId: string) => request<import('../types').ClaudeAuditResult>(`/ai/claude-audit/${runId}`),

  // Team Pulse
  getPulseSummary: () => request<{
    total_entries: number;
    average_friction: number;
    role_distribution: Record<string, number>;
    category_distribution: Record<string, number>;
    recent_entries: TeamPulseFeedback[];
  }>('/pulse/summary'),
  submitPulseFeedback: (data: { submitter_role: string; friction_score: number; category: string; feedback_notes: string }) =>
    request<TeamPulseFeedback>('/pulse', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  // Health & Instance
  getHealth: () => request<{
    status: string;
    service: string;
    profile?: 'entwicklung' | 'heimserver' | 'organisation';
    stage?: 'test' | 'staging' | 'produktion';
    instance_mode?: string;
    gemini_configured?: boolean;
    /** Zeitzone der Instanz (TIME_ZONE im Backend, TW-223). */
    time_zone?: string;
  }>('/health'),

  // CI/CD & Deployment
  // Ohne Ziel: Builds der laufenden KIKokon-Instanz; sonst nach Anwendung/Projekt abgegrenzt.
  getPipelineStatus: (target?: { applicationId?: string; projectId?: string }) =>
    request<PipelineStatus>(`/cicd/status${buildScopeQuery(target)}`),
  getMainBuildStatus: (target?: { applicationId?: string; projectId?: string }) =>
    request<MainBuildStatus>(`/cicd/main-status${buildScopeQuery(target)}`),
  getStagingVersion: (target?: { applicationId?: string; projectId?: string }) =>
    request<import('../types').StageVersion>(`/cicd/staging-version${buildScopeQuery(target)}`),
  restartMainBuild: (target?: { applicationId?: string; projectId?: string }) =>
    request<MainBuildRestartResult>('/cicd/main-build/restart', {
      method: 'POST',
      body: JSON.stringify({
        application_id: target?.applicationId ?? null,
        project_id: target?.projectId ?? null,
      }),
    }),
  getBuildRuns: (branch?: string, target?: { applicationId?: string; projectId?: string }) =>
    request<BuildRun[]>(`/cicd/builds${buildScopeQuery(target, branch)}`),
  triggerDeploy: () =>
    request<{ success: boolean; message: string; status_code?: number }>('/cicd/deploy', {
      method: 'POST',
    }),

  // Projects & Stages
  getProjects: (params?: { search?: string; status?: string; portfolio_prio?: string; limit?: number; offset?: number }) => {
    const cleanParams: Record<string, string> = {};
    if (params?.search) cleanParams.search = params.search;
    if (params?.status) cleanParams.status = params.status;
    if (params?.portfolio_prio) cleanParams.portfolio_prio = params.portfolio_prio;
    if (params?.limit !== undefined) cleanParams.limit = String(params.limit);
    if (params?.offset !== undefined) cleanParams.offset = String(params.offset);
    const query = new URLSearchParams(cleanParams).toString();
    return request<Project[]>(`/projects/${query ? `?${query}` : ''}`);
  },
  getProjectsPaged: (params?: { search?: string; status?: string; portfolio_prio?: string; limit?: number; offset?: number }) => {
    const cleanParams: Record<string, string> = {};
    if (params?.search) cleanParams.search = params.search;
    if (params?.status) cleanParams.status = params.status;
    if (params?.portfolio_prio) cleanParams.portfolio_prio = params.portfolio_prio;
    if (params?.limit !== undefined) cleanParams.limit = String(params.limit);
    if (params?.offset !== undefined) cleanParams.offset = String(params.offset);
    const query = new URLSearchParams(cleanParams).toString();
    return request<{ total: number; limit: number; offset: number; items: Project[] }>(
      `/projects/paged${query ? `?${query}` : ''}`
    );
  },
  getProject: (id: string) => request<Project>(`/projects/${id}`),
  createProject: (data: ProjectIn) => request<Project>('/projects/', {
    method: 'POST',
    body: JSON.stringify(data),
  }),
  updateProject: (id: string, data: ProjectIn) => request<Project>(`/projects/${id}`, {
    method: 'PUT',
    body: JSON.stringify(data),
  }),
  deleteProject: (id: string) => request<{ success?: boolean; error?: string }>(`/projects/${id}`, {
    method: 'DELETE',
  }),
  toggleProjectPause: (projectId: string) => request<{ success: boolean; project_id: string; is_paused: boolean }>(`/projects/${projectId}/toggle-pause`, {
    method: 'POST',
  }),
  toggleThreadPause: (projectId: string, threadId: string) => request<{ success: boolean; thread_id: string; is_paused: boolean }>(`/projects/${projectId}/threads/${threadId}/toggle-pause`, {
    method: 'POST',
  }),
  reapproveBudget: (projectId: string, addSp = 25) =>
    request<{ success: boolean; new_budget_sp: number; message: string }>(
      `/projects/${projectId}/reapprove-budget?add_sp=${addSp}`,
      { method: 'POST' }
    ),
  chatIntake: (data: { customer_name: string; user_message: string }) =>
    request<import('../types').IntakeChatResponse>('/projects/intake/chat', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  convertIntakeToProject: (data: import('../types').ConvertIntakeRequest) =>
    request<import('../types').Project>('/projects/intake/convert', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  addStage: (projectId: string, data: ProjectStageIn) =>
    request<ProjectStage>(`/projects/${projectId}/stages/`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateStage: (projectId: string, stageId: string, data: ProjectStageIn) =>
    request<ProjectStage>(`/projects/${projectId}/stages/${stageId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  deleteStage: (projectId: string, stageId: string) =>
    request<{ success: boolean }>(`/projects/${projectId}/stages/${stageId}`, {
      method: 'DELETE',
    }),
  deployToStage: (projectId: string, stageId: string) =>
    request<StageDeployResult>(`/projects/${projectId}/stages/${stageId}/deploy`, {
      method: 'POST',
    }),

  // Releaseplan (PO Release-Pakete & User-Bericht)
  getProjectReleases: (projectId: string) =>
    request<import('../types').ProjectRelease[]>(`/projects/${projectId}/releases/`),
  createProjectRelease: (
    projectId: string,
    data: import('../types').ProjectReleaseIn
  ) =>
    request<import('../types').ProjectRelease>(`/projects/${projectId}/releases/`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  /** Vorschläge für das genannte Release; es zählt dabei selbst nicht mit. */
  getReleaseSemverPreview: (owner: import('../types').ReleaseOwner, releaseId: string, stageId?: string) =>
    request<import('../types').ReleaseSemverPreview>(
      `${releasesPath(owner)}/semver-preview?release_id=${encodeURIComponent(releaseId)}${stageId ? `&stage_id=${encodeURIComponent(stageId)}` : ''}`
    ),
  assignReleaseVersion: (
    owner: import('../types').ReleaseOwner,
    releaseId: string,
    data: { bump_type?: 'MAJOR' | 'MINOR' | 'PATCH'; custom_version?: string }
  ) =>
    request<import('../types').ProjectRelease>(`${releasesPath(owner)}/${releaseId}/assign-version`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateProjectRelease: (
    projectId: string,
    releaseId: string,
    data: import('../types').ProjectReleaseUpdateIn
  ) =>
    request<import('../types').ProjectRelease>(`/projects/${projectId}/releases/${releaseId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  deleteProjectRelease: (projectId: string, releaseId: string) =>
    request<{ success: boolean }>(`/projects/${projectId}/releases/${releaseId}`, {
      method: 'DELETE',
    }),
  saveReleaseOrder: (projectId: string, releaseId: string, data: import('../types').ReleaseOrderIn) =>
    request<import('../types').ProjectRelease>(`/projects/${projectId}/releases/${releaseId}/order`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  assignReleaseTasks: (
    projectId: string,
    releaseId: string,
    taskIds: string[],
    mode: import('../types').ReleaseAssignMode
  ) =>
    request<import('../types').ReleaseAssignTasksResult>(`/projects/${projectId}/releases/${releaseId}/tasks`, {
      method: 'POST',
      body: JSON.stringify({ task_ids: taskIds, mode }),
    }),
  generateReleaseNotesDraft: (projectId: string, releaseId: string) =>
    request<import('../types').ProjectRelease>(
      `/projects/${projectId}/releases/${releaseId}/release-notes-draft`,
      { method: 'POST' }
    ),
  /** Dringende Änderung: Vorschau für Vorziehen oder Release-Schnitt (ändert nichts). */
  previewUrgentChange: (projectId: string, releaseId: string, taskId: string) =>
    request<import('../types').UrgentChangePreview>(`/projects/${projectId}/releases/${releaseId}/urgent?task_id=${taskId}`),
  /** Führt Vorziehen (ADVANCE) oder Schnitt (CUT) nach Bestätigung aus. */
  applyUrgentChange: (
    projectId: string,
    releaseId: string,
    data: { task_id: string; action: 'ADVANCE' | 'CUT'; version?: string; title?: string },
  ) =>
    request<{ action: string; new_release_id: string; new_version: string; release_order: number; new_order: number }>(
      `/projects/${projectId}/releases/${releaseId}/urgent`,
      { method: 'POST', body: JSON.stringify(data) },
    ),
  previewApplicationUrgentChange: (applicationId: string, releaseId: string, taskId: string) =>
    request<import('../types').UrgentChangePreview>(`/projects/applications/${applicationId}/releases/${releaseId}/urgent?task_id=${taskId}`),
  applyApplicationUrgentChange: (
    applicationId: string,
    releaseId: string,
    data: { task_id: string; action: 'ADVANCE' | 'CUT'; version?: string; title?: string },
  ) =>
    request<{ action: string; new_release_id: string; new_version: string; release_order: number; new_order: number }>(
      `/projects/applications/${applicationId}/releases/${releaseId}/urgent`,
      { method: 'POST', body: JSON.stringify(data) },
    ),
  // Planungssitzung (TH-30): Auswahl, KI-Dialog, Vorschlag, Bestätigung
  listPlanningSessions: (projectId: string, status?: string) =>
    request<import('../types').PlanningSession[]>(
      `/projects/${projectId}/planning-sessions${status ? `?status=${status}` : ''}`,
    ),
  createPlanningSession: (projectId: string, data: { statuses?: string[]; tql_query?: string; task_ids?: string[] }) =>
    request<import('../types').PlanningSession>(`/projects/${projectId}/planning-sessions`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  getPlanningSession: (projectId: string, sessionId: string) =>
    request<import('../types').PlanningSession>(`/projects/${projectId}/planning-sessions/${sessionId}`),
  sendPlanningMessage: (projectId: string, sessionId: string, content: string) =>
    request<import('../types').PlanningSession>(`/projects/${projectId}/planning-sessions/${sessionId}/messages`, {
      method: 'POST',
      body: JSON.stringify({ content }),
    }),
  savePlanningProposal: (projectId: string, sessionId: string, proposal: import('../types').PlanningProposal) =>
    request<import('../types').PlanningSession>(`/projects/${projectId}/planning-sessions/${sessionId}/proposal`, {
      method: 'PUT',
      body: JSON.stringify({ proposal }),
    }),
  confirmPlanningSession: (projectId: string, sessionId: string) =>
    request<import('../types').PlanningSession>(`/projects/${projectId}/planning-sessions/${sessionId}/confirm`, {
      method: 'POST',
    }),
  cancelPlanningSession: (projectId: string, sessionId: string) =>
    request<import('../types').PlanningSession>(`/projects/${projectId}/planning-sessions/${sessionId}/cancel`, {
      method: 'POST',
    }),
  /** Hotfix vom Prod-Stand: Vorschau (Basis-Release, Version, Zweig). Legt nichts an. */
  previewHotfixRelease: (projectId: string) =>
    request<import('../types').HotfixPreview>(`/projects/${projectId}/hotfix-release`),
  /** Legt das Hotfix-Release an; Forgejo zweigt hotfix/x.y.z vom Prod-Commit ab. */
  createHotfixRelease: (projectId: string, data: { version?: string; title?: string; prod_commit_sha?: string; use_running_commit?: boolean }) =>
    request<import('../types').ProjectRelease>(`/projects/${projectId}/hotfix-release`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  /** Lage vor Merge und Promote: PR-Stand je Task, „Merge freigeben“, erlaubte Stages mit Grund (nur lesend). */
  getReleaseGate: (projectId: string, releaseId: string) =>
    request<import('../types').ReleaseGate>(`/projects/${projectId}/releases/${releaseId}/gate`),
  approveLinkedTaskPr: (
    taskId: string,
    approval: { release_id: string; pr_number: number; head_sha: string; base: string },
    user: Pick<import('../types').TeamUser, 'username' | 'role'>,
  ) =>
    request<{ message: string }>(`/tasks/${taskId}/pr/approve`, {
      method: 'POST',
      headers: { [HEADERS.user]: user.username, [HEADERS.role]: user.role },
      body: JSON.stringify(approval),
    }),
  /** Rückführung eines Hotfix nach main: Stand von Forgejo lesen bzw. den Pull-Request erneut anlegen. Mergt nie. */
  /** TW-176: Ob Prod auf dieses frühere Release zurück könnte (Image, Migrationen dazwischen). Ändert nichts. */
  getReleaseRollback: (projectId: string, releaseId: string) =>
    request<import('../types').RollbackPreview>(`/projects/${projectId}/releases/${releaseId}/rollback`),
  rollbackRelease: (projectId: string, releaseId: string, acknowledge: boolean) =>
    request<{ success: boolean; message: string; release_version: string; target_commit: string }>(
      `/projects/${projectId}/releases/${releaseId}/rollback`,
      { method: 'POST', body: JSON.stringify({ acknowledge }) },
    ),
  refreshReleaseBackmerge: (projectId: string, releaseId: string) =>
    request<import('../types').ProjectRelease>(`/projects/${projectId}/releases/${releaseId}/backmerge`, { method: 'POST' }),
  /** Gibt die approbierten Pull-Requests des aktiven Releases zum Merge frei. */
  mergeRelease: (projectId: string, releaseId: string) =>
    request<import('../types').ReleaseMergeResult>(`/projects/${projectId}/releases/${releaseId}/merge`, {
      method: 'POST',
    }),
  deployReleaseToStage: (
    projectId: string,
    releaseId: string,
    stageId: string,
    markTasksDone = false,
    options?: string | { deployedImage?: string; closeTasks?: boolean; withoutVersion?: boolean }
  ) => {
    const deployedImage = typeof options === 'string' ? options : options?.deployedImage;
    const closeTasks = typeof options === 'object' ? Boolean(options?.closeTasks) : false;
    return request<import('../types').ReleaseDeployResult>(
      `/projects/${projectId}/releases/${releaseId}/deploy`,
      {
        method: 'POST',
        body: JSON.stringify({
          stage_id: stageId,
          mark_tasks_done: markTasksDone,
          close_tasks: closeTasks,
          ...(deployedImage ? { deployed_image: deployedImage } : {}),
          ...(typeof options === 'object' && options.withoutVersion ? { without_version: true } : {}),
        }),
      }
    );
  },
  syncProjectWithForgejo: (projectId: string) =>
    request<import('../types').ProjectForgejoSyncResult>(`/projects/${projectId}/sync-forgejo`, {
      method: 'POST',
    }),
  getProjectCodeMap: (projectId: string) =>
    request<import('../types').ProjectCodeMap>(`/projects/${projectId}/code-map`),
  scanProjectCodeMap: (projectId: string, autoWake = false) =>
    request<import('../types').ProjectCodeMap>(
      `/projects/${projectId}/code-map/scan${autoWake ? '?auto_wake=true' : ''}`,
      { method: 'POST' }
    ),

  // Anwendungskatalog / Service-Inventar (TH-12 / TW-38, TW-39)
  getApplications: (params?: { lifecycle_status?: string; service_type?: string; q?: string }) => {
    const clean: Record<string, string> = {};
    if (params?.lifecycle_status) clean.lifecycle_status = params.lifecycle_status;
    if (params?.service_type) clean.service_type = params.service_type;
    if (params?.q) clean.q = params.q;
    const qs = new URLSearchParams(clean).toString();
    return request<import('../types').Application[]>(`/projects/applications/${qs ? `?${qs}` : ''}`);
  },
  /** Ziele zu einem Kurzlink wie TW-123 oder KASSE/DRAFT-13; leer = unbekannt. */
  resolveShortLink: (key: string) =>
    request<import('../types').ShortLinkHit[]>(`/short-links/resolve?key=${encodeURIComponent(key)}`),
  getApplication: (id: string) =>
    request<import('../types').Application>(`/projects/applications/${id}`),
  startEapScan: (id: string) =>
    request<import('../types').EapScan>(`/projects/applications/${id}/eap-scan`, { method: 'POST' }),
  getEapScan: (id: string) =>
    request<import('../types').EapScan>(`/projects/applications/${id}/eap-scan`),
  createApplication: (data: import('../types').ApplicationIn) =>
    request<import('../types').Application>('/projects/applications/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateApplication: (id: string, data: Partial<import('../types').ApplicationIn>) =>
    request<import('../types').Application>(`/projects/applications/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  getApplicationDependencies: (id: string) =>
    request<import('../types').ApplicationDependenciesResponse>(`/projects/applications/${id}/dependencies`),
  /** Alle Abhängigkeiten des Katalogs (für die Abhängigkeitskarte) */
  getAllApplicationDependencies: () =>
    request<import('../types').ApplicationDependency[]>('/projects/applications/dependencies'),
  createApplicationDependency: (data: import('../types').ApplicationDependencyIn) =>
    request<import('../types').ApplicationDependency>('/projects/applications/dependencies', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  setApplicationDependencyStatus: (id: string, status: import('../types').ApplicationDependencyStatus) =>
    request<import('../types').ApplicationDependency>(`/projects/applications/dependencies/${id}`, {
      method: 'PATCH',
      body: JSON.stringify({ status }),
    }),
  getProjectApplicationLinks: (projectId: string) =>
    request<import('../types').ProjectApplicationLink[]>(`/projects/applications/project-links/${projectId}`),
  setProjectApplicationLinks: (
    projectId: string,
    data: { application_ids: string[]; primary_id: string | null }
  ) =>
    request<import('../types').ProjectApplicationLink[]>(`/projects/applications/project-links/${projectId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  importInventoryMarkdown: (markdown_text: string, dry_run = false) =>
    request<import('../types').InventoryMarkdownImportResult>('/projects/applications/import-markdown', {
      method: 'POST',
      body: JSON.stringify({ markdown_text, dry_run }),
    }),
  syncForgejoInventory: (params?: { git_url?: string; file_path?: string; dry_run?: boolean }) =>
    request<import('../types').ForgejoInventorySyncResult>('/projects/applications/sync-forgejo-inventory', {
      method: 'POST',
      body: JSON.stringify({
        git_url: params?.git_url,
        file_path: params?.file_path,
        dry_run: params?.dry_run ?? false,
      }),
    }),
  getApplicationStages: (applicationId: string) =>
    request<ProjectStage[]>(`/projects/applications/${applicationId}/stages`),
  createApplicationStage: (applicationId: string, data: ProjectStageIn) =>
    request<ProjectStage>(`/projects/applications/${applicationId}/stages`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateApplicationStage: (applicationId: string, stageId: string, data: ProjectStageIn) =>
    request<ProjectStage>(`/projects/applications/${applicationId}/stages/${stageId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  // APEX-Stages (TW-177): Zugangsdaten nur schreiben, nie lesen
  getApexStage: (stageId: string) => request<import('../types').ApexStageStatus>(`/apex/stages/${stageId}`),
  setApexCredentials: (
    stageId: string,
    data: { dbPassword?: string; walletPassword?: string; wallet?: File | null; testUser?: string; testPassword?: string },
  ) => {
    const form = new FormData();
    if (data.testUser) form.append('test_user', data.testUser);
    if (data.testPassword) form.append('test_password', data.testPassword);
    if (data.dbPassword) form.append('db_password', data.dbPassword);
    if (data.walletPassword) form.append('wallet_password', data.walletPassword);
    if (data.wallet) form.append('wallet', data.wallet, data.wallet.name);
    return request<import('../types').ApexStageStatus>(`/apex/stages/${stageId}/credentials`, { method: 'POST', body: form });
  },
  pingApexStage: (stageId: string) =>
    request<import('../types').ApexJob>(`/apex/stages/${stageId}/ping`, { method: 'POST' }),
  smokeApexStage: (stageId: string) =>
    request<import('../types').ApexJob>(`/apex/stages/${stageId}/smoke`, { method: 'POST' }),
  prepareApexSchema: (stageId: string) =>
    request<import('../types').ApexJob>(`/apex/stages/${stageId}/prepare-schema`, { method: 'POST' }),
  runApexDbScripts: (stageId: string) =>
    request<import('../types').ApexJob>(`/apex/stages/${stageId}/dbscripts`, { method: 'POST', body: JSON.stringify({}) }),
  exportApexStage: (stageId: string) =>
    request<import('../types').ApexJob>(`/apex/stages/${stageId}/export`, { method: 'POST' }),
  getApexJob: (jobId: string) => request<import('../types').ApexJob>(`/apex/jobs/${jobId}`),
  deleteApexCredentials: (stageId: string) =>
    request<import('../types').ApexStageStatus>(`/apex/stages/${stageId}/credentials`, { method: 'DELETE' }),
  // Container-Stages (TW-205): Secrets nur schreiben, nie lesen
  getContainerStage: (stageId: string) => request<import('../types').ContainerStageStatus>(`/container/stages/${stageId}`),
  updateContainerStage: (stageId: string, data: import('../types').ContainerStageConfigIn) =>
    request<import('../types').ContainerStageStatus>(`/container/stages/${stageId}`, { method: 'PUT', body: JSON.stringify(data) }),
  setContainerSecrets: (
    stageId: string,
    data: {
      privateKey?: string; dbPassword?: string; migrationPassword?: string; secretEnvName?: string; secretEnvValue?: string;
      wallet?: File | null; registryToken?: string; smokeUser?: string; smokePassword?: string; smokeClear?: boolean;
    },
  ) => {
    const form = new FormData();
    if (data.registryToken) form.append('registry_token', data.registryToken);
    if (data.smokeUser) form.append('smoke_user', data.smokeUser);
    if (data.smokePassword) form.append('smoke_password', data.smokePassword);
    if (data.smokeClear) form.append('smoke_clear', 'true');
    if (data.privateKey) form.append('private_key', data.privateKey);
    if (data.dbPassword) form.append('db_password', data.dbPassword);
    if (data.migrationPassword) form.append('migration_password', data.migrationPassword);
    if (data.secretEnvName) {
      form.append('secret_env_name', data.secretEnvName);
      form.append('secret_env_value', data.secretEnvValue ?? '');
    }
    if (data.wallet) form.append('wallet', data.wallet, data.wallet.name);
    return request<import('../types').ContainerStageStatus>(`/container/stages/${stageId}/secrets`, { method: 'POST', body: form });
  },
  deleteContainerSecrets: (stageId: string) =>
    request<import('../types').ContainerStageStatus>(`/container/stages/${stageId}/secrets`, { method: 'DELETE' }),
  checkContainerStage: (stageId: string) =>
    request<import('../types').ContainerJob>(`/container/stages/${stageId}/check`, { method: 'POST' }),
  rollbackContainerStage: (stageId: string) =>
    request<import('../types').ContainerJob>(`/container/stages/${stageId}/rollback`, { method: 'POST' }),
  getContainerJob: (jobId: string, screenshot = false) =>
    request<import('../types').ContainerJob>(`/container/jobs/${jobId}${screenshot ? '?screenshot=true' : ''}`),
  deployApplicationStage: (applicationId: string, stageId: string) =>
    request<StageDeployResult>(`/projects/applications/${applicationId}/stages/${stageId}/deploy`, {
      method: 'POST',
    }),
  getApplicationReleases: (applicationId: string) =>
    request<import('../types').ProjectRelease[]>(`/projects/applications/${applicationId}/releases`),
  createApplicationRelease: (applicationId: string, data: import('../types').ApplicationReleaseIn) =>
    request<import('../types').ProjectRelease>(`/projects/applications/${applicationId}/releases`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateApplicationRelease: (applicationId: string, releaseId: string, data: import('../types').ProjectReleaseUpdateIn) =>
    request<import('../types').ProjectRelease>(`/projects/applications/${applicationId}/releases/${releaseId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  deleteApplicationRelease: (applicationId: string, releaseId: string) =>
    request<{ success: boolean }>(`/projects/applications/${applicationId}/releases/${releaseId}`, {
      method: 'DELETE',
    }),
  assignApplicationReleaseTasks: (
    applicationId: string,
    releaseId: string,
    taskIds: string[],
    mode: import('../types').ReleaseAssignMode
  ) =>
    request<import('../types').ReleaseAssignTasksResult>(
      `/projects/applications/${applicationId}/releases/${releaseId}/tasks`,
      {
        method: 'POST',
        body: JSON.stringify({ task_ids: taskIds, mode }),
      }
    ),
  saveApplicationReleaseOrder: (applicationId: string, releaseId: string, data: import('../types').ReleaseOrderIn) =>
    request<import('../types').ProjectRelease>(`/projects/applications/${applicationId}/releases/${releaseId}/order`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  generateApplicationReleaseNotesDraft: (applicationId: string, releaseId: string) =>
    request<import('../types').ProjectRelease>(
      `/projects/applications/${applicationId}/releases/${releaseId}/release-notes-draft`,
      { method: 'POST' }
    ),
  getApplicationReleaseDiagramSuggestion: (applicationId: string, releaseId: string) =>
    request<import('../types').DiagramSuggestion>(
      `/projects/applications/${applicationId}/releases/${releaseId}/diagram-suggestion`
    ),
  startApplicationReleaseDiagramSuggestion: (applicationId: string, releaseId: string) =>
    request<import('../types').DiagramSuggestion>(
      `/projects/applications/${applicationId}/releases/${releaseId}/diagram-suggestion`,
      { method: 'POST' }
    ),
  discardApplicationReleaseDiagramSuggestion: (applicationId: string, releaseId: string) =>
    request<import('../types').DiagramSuggestion>(
      `/projects/applications/${applicationId}/releases/${releaseId}/diagram-suggestion`,
      { method: 'DELETE' }
    ),
  // TW-479: Öffentliche Roadmap (Freigabe nur PO/ADMIN, KI-Vorschlag läuft im Hintergrund)
  getPublicFields: (kind: import('../types').PublicItemKind, id: string) =>
    request<import('../types').PublicFieldsState>(`/roadmap/${kind}/${id}`),
  savePublicFields: (
    kind: import('../types').PublicItemKind,
    id: string,
    data: { is_public: boolean; public_title: string; public_summary: string }
  ) =>
    request<import('../types').PublicFieldsState>(`/roadmap/${kind}/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  startPublicTextSuggestion: (kind: import('../types').PublicItemKind, id: string) =>
    request<import('../types').PublicTextSuggestion>(`/roadmap/${kind}/${id}/suggestion`, { method: 'POST' }),
  discardPublicTextSuggestion: (kind: import('../types').PublicItemKind, id: string) =>
    request<import('../types').PublicTextSuggestion>(`/roadmap/${kind}/${id}/suggestion`, { method: 'DELETE' }),
  setApplicationPublicRoadmap: (applicationId: string, publicRoadmap: boolean) =>
    request<{ id: string; public_roadmap: boolean }>(`/roadmap/applications/${applicationId}`, {
      method: 'PUT',
      body: JSON.stringify({ public_roadmap: publicRoadmap }),
    }),
  getRoadmapPreview: () => request<import('../types').RoadmapPreview>('/roadmap/preview'),
  // TW-510: Entwurf der Themen-Roadmap (docs/roadmap.md) – Vorschau und Vorschlag als Pull-Request
  getRoadmapDraft: (projectId: string) =>
    request<import('../types').RoadmapDraft>(`/roadmap/draft?project_id=${encodeURIComponent(projectId)}`),
  proposeRoadmapDraft: (projectId: string) =>
    request<import('../types').RoadmapDraftPullRequest>('/roadmap/draft/pull-request', {
      method: 'POST',
      body: JSON.stringify({ project_id: projectId }),
    }),
  deployApplicationRelease: (
    applicationId: string,
    releaseId: string,
    stageId: string,
    markTasksDone = false,
    options?: string | { deployedImage?: string; closeTasks?: boolean; withoutVersion?: boolean }
  ) => {
    const deployedImage = typeof options === 'string' ? options : options?.deployedImage;
    const closeTasks = typeof options === 'object' ? Boolean(options?.closeTasks) : false;
    return request<import('../types').ReleaseDeployResult>(
      `/projects/applications/${applicationId}/releases/${releaseId}/deploy`,
      {
        method: 'POST',
        body: JSON.stringify({
          stage_id: stageId,
          mark_tasks_done: markTasksDone,
          close_tasks: closeTasks,
          ...(deployedImage ? { deployed_image: deployedImage } : {}),
          ...(typeof options === 'object' && options.withoutVersion ? { without_version: true } : {}),
        }),
      }
    );
  },
  /** TW-470: Gespeicherte SBOM-Komponentenliste eines Projekts oder einer Anwendung */
  getSbomComponents: (kind: import('../types').SbomOwnerKind, ownerId: string) =>
    request<import('../types').SbomComponentList>(`${sbomBasePath(kind, ownerId)}/sbom/components`),
  /** TW-470: SBOM-Datei (CycloneDX-JSON) als Text für den Download */
  downloadSbom: (kind: import('../types').SbomOwnerKind, ownerId: string) =>
    request<unknown>(`${sbomBasePath(kind, ownerId)}/sbom/download`).then((doc) => JSON.stringify(doc, null, 2)),
  getApplicationUsage: (applicationId: string, params?: { from?: string; to?: string }) => {
    const clean: Record<string, string> = {};
    if (params?.from) clean.from = params.from;
    if (params?.to) clean.to = params.to;
    const qs = new URLSearchParams(clean).toString();
    return request<import('../types').ApplicationLifecycleUsage>(
      `/projects/applications/${applicationId}/usage${qs ? `?${qs}` : ''}`
    );
  },
  getApplicationTemplateSuggestions: (
    applicationId: string,
    params?: { design_guide_id?: string | null; dummy_profile?: string; technology?: string }
  ) => {
    const qs = new URLSearchParams();
    if (params?.design_guide_id) qs.append('design_guide_id', params.design_guide_id);
    if (params?.dummy_profile) qs.append('dummy_profile', params.dummy_profile);
    if (params?.technology) qs.append('technology', params.technology);
    const query = qs.toString();
    return request<import('../types').ImplementationTemplateSuggestion[]>(
      `/projects/applications/${applicationId}/template-suggestions${query ? `?${query}` : ''}`
    );
  },
  getDesignGuides: () => request<import('../types').DesignGuide[]>('/projects/design-guides/'),
  createDesignGuide: (data: import('../types').DesignGuideIn) =>
    request<import('../types').DesignGuide>('/projects/design-guides/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateDesignGuide: (guideId: string, data: Partial<import('../types').DesignGuideIn>) =>
    request<import('../types').DesignGuide>(`/projects/design-guides/${guideId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  uploadDesignGuideTokens: (guideId: string, file: File, version: string) => {
    const form = new FormData();
    form.append('file', file, file.name || 'tokens.json');
    form.append('version', version);
    return request<import('../types').DesignGuide>(`/projects/design-guides/${guideId}/tokens`, {
      method: 'POST',
      body: form,
    });
  },
  deleteDesignGuide: (guideId: string) =>
    request<{ deleted: boolean; id: string }>(`/projects/design-guides/${guideId}`, { method: 'DELETE' }),
  importDesignGuides: (data: {
    content?: string;
    git_url?: string;
    file_path?: string;
    ref?: string;
    filename?: string;
    dry_run?: boolean;
  }) =>
    request<import('../types').DesignBundleImportResult>('/projects/design-guides/import', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  importDesignGuidesFile: (file: File, dryRun = false) => {
    const form = new FormData();
    form.append('file', file, file.name || 'design-guides.yaml');
    form.append('dry_run', dryRun ? 'true' : 'false');
    return request<import('../types').DesignBundleImportResult>('/projects/design-guides/import-file', {
      method: 'POST',
      body: form,
    });
  },
  getImplementationTemplates: (params?: { design_guide_id?: string; dummy_profile?: string; status?: string }) => {
    const qs = new URLSearchParams();
    if (params?.design_guide_id) qs.append('design_guide_id', params.design_guide_id);
    if (params?.dummy_profile) qs.append('dummy_profile', params.dummy_profile);
    if (params?.status) qs.append('status', params.status);
    const query = qs.toString();
    return request<import('../types').ImplementationTemplate[]>(
      `/projects/implementation-templates/${query ? `?${query}` : ''}`
    );
  },
  suggestImplementationTemplates: (params?: {
    design_guide_id?: string | null;
    dummy_profile?: string;
    technology?: string;
  }) => {
    const qs = new URLSearchParams();
    if (params?.design_guide_id) qs.append('design_guide_id', params.design_guide_id);
    if (params?.dummy_profile) qs.append('dummy_profile', params.dummy_profile);
    if (params?.technology) qs.append('technology', params.technology);
    const query = qs.toString();
    return request<import('../types').ImplementationTemplateSuggestion[]>(
      `/projects/implementation-templates/suggest${query ? `?${query}` : ''}`
    );
  },
  createImplementationTemplate: (data: import('../types').ImplementationTemplateIn) =>
    request<import('../types').ImplementationTemplate>('/projects/implementation-templates/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateImplementationTemplate: (
    templateId: string,
    data: Partial<import('../types').ImplementationTemplateIn>
  ) =>
    request<import('../types').ImplementationTemplate>(`/projects/implementation-templates/${templateId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  approveImplementationTemplate: (templateId: string) =>
    request<import('../types').ImplementationTemplate>(`/projects/implementation-templates/${templateId}/approve`, {
      method: 'POST',
    }),
  draftImplementationTemplate: (templateId: string) =>
    request<import('../types').ImplementationTemplate>(`/projects/implementation-templates/${templateId}/draft`, {
      method: 'POST',
    }),
  deleteImplementationTemplate: (templateId: string) =>
    request<{ deleted: boolean; id: string }>(`/projects/implementation-templates/${templateId}`, {
      method: 'DELETE',
    }),

  // Feature Threads (Epics / Streams)
  getThreads: (projectId: string) =>
    request<import('../types').ProjectThread[]>(`/projects/${projectId}/threads/`),
  createThread: (projectId: string, data: import('../types').ProjectThreadIn) =>
    request<import('../types').ProjectThread>(`/projects/${projectId}/threads/`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateThread: (projectId: string, threadId: string, data: import('../types').ProjectThreadIn) =>
    request<import('../types').ProjectThread>(`/projects/${projectId}/threads/${threadId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  publishHandbook: (projectId: string) =>
    request<{ message: string; url?: string }>(`/projects/${projectId}/handbook/pull-request`, { method: 'POST' }),
  updateThreadHandbook: (projectId: string, threadId: string, public_handbook: boolean) =>
    request<{ public_handbook: boolean }>(`/projects/${projectId}/threads/${threadId}`, {
      method: 'PATCH',
      body: JSON.stringify({ public_handbook }),
    }),
  setThreadsOrder: (projectId: string, ids: string[]) =>
    request<import('../types').ProjectThread[]>(`/projects/${projectId}/threads-order`, {
      method: 'PUT',
      body: JSON.stringify({ ids }),
    }),
  setThreadTasksOrder: (projectId: string, threadId: string, ids: string[]) =>
    request<{ success: boolean }>(`/projects/${projectId}/threads/${threadId}/tasks-order`, {
      method: 'PUT',
      body: JSON.stringify({ ids }),
    }),
  getNextThreadTask: (projectId: string, threadId: string) =>
    request<{ task_id: string | null; task_key: string; title: string; position: number | null; blocked_task_ids: string[] }>(
      `/projects/${projectId}/threads/${threadId}/next-task`,
    ),

  // Konzept-Threads (Brainstorming → Umsetzungsplan)
  listConcepts: (projectId?: string, includeArchived = false) => {
    const params = new URLSearchParams();
    if (projectId) params.set('project_id', projectId);
    if (includeArchived) params.set('include_archived', 'true');
    const qs = params.toString();
    return request<import('../types').ConceptSummary[]>(`/concepts/${qs ? `?${qs}` : ''}`);
  },
  archiveConcept: (id: string, archived: boolean) =>
    request<import('../types').Concept>(`/concepts/${id}/archive`, { method: 'POST', body: JSON.stringify({ archived }) }),
  deleteConcept: (id: string) =>
    request<{ success: boolean; derived_threads_kept: number }>(`/concepts/${id}`, { method: 'DELETE' }),
  getConcept: (id: string) => request<import('../types').Concept>(`/concepts/${id}`),
  /** Verwandte Anwendungen (max. 3), deren Repos die KI im Konzept lesend einbezieht. */
  setConceptRelated: (id: string, related_application_ids: string[]) =>
    request<import('../types').Concept>(`/concepts/${id}/related`, {
      method: 'PUT',
      body: JSON.stringify({ related_application_ids }),
    }),
  /** Prüfauftrag für die offenen „nicht geprüft“-Punkte der letzten KI-Antwort (Hintergrund-Runde). */
  searchConceptFiles: (id: string, query: string) =>
    request<{ items: string[]; message: string }>(`/concepts/${id}/repo-files?q=${encodeURIComponent(query)}`),
  setConceptContextPaths: (id: string, paths: string[]) =>
    request<import('../types').Concept>(`/concepts/${id}/context-paths`, { method: 'PUT', body: JSON.stringify({ paths }) }),
  verifyConceptOpenPoints: (id: string) =>
    request<import('../types').Concept>(`/concepts/${id}/verify-open-points`, { method: 'POST' }),
  setConceptSituation: (id: string, enabled: boolean) =>
    request<import('../types').Concept>(`/concepts/${id}/situation`, { method: 'PUT', body: JSON.stringify({ enabled }) }),
  previewConceptSituation: (id: string) => request<{ text: string }>(`/concepts/${id}/situation`),
  executeConceptAction: (id: string, messageId: string, index: number) =>
    request<import('../types').ConceptActionResult & { concept: import('../types').Concept }>(`/concepts/${id}/actions`, {
      method: 'POST',
      body: JSON.stringify({ message_id: messageId, index }),
    }),
  createConcept: (data: {
    project_id: string;
    title: string;
    objective?: string;
    description?: string;
    ai_provider: import('../types').ConceptProvider;
    ai_model?: string;
  }) =>
    request<import('../types').Concept>('/concepts/', { method: 'POST', body: JSON.stringify(data) }),
  sendConceptMessage: (id: string, text: string, useRepoContext = false) =>
    request<import('../types').Concept>(`/concepts/${id}/messages`, {
      method: 'POST',
      body: JSON.stringify({ text, use_repo_context: useRepoContext }),
    }),
  retryConcept: (id: string) => request<import('../types').Concept>(`/concepts/${id}/retry`, { method: 'POST' }),
  updateConceptDocument: (id: string, documentation_markdown: string) =>
    request<import('../types').Concept>(`/concepts/${id}/document`, {
      method: 'PUT',
      body: JSON.stringify({ documentation_markdown }),
    }),
  setConceptTargetStructure: (id: string, target_structure: string) =>
    request<import('../types').Concept>(`/concepts/${id}/target-structure`, {
      method: 'PUT',
      body: JSON.stringify({ target_structure }),
    }),
  switchConceptModel: (id: string, data: { ai_provider: import('../types').ConceptProvider; ai_model?: string; reason: string }) =>
    request<import('../types').Concept>(`/concepts/${id}/switch-model`, { method: 'POST', body: JSON.stringify(data) }),
  deriveConceptPlan: (id: string, instructions = '') =>
    request<import('../types').Concept>(`/concepts/${id}/derive-plan`, {
      method: 'POST',
      body: JSON.stringify({ instructions }),
    }),
  checkConceptPlan: (id: string) =>
    request<import('../types').Concept>(`/concepts/${id}/check-plan`, { method: 'POST' }),
  saveConceptPlanDraft: (id: string, draft: import('../types').PlanDraft) =>
    request<import('../types').Concept>(`/concepts/${id}/plan-draft`, { method: 'PUT', body: JSON.stringify({ draft }) }),
  applyConceptPlan: (id: string) =>
    request<{ created_threads: import('../types').ConceptCreatedThread[]; concept: import('../types').Concept }>(
      `/concepts/${id}/apply-plan`,
      { method: 'POST', body: '{}' },
    ),
  deleteThread: (projectId: string, threadId: string, taskAction = 'KEEP') =>
    request<{ success: boolean }>(`/projects/${projectId}/threads/${threadId}?task_action=${encodeURIComponent(taskAction)}`, {
      method: 'DELETE',
    }),
  approveArchitecture: (projectId: string, threadId: string, username?: string) =>
    request<import('../types').ProjectThread>(
      `/projects/${projectId}/threads/${threadId}/approve-architecture${username ? `?username=${encodeURIComponent(username)}` : ''}`,
      { method: 'POST' }
    ),
  approveCode: (projectId: string, threadId: string, username = 'Alex') =>
    request<import('../types').ProjectThread>(
      `/projects/${projectId}/threads/${threadId}/approve-code?username=${encodeURIComponent(username)}`,
      { method: 'POST' }
    ),
  generateThreadDocs: (projectId: string, threadId: string) =>
    request<import('../types').ThreadDocsResult>(
      `/projects/${projectId}/threads/${threadId}/generate-docs`,
      { method: 'POST' }
    ),

  // Multi-User Collaboration & @Mentions
  getTeamUsers: () =>
    request<import('../types').TeamUser[]>('/collaboration/users'),
  getMentionAgents: () =>
    request<import('../types').MentionAgentTarget[]>('/collaboration/mention-agents'),
  getComments: (params?: { task_id?: string; thread_id?: string }) => {
    const cleanParams: Record<string, string> = {};
    if (params?.task_id) cleanParams.task_id = params.task_id;
    if (params?.thread_id) cleanParams.thread_id = params.thread_id;
    const q = new URLSearchParams(cleanParams).toString();
    return request<import('../types').Comment[]>(`/collaboration/comments${q ? `?${q}` : ''}`);
  },
  postComment: (data: import('../types').CommentIn) =>
    request<import('../types').Comment>('/collaboration/comments', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateComment: (commentId: string, content: string, kind?: import('../types').CommentKind) =>
    request<import('../types').Comment>(`/collaboration/comments/${commentId}`, {
      method: 'PATCH',
      body: JSON.stringify(kind ? { content, kind } : { content }),
    }),
  retryCommentAi: (commentId: string) =>
    request<{ success: boolean; source_comment_id: string; mentions: string[] }>(
      `/collaboration/comments/${commentId}/retry-ai`,
      { method: 'POST' }
    ),
  getNotifications: (username?: string) =>
    request<import('../types').TeamNotification[]>(`/collaboration/notifications${username ? `?username=${encodeURIComponent(username)}` : ''}`),
  markNotificationRead: (id: string) =>
    request<{ success: boolean }>(`/collaboration/notifications/${id}/read`, {
      method: 'POST',
    }),
  markAllNotificationsRead: (username?: string) =>
    request<{ success: boolean }>(`/collaboration/notifications/read-all${username ? `?username=${encodeURIComponent(username)}` : ''}`, {
      method: 'POST',
    }),

  // TW-66: Team-Posteingang (/inbox) Kanban & Triage
  getInbox: (params?: { project_id?: string; include_completed?: boolean }) => {
    const cleanParams: Record<string, string> = {};
    if (params?.project_id) cleanParams.project_id = params.project_id;
    if (params?.include_completed) cleanParams.include_completed = 'true';
    const q = new URLSearchParams(cleanParams).toString();
    return request<import('../types').InboxListResponse>(`/collaboration/inbox${q ? `?${q}` : ''}`);
  },
  getInboxRevision: (params?: { project_id?: string }) => {
    const q = params?.project_id ? `?project_id=${encodeURIComponent(params.project_id)}` : '';
    return request<import('../types').InboxRevisionResponse>(`/collaboration/inbox/revision${q}`);
  },
  transitionInboxItem: (payload: import('../types').InboxTransitionRequest) =>
    request<import('../types').InboxTransitionResponse>('/collaboration/inbox/transition', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  // Compliance, DSGVO & Acceptance Protocols (Epic 4)
  getGdprRecords: (projectId?: string) => {
    const q = projectId ? `?project_id=${projectId}` : '';
    return request<import('../types').DataProcessingRecord[]>(`/compliance/gdpr-records${q}`);
  },
  createGdprRecord: (data: Partial<import('../types').DataProcessingRecord>) =>
    request<import('../types').DataProcessingRecord>('/compliance/gdpr-records', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  getSecurityAlerts: (params?: { project_id?: string; status?: string }) => {
    const q = new URLSearchParams(params as Record<string, string>).toString();
    return request<import('../types').SecurityAlert[]>(`/compliance/security-alerts${q ? `?${q}` : ''}`);
  },
  createSecurityAlert: (data: {
    project_id?: string | null;
    cve_id?: string;
    package_name: string;
    vulnerable_version?: string;
    patched_version?: string;
    severity?: string;
    summary: string;
    auto_create_task?: boolean;
  }) =>
    request<import('../types').SecurityAlert>('/compliance/security-alerts', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateSecurityAlertStatus: (
    alertId: string,
    data: { status: 'OPEN' | 'IN_PROGRESS' | 'RESOLVED' | 'DISMISSED'; ignore_reason?: string }
  ) =>
    request<import('../types').SecurityAlert>(`/compliance/security-alerts/${alertId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  generateAcceptanceProtocol: (threadId: string, testerName?: string) =>
    request<import('../types').AcceptanceProtocol>(
      `/compliance/threads/${threadId}/acceptance-protocol${testerName ? `?tester_name=${encodeURIComponent(testerName)}` : ''}`,
      { method: 'POST' }
    ),
  getCheckCatalogs: () =>
    request<import('../types').CheckCatalog[]>('/compliance/check-catalogs'),
  getCheckCatalog: (catalogId: string) =>
    request<import('../types').CheckCatalog>(`/compliance/check-catalogs/${catalogId}`),
  importCheckCatalog: (data: {
    content?: string;
    git_url?: string;
    file_path?: string;
    ref?: string;
    filename?: string;
    slug?: string;
    name?: string;
    version?: string;
    dry_run?: boolean;
  }) =>
    request<import('../types').CheckCatalogImportResult>('/compliance/check-catalogs/import', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  importCheckCatalogFile: (
    file: File,
    options?: { slug?: string; name?: string; version?: string; dry_run?: boolean }
  ) => {
    const form = new FormData();
    form.append('file', file, file.name || 'pruefkatalog.md');
    if (options?.slug) form.append('slug', options.slug);
    if (options?.name) form.append('name', options.name);
    if (options?.version) form.append('version', options.version);
    form.append('dry_run', options?.dry_run ? 'true' : 'false');
    return request<import('../types').CheckCatalogImportResult>('/compliance/check-catalogs/import-file', {
      method: 'POST',
      body: form,
    });
  },
  deleteCheckCatalog: (catalogId: string) =>
    request<{ deleted: boolean; id: string }>(`/compliance/check-catalogs/${catalogId}`, {
      method: 'DELETE',
    }),

  // Service Desk, Ticketsystem-Adapter & In-App Assistant (Epic 5)
  getServiceDeskAdapters: () =>
    request<import('../types').TicketAdapterInfo[]>('/servicedesk/adapters'),
  getServiceDeskTickets: (params?: { project_id?: string; status?: string; include_archived?: boolean }) => {
    const cleanParams: Record<string, string> = {};
    if (params?.project_id) cleanParams.project_id = params.project_id;
    if (params?.status) cleanParams.status = params.status;
    if (params?.include_archived) cleanParams.include_archived = 'true';
    const q = new URLSearchParams(cleanParams).toString();
    return request<import('../types').ServiceDeskTicket[]>(`/servicedesk/tickets${q ? `?${q}` : ''}`);
  },
  archiveServiceDeskTicket: (ticketId: string, archived = true) =>
    request<import('../types').TicketArchiveResponse>(
      `/servicedesk/tickets/${ticketId}/archive?archived=${archived ? 'true' : 'false'}`,
      { method: 'POST' }
    ),
  createTaskForServiceDeskTicket: (ticketId: string) =>
    request<import('../types').CreateTaskForTicketResponse>(
      `/servicedesk/tickets/${ticketId}/create-task`,
      { method: 'POST' }
    ),
  backfillMissingServiceDeskTasks: (params?: { dry_run?: boolean; project_id?: string }) => {
    const cleanParams: Record<string, string> = {
      dry_run: params?.dry_run === false ? 'false' : 'true',
    };
    if (params?.project_id) cleanParams.project_id = params.project_id;
    const q = new URLSearchParams(cleanParams).toString();
    return request<import('../types').BackfillMissingTasksResponse>(
      `/servicedesk/tickets/backfill-missing-tasks?${q}`,
      { method: 'POST' }
    );
  },
  sendTicketWebhook: (adapterId: string, payload: Record<string, unknown>) =>
    request<import('../types').ServiceDeskTicket>(`/servicedesk/webhook/${encodeURIComponent(adapterId)}`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  askAssistantHelp: (user_query: string, context_route = '/') =>
    request<import('../types').AssistantHelpResponse>('/servicedesk/assistant/help', {
      method: 'POST',
      body: JSON.stringify({ user_query, context_route }),
    }),

  // Epic 3: AI- & Human-Kollaboration, Widgets, Role Docs & Schnittstellen-Mockups
  getWidgets: (params?: { thread_id?: string; task_id?: string }) => {
    const cleanParams: Record<string, string> = {};
    if (params?.thread_id) cleanParams.thread_id = params.thread_id;
    if (params?.task_id) cleanParams.task_id = params.task_id;
    const q = new URLSearchParams(cleanParams).toString();
    return request<import('../types').CollaborationWidget[]>(`/collaboration/widgets${q ? `?${q}` : ''}`);
  },
  createWidget: (data: Partial<import('../types').CollaborationWidget>) =>
    request<import('../types').CollaborationWidget>('/collaboration/widgets', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateWidget: (id: string, data: Partial<import('../types').CollaborationWidget>) =>
    request<import('../types').CollaborationWidget>(`/collaboration/widgets/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  getRoleDocs: (role_type?: string) => {
    const q = role_type ? `?role_type=${encodeURIComponent(role_type)}` : '';
    return request<import('../types').RoleDocPool[]>(`/collaboration/role-docs${q}`);
  },
  createRoleDoc: (data: Partial<import('../types').RoleDocPool>) =>
    request<import('../types').RoleDocPool>('/collaboration/role-docs', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  getInterfaceMockups: () =>
    request<import('../types').SharedInterfaceMockup[]>('/collaboration/mockups'),
  createInterfaceMockup: (data: Partial<import('../types').SharedInterfaceMockup>) =>
    request<import('../types').SharedInterfaceMockup>('/collaboration/mockups', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  simulateMockup: (path: string) =>
    request<any>(`/collaboration/mockups/simulate/${path.replace(/^\//, '')}`),

  // F-20: Lastenheft-Analyse & Strukturierung
  analyzeSpecification: (projectId: string, data: { document_title: string; document_text: string; task_kind?: Task['task_kind'] }) =>
    request<import('../types').SpecificationAnalysisResponse>(`/projects/${projectId}/specification/analyze`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  // Zentrale Admin-Einstellungen
  getSettings: () => request<import('../types').SystemSettings>('/settings/'),
  getGitServerStatus: () => request<import('../types').GitServerStatus>('/settings/git-server'),
  getLiteLLMModels: () => request<{ configured: boolean; models: string[]; error?: string | null }>('/settings/litellm/models'),
  updateSettings: (data: import('../types').SystemSettingsUpdate) =>
    request<import('../types').SystemSettings>('/settings/', {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  resetSettings: () =>
    request<import('../types').SystemSettings>('/settings/reset', {
      method: 'POST',
    }),
  getSystemLogs: (params?: { limit?: number; level?: string; search?: string }) => {
    const clean: Record<string, string> = {};
    if (params?.limit) clean.limit = String(params.limit);
    if (params?.level) clean.level = params.level;
    if (params?.search) clean.search = params.search;
    const q = new URLSearchParams(clean).toString();
    return request<import('../types').SystemLogsResponse>(`/settings/logs${q ? `?${q}` : ''}`);
  },
  clearSystemLogs: () =>
    request<{ success: boolean }>('/settings/logs', {
      method: 'DELETE',
    }),

  // Rollenprofile
  getRoleProfiles: () => request<import('../types').RoleProfile[]>('/settings/role-profiles'),
  getRoleProfile: (key: string) =>
    request<import('../types').RoleProfile>(`/settings/role-profiles/${encodeURIComponent(key)}`),
  updateRoleProfile: (key: string, data: import('../types').RoleProfileUpdate) =>
    request<import('../types').RoleProfile>(`/settings/role-profiles/${encodeURIComponent(key)}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),

  // TW-313 (D1): Entwurfsbilder aus Design-Guide-Tokens & Feedback-Pins
  getDesignMockups: (params?: { task_id?: string; application_id?: string; project_id?: string; target_kind?: string }) => {
    const qs = new URLSearchParams();
    if (params?.task_id) qs.append('task_id', params.task_id);
    if (params?.application_id) qs.append('application_id', params.application_id);
    if (params?.project_id) qs.append('project_id', params.project_id);
    if (params?.target_kind) qs.append('target_kind', params.target_kind);
    const q = qs.toString();
    return request<import('../types').DesignMockup[]>(`/design-mockups/${q ? `?${q}` : ''}`);
  },
  getDesignMockup: (mockupId: string) =>
    request<import('../types').DesignMockup>(`/design-mockups/${encodeURIComponent(mockupId)}`),
  createDesignMockup: (data: import('../types').DesignMockupIn) =>
    request<import('../types').DesignMockup>('/design-mockups/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  generateDesignMockup: (data: import('../types').DesignMockupGenerateIn) =>
    request<import('../types').DesignMockup>('/design-mockups/generate', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  renderDesignMockup: (
    mockupId: string,
    data?: { html_source?: string; width?: number; height?: number; grayscale?: boolean },
  ) =>
    request<import('../types').DesignMockup>(`/design-mockups/${encodeURIComponent(mockupId)}/render`, {
      method: 'POST',
      body: JSON.stringify(data || {}),
    }),
  uploadDesignMockupImage: async (mockupId: string, file: File): Promise<import('../types').DesignMockup> => {
    const formData = new FormData();
    formData.append('file', file);
    return request(`/design-mockups/${encodeURIComponent(mockupId)}/upload-image`, {
      method: 'POST', body: formData,
    });
  },
  deleteDesignMockup: (mockupId: string) =>
    request<{ success: boolean }>(`/design-mockups/${encodeURIComponent(mockupId)}`, {
      method: 'DELETE',
    }),
  createDesignMockupPin: (
    mockupId: string,
    data: { x_pct: number; y_pct: number; message: string; kind?: import('../types').DesignMockupPinKind },
  ) =>
    request<import('../types').DesignMockupPin>(`/design-mockups/${encodeURIComponent(mockupId)}/pins`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateDesignMockupPin: (
    mockupId: string,
    pinId: string,
    data: { status?: import('../types').DesignMockupPinStatus; message?: string },
  ) =>
    request<import('../types').DesignMockupPin>(
      `/design-mockups/${encodeURIComponent(mockupId)}/pins/${encodeURIComponent(pinId)}`,
      { method: 'PATCH', body: JSON.stringify(data) },
    ),
  deleteDesignMockupPin: (mockupId: string, pinId: string) =>
    request<{ success: boolean }>(
      `/design-mockups/${encodeURIComponent(mockupId)}/pins/${encodeURIComponent(pinId)}`,
      { method: 'DELETE' },
    ),
};
