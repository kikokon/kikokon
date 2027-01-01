import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React, { useState } from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

const settingsState = {
  settings: {
    automation_run_timeout_minutes: 60,
    max_context_tokens: 60000,
    cost_per_1k_tokens_eur: 0.012,
    ai_worker_profiles: [] as Array<Record<string, unknown>>,
    ai_worker_routes: {} as Record<string, string>,
  },
};

const apiMock = vi.hoisted(() => ({
  searchPromptLogs: vi.fn(),
  getSuperpowersSkills: vi.fn(),
  getTaskWorktree: vi.fn(),
  getTaskWorktreePreview: vi.fn(),
  getExecutionRuns: vi.fn(),
  getExecutionRun: vi.fn(),
  getTaskFreshness: vi.fn(),
  getProjects: vi.fn(),
  executeWorkerCli: vi.fn(),
  getTaskPullRequest: vi.fn(),
}));

const notifyMock = vi.hoisted(() => ({
  success: vi.fn(),
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({
    currentUser: { username: 'admin-test', role: 'ADMIN' },
    canWrite: true,
    hasRole: () => true,
  }),
}));
vi.mock('../context/SettingsContext', () => ({
  useSettings: () => ({ settings: settingsState.settings, loading: false, refreshSettings: vi.fn() }),
}));
vi.mock('../hooks/useImplementationRelease', () => ({
  useImplementationRelease: () => ({
    runWithRelease: async (_opts: unknown, fn: () => Promise<unknown>) => fn(),
    dialog: null,
  }),
}));

import { AiAssistantModal } from './AiAssistantModal';
import { ProjectTestScopesEditor, normalizeScopesForPayload } from './ProjectTestScopesEditor';
import { runFacts } from '../utils/runDisplay';

describe('TW-711: Laufzeitanzeige für Schärfung (15:00) vs. Umsetzung und Prüfbereichs-Ergebnisse', () => {
  beforeEach(() => {
    settingsState.settings = {
      automation_run_timeout_minutes: 60,
      max_context_tokens: 60000,
      cost_per_1k_tokens_eur: 0.012,
      ai_worker_profiles: [],
      ai_worker_routes: {},
    };
    apiMock.searchPromptLogs.mockResolvedValue({
      items: [], total: 0, limit: 20, offset: 0, available_models: [], available_purposes: [],
    });
    apiMock.getSuperpowersSkills.mockResolvedValue([
      { id: 'test-driven-development', name: 'TDD', phase: 'IMPLEMENTATION', is_implementation_default: true, token_weight: '~100', instruction: '' },
      { id: 'grill-me', name: 'Grill Me', phase: 'REFINEMENT', is_implementation_default: false, token_weight: '~100', instruction: '' },
    ]);
    apiMock.getTaskWorktree.mockRejectedValue(new Error('Kein Worktree'));
    apiMock.getTaskWorktreePreview.mockRejectedValue(new Error('Keine Vorschau'));
    apiMock.getExecutionRuns.mockResolvedValue([]);
    apiMock.getExecutionRun.mockResolvedValue(null);
    apiMock.getTaskFreshness.mockResolvedValue({
      stale: true,
      since_commit: 'abcdef1234567',
      changed_files: ['backend/app.py'],
    });
    apiMock.getProjects.mockResolvedValue([{ id: 'p-1', name: 'Projekt' }]);
    apiMock.getTaskPullRequest.mockRejectedValue(new Error('Kein PR'));
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it('zeigt bei einer gestarteten Schärfung / 15:00 und bei einer Umsetzung das Limit aus den Einstellungen', async () => {
    apiMock.executeWorkerCli.mockResolvedValueOnce({
      success: true,
      run_id: 'run-ref-1',
      status: 'PENDING',
      cli: 'claude',
      model: 'claude',
      output: '',
      duration_ms: 0,
    });
    apiMock.getExecutionRun.mockImplementation(() => new Promise(() => undefined));

    const { unmount } = render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t1" taskTitle="Feature" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );

    const refineBtn = await screen.findByRole('button', { name: 'Mit KI nachschärfen' });
    fireEvent.click(refineBtn);

    await waitFor(() => expect(screen.getByText(/\/ 15:00/)).toBeInTheDocument());
    unmount();

    // Umsetzung zeigt das Limit aus den Einstellungen (60:00)
    apiMock.executeWorkerCli.mockResolvedValueOnce({
      success: true,
      run_id: 'run-impl-1',
      status: 'PENDING',
      cli: 'claude',
      model: 'claude',
      output: '',
      duration_ms: 0,
    });
    render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t1" taskTitle="Feature" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('button', { name: 'KI-Umsetzung starten' }));
    await waitFor(() => expect(screen.getByText(/\/ 60:00/)).toBeInTheDocument());
  });

  it('zeigt auch nach erneutem Öffnen des Dialogs bei laufender Schärfung / 15:00', async () => {
    apiMock.getExecutionRuns.mockResolvedValueOnce([
      {
        id: 'run-ref-reopen',
        title: 'Schärfung',
        model_name: 'claude',
        skill_used: 'grill-me',
        status: 'PENDING',
        phase: 'LAEUFT',
        summary: '',
        steps: [],
        total_duration_ms: 0,
        timeout_sec: 900,
        started_at: new Date().toISOString(),
        created_at: new Date().toISOString(),
      },
    ]);
    apiMock.getExecutionRun.mockImplementation(() => new Promise(() => undefined));

    render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t1" taskTitle="Feature" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText(/\/ 15:00/)).toBeInTheDocument());
  });

  it('zeigt je Prüfbereich das Ergebnis einschließlich „nicht betroffen“ in runFacts', () => {
    const facts = runFacts({
      status: 'SUCCESS',
      created_at: '2026-12-28T10:00:00Z',
      cli_outcome: 'OK',
      test_evidence: 'TW_TESTS: 42 passed',
      test_scope_results: [
        { id: 'backend', label: 'Backend', affected: false, status: 'not_affected', evidence: 'nicht betroffen', triggering_files: [] },
        { id: 'frontend', label: 'Frontend', affected: true, status: 'passed', evidence: 'Tests 42 passed', triggering_files: ['frontend/src/App.tsx'] },
      ],
    });
    expect(facts).toContainEqual({ label: 'Tests: Backend', value: 'nicht betroffen' });
    expect(facts).toContainEqual({ label: 'Tests: Frontend', value: 'Tests 42 passed' });
  });

  it('erlaubt ADMIN das Bearbeiten von Prüfbereichen und sperrt die Felder für Nicht-ADMIN', () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <ProjectTestScopesEditor value={{}} disabled={true} onChange={onChange} />,
    );
    expect(screen.getByText(/Nur Administratoren \(ADMIN\) dürfen Prüfbereiche ändern/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Prüfbereich hinzufügen' })).toBeDisabled();

    rerender(<ProjectTestScopesEditor value={{}} disabled={false} onChange={onChange} />);
    fireEvent.click(screen.getByRole('button', { name: 'Prüfbereich hinzufügen' }));
    expect(onChange).toHaveBeenCalledWith({
      scopes: [{ id: '', label: '', paths: [], commands: [], notes: '' }],
    });

    expect(
      normalizeScopesForPayload({
        scopes: [{ id: '', label: 'Frontend', paths: [' frontend/** '], commands: [' npm run verify '], notes: '' }],
        neutral_paths: [' CHANGELOG.md '],
        cross_reference_paths: [' backend/VERSION '],
      }),
    ).toEqual({
      scopes: [{ id: 'frontend', label: 'Frontend', paths: ['frontend/**'], commands: ['npm run verify'], notes: '' }],
      neutral_paths: ['CHANGELOG.md'],
      cross_reference_paths: ['backend/VERSION'],
    });
  });

  it('erhält Leerzeichen und Zeilenumbrüche beim Tippen Zeichen für Zeichen und bereinigt erst beim Speichern', () => {
    let latest: ReturnType<typeof normalizeScopesForPayload> = {};
    const Harness: React.FC = () => {
      const [scopes, setScopes] = useState({
        scopes: [{ id: 'backend', label: 'Backend', paths: [], commands: [], notes: '' }],
        neutral_paths: [],
        cross_reference_paths: [],
      });
      latest = scopes;
      return <ProjectTestScopesEditor value={scopes} disabled={false} onChange={(next) => setScopes(next as typeof scopes)} />;
    };

    const typeCharByChar = (el: HTMLTextAreaElement, text: string) => {
      let current = el.value;
      for (const ch of text) {
        current += ch;
        fireEvent.change(el, { target: { value: current } });
        expect(el.value).toBe(current);
      }
    };

    render(<Harness />);

    const cmdInput = screen.getByLabelText('Prüfbefehle (einer je Zeile)') as HTMLTextAreaElement;
    typeCharByChar(cmdInput, 'cd backend && x\n  python manage.py check  \n');
    expect(cmdInput.value).toBe('cd backend && x\n  python manage.py check  \n');

    const pathInput = screen.getByLabelText('Pfadmuster (eins je Zeile)') as HTMLTextAreaElement;
    typeCharByChar(pathInput, 'backend/**\n\n  scripts/a b.py  ');
    expect(pathInput.value).toBe('backend/**\n\n  scripts/a b.py  ');

    const neutralInput = screen.getByLabelText('Neutrale Dateien (eins je Zeile)') as HTMLTextAreaElement;
    typeCharByChar(neutralInput, 'CHANGELOG.md\n  docs/my notes.md  ');
    expect(neutralInput.value).toBe('CHANGELOG.md\n  docs/my notes.md  ');

    const crossRefInput = screen.getByLabelText('Querbezüge (eins je Zeile)') as HTMLTextAreaElement;
    typeCharByChar(crossRefInput, 'backend/VERSION\n  frontend/vite.config.ts  ');
    expect(crossRefInput.value).toBe('backend/VERSION\n  frontend/vite.config.ts  ');

    expect(normalizeScopesForPayload(latest)).toEqual({
      scopes: [
        {
          id: 'backend',
          label: 'Backend',
          paths: ['backend/**', 'scripts/a b.py'],
          commands: ['cd backend && x', 'python manage.py check'],
          notes: '',
        },
      ],
      neutral_paths: ['CHANGELOG.md', 'docs/my notes.md'],
      cross_reference_paths: ['backend/VERSION', 'frontend/vite.config.ts'],
    });
  });
});
