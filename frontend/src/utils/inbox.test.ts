import { beforeEach, describe, expect, it } from 'vitest';
import type { InboxItem } from '../types';
import {
  DEFAULT_INBOX_FILTERS,
  INBOX_VIEW_MODE_STORAGE_KEY,
  filterAndSortInboxItems,
  getActiveFilterChips,
  getConfirmationCopy,
  getVisibleKanbanColumns,
  loadInboxViewMode,
  saveInboxViewMode,
} from './inbox';

const makeItem = (overrides: Partial<InboxItem>): InboxItem => ({
  id: 'review-1',
  kind: 'TASK_REVIEW',
  triage_status: 'READY_FOR_REVIEW',
  title: 'Posteingang Kanban implementieren',
  subtitle: 'KIKokon Core · PR gemergt',
  detail: 'Bereit für Review und Freigabe.',
  priority: 'HIGH',
  target_route: '/tasks?task=1',
  project_id: 'proj-1',
  project_name: 'KIKokon Core',
  thread_id: 'thread-1',
  thread_key: 'TH-12',
  thread_title: 'Inbox & Triage',
  task_id: 'task-1',
  task_key: 'TW-66',
  ticket_id: null,
  ticket_key: '',
  assignee_username: 'morgan',
  assignee_display: 'Morgan (PO)',
  assignee_type: 'AI',
  source_status: 'REVIEW',
  version: 'v1',
  created_at: '2026-11-29T10:00:00Z',
  updated_at: '2026-11-29T10:00:00Z',
  can_transition: true,
  can_approve: true,
  allowed_target_statuses: ['NEW', 'WAITING', 'READY_FOR_REVIEW', 'DONE'],
  requires_confirmation_for: ['DONE'],
  permission_hint: '',
  primary_action_label: 'Freigeben',
  ...overrides,
});

describe('inbox utils', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('persists only the view mode in localStorage and defaults to list', () => {
    expect(loadInboxViewMode()).toBe('list');
    saveInboxViewMode('kanban');
    expect(localStorage.getItem(INBOX_VIEW_MODE_STORAGE_KEY)).toBe('kanban');
    expect(loadInboxViewMode()).toBe('kanban');
    expect(localStorage.length).toBe(1);
  });

  it('returns 3 active Kanban columns by default and adds DONE only when showCompleted is true', () => {
    const defaultCols = getVisibleKanbanColumns(false);
    expect(defaultCols.map((c) => c.status)).toEqual(['NEW', 'WAITING', 'READY_FOR_REVIEW']);

    const withDoneCols = getVisibleKanbanColumns(true);
    expect(withDoneCols.map((c) => c.status)).toEqual(['NEW', 'WAITING', 'READY_FOR_REVIEW', 'DONE']);
  });

  it('filters consistently by kind, project, thread, assignee, priority, status, completed toggle and TW search', () => {
    const items: InboxItem[] = [
      makeItem({
        id: 'review-1',
        kind: 'TASK_REVIEW',
        triage_status: 'READY_FOR_REVIEW',
        task_key: 'TW-66',
        priority: 'CRITICAL',
        assignee_username: 'morgan',
        assignee_type: 'AI',
        created_at: '2026-11-29T09:00:00Z',
      }),
      makeItem({
        id: 'aiq-2',
        kind: 'AI_QUESTION',
        triage_status: 'WAITING',
        title: 'Rückfrage zu Filtern',
        task_key: 'TW-67',
        thread_id: 'thread-2',
        thread_key: 'TH-15',
        thread_title: 'Filter UX',
        project_id: 'proj-2',
        project_name: 'Nebenprojekt',
        priority: 'MEDIUM',
        assignee_username: 'lead_dev',
        assignee_type: 'AI',
        created_at: '2026-11-29T12:00:00Z',
      }),
      makeItem({
        id: 'noti-3',
        kind: 'MENTION',
        triage_status: 'NEW',
        title: 'Erwähnung von @Morgan',
        task_key: 'TW-66',
        priority: 'LOW',
        assignee_username: 'lead_dev',
        assignee_type: 'HUMAN',
        created_at: '2026-11-29T08:00:00Z',
      }),
      makeItem({
        id: 'review-done',
        kind: 'TASK_REVIEW',
        triage_status: 'DONE',
        title: 'Bereits erledigt',
        task_key: 'TW-10',
        priority: 'HIGH',
        assignee_username: 'morgan',
        assignee_type: 'HUMAN',
        created_at: '2026-11-28T08:00:00Z',
      }),
    ];

    // Default hides DONE
    const defaultRes = filterAndSortInboxItems(items, DEFAULT_INBOX_FILTERS, 'PRIORITY', 'morgan');
    expect(defaultRes.map((i) => i.id)).toEqual(['review-1', 'aiq-2', 'noti-3']);

    // Show completed reveals DONE
    const withCompleted = filterAndSortInboxItems(
      items,
      { ...DEFAULT_INBOX_FILTERS, showCompleted: true },
      'PRIORITY',
      'morgan'
    );
    expect(withCompleted.map((i) => i.id)).toContain('review-done');

    // Search by TW number matches both review-1 and mention linked to TW-66
    const searchTw = filterAndSortInboxItems(
      items,
      { ...DEFAULT_INBOX_FILTERS, search: 'tw-66' },
      'PRIORITY',
      'morgan'
    );
    expect(searchTw.map((i) => i.id)).toEqual(['review-1', 'noti-3']);

    // Combined filters: kind + assignee HUMAN + thread
    const combined = filterAndSortInboxItems(
      items,
      {
        ...DEFAULT_INBOX_FILTERS,
        kinds: ['MENTION'],
        assigneeFilter: 'HUMAN',
        threadId: 'thread-1',
      },
      'PRIORITY',
      'morgan'
    );
    expect(combined.map((i) => i.id)).toEqual(['noti-3']);

    // Assignee MINE
    const mine = filterAndSortInboxItems(
      items,
      { ...DEFAULT_INBOX_FILTERS, assigneeFilter: 'MINE' },
      'PRIORITY',
      'lead_dev'
    );
    expect(mine.map((i) => i.id)).toEqual(['aiq-2', 'noti-3']);

    // Sorting: NEWEST & OLDEST
    const newest = filterAndSortInboxItems(items, DEFAULT_INBOX_FILTERS, 'NEWEST', 'morgan');
    expect(newest.map((i) => i.id)).toEqual(['aiq-2', 'review-1', 'noti-3']);

    const oldest = filterAndSortInboxItems(items, DEFAULT_INBOX_FILTERS, 'OLDEST', 'morgan');
    expect(oldest.map((i) => i.id)).toEqual(['noti-3', 'review-1', 'aiq-2']);
  });

  it('spricht beim Code-Review im Einzelbetrieb nicht vom Vier-Augen-Prinzip (TW-796)', () => {
    const gate = makeItem({ kind: 'CODE_GATE', title: 'Freigaben' });
    expect(getConfirmationCopy(gate, 'DONE').message).toBe('Möchtest du das Vier-Augen-Code-Review für "Freigaben" verbindlich freigeben?');
    const solo = getConfirmationCopy({ ...gate, permission_hint: 'Einzelbetrieb: Du hast auch die Architektur freigegeben.' }, 'DONE').message;
    expect(solo).toContain('Einzelbetrieb: Du hast auch die Architektur freigegeben.');
    expect(solo).not.toContain('Vier-Augen');
  });

  it('builds removable filter chips for all active filters', () => {
    const chips = getActiveFilterChips(
      {
        search: 'TW-66',
        kinds: ['TASK_REVIEW', 'MENTION'],
        projectId: 'proj-1',
        threadId: 'thread-1',
        assigneeFilter: 'MINE',
        triageStatus: 'WAITING',
        priority: 'CRITICAL',
        showCompleted: true,
      },
      {
        projectsById: { 'proj-1': 'KIKokon Core' },
        threadsById: { 'thread-1': 'TH-12 · Inbox' },
        usersByUsername: {},
      }
    );

    expect(chips.length).toBeGreaterThanOrEqual(8);
    expect(chips.some((c) => c.label.includes('TW-66'))).toBe(true);
    expect(chips.some((c) => c.label.includes('Erledigte anzeigen'))).toBe(true);
    expect(chips.some((c) => c.label.includes('Mir zugewiesen'))).toBe(true);
  });
});
