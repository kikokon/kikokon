import { expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { MemoryRouter } from 'react-router-dom';

const apiMock = vi.hoisted(() => ({
  searchPromptLogs: vi.fn(async () => ({ items: [], total: 0, available_models: [], available_purposes: [] })),
  getProjects: vi.fn(async () => [{ id: 'p-1', name: 'Kasse' }]),
  getPromptLogs: vi.fn(async () => [] as Array<Record<string, unknown>>),
}));
// Alles, was die Seite sonst lädt, ist hier leer
vi.mock('../api/client', () => ({
  api: new Proxy(apiMock as Record<string, unknown>, { get: (known, name: string) => known[name] ?? (async () => []) }),
}));
vi.mock('../context/ProjectContext', () => ({ useActiveProject: () => ({ activeProjectId: 'p-1' }) }));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: {} }) }));
vi.mock('../context/UserContext', () => ({ useUser: () => ({ currentUser: { username: 'admin-test', role: 'ADMIN' } }) }));
vi.mock('../context/ToastContext', () => {
  const notify = { success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() };
  return { useNotify: () => notify };
});
vi.mock('../components/RunIncidentNotice', () => ({
  TaskIncidentNotices: ({ projectId, showAll }: { projectId?: string; showAll?: boolean }) => (
    <p>{`Liste ${projectId} ${showAll ? 'alle' : 'offene'}`}</p>
  ),
}));

import { AiStudioPage } from './AiStudioPage';
import { setBasePath } from '../utils/basePath.testutil';

const open = (entry: string) =>
  render(
    <PrimeReactProvider>
      <MemoryRouter initialEntries={[entry]}><AiStudioPage /></MemoryRouter>
    </PrimeReactProvider>,
  );

it('wechselt in der Historie zwischen Prompts und Zwischenfällen des gewählten Projekts', async () => {
  open('/ai-studio?tab=history');
  expect(await screen.findByText('Keine passenden Audits oder Prompts gefunden.')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Zwischenfälle' }));
  expect(screen.getByText('Liste p-1 alle')).toBeInTheDocument();
  expect(screen.queryByText('Keine passenden Audits oder Prompts gefunden.')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Prompts & Audits' }));
  expect(screen.queryByText('Liste p-1 alle')).not.toBeInTheDocument();
});

it('öffnet die Zwischenfälle direkt über die Adresse', async () => {
  open('/ai-studio?tab=incidents');
  expect(await screen.findByText('Liste p-1 alle')).toBeInTheDocument();
});

it('nutzt .tw-toggle-bar für die Bereichs- und Unteransichts-Umschaltleisten (TW-584)', async () => {
  open('/ai-studio?tab=history');
  expect(await screen.findByText('Keine passenden Audits oder Prompts gefunden.')).toBeInTheDocument();

  const studioBar = screen.getByRole('button', { name: 'Konzept-Threads' }).parentElement;
  expect(studioBar).not.toBeNull();
  expect(studioBar).toHaveClass('tw-toggle-bar');
  for (const label of [
    /^KI-Läufe/,
    'Brainstorming & Entwurf',
    'Konzept-Threads',
    'Audit',
    /^Prompt-Historie/,
    'Skills',
    'Hilfe',
  ]) {
    expect(screen.getByRole('button', { name: label }).parentElement).toBe(studioBar);
  }

  const historyBar = screen.getByRole('button', { name: 'Prompts & Audits' }).parentElement;
  expect(historyBar).toHaveClass('tw-toggle-bar');
  expect(screen.getByRole('button', { name: 'Zwischenfälle' }).parentElement).toBe(historyBar);
});

it('rendert KI-Läufe und Prompt-Historie als gestapelte Karten unter 576 px mit mobiler Sortierung (TW-587)', async () => {
  apiMock.getPromptLogs.mockResolvedValueOnce([
    {
      id: 'log-b',
      prompt_purpose: 'BRAINSTORM',
      model_name: 'Model-B',
      prompt_text: 'Beta',
      response_text: 'Antwort B',
      duration_ms: 900,
      created_at: '2026-12-26T10:00:00Z',
    },
    {
      id: 'log-a',
      prompt_purpose: 'AUDIT',
      model_name: 'Model-A',
      prompt_text: 'Alpha',
      response_text: 'Antwort A',
      duration_ms: 300,
      created_at: '2026-12-26T11:00:00Z',
    },
  ]);

  open('/ai');
  expect((await screen.findAllByText('Model-A')).length).toBeGreaterThan(0);

  const runsTable = document.querySelector('.p-datatable');
  expect(runsTable).toHaveClass('p-datatable-responsive-stack');

  // PrimeReact rendert Spaltentitel in den Zellen für die gestapelte Kartenansicht
  const columnTitles = Array.from(document.querySelectorAll('.p-datatable-tbody .p-column-title')).map((el) =>
    el.textContent?.trim(),
  );
  expect(columnTitles).toContain('AUSFÜHRUNG');
  expect(columnTitles).toContain('STATUS');

  // Zeilenaktion erreichbar
  expect(screen.getAllByRole('button', { name: 'Öffnen' }).length).toBeGreaterThanOrEqual(2);

  // Mobile Sortierung nach Ausführung sortiert Model-A vor Model-B
  fireEvent.click(screen.getByRole('button', { name: 'Sortierung: KI-Läufe' }));
  const execOpt = Array.from(document.querySelectorAll('.p-dropdown-panel .p-dropdown-item')).find(
    (el) => el.textContent?.trim() === 'Ausführung',
  );
  expect(execOpt).toBeTruthy();
  fireEvent.click(execOpt as Element);
  const rows = Array.from(document.querySelectorAll('.p-datatable-tbody > tr'));
  expect(rows[0].textContent).toContain('Model-A');
  expect(rows[1].textContent).toContain('Model-B');

  // Auch Prompt-Historie nutzt Stack-Layout + mobile Sortierung
  fireEvent.click(screen.getByRole('button', { name: /^Prompt-Historie/ }));
  expect(await screen.findByText('Keine passenden Audits oder Prompts gefunden.')).toBeInTheDocument();
  expect(document.querySelector('.p-datatable')).toHaveClass('p-datatable-responsive-stack');
  expect(screen.getByRole('button', { name: 'Sortierung: Prompt-Historie' })).toBeInTheDocument();
});

it('die Hilfe übernimmt die Ansicht nur aus Fenstern der eigenen Installation (TW-846)', async () => {
  const visit = (key: string, pageTitle: string) => act(() => {
    window.dispatchEvent(new StorageEvent('storage', { key, newValue: JSON.stringify({ route: '/tasks', pageTitle }) }));
  });
  setBasePath('/org.example.kikokon-t');
  try {
    open('/ai?tab=help');
    await screen.findByText(/Aktuelle Ansicht mitgeben/);
    visit('/org.example.kikokon-t:tw_last_active_context', 'Eigene Seite');
    expect(screen.getByText('Eigene Seite')).toBeInTheDocument();
    visit('tw_last_active_context', 'Fremde Seite');
    visit('/org.example.kikokon-p:tw_last_active_context', 'Fremde Seite');
    expect(screen.getByText('Eigene Seite')).toBeInTheDocument();
  } finally {
    setBasePath('');
  }
});
