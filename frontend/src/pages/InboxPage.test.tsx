import '@testing-library/jest-dom/vitest';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { InboxPage } from './InboxPage';
import { ApiError, api } from '../api/client';
import { ToastProvider } from '../context/ToastContext';
import type { InboxItem, InboxListResponse } from '../types';
import { INBOX_VIEW_MODE_STORAGE_KEY } from '../utils/inbox';

vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({
    activeProjectId: null,
    setActiveProjectId: vi.fn(),
  }),
}));

vi.mock('../context/SettingsContext', () => ({
  useSettings: () => ({
    settings: {
      ui_polling_seconds: 300,
    },
  }),
}));

const mockCurrentUser = {
  id: 1,
  username: 'morgan',
  display_name: 'Morgan (Product Owner)',
  role: 'PRODUCT_OWNER',
  avatar_color: '#0d9488',
};

vi.mock('../context/UserContext', () => ({
  useUser: () => ({
    currentUser: mockCurrentUser,
    users: [
      mockCurrentUser,
      {
        id: 4,
        username: 'lead_dev',
        display_name: 'Ing. Steiner (Lead Developer)',
        role: 'DEVELOPER',
        avatar_color: '#16a34a',
      },
    ],
    setCurrentUser: vi.fn(),
    refreshUsers: vi.fn(),
  }),
}));

const makeItem = (overrides: Partial<InboxItem>): InboxItem => ({
  id: 'review-1',
  kind: 'TASK_REVIEW',
  triage_status: 'READY_FOR_REVIEW',
  title: 'Posteingang Kanban implementieren',
  subtitle: 'KIKokon Core · PR gemergt',
  detail: 'Bereit für Review und Freigabe (FREIGEGEBEN).',
  priority: 'CRITICAL',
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
  assignee_display: 'KI-Umsetzung → PO Review',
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

const ACTIVE_ITEMS: InboxItem[] = [
  makeItem({
    id: 'noti-1',
    kind: 'MENTION',
    triage_status: 'NEW',
    title: 'Erwähnung von @Morgan',
    subtitle: 'Von Morgan · an @lead_dev',
    detail: 'Bitte API prüfen',
    priority: 'LOW',
    task_key: 'TW-66',
    assignee_username: 'lead_dev',
    assignee_display: 'Ing. Steiner',
    assignee_type: 'HUMAN',
    can_transition: false,
    can_approve: false,
    allowed_target_statuses: [],
    requires_confirmation_for: [],
    permission_hint: 'Nur @lead_dev, Product Owner oder Admin darf diese Erwähnung bearbeiten.',
    primary_action_label: 'Als erledigt markieren',
    created_at: '2026-11-29T08:00:00Z',
  }),
  makeItem({
    id: 'aiq-1',
    kind: 'AI_QUESTION',
    triage_status: 'WAITING',
    title: 'KI-Rückfrage: Filter-Persistenz',
    subtitle: 'KIKokon Core · von Antigravity CLI',
    detail: 'Sollen Filter beim Neuladen leer starten?',
    priority: 'MEDIUM',
    task_key: 'TW-67',
    assignee_username: 'morgan',
    assignee_display: 'Antigravity CLI',
    assignee_type: 'AI',
    can_transition: true,
    can_approve: true,
    allowed_target_statuses: ['NEW', 'WAITING', 'READY_FOR_REVIEW', 'DONE'],
    requires_confirmation_for: [],
    primary_action_label: 'Als geklärt markieren',
    created_at: '2026-11-29T12:00:00Z',
  }),
  makeItem({
    id: 'review-1',
    kind: 'TASK_REVIEW',
    triage_status: 'READY_FOR_REVIEW',
    title: 'Posteingang Kanban implementieren',
    priority: 'CRITICAL',
    task_key: 'TW-66',
    created_at: '2026-11-29T10:00:00Z',
  }),
];

const DONE_ITEM = makeItem({
  id: 'review-done',
  kind: 'TASK_REVIEW',
  triage_status: 'DONE',
  title: 'Bereits freigegebener Task',
  priority: 'LOW',
  task_key: 'TW-10',
  source_status: 'APPROVED',
  primary_action_label: null,
  created_at: '2026-11-28T09:00:00Z',
});

function buildInboxResponse(items: InboxItem[], revision = 'rev-1'): InboxListResponse {
  return {
    revision,
    generated_at: '2026-11-29T12:00:00Z',
    counts: {
      total_active: items.filter((i) => i.triage_status !== 'DONE').length,
      new: items.filter((i) => i.triage_status === 'NEW').length,
      waiting: items.filter((i) => i.triage_status === 'WAITING').length,
      ready_for_review: items.filter((i) => i.triage_status === 'READY_FOR_REVIEW').length,
      done: items.filter((i) => i.triage_status === 'DONE').length,
      arch: 0,
      review: items.filter((i) => i.kind === 'TASK_REVIEW' && i.triage_status !== 'DONE').length,
      paused_or_sd: items.filter((i) => i.kind === 'AI_QUESTION' && i.triage_status !== 'DONE').length,
    },
    items,
  };
}

function setMatchMedia(isMobile: boolean) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: isMobile && query.includes('max-width'),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
}

function renderInbox() {
  return render(
    <MemoryRouter>
      <ToastProvider>
        <InboxPage />
      </ToastProvider>
    </MemoryRouter>
  );
}

describe('InboxPage (/inbox) TW-66', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
    setMatchMedia(false);

    vi.spyOn(api, 'getInbox').mockImplementation(async (params) => {
      const list = params?.include_completed ? [...ACTIVE_ITEMS, DONE_ITEM] : ACTIVE_ITEMS;
      return buildInboxResponse(list, 'rev-1');
    });
    vi.spyOn(api, 'getInboxRevision').mockResolvedValue({ revision: 'rev-1', total_active: 3 });
  });

  it('toggles between Liste and Kanban, persists only view mode in localStorage, and resets filters on reload', async () => {
    const { unmount } = renderInbox();
    await screen.findByText('Posteingang Kanban implementieren');

    // Default is Liste
    expect(screen.getByTestId('inbox-list-view')).toBeInTheDocument();

    // Type search filter & switch to Kanban
    const searchInput = screen.getByPlaceholderText(/TW-Nr/i);
    fireEvent.change(searchInput, { target: { value: 'TW-66' } });
    expect(screen.queryByText('KI-Rückfrage: Filter-Persistenz')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Kanban/i }));
    expect(screen.getByTestId('inbox-kanban-view')).toBeInTheDocument();
    expect(localStorage.getItem(INBOX_VIEW_MODE_STORAGE_KEY)).toBe('kanban');
    expect(localStorage.length).toBe(1);

    // Remount simulates page reload -> Kanban is persisted, search filter starts empty
    unmount();
    renderInbox();
    await screen.findByText('KI-Rückfrage: Filter-Persistenz');
    expect(screen.getByTestId('inbox-kanban-view')).toBeInTheDocument();
    expect((screen.getByPlaceholderText(/TW-Nr/i) as HTMLInputElement).value).toBe('');
  });

  it('zeigt eine KI-Rückfrage mit Optionen und beantwortet sie direkt auf der Karte (6.3)', async () => {
    const question = makeItem({
      id: 'question-q1',
      kind: 'AI_QUESTION',
      triage_status: 'NEW',
      title: 'Wartet auf Antwort: Status aufräumen',
      detail: 'Die Spalte alt_status wird noch gelesen.\n\nFrage: Soll alt_status bleiben?',
      source_status: 'WAITING_FOR_ANSWER',
      can_transition: false,
      can_approve: false,
      allowed_target_statuses: [],
      requires_confirmation_for: [],
      primary_action_label: null,
      question_id: 'q1',
      answer_options: ['Behalten', 'Später entfernen'],
      can_answer: true,
    });
    const getInbox = vi.spyOn(api, 'getInbox').mockResolvedValue(buildInboxResponse([question], 'rev-q'));
    const answer = vi.spyOn(api, 'answerAgentQuestion').mockResolvedValue({ question: {} as never, followup_run_id: 'run-2', note: '' });
    renderInbox();

    const card = await screen.findByTestId('inbox-card-question-q1');
    expect(card).toHaveTextContent('Soll alt_status bleiben?');
    const calls = getInbox.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: 'Behalten' }));

    await waitFor(() => expect(answer).toHaveBeenCalledWith('q1', 'Behalten'));
    await waitFor(() => expect(getInbox.mock.calls.length).toBeGreaterThan(calls)); // Karte neu laden
  });

  it('renders 3 active Kanban columns by default and shows DONE column only when Erledigte anzeigen is enabled', async () => {
    localStorage.setItem(INBOX_VIEW_MODE_STORAGE_KEY, 'kanban');
    renderInbox();

    await screen.findByTestId('kanban-col-NEW');
    expect(screen.getByTestId('kanban-col-WAITING')).toBeInTheDocument();
    expect(screen.getByTestId('kanban-col-READY_FOR_REVIEW')).toBeInTheDocument();
    expect(screen.queryByTestId('kanban-col-DONE')).not.toBeInTheDocument();

    // Enable "Erledigte anzeigen"
    const toggle = screen.getByRole('checkbox', { name: /Erledigte anzeigen/i });
    fireEvent.click(toggle);

    await screen.findByTestId('kanban-col-DONE');
    expect(within(screen.getByTestId('kanban-col-DONE')).getByText('Bereits freigegebener Task')).toBeInTheDocument();
  });

  it('supports drag-and-drop status transitions with backend call and clean rollback on error', async () => {
    localStorage.setItem(INBOX_VIEW_MODE_STORAGE_KEY, 'kanban');
    const transitionSpy = vi.spyOn(api, 'transitionInboxItem').mockRejectedValueOnce(new ApiError(500, 'Netzwerkfehler'));

    renderInbox();
    await screen.findByTestId('kanban-col-READY_FOR_REVIEW');

    const card = screen.getByTestId('inbox-card-review-1');
    const waitingCol = screen.getByTestId('kanban-col-WAITING');

    const dataTransfer = {
      data: {} as Record<string, string>,
      setData(k: string, v: string) {
        this.data[k] = v;
      },
      getData(k: string) {
        return this.data[k] || '';
      },
      effectAllowed: 'move',
    };

    fireEvent.dragStart(card, { dataTransfer });
    fireEvent.dragOver(waitingCol, { dataTransfer });
    fireEvent.drop(waitingCol, { dataTransfer });

    await waitFor(() => {
      expect(transitionSpy).toHaveBeenCalledWith({
        item_id: 'review-1',
        target_status: 'WAITING',
        expected_version: 'v1',
      });
    });

    // After failed call, card rolls back to READY_FOR_REVIEW
    await waitFor(() => {
      expect(within(screen.getByTestId('kanban-col-READY_FOR_REVIEW')).getByTestId('inbox-card-review-1')).toBeInTheDocument();
    });
  });

  it('opens confirmation dialog before approving TASK_REVIEW and executes approval on confirm', async () => {
    const approvedItem = makeItem({
      id: 'review-1',
      triage_status: 'DONE',
      source_status: 'APPROVED',
      version: 'v2',
      primary_action_label: null,
    });
    const transitionSpy = vi.spyOn(api, 'transitionInboxItem').mockResolvedValue({
      success: true,
      message: 'Task TW-66 wurde auf FREIGEGEBEN gesetzt.',
      revision: 'rev-2',
      item: approvedItem,
    });

    renderInbox();
    await screen.findByText('Posteingang Kanban implementieren');

    const approveBtn = screen.getByRole('button', { name: /^Freigeben$/i });
    fireEvent.click(approveBtn);

    // Confirmation dialog must appear before backend call
    expect(transitionSpy).not.toHaveBeenCalled();
    await screen.findByText(/Task-Review freigeben/i);

    fireEvent.click(screen.getByRole('button', { name: /Jetzt freigeben/i }));

    await waitFor(() => {
      expect(transitionSpy).toHaveBeenCalledWith({
        item_id: 'review-1',
        target_status: 'DONE',
        action: 'APPROVE',
        expected_version: 'v1',
      });
    });
  });

  it('disables protected actions with permission tooltip for unauthorized users', async () => {
    renderInbox();
    await screen.findByText('Erwähnung von @Morgan');

    const lockedBtn = screen.getByRole('button', { name: /Als erledigt markieren/i });
    expect(lockedBtn).toBeDisabled();
    expect(lockedBtn.closest('[title]')?.getAttribute('title')).toContain('Nur @lead_dev');
  });

  it('displays stale conflict banner on HTTP 409 and reloads when Aktualisieren is clicked', async () => {
    localStorage.setItem(INBOX_VIEW_MODE_STORAGE_KEY, 'kanban');
    vi.spyOn(api, 'transitionInboxItem').mockRejectedValueOnce(
      new ApiError(409, 'Veralteter Stand – Eintrag wurde zwischenzeitlich geändert.')
    );

    renderInbox();
    await screen.findByTestId('inbox-card-aiq-1');

    const card = screen.getByTestId('inbox-card-aiq-1');
    const newCol = screen.getByTestId('kanban-col-NEW');
    const dt = { setData: vi.fn(), getData: () => 'aiq-1', effectAllowed: 'move' };
    fireEvent.dragStart(card, { dataTransfer: dt });
    fireEvent.drop(newCol, { dataTransfer: dt });

    const banner = await screen.findByTestId('inbox-stale-banner');
    expect(banner).toHaveTextContent(/Veralteter Stand/i);

    const refreshBtn = within(banner).getByRole('button', { name: /Aktualisieren/i });
    fireEvent.click(refreshBtn);

    await waitFor(() => {
      expect(screen.queryByTestId('inbox-stale-banner')).not.toBeInTheDocument();
    });
  });

  it('renders mobile column tabs with counter badges and keeps status actions usable on narrow viewports', async () => {
    setMatchMedia(true);
    localStorage.setItem(INBOX_VIEW_MODE_STORAGE_KEY, 'kanban');

    renderInbox();
    const tabBar = await screen.findByTestId('inbox-mobile-tabs');
    expect(within(tabBar).getByRole('tab', { name: /Neu/i })).toBeInTheDocument();
    expect(within(tabBar).getByRole('tab', { name: /Wartend/i })).toBeInTheDocument();
    expect(within(tabBar).getByRole('tab', { name: /Review/i })).toBeInTheDocument();
    // TW-563: Spalten-Tabs sind mobil 44-px-Touch-Ziele
    for (const tab of within(tabBar).getAllByRole('tab')) expect(tab).toHaveClass('tw-touch-target');

    // Switch to Review tab and verify card + action button are rendered
    fireEvent.click(within(tabBar).getByRole('tab', { name: /Review/i }));
    await screen.findByText('Posteingang Kanban implementieren');
    expect(screen.getByRole('button', { name: /^Freigeben$/i })).toBeInTheDocument();
  });

  it('zeigt mehrdeutiges Vorschau-Feedback mit Screenshot und ordnet es einer Story zu (TW-322)', async () => {
    const feedbackItem = makeItem({
      id: 'preview-feedback-7',
      kind: 'PREVIEW_FEEDBACK',
      triage_status: 'NEW',
      title: 'Vorschau-Feedback zuordnen: Pilot',
      subtitle: 'Kundenportal · Stage: Vorschau · /checkout',
      detail: 'Schriftgröße hier zu klein\nErkannte Story-Markierungen: TW-12, TW-34',
      source_status: 'AMBIGUOUS',
      task_id: null,
      task_key: '',
      requires_confirmation_for: ['DONE'],
      primary_action_label: 'Verwerfen',
      preview_feedback_id: 7,
      preview_feedback_screenshot_url: '/api/v1/preview-shares/feedback/7/screenshot',
      preview_feedback_stories: [
        { task_id: 'task-a', task_key: 'TW-12', title: 'Bestellungen', is_candidate: true },
        { task_id: 'task-b', task_key: 'TW-34', title: 'Warenkorb', is_candidate: true },
      ],
      can_assign_feedback: true,
    });
    const getInbox = vi.spyOn(api, 'getInbox').mockResolvedValue(buildInboxResponse([feedbackItem], 'rev-fb'));
    const assignSpy = vi.spyOn(api, 'assignPreviewFeedback').mockResolvedValue({
      feedback_id: 7,
      task_id: 'task-b',
      task_key: 'TW-34',
      comment_id: 'comment-1',
      attachment_id: 'att-1',
    });

    renderInbox();

    const card = await screen.findByTestId('inbox-card-preview-feedback-7');
    expect(card).toHaveTextContent('Vorschau-Rückmeldung');
    expect(card).toHaveTextContent('Schriftgröße hier zu klein');
    const screenshot = within(card).getByAltText('Vorschau-Screenshot');
    expect(screenshot).toHaveAttribute('src', '/api/v1/preview-shares/feedback/7/screenshot');

    const callsBefore = getInbox.mock.calls.length;
    fireEvent.click(within(card).getByRole('button', { name: /TW-34/i }));

    await waitFor(() => expect(assignSpy).toHaveBeenCalledWith(7, 'task-b'));
    await waitFor(() => expect(getInbox.mock.calls.length).toBeGreaterThan(callsBefore));
  });

  it('bricht die Header-Toolbar bei schmaler Breite um und nutzt kein ungültiges min-w-12rem im Suchfeld (TW-560)', async () => {
    renderInbox();
    await screen.findByText('Posteingang Kanban implementieren');

    const refreshButton = screen.getByRole('button', { name: /^Aktualisieren$/i });
    const toolbar = refreshButton.parentElement;
    expect(toolbar).not.toBeNull();
    expect(toolbar).toHaveClass('flex', 'flex-wrap');
    expect(within(toolbar!).getByRole('button', { name: /Liste/i })).toBeInTheDocument();
    expect(within(toolbar!).getByRole('button', { name: /Kanban/i })).toBeInTheDocument();

    const searchInput = screen.getByPlaceholderText(/TW-Nr/i);
    const searchField = searchInput.closest('.p-icon-field');
    expect(searchField).not.toBeNull();
    expect(searchField).not.toHaveClass('min-w-12rem');
    expect(searchField).toHaveClass('w-full');
    expect((searchField as HTMLElement).style.minWidth).toBe('min(100%, 12rem)');
  });
});
