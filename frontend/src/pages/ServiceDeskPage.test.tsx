import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { MemoryRouter } from 'react-router-dom';

const active = vi.hoisted(() => ({ id: null as string | null, set: vi.fn() }));
const apiMock = vi.hoisted(() => ({
  getServiceDeskTickets: vi.fn(),
  getServiceDeskAdapters: vi.fn(),
  getProjects: vi.fn(),
  createTask: vi.fn(),
  updateTask: vi.fn(),
  uploadAttachment: vi.fn(),
  getAttachments: vi.fn(async (): Promise<unknown[]> => []),
  sendTicketWebhook: vi.fn(),
  getIncidents: vi.fn(async () => ({ items: [], total: 0 })),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));

vi.mock('../api/client', () => ({
  // Der Task-Dialog fragt noch weitere Listen ab, die hier keine Rolle spielen
  api: new Proxy(apiMock, { get: (target, key: string) => target[key as keyof typeof target] ?? (() => Promise.resolve([])) }),
}));
vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({ activeProjectId: active.id, activeProject: null, setActiveProjectId: active.set }),
}));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: {} }) }));
vi.mock('../context/ReleaseGateContext', () => ({
  useReleaseGate: () => (_context: unknown, run: (id?: string) => unknown) => run(),
}));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/UserContext', () => ({ useUser: () => ({ currentUser: { id: 1, username: 'po', display_name: 'PO', role: 'PRODUCT_OWNER' } }) }));
vi.mock('../components/CommentStream', () => ({ CommentStream: () => null }));
vi.mock('../components/PublicRoadmapPanel', () => ({ PublicRoadmapPanel: () => null }));

import {
  FALLBACK_ADAPTERS,
  ServiceDeskPage,
  buildSimulatorWebhookPayload,
  buildTaskDeepLinkUrl,
  buildTicketAiProfileOptions,
  getExternalTicketId,
  getTicketStatusMeta,
  ticketAiPayload,
} from './ServiceDeskPage';

describe('ServiceDeskPage helpers', () => {
  it('falls back to the vendor-neutral generic webhook adapter only (TW-508)', () => {
    expect(FALLBACK_ADAPTERS.map((a) => a.id)).toEqual(['generic']);
    expect(FALLBACK_ADAPTERS[0].webhook_path).toBe('/api/v1/servicedesk/webhook/generic');
  });

  it('sends every simulated ticket with external_ticket_id to the general webhook (TW-508)', () => {
    expect(buildSimulatorWebhookPayload('TICKET-1', { title: 'T', description: 'D' })).toEqual({
      external_ticket_id: 'TICKET-1',
      title: 'T',
      description: 'D',
    });
  });

  it('builds a direct task deep-link URL with return breadcrumb to Service Desk', () => {
    const taskId = '11111111-2222-3333-4444-555555555555';
    const url = buildTaskDeepLinkUrl(taskId);
    expect(url).toBe(
      '/tasks?task=11111111-2222-3333-4444-555555555555&returnTo=%2Fservicedesk&returnLabel=Service%20Desk'
    );
  });

  it('maps ticket statuses to German labels and PrimeReact severities', () => {
    expect(getTicketStatusMeta('TASK_CREATED')).toEqual({ label: 'In Entwicklung', severity: 'success' });
    expect(getTicketStatusMeta('RESOLVED')).toEqual({ label: 'Gelöst', severity: 'info' });
    expect(getTicketStatusMeta('IN_ANALYSIS')).toEqual({ label: 'KI-Analyse', severity: 'warning' });
    expect(getTicketStatusMeta('NEW')).toEqual({ label: 'Neu', severity: 'secondary' });
    expect(getTicketStatusMeta('CLOSED')).toEqual({ label: 'Geschlossen', severity: 'secondary' });
  });

  it('offers the default first and only enabled CLI profiles for the ticket analysis (TW-75)', () => {
    const profiles = [
      { id: 'worker-agy', name: 'Google Antigravity CLI', kind: 'CLI', enabled: true },
      { id: 'worker-claude', name: 'Claude Code CLI', kind: 'CLI', enabled: true },
      { id: 'worker-codex', name: 'Codex CLI', kind: 'CLI', enabled: false },
      { id: 'gateway', name: 'LiteLLM', kind: 'GATEWAY', enabled: true },
    ];
    expect(buildTicketAiProfileOptions(profiles, undefined)).toEqual([
      { label: 'Standard (Google Antigravity CLI, bei Fehlschlag Claude)', value: '' },
      { label: 'Google Antigravity CLI', value: 'worker-agy' },
      { label: 'Claude Code CLI', value: 'worker-claude' },
    ]);
    expect(buildTicketAiProfileOptions(profiles, 'worker-claude')[0].label).toBe('Standard aus den Einstellungen (Claude Code CLI)');
    // eine Route auf ein abgeschaltetes Profil gilt nicht: das Backend fällt dann ebenfalls auf das alte Verhalten zurück
    expect(buildTicketAiProfileOptions(profiles, 'worker-codex')[0].label).toBe('Standard (Google Antigravity CLI, bei Fehlschlag Claude)');
    expect(buildTicketAiProfileOptions(undefined, undefined)).toHaveLength(1);
  });

  it('sends the chosen model only when the analysis is switched on (TW-75)', () => {
    expect(ticketAiPayload(true, '')).toEqual({ auto_reproduce_with_ai: true });
    expect(ticketAiPayload(true, 'worker-claude')).toEqual({ auto_reproduce_with_ai: true, ai_profile_id: 'worker-claude' });
    expect(ticketAiPayload(false, 'worker-claude')).toEqual({ auto_reproduce_with_ai: false });
  });

  it('prefers external_ticket_id and falls back to legacy helix_ticket_id (TW-426)', () => {
    expect(getExternalTicketId({ external_ticket_id: 'SUP-42', helix_ticket_id: 'INC-1' })).toBe('SUP-42');
    expect(getExternalTicketId({ helix_ticket_id: 'INC-99' })).toBe('INC-99');
    expect(getExternalTicketId({})).toBe('');
  });
});

describe('ServiceDeskPage responsive table (TW-587)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getServiceDeskAdapters.mockResolvedValue(FALLBACK_ADAPTERS);
    apiMock.getProjects.mockResolvedValue([]);
    apiMock.getServiceDeskTickets.mockResolvedValue([
      {
        id: 't-1',
        external_ticket_id: 'SUP-200',
        title: 'Zweiter Fehler',
        description: 'Details',
        submitter_email: 'user-b@example.org',
        severity: '2_HIGH',
        status: 'NEW',
        created_task_id: null,
        created_task_key: null,
        is_archived: false,
        created_at: '2026-12-26T10:00:00Z',
      },
      {
        id: 't-2',
        external_ticket_id: 'SUP-100',
        title: 'Erster Fehler',
        description: 'Details',
        submitter_email: 'user-a@example.org',
        severity: '1_CRITICAL',
        status: 'TASK_CREATED',
        created_task_id: 'task-1',
        created_task_key: 'TW-10',
        is_archived: false,
        created_at: '2026-12-26T11:00:00Z',
      },
    ]);
  });

  it('rendert Tickets als gestapelte Karten unter 576 px mit mobiler Sortierung und allen Zeilenaktionen', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter>
          <ServiceDeskPage />
        </MemoryRouter>
      </PrimeReactProvider>,
    );

    expect(await screen.findByText('Zweiter Fehler')).toBeInTheDocument();

    const tableRoot = document.querySelector('.p-datatable');
    expect(tableRoot).toHaveClass('p-datatable-responsive-stack');

    const columnTitles = Array.from(document.querySelectorAll('.p-datatable-tbody .p-column-title')).map((el) =>
      el.textContent?.trim(),
    );
    expect(columnTitles).toContain('Ticket-ID');
    expect(columnTitles).toContain('Aktionen');

    // Zeilenaktionen bleiben erreichbar
    expect(screen.getByRole('button', { name: 'Task anlegen' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'TW-10' })).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'KI-Support Analyse & Details' })).toHaveLength(2);
    expect(screen.getAllByRole('button', { name: 'Ticket archivieren' })).toHaveLength(2);

    // Mobile Sortierung nach Titel sortiert „Erster Fehler“ vor „Zweiter Fehler“
    fireEvent.click(screen.getByRole('button', { name: 'Sortierung: Tickets' }));
    const titleOpt = Array.from(document.querySelectorAll('.p-dropdown-panel .p-dropdown-item')).find(
      (el) => el.textContent?.trim() === 'Titel & Melder',
    );
    expect(titleOpt).toBeTruthy();
    fireEvent.click(titleOpt as Element);

    const rows = Array.from(document.querySelectorAll('.p-datatable-tbody > tr'));
    expect(rows[0].textContent).toContain('Erster Fehler');
    expect(rows[1].textContent).toContain('Zweiter Fehler');
  });
});

describe('Bilder am Change-Request-Task (TW-863)', () => {
  const created = {
    id: 'task-9', task_key: 'TW-9', title: 'CR', description: '', status: 'TODO', ui_phase: '', priority: 'MEDIUM', category: 'GENERAL',
    required_skill: 'none', tags: [], story_points: 3, created_at: '2026-12-31T00:00:00Z', updated_at: '2026-12-31T00:00:00Z',
  };
  const uploads = () => apiMock.uploadAttachment.mock.calls.map(([file, target]) => [file.name, target.task_id]);

  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
    apiMock.getServiceDeskAdapters.mockResolvedValue(FALLBACK_ADAPTERS);
    apiMock.getProjects.mockResolvedValue([]);
    apiMock.getServiceDeskTickets.mockResolvedValue([{
      id: 't-1', external_ticket_id: 'SUP-1', title: 'Fehler', description: 'Details', submitter_email: 'user@example.org', severity: '3_MEDIUM',
      status: 'NEW', created_task_id: null, created_task_key: null, is_archived: false, created_at: '2026-12-31T10:00:00Z',
    }]);
    apiMock.createTask.mockResolvedValue(created);
    apiMock.updateTask.mockResolvedValue(created);
  });

  async function openWithImages(...names: string[]) {
    render(<PrimeReactProvider><MemoryRouter><ServiceDeskPage /></MemoryRouter></PrimeReactProvider>);
    fireEvent.click((await screen.findAllByRole('button', { name: 'KI-Support Analyse & Details' }))[0]);
    fireEvent.click(await screen.findByRole('button', { name: 'Change Request als Task anlegen' }));
    await waitFor(() => expect(document.querySelector('#title')).not.toBeNull());
    fireEvent.change(document.querySelector('#title')?.closest('.p-dialog')?.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: names.map((name) => new File(['x'], name, { type: 'image/png' })) },
    });
    await screen.findByText(names[names.length - 1]);
  }
  const save = () => fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));

  it('lädt die Bilder zum neuen Task hoch', async () => {
    apiMock.uploadAttachment.mockResolvedValue({});
    await openWithImages('eins.png', 'zwei.png');
    save();
    await waitFor(() => expect(document.querySelector('#title')).toBeNull());
    expect(uploads()).toEqual([['eins.png', 'task-9'], ['zwei.png', 'task-9']]);
    expect(notifyMock.success).toHaveBeenCalledTimes(1);
    expect(notifyMock.error).not.toHaveBeenCalled();
  });

  it('behält nicht gespeicherte Bilder im Dialog und legt den Task kein zweites Mal an', async () => {
    apiMock.uploadAttachment.mockResolvedValueOnce({}).mockRejectedValueOnce(new Error('blockiert'));
    await openWithImages('eins.png', 'zwei.png');
    save();
    await waitFor(() => expect(notifyMock.error).toHaveBeenCalledWith(expect.stringMatching(/TW-9 gespeichert.*noch im Dialog.*blockiert/)));
    expect(notifyMock.success).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByText('eins.png')).toBeNull());
    expect(screen.getByText('zwei.png')).toBeInTheDocument();

    apiMock.uploadAttachment.mockClear().mockResolvedValue({});
    save();
    await waitFor(() => expect(document.querySelector('#title')).toBeNull());
    expect(uploads()).toEqual([['zwei.png', 'task-9']]);
    expect(apiMock.createTask).toHaveBeenCalledTimes(1);
    expect(apiMock.updateTask).toHaveBeenCalledWith('task-9', expect.anything());
  });
});

describe('Bilder am simulierten Ticket (TW-863)', () => {
  const image = (name: string) => new File(['x'], name, { type: 'image/png' });
  const names = () => apiMock.uploadAttachment.mock.calls.map(([file]) => file.name);
  const sendButton = () => within(screen.getByRole('dialog')).getByRole('button', { name: /absenden/i });

  const openSimulator = async (...files: string[]) => {
    vi.clearAllMocks();
    apiMock.uploadAttachment.mockReset();
    apiMock.getAttachments.mockResolvedValue([]);
    apiMock.getServiceDeskAdapters.mockResolvedValue([...FALLBACK_ADAPTERS, { ...FALLBACK_ADAPTERS[0], id: 'po-test', name: 'Anderes System' }]);
    apiMock.getProjects.mockResolvedValue([{ id: 'p-a', name: 'Projekt A' }, { id: 'p-b', name: 'Projekt B' }]);
    apiMock.getServiceDeskTickets.mockResolvedValue([]);
    apiMock.sendTicketWebhook.mockResolvedValue({ id: 'ticket-1' });
    render(<PrimeReactProvider><MemoryRouter><ServiceDeskPage /></MemoryRouter></PrimeReactProvider>);
    fireEvent.click(await screen.findByRole('button', { name: 'Neues Ticket simulieren' }));
    const dialog = await screen.findByRole('dialog');
    dialog.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>('input.p-inputtext, textarea').forEach((field) => {
      if (!field.value) fireEvent.change(field, { target: { value: 'Fehler' } });
    });
    fireEvent.change(dialog.querySelector('input[type="file"]') as HTMLInputElement, { target: { files: files.map(image) } });
    await screen.findByText(files[files.length - 1]);
  };

  it('ein erneuter Versuch lädt schon gespeicherte Bilder nicht noch einmal hoch', async () => {
    await openSimulator('eins.png', 'zwei.png');
    apiMock.uploadAttachment.mockResolvedValueOnce({}).mockRejectedValueOnce(new Error('blockiert')).mockResolvedValue({});
    fireEvent.click(sendButton());
    await waitFor(() => expect(notifyMock.error).toHaveBeenCalledWith(expect.stringContaining('blockiert')));
    await waitFor(() => expect(screen.queryByText('eins.png')).toBeNull());
    await waitFor(() => expect(sendButton()).toBeEnabled());
    fireEvent.click(sendButton());
    await waitFor(() => expect(names()).toEqual(['eins.png', 'zwei.png', 'zwei.png']));
  });

  it('nimmt während des Sendens kein Bild an, das danach verloren ginge', async () => {
    await openSimulator('eins.png', 'zwei.png');
    let finish: (value: unknown) => void = () => {};
    apiMock.uploadAttachment.mockImplementationOnce(() => new Promise((done) => { finish = done; })).mockRejectedValueOnce(new Error('blockiert'));
    fireEvent.click(sendButton());
    await waitFor(() => expect(names()).toEqual(['eins.png']));
    const paste = () => {
      const event = new Event('paste', { bubbles: true, cancelable: true });
      Object.assign(event, { clipboardData: { items: [{ type: 'image/png', getAsFile: () => image('x.png') }] } });
      act(() => { window.dispatchEvent(event); });
    };
    paste();
    expect(screen.getByText(/Bilder \(2\)/)).toBeInTheDocument();
    expect(document.querySelector('.p-dialog-content')).toHaveAttribute('inert');
    await act(async () => finish({}));
    await waitFor(() => expect(notifyMock.error).toHaveBeenCalled());
    await waitFor(() => expect(sendButton()).toBeEnabled());
    expect(screen.getByText('zwei.png')).toBeInTheDocument();
    expect(document.querySelector('.p-dialog-content')).not.toHaveAttribute('inert');
  });

  const choose = async (label: string, name: string) => {
    const field = within(screen.getByRole('dialog')).getByText(label).parentElement as HTMLElement;
    fireEvent.click(field.querySelector('.p-dropdown') as HTMLElement);
    fireEvent.click(await screen.findByText(name, { selector: '.p-dropdown-item, .p-dropdown-item *' }));
    await waitFor(() => expect(field.querySelector('.p-dropdown-label')).toHaveTextContent(name));
  };

  describe('mit aktivem Projekt', () => {
    const sentProjects = () => apiMock.sendTicketWebhook.mock.calls.map(([, payload]) => payload.project_id);
    beforeEach(() => { active.id = 'p-a'; });
    afterEach(() => { active.id = null; });

    it('behält das gewählte Projekt, wenn ein Bild scheitert und die Liste neu lädt', async () => {
      await openSimulator('eins.png');
      expect(within(screen.getByRole('dialog')).getAllByText('Projekt A').length).toBeGreaterThan(0);
      await choose('Zugeordnetes Projekt', 'Projekt B');
      apiMock.uploadAttachment.mockRejectedValueOnce(new Error('blockiert')).mockResolvedValue({});
      fireEvent.click(sendButton());
      await waitFor(() => expect(notifyMock.error).toHaveBeenCalled());
      await waitFor(() => expect(sendButton()).toBeEnabled());
      fireEvent.click(sendButton());
      await waitFor(() => expect(sentProjects()).toEqual(['p-b', 'p-b']));
      await waitFor(() => expect(active.set).toHaveBeenCalledWith('p-b'));
    });

    it('behält es auch, wenn eine Liste erst nach der Auswahl eintrifft', async () => {
      await openSimulator('eins.png');
      let finish: (value: unknown) => void = () => {};
      apiMock.getServiceDeskTickets.mockImplementationOnce(() => new Promise((done) => { finish = done; }));
      fireEvent.click(document.querySelector('[aria-label="Aktualisieren"]') as HTMLElement);
      await choose('Zugeordnetes Projekt', 'Projekt B');
      await act(async () => finish([]));
      apiMock.uploadAttachment.mockResolvedValue({});
      fireEvent.click(sendButton());
      await waitFor(() => expect(sentProjects()).toEqual(['p-b']));
    });
  });

  it('sperrt alle Eingaben während „Erneut hochladen“ und behält das Bild, wenn es wieder scheitert', async () => {
    await openSimulator('eins.png');
    apiMock.uploadAttachment.mockRejectedValueOnce(new Error('blockiert'));
    fireEvent.click(sendButton());
    const retry = await screen.findByRole('button', { name: 'eins.png erneut hochladen' });
    await waitFor(() => expect(sendButton()).toBeEnabled());
    const content = () => document.querySelector('.p-dialog-content');
    expect(content()).not.toHaveAttribute('inert');
    let fail: (reason: Error) => void = () => {};
    apiMock.uploadAttachment.mockImplementationOnce(() => new Promise((_done, reject) => { fail = reject; }));
    fireEvent.click(retry);
    await waitFor(() => expect(names()).toHaveLength(2));
    expect(content()).toHaveAttribute('inert');
    expect(sendButton()).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Abbrechen' })).toBeDisabled();
    await act(async () => fail(new Error('blockiert')));
    expect(await screen.findByText('eins.png')).toBeInTheDocument();
    await waitFor(() => expect(content()).not.toHaveAttribute('inert'));
  });

  const setTicketId = async (from: string, to: string) => {
    const field = Array.from(screen.getByRole('dialog').querySelectorAll('input')).find((input) => input.value === from) as HTMLInputElement;
    fireEvent.change(field, { target: { value: to } });
  };
  const sentId = () => apiMock.sendTicketWebhook.mock.calls[0][1].external_ticket_id as string;

  it.each([
    ['Ticket-ID', () => setTicketId(sentId(), 'TICKET-1'), () => setTicketId('TICKET-1', sentId())],
    ['Projekt', () => choose('Zugeordnetes Projekt', 'Projekt B'), () => choose('Zugeordnetes Projekt', 'Projekt A')],
    ['Ticketsystem', () => choose('Ticketsystem-Adapter', 'Anderes System'), () => choose('Ticketsystem-Adapter', FALLBACK_ADAPTERS[0].name)],
  ])('lädt Bilder nur an das angelegte Ticket, solange der Dialog es zeigt: %s gewechselt und zurück', async (_name, change, changeBack) => {
    await openSimulator('eins.png');
    apiMock.uploadAttachment.mockRejectedValueOnce(new Error('blockiert')).mockResolvedValue({});
    const retry = (name = 'eins.png') => screen.queryByRole('button', { name: `${name} erneut hochladen` });
    expect(retry()).toBeNull();
    fireEvent.click(sendButton());
    await waitFor(() => expect(retry()).not.toBeNull());
    await waitFor(() => expect(sendButton()).toBeEnabled());

    await change();
    expect(retry()).toBeNull();
    // Ein weiteres Bild wartet, statt an das alte Ticket zu gehen
    fireEvent.change(screen.getByRole('dialog').querySelector('input[type="file"]') as HTMLInputElement, { target: { files: [image('zwei.png')] } });
    expect(await screen.findByText('zwei.png')).toBeInTheDocument();
    expect(screen.getByText('eins.png')).toBeInTheDocument();
    expect(names()).toEqual(['eins.png']);

    await changeBack();
    expect(retry('zwei.png')).not.toBeNull();
    fireEvent.click(retry() as HTMLElement);
    await waitFor(() => expect(screen.queryByText('eins.png')).toBeNull());
    expect(apiMock.uploadAttachment).toHaveBeenLastCalledWith(expect.objectContaining({ name: 'eins.png' }), expect.objectContaining({ ticket_id: 'ticket-1' }));
    expect(screen.getByText('zwei.png')).toBeInTheDocument();
    expect(apiMock.sendTicketWebhook).toHaveBeenCalledTimes(1);
  });
});
