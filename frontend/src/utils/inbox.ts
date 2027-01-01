import type {
  InboxItem,
  InboxItemKind,
  InboxSortOption,
  InboxTriageStatus,
  InboxViewMode,
  TaskPriority,
} from '../types';
import { appLocalStorage } from './appStorage';

export const INBOX_VIEW_MODE_STORAGE_KEY = 'tw_inbox_view_mode';

export interface InboxKanbanColumn {
  status: InboxTriageStatus;
  label: string;
  shortLabel: string;
  dot: string;
  description: string;
  isTemporary?: boolean;
}

export const INBOX_COLUMNS: InboxKanbanColumn[] = [
  {
    status: 'NEW',
    label: 'Neu / Ungeprüft',
    shortLabel: 'Neu',
    dot: '#64748B',
    description: 'Neue Eingänge, Erwähnungen und noch ungesichtete Tickets',
  },
  {
    status: 'WAITING',
    label: 'Rückfrage / Wartend',
    shortLabel: 'Wartend',
    dot: '#F58E15',
    description: 'Offene KI-Rückfragen, pausierte Läufe oder laufende Klärungen',
  },
  {
    status: 'READY_FOR_REVIEW',
    label: 'Bereit zur Freigabe (Review)',
    shortLabel: 'Review',
    dot: '#0072EF',
    description: 'Task-Reviews, Architektur- und Code-Gates bereit zur Entscheidung',
  },
  {
    status: 'DONE',
    label: 'Erledigt / Archiviert',
    shortLabel: 'Erledigt',
    dot: '#18873D',
    description: 'Freigegebene, quittierte oder gelöste Einträge',
    isTemporary: true,
  },
];

export const INBOX_KIND_META: Record<
  InboxItemKind,
  { label: string; severity: 'info' | 'warning' | 'danger' | 'success' | 'secondary'; icon: string }
> = {
  TASK_REVIEW: { label: 'Task-Review', severity: 'info', icon: 'pi pi-check-square' },
  AI_QUESTION: { label: 'KI-Rückfrage', severity: 'warning', icon: 'pi pi-question-circle' },
  PREVIEW_FEEDBACK: { label: 'Vorschau-Rückmeldung', severity: 'warning', icon: 'pi pi-comment' },
  MENTION: { label: 'Erwähnung', severity: 'info', icon: 'pi pi-at' },
  ARCH_GATE: { label: 'Architektur-Gate', severity: 'warning', icon: 'pi pi-sitemap' },
  CODE_GATE: { label: 'Code-Review-Gate', severity: 'info', icon: 'pi pi-code' },
  PAUSED_TASK: { label: 'Pausiert / KI-Gate', severity: 'danger', icon: 'pi pi-pause-circle' },
  SERVICE_DESK: { label: 'Service Desk', severity: 'warning', icon: 'pi pi-ticket' },
  SYSTEM_NOTICE: { label: 'Systemhinweis', severity: 'secondary', icon: 'pi pi-bell' },
};

export const INBOX_STATUS_META: Record<
  InboxTriageStatus,
  { label: string; severity: 'secondary' | 'warning' | 'info' | 'success' }
> = {
  NEW: { label: 'Neu / Ungeprüft', severity: 'secondary' },
  WAITING: { label: 'Rückfrage / Wartend', severity: 'warning' },
  READY_FOR_REVIEW: { label: 'Bereit zur Freigabe (Review)', severity: 'info' },
  DONE: { label: 'Erledigt / Archiviert', severity: 'success' },
};

export const INBOX_PRIORITY_META: Record<
  TaskPriority,
  { label: string; rank: number; severity: 'danger' | 'warning' | 'info' | 'secondary' }
> = {
  CRITICAL: { label: 'Kritisch', rank: 0, severity: 'danger' },
  HIGH: { label: 'Hoch', rank: 1, severity: 'warning' },
  MEDIUM: { label: 'Mittel', rank: 2, severity: 'info' },
  LOW: { label: 'Niedrig', rank: 3, severity: 'secondary' },
};

export const INBOX_SORT_OPTIONS: Array<{ label: string; value: InboxSortOption }> = [
  { label: 'Priorität', value: 'PRIORITY' },
  { label: 'Neueste zuerst', value: 'NEWEST' },
  { label: 'Älteste zuerst', value: 'OLDEST' },
];

export interface InboxFilters {
  search: string;
  kinds: InboxItemKind[];
  projectId: string | null;
  threadId: string | null;
  assigneeFilter: string;
  triageStatus: InboxTriageStatus | null;
  priority: TaskPriority | null;
  showCompleted: boolean;
}

export const DEFAULT_INBOX_FILTERS: InboxFilters = {
  search: '',
  kinds: [],
  projectId: null,
  threadId: null,
  assigneeFilter: 'ALL',
  triageStatus: null,
  priority: null,
  showCompleted: false,
};

export function loadInboxViewMode(): InboxViewMode {
  try {
    const raw = appLocalStorage.getItem(INBOX_VIEW_MODE_STORAGE_KEY);
    if (raw === 'kanban' || raw === 'list') {
      return raw;
    }
  } catch {
    // ignore storage errors
  }
  return 'list';
}

export function saveInboxViewMode(mode: InboxViewMode): void {
  try {
    appLocalStorage.setItem(INBOX_VIEW_MODE_STORAGE_KEY, mode);
  } catch {
    // ignore storage errors
  }
}

export function getVisibleKanbanColumns(showCompleted: boolean): InboxKanbanColumn[] {
  return showCompleted ? INBOX_COLUMNS : INBOX_COLUMNS.filter((c) => !c.isTemporary);
}

function matchesSearch(item: InboxItem, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;

  const fields = [
    item.task_key,
    item.thread_key,
    item.ticket_key,
    item.title,
    item.subtitle,
    item.detail,
    item.project_name || '',
    item.thread_title || '',
    item.assignee_display,
    item.assignee_username,
  ];
  return fields.some((val) => val.toLowerCase().includes(q));
}

export function filterAndSortInboxItems(
  items: InboxItem[],
  filters: InboxFilters,
  sort: InboxSortOption,
  currentUsername: string
): InboxItem[] {
  const currentUserLc = (currentUsername || '').trim().toLowerCase();

  const filtered = items.filter((item) => {
    if (!filters.showCompleted && item.triage_status === 'DONE') {
      return false;
    }
    if (filters.kinds.length > 0 && !filters.kinds.includes(item.kind)) {
      return false;
    }
    if (filters.projectId && item.project_id !== filters.projectId) {
      return false;
    }
    if (filters.threadId && item.thread_id !== filters.threadId) {
      return false;
    }
    if (filters.triageStatus && item.triage_status !== filters.triageStatus) {
      return false;
    }
    if (filters.priority && item.priority !== filters.priority) {
      return false;
    }
    if (filters.assigneeFilter && filters.assigneeFilter !== 'ALL') {
      if (filters.assigneeFilter === 'MINE') {
        if (item.assignee_username.trim().toLowerCase() !== currentUserLc) {
          return false;
        }
      } else if (filters.assigneeFilter === 'HUMAN') {
        if (item.assignee_type !== 'HUMAN') {
          return false;
        }
      } else if (filters.assigneeFilter === 'AI') {
        if (item.assignee_type !== 'AI') {
          return false;
        }
      } else if (item.assignee_username.trim().toLowerCase() !== filters.assigneeFilter.trim().toLowerCase()) {
        return false;
      }
    }
    if (!matchesSearch(item, filters.search)) {
      return false;
    }
    return true;
  });

  return [...filtered].sort((a, b) => {
    const timeA = Date.parse(a.created_at) || 0;
    const timeB = Date.parse(b.created_at) || 0;
    if (sort === 'NEWEST') {
      return timeB - timeA;
    }
    if (sort === 'OLDEST') {
      return timeA - timeB;
    }
    // PRIORITY
    const rankA = INBOX_PRIORITY_META[a.priority]?.rank ?? 2;
    const rankB = INBOX_PRIORITY_META[b.priority]?.rank ?? 2;
    if (rankA !== rankB) {
      return rankA - rankB;
    }
    return timeB - timeA;
  });
}

export interface ActiveFilterChip {
  key: string;
  label: string;
  clear: (prev: InboxFilters) => InboxFilters;
}

export function getActiveFilterChips(
  filters: InboxFilters,
  context: {
    projectsById: Record<string, string>;
    threadsById: Record<string, string>;
    usersByUsername: Record<string, string>;
  }
): ActiveFilterChip[] {
  const chips: ActiveFilterChip[] = [];

  if (filters.search.trim()) {
    chips.push({
      key: 'search',
      label: `Suche: "${filters.search.trim()}"`,
      clear: (prev) => ({ ...prev, search: '' }),
    });
  }

  for (const kind of filters.kinds) {
    chips.push({
      key: `kind:${kind}`,
      label: `Typ: ${INBOX_KIND_META[kind]?.label || kind}`,
      clear: (prev) => ({ ...prev, kinds: prev.kinds.filter((k) => k !== kind) }),
    });
  }

  if (filters.projectId) {
    chips.push({
      key: 'project',
      label: `Projekt: ${context.projectsById[filters.projectId] || filters.projectId}`,
      clear: (prev) => ({ ...prev, projectId: null }),
    });
  }

  if (filters.threadId) {
    chips.push({
      key: 'thread',
      label: `Thread: ${context.threadsById[filters.threadId] || filters.threadId}`,
      clear: (prev) => ({ ...prev, threadId: null }),
    });
  }

  if (filters.assigneeFilter && filters.assigneeFilter !== 'ALL') {
    const assigneeLabel =
      filters.assigneeFilter === 'MINE'
        ? 'Mir zugewiesen'
        : filters.assigneeFilter === 'HUMAN'
          ? 'Human'
          : filters.assigneeFilter === 'AI'
            ? 'KI'
            : context.usersByUsername[filters.assigneeFilter] || `@${filters.assigneeFilter}`;
    chips.push({
      key: 'assignee',
      label: `Zuständig: ${assigneeLabel}`,
      clear: (prev) => ({ ...prev, assigneeFilter: 'ALL' }),
    });
  }

  if (filters.triageStatus) {
    chips.push({
      key: 'status',
      label: `Status: ${INBOX_STATUS_META[filters.triageStatus]?.label || filters.triageStatus}`,
      clear: (prev) => ({ ...prev, triageStatus: null }),
    });
  }

  if (filters.priority) {
    chips.push({
      key: 'priority',
      label: `Priorität: ${INBOX_PRIORITY_META[filters.priority]?.label || filters.priority}`,
      clear: (prev) => ({ ...prev, priority: null }),
    });
  }

  if (filters.showCompleted) {
    chips.push({
      key: 'showCompleted',
      label: 'Erledigte anzeigen: An',
      clear: (prev) => ({
        ...prev,
        showCompleted: false,
        triageStatus: prev.triageStatus === 'DONE' ? null : prev.triageStatus,
      }),
    });
  }

  return chips;
}

export function getConfirmationCopy(
  item: InboxItem,
  targetStatus: InboxTriageStatus
): { header: string; message: string; acceptLabel: string } {
  if (targetStatus === 'DONE') {
    if (item.kind === 'TASK_REVIEW') {
      const ref = item.task_key ? `${item.task_key} (${item.title})` : item.title;
      return {
        header: 'Task-Review freigeben?',
        message: `Möchtest du "${ref}" jetzt freigeben? Der zugehörige Task wird im Board auf FREIGEGEBEN (APPROVED) gesetzt.`,
        acceptLabel: 'Jetzt freigeben',
      };
    }
    if (item.kind === 'ARCH_GATE') {
      return {
        header: 'Architektur-Gate freigeben?',
        message: `Möchtest du die Architektur für "${item.title}" verbindlich freigeben? Der Feature-Thread wechselt in die nächste Phase.`,
        acceptLabel: 'Architektur freigeben',
      };
    }
    if (item.kind === 'CODE_GATE') {
      return {
        header: 'Code-Review-Gate freigeben?',
        // Ein Hinweis trotz erlaubter Freigabe heißt: Sie ist nur im Einzelbetrieb möglich (TW-796).
        message: item.can_approve && item.permission_hint
          ? `Möchtest du das Code-Review für "${item.title}" verbindlich freigeben? ${item.permission_hint}`
          : `Möchtest du das Vier-Augen-Code-Review für "${item.title}" verbindlich freigeben?`,
        acceptLabel: 'Code freigeben',
      };
    }
    if (item.kind === 'PAUSED_TASK') {
      return {
        header: 'Pausierten Task fortsetzen?',
        message: `Möchtest du den Not-Aus für "${item.title}" aufheben und den Task wieder freigeben?`,
        acceptLabel: 'Fortsetzen',
      };
    }
    if (item.kind === 'SERVICE_DESK') {
      return {
        header: 'Service-Desk-Ticket als gelöst markieren?',
        message: `Möchtest du "${item.title}" im Service Desk auf GELÖST (RESOLVED) setzen?`,
        acceptLabel: 'Als gelöst markieren',
      };
    }
    if (item.kind === 'PREVIEW_FEEDBACK') {
      return {
        header: 'Vorschau-Feedback verwerfen?',
        message: `Möchtest du "${item.title}" ohne Zuordnung zu einer Story schließen?`,
        acceptLabel: 'Verwerfen',
      };
    }
  }
  const colLabel = INBOX_STATUS_META[targetStatus]?.label || targetStatus;
  return {
    header: 'Statuswechsel bestätigen?',
    message: `Möchtest du "${item.title}" in den Status "${colLabel}" verschieben?`,
    acceptLabel: 'Bestätigen',
  };
}
