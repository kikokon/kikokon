import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Badge } from 'primereact/badge';
import { Button } from 'primereact/button';
import { Tag } from 'primereact/tag';
import { InputText } from 'primereact/inputtext';
import { IconField } from 'primereact/iconfield';
import { InputIcon } from 'primereact/inputicon';
import { Dropdown } from 'primereact/dropdown';
import { MultiSelect } from 'primereact/multiselect';
import { Checkbox } from 'primereact/checkbox';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { ApiError, api } from '../api/client';
import { AgentQuestionAnswer } from '../components/AgentQuestionAnswer';
import { PreviewFeedbackAssign } from '../components/PreviewFeedbackAssign';
import { useActiveProject } from '../context/ProjectContext';
import { useUser } from '../context/UserContext';
import { useSettings } from '../context/SettingsContext';
import { useNotify } from '../context/ToastContext';
import type {
  InboxItem,
  InboxItemKind,
  InboxSortOption,
  InboxTransitionRequest,
  InboxTriageStatus,
  InboxViewMode,
} from '../types';
import {
  DEFAULT_INBOX_FILTERS,
  INBOX_KIND_META,
  INBOX_PRIORITY_META,
  INBOX_SORT_OPTIONS,
  INBOX_STATUS_META,
  InboxFilters,
  InboxKanbanColumn,
  filterAndSortInboxItems,
  getActiveFilterChips,
  getConfirmationCopy,
  getVisibleKanbanColumns,
  loadInboxViewMode,
  saveInboxViewMode,
} from '../utils/inbox';

function useIsMobile(query = '(max-width: 768px)'): boolean {
  const [isMobile, setIsMobile] = useState(() => {
    try {
      return window.matchMedia(query).matches;
    } catch {
      return false;
    }
  });

  useEffect(() => {
    let mql: MediaQueryList;
    try {
      mql = window.matchMedia(query);
    } catch {
      return undefined;
    }
    const handler = () => setIsMobile(mql.matches);
    handler();
    if (mql.addEventListener) {
      mql.addEventListener('change', handler);
    } else {
      mql.addListener(handler);
    }
    return () => {
      if (mql.removeEventListener) {
        mql.removeEventListener('change', handler);
      } else {
        mql.removeListener(handler);
      }
    };
  }, [query]);

  return isMobile;
}

export const InboxPage: React.FC = () => {
  const navigate = useNavigate();
  const notify = useNotify();
  const { currentUser, users } = useUser();
  const { activeProjectId } = useActiveProject();
  const { settings } = useSettings();
  const isMobile = useIsMobile();

  const [viewMode, setViewModeState] = useState<InboxViewMode>(() => loadInboxViewMode());
  const [loading, setLoading] = useState(true);
  const [items, setItems] = useState<InboxItem[]>([]);
  const [filters, setFilters] = useState<InboxFilters>(DEFAULT_INBOX_FILTERS);
  const [sort, setSort] = useState<InboxSortOption>('PRIORITY');
  const [staleBanner, setStaleBanner] = useState(false);
  const [draggedItemId, setDraggedItemId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [activeMobileColumn, setActiveMobileColumn] = useState<InboxTriageStatus>('NEW');

  const setViewMode = (mode: InboxViewMode) => {
    setViewModeState(mode);
    saveInboxViewMode(mode);
  };

  const loadInbox = useCallback(async () => {
    setLoading(true);
    try {
      const resp = await api.getInbox({
        project_id: activeProjectId || undefined,
        include_completed: filters.showCompleted,
      });
      setItems(resp.items);
    } catch (err) {
      notify.error(err instanceof ApiError ? err.detail : 'Posteingang konnte nicht geladen werden.');
    } finally {
      setLoading(false);
    }
  }, [activeProjectId, filters.showCompleted, notify]);

  useEffect(() => {
    loadInbox();
  }, [loadInbox]);

  useEffect(() => {
    const pollMs = Math.max(5, settings.ui_polling_seconds || 30) * 1000;
    const interval = setInterval(() => {
      loadInbox();
    }, pollMs);
    return () => clearInterval(interval);
  }, [loadInbox, settings.ui_polling_seconds]);

  const filteredSortedItems = useMemo(
    () => filterAndSortInboxItems(items, filters, sort, currentUser.username),
    [items, filters, sort, currentUser.username]
  );

  const visibleColumns = useMemo(() => getVisibleKanbanColumns(filters.showCompleted), [filters.showCompleted]);

  const counts = useMemo(() => {
    const active = items.filter((i) => i.triage_status !== 'DONE');
    return {
      total: active.length,
      new: active.filter((i) => i.triage_status === 'NEW').length,
      waiting: active.filter((i) => i.triage_status === 'WAITING').length,
      review: active.filter((i) => i.triage_status === 'READY_FOR_REVIEW').length,
    };
  }, [items]);

  const projectOptions = useMemo(() => {
    const map = new Map<string, string>();
    items.forEach((i) => {
      if (i.project_id) map.set(i.project_id, i.project_name || i.project_id);
    });
    return Array.from(map.entries()).map(([value, label]) => ({ value, label }));
  }, [items]);

  const threadOptions = useMemo(() => {
    const map = new Map<string, string>();
    items.forEach((i) => {
      if (i.thread_id) {
        map.set(i.thread_id, `${i.thread_key ? i.thread_key + ' · ' : ''}${i.thread_title || i.thread_id}`);
      }
    });
    return Array.from(map.entries()).map(([value, label]) => ({ value, label }));
  }, [items]);

  const kindOptions = useMemo(
    () =>
      (Object.entries(INBOX_KIND_META) as Array<[InboxItemKind, (typeof INBOX_KIND_META)[InboxItemKind]]>).map(
        ([value, meta]) => ({ value, label: meta.label })
      ),
    []
  );

  const assigneeOptions = useMemo(
    () => [
      { value: 'MINE', label: 'Mir zugewiesen' },
      { value: 'HUMAN', label: 'Human' },
      { value: 'AI', label: 'KI' },
      ...users.map((u) => ({ value: u.username, label: u.display_name })),
    ],
    [users]
  );

  const statusOptions = useMemo(
    () => Object.entries(INBOX_STATUS_META).map(([value, meta]) => ({ value, label: meta.label })),
    []
  );

  const priorityOptions = useMemo(
    () => Object.entries(INBOX_PRIORITY_META).map(([value, meta]) => ({ value, label: meta.label })),
    []
  );

  const chipContext = useMemo(
    () => ({
      projectsById: Object.fromEntries(projectOptions.map((o) => [o.value, o.label])),
      threadsById: Object.fromEntries(threadOptions.map((o) => [o.value, o.label])),
      usersByUsername: Object.fromEntries(users.map((u) => [u.username, u.display_name])),
    }),
    [projectOptions, threadOptions, users]
  );

  const chips = useMemo(() => getActiveFilterChips(filters, chipContext), [filters, chipContext]);

  const performTransition = async (item: InboxItem, targetStatus: InboxTriageStatus, action?: 'APPROVE') => {
    const snapshot = items;
    setItems((prev) => prev.map((i) => (i.id === item.id ? { ...i, triage_status: targetStatus } : i)));
    setBusyId(item.id);
    try {
      const payload: InboxTransitionRequest = {
        item_id: item.id,
        target_status: targetStatus,
        expected_version: item.version,
      };
      if (action) payload.action = action;
      const res = await api.transitionInboxItem(payload);
      setItems((prev) => prev.map((i) => (i.id === item.id ? res.item : i)));
      notify.success(res.message);
    } catch (err) {
      setItems(snapshot);
      if (err instanceof ApiError && err.status === 409) {
        setStaleBanner(true);
      } else {
        notify.error(err instanceof ApiError ? err.detail : 'Statuswechsel fehlgeschlagen.');
      }
    } finally {
      setBusyId(null);
    }
  };

  const requestTransition = (item: InboxItem, targetStatus: InboxTriageStatus, action?: 'APPROVE') => {
    if (item.requires_confirmation_for.includes(targetStatus)) {
      const copy = getConfirmationCopy(item, targetStatus);
      confirmDialog({
        header: copy.header,
        message: copy.message,
        icon: 'pi pi-exclamation-triangle',
        acceptLabel: copy.acceptLabel,
        rejectLabel: 'Abbrechen',
        accept: () => performTransition(item, targetStatus, action),
      });
      return;
    }
    performTransition(item, targetStatus, action);
  };

  const handlePrimaryAction = (item: InboxItem) => {
    requestTransition(item, 'DONE', 'APPROVE');
  };

  const handleColumnDrop = (column: InboxKanbanColumn, e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    const droppedId = draggedItemId || e.dataTransfer.getData('text/plain');
    setDraggedItemId(null);
    if (!droppedId) return;
    const dragged = items.find((i) => i.id === droppedId);
    if (!dragged || dragged.triage_status === column.status) return;
    requestTransition(dragged, column.status);
  };

  const renderItemCard = (item: InboxItem, draggable: boolean) => {
    const kindMeta = INBOX_KIND_META[item.kind];
    const priorityMeta = INBOX_PRIORITY_META[item.priority];
    const statusMeta = INBOX_STATUS_META[item.triage_status];
    const canDrag = draggable && item.can_transition;

    return (
      <div
        key={item.id}
        data-testid={`inbox-card-${item.id}`}
        draggable={canDrag}
        onDragStart={
          canDrag
            ? (e) => {
                setDraggedItemId(item.id);
                e.dataTransfer.setData('text/plain', item.id);
                e.dataTransfer.effectAllowed = 'move';
              }
            : undefined
        }
        onDragEnd={canDrag ? () => setDraggedItemId(null) : undefined}
        className={`bg-white border-1 surface-border border-round p-3 flex flex-column gap-2 transition-duration-150 ${
          canDrag ? 'cursor-grab' : ''
        } ${draggedItemId === item.id ? 'opacity-60 border-primary' : ''}`}
      >
        <div className="flex flex-wrap align-items-center gap-2">
          <Tag value={kindMeta.label} severity={kindMeta.severity} icon={kindMeta.icon} />
          <Tag value={priorityMeta.label} severity={priorityMeta.severity} />
          {viewMode === 'list' && <Tag value={statusMeta.label} severity={statusMeta.severity} />}
          {item.task_key && <span className="text-xs font-bold text-600">{item.task_key}</span>}
        </div>
        <div className="text-sm font-bold text-900">{item.title}</div>
        <div className="text-xs text-500">{item.subtitle}</div>
        <div className="text-xs text-600 line-height-3" style={item.question_id || typeof item.preview_feedback_id === 'number' ? { whiteSpace: 'pre-wrap' } : undefined}>
          {item.detail}
        </div>
        {item.question_id && item.triage_status !== 'DONE' && (
          <AgentQuestionAnswer
            questionId={item.question_id}
            options={item.answer_options ?? []}
            disabled={!item.can_answer}
            disabledHint={item.permission_hint}
            onAnswered={() => loadInbox()}
          />
        )}
        {typeof item.preview_feedback_id === 'number' && item.triage_status !== 'DONE' && (
          <PreviewFeedbackAssign
            feedbackId={item.preview_feedback_id}
            screenshotUrl={item.preview_feedback_screenshot_url}
            stories={item.preview_feedback_stories ?? []}
            aiStatus={item.preview_feedback_ai_status}
            aiTaskId={item.preview_feedback_ai_task_id}
            aiTaskKey={item.preview_feedback_ai_task_key}
            aiTaskTitle={item.preview_feedback_ai_task_title}
            aiReason={item.preview_feedback_ai_reason}
            disabled={!item.can_assign_feedback}
            disabledHint={item.permission_hint}
            onAssigned={() => loadInbox()}
          />
        )}
        <div className="flex flex-wrap align-items-center justify-content-between gap-2 mt-1">
          <span className="text-xs text-500">{item.assignee_display}</span>
          <div className="flex align-items-center gap-2 flex-shrink-0">
            {item.primary_action_label && (
              <Button
                type="button"
                size="small"
                icon="pi pi-check"
                label={item.primary_action_label}
                disabled={!item.can_approve || busyId === item.id}
                loading={busyId === item.id}
                title={!item.can_approve ? item.permission_hint : undefined}
                onClick={() => handlePrimaryAction(item)}
              />
            )}
            <Button
              type="button"
              size="small"
              outlined
              severity="secondary"
              label="Öffnen"
              onClick={() => navigate(item.target_route)}
            />
          </div>
        </div>
      </div>
    );
  };

  const renderDesktopColumn = (col: InboxKanbanColumn) => {
    const colItems = filteredSortedItems.filter((i) => i.triage_status === col.status);
    return (
      <div
        key={col.status}
        data-testid={`kanban-col-${col.status}`}
        onDragOver={(e) => {
          if (!draggedItemId) return;
          e.preventDefault();
          e.dataTransfer.dropEffect = 'move';
        }}
        onDrop={(e) => handleColumnDrop(col, e)}
        className="flex-1 min-w-15rem bg-gray-50 border-1 surface-border border-round p-2 flex flex-column gap-2"
      >
        <div className="flex align-items-center justify-content-between px-1">
          <div className="flex align-items-center gap-2">
            <span className="border-circle inline-block" style={{ width: 8, height: 8, background: col.dot }} />
            <span className="text-sm font-bold text-900">{col.label}</span>
          </div>
          <Badge value={colItems.length} severity="secondary" />
        </div>
        <div className="flex flex-column gap-2">
          {colItems.map((item) => renderItemCard(item, true))}
          {colItems.length === 0 && (
            <div className="text-xs text-500 text-center p-3">Keine Einträge in dieser Spalte.</div>
          )}
        </div>
      </div>
    );
  };

  const renderMobileKanban = () => {
    const activeCol = visibleColumns.find((c) => c.status === activeMobileColumn) || visibleColumns[0];
    const colItems = filteredSortedItems.filter((i) => i.triage_status === activeCol.status);
    return (
      <div data-testid="inbox-kanban-view" className="flex flex-column gap-3">
        <div data-testid="inbox-mobile-tabs" role="tablist" className="flex gap-2 overflow-x-auto pb-1">
          {visibleColumns.map((col) => {
            const count = filteredSortedItems.filter((i) => i.triage_status === col.status).length;
            const selected = col.status === activeCol.status;
            return (
              <button
                key={col.status}
                type="button"
                role="tab"
                aria-selected={selected}
                onClick={() => setActiveMobileColumn(col.status)}
                className={`tw-touch-target border-round px-3 py-2 text-sm font-semibold white-space-nowrap border-1 ${
                  selected ? 'bg-primary text-white border-primary' : 'bg-white text-700 surface-border'
                }`}
              >
                {col.shortLabel} ({count})
              </button>
            );
          })}
        </div>
        <div
          data-testid={`kanban-col-${activeCol.status}`}
          onDragOver={(e) => {
            if (!draggedItemId) return;
            e.preventDefault();
          }}
          onDrop={(e) => handleColumnDrop(activeCol, e)}
          className="flex flex-column gap-2"
        >
          {colItems.map((item) => renderItemCard(item, false))}
          {colItems.length === 0 && (
            <div className="text-xs text-500 text-center p-3">Keine Einträge in dieser Spalte.</div>
          )}
        </div>
      </div>
    );
  };

  return (
    <div className="p-3 sm:p-4 max-w-screen-xl mx-auto flex flex-column gap-4">
      <ConfirmDialog />

      {/* Header */}
      <div className="flex flex-wrap align-items-center justify-content-between gap-2">
        <div>
          <div className="text-xs font-bold text-500 tracking-wider">ARBEIT</div>
          <h2 className="m-0 text-2xl font-bold text-900">Posteingang</h2>
          <p className="m-0 mt-1 text-sm text-600">
            Team-Posteingang für Task-Reviews, KI-Rückfragen, Erwähnungen und Freigaben.
          </p>
        </div>
        <div className="flex flex-wrap align-items-center gap-2">
          <Button size="small" outlined icon="pi pi-shield" label="Zwischenfälle" onClick={() => navigate('/incidents')} />
          <div className="tw-toggle-bar border-1 surface-border border-round bg-white p-1 gap-1">
            <Button
              type="button"
              size="small"
              text={viewMode !== 'list'}
              icon="pi pi-list"
              label="Liste"
              onClick={() => setViewMode('list')}
            />
            <Button
              type="button"
              size="small"
              text={viewMode !== 'kanban'}
              icon="pi pi-th-large"
              label="Kanban"
              onClick={() => setViewMode('kanban')}
            />
          </div>
          <Button
            type="button"
            icon="pi pi-refresh"
            label="Aktualisieren"
            outlined
            severity="secondary"
            size="small"
            loading={loading}
            onClick={() => loadInbox()}
          />
        </div>
      </div>

      {/* KPI Cards */}
      <div className="grid">
        <div className="col-6 lg:col-3">
          <div className="bg-white border-1 surface-border border-round p-3">
            <div className="text-xs font-bold text-500">AKTIVE EINTRÄGE</div>
            <div className="text-2xl font-bold text-900 mt-1">{counts.total}</div>
          </div>
        </div>
        <div className="col-6 lg:col-3">
          <div className="bg-white border-1 surface-border border-round p-3">
            <div className="text-xs font-bold text-500">NEU / UNGEPRÜFT</div>
            <div className="text-2xl font-bold text-900 mt-1">{counts.new}</div>
          </div>
        </div>
        <div className="col-6 lg:col-3">
          <div className="bg-white border-1 surface-border border-round p-3">
            <div className="text-xs font-bold text-500">RÜCKFRAGE / WARTEND</div>
            <div className="text-2xl font-bold text-900 mt-1">{counts.waiting}</div>
          </div>
        </div>
        <div className="col-6 lg:col-3">
          <div className="bg-white border-1 surface-border border-round p-3">
            <div className="text-xs font-bold text-500">BEREIT ZUR FREIGABE</div>
            <div className="text-2xl font-bold text-900 mt-1">{counts.review}</div>
          </div>
        </div>
      </div>

      {/* Stale Banner */}
      {staleBanner && (
        <div
          data-testid="inbox-stale-banner"
          className="bg-orange-50 border-1 border-orange-300 border-round p-3 flex flex-wrap align-items-center justify-content-between gap-3"
        >
          <div className="flex align-items-center gap-2 text-orange-900">
            <i className="pi pi-exclamation-triangle" />
            <span className="text-sm font-semibold">
              Veralteter Stand – es liegen neuere Änderungen vor. Bitte aktualisieren.
            </span>
          </div>
          <Button
            type="button"
            size="small"
            icon="pi pi-refresh"
            label="Aktualisieren"
            onClick={async () => {
              await loadInbox();
              setStaleBanner(false);
            }}
          />
        </div>
      )}

      {/* Filters */}
      <div className="bg-white border-1 surface-border border-round p-3 flex flex-column gap-3">
        <div className="flex flex-wrap gap-2 align-items-center">
          <IconField iconPosition="left" className="w-full sm:w-auto sm:flex-1" style={{ minWidth: 'min(100%, 12rem)' }}>
            <InputIcon className="pi pi-search" />
            <InputText
              value={filters.search}
              onChange={(e) => setFilters((f) => ({ ...f, search: e.target.value }))}
              placeholder="Schnellsuche nach TW-Nr. oder Titel..."
              className="w-full p-inputtext-sm"
            />
          </IconField>
          <MultiSelect
            value={filters.kinds}
            options={kindOptions}
            onChange={(e) => setFilters((f) => ({ ...f, kinds: e.value || [] }))}
            placeholder="Typ / Kategorie"
            filter
            showClear
            maxSelectedLabels={1}
            selectedItemsLabel="{0} Typen"
            className="p-inputtext-sm"
            style={{ minWidth: '12rem' }}
          />
          <Dropdown
            value={filters.projectId}
            options={projectOptions}
            onChange={(e) => setFilters((f) => ({ ...f, projectId: e.value }))}
            placeholder="Projekt"
            showClear
            filter
            className="p-inputtext-sm"
            style={{ minWidth: '10rem' }}
          />
          <Dropdown
            value={filters.threadId}
            options={threadOptions}
            onChange={(e) => setFilters((f) => ({ ...f, threadId: e.value }))}
            placeholder="Feature-Thread"
            showClear
            filter
            className="p-inputtext-sm"
            style={{ minWidth: '10rem' }}
          />
          <Dropdown
            value={filters.assigneeFilter === 'ALL' ? null : filters.assigneeFilter}
            options={assigneeOptions}
            onChange={(e) => setFilters((f) => ({ ...f, assigneeFilter: e.value || 'ALL' }))}
            placeholder="Zuständigkeit"
            showClear
            filter
            className="p-inputtext-sm"
            style={{ minWidth: '10rem' }}
          />
          <Dropdown
            value={filters.triageStatus}
            options={statusOptions}
            onChange={(e) => setFilters((f) => ({ ...f, triageStatus: e.value }))}
            placeholder="Status"
            showClear
            className="p-inputtext-sm"
            style={{ minWidth: '10rem' }}
          />
          <Dropdown
            value={filters.priority}
            options={priorityOptions}
            onChange={(e) => setFilters((f) => ({ ...f, priority: e.value }))}
            placeholder="Priorität"
            showClear
            className="p-inputtext-sm"
            style={{ minWidth: '9rem' }}
          />
          <Dropdown
            value={sort}
            options={INBOX_SORT_OPTIONS}
            onChange={(e) => setSort(e.value)}
            className="p-inputtext-sm"
            style={{ minWidth: '9rem' }}
          />
          <div className="flex align-items-center gap-2">
            <Checkbox
              inputId="inbox-show-completed"
              checked={filters.showCompleted}
              onChange={(e) => setFilters((f) => ({ ...f, showCompleted: !!e.checked }))}
            />
            <label htmlFor="inbox-show-completed" className="text-sm text-700 cursor-pointer">
              Erledigte anzeigen
            </label>
          </div>
          <Button
            type="button"
            size="small"
            outlined
            severity="secondary"
            icon="pi pi-filter-slash"
            label="Filter zurücksetzen"
            onClick={() => setFilters(DEFAULT_INBOX_FILTERS)}
          />
        </div>
        {chips.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {chips.map((chip) => (
              <Tag
                key={chip.key}
                value={chip.label}
                icon="pi pi-times"
                className="cursor-pointer"
                onClick={() => setFilters(chip.clear)}
              />
            ))}
          </div>
        )}
      </div>

      {/* Empty state */}
      {!loading && filteredSortedItems.length === 0 && (
        <div className="bg-white border-1 surface-border border-round p-5 text-center text-600">
          <i className="pi pi-check-circle text-3xl text-green-600 mb-2 block" />
          <div className="font-semibold text-900">Keine Einträge in dieser Ansicht</div>
          <div className="text-xs mt-1">Alle Filter sind erfüllt oder der Posteingang ist leer.</div>
        </div>
      )}

      {/* List view */}
      {viewMode === 'list' && (
        <div data-testid="inbox-list-view" className="flex flex-column gap-2">
          {filteredSortedItems.map((item) => renderItemCard(item, false))}
        </div>
      )}

      {/* Kanban view */}
      {viewMode === 'kanban' &&
        (isMobile ? (
          renderMobileKanban()
        ) : (
          <div data-testid="inbox-kanban-view" className="flex gap-3 overflow-x-auto pb-2">
            {visibleColumns.map((col) => renderDesktopColumn(col))}
          </div>
        ))}
    </div>
  );
};
