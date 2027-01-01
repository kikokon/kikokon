import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { SuperpowersSkill } from '../types';
import { AiAssistantModal, resolveSkillForImplementation } from './AiAssistantModal';

const SKILLS: SuperpowersSkill[] = [
  {
    id: 'grill-me',
    name: 'Grill Me (Anforderungen schärfen)',
    phase: 'REFINEMENT',
    is_implementation_default: false,
    token_weight: '~140 tokens',
    instruction: '',
  },
  {
    id: 'brainstorming-design',
    name: 'Architecture & Brainstorming',
    phase: 'REFINEMENT',
    is_implementation_default: false,
    token_weight: '~110 tokens',
    instruction: '',
  },
  {
    id: 'test-driven-development',
    name: 'Test-Driven Development (TDD)',
    phase: 'IMPLEMENTATION',
    is_implementation_default: true,
    token_weight: '~120 tokens',
    instruction: '',
  },
  {
    id: 'systematic-debugging',
    name: 'Systematic Debugging',
    phase: 'IMPLEMENTATION',
    is_implementation_default: false,
    token_weight: '~130 tokens',
    instruction: '',
  },
];

describe('resolveSkillForImplementation (Smart-Guard)', () => {
  it('switches automatically from REFINEMENT skills to TDD default', () => {
    const res = resolveSkillForImplementation('grill-me', SKILLS);
    expect(res.effectiveSkill).toBe('test-driven-development');
    expect(res.guardMessage).toContain('Grill Me');
    expect(res.guardMessage).toContain('Test-Driven Development');

    const brainstorm = resolveSkillForImplementation('brainstorming-design', SKILLS);
    expect(brainstorm.effectiveSkill).toBe('test-driven-development');
    expect(brainstorm.guardMessage).toContain('Architecture & Brainstorming');
  });

  it('preselects TDD default when no skill is set', () => {
    const res = resolveSkillForImplementation('none', SKILLS);
    expect(res.effectiveSkill).toBe('test-driven-development');
    expect(res.guardMessage).toContain('Kein Umsetzungs-Skill');
  });

  it('keeps an existing IMPLEMENTATION skill without switching', () => {
    const res = resolveSkillForImplementation('systematic-debugging', SKILLS);
    expect(res.effectiveSkill).toBe('systematic-debugging');
    expect(res.guardMessage).toBeNull();
  });
});

describe('Merge-Prüfung im KI-Dialog', () => {
  afterEach(() => vi.restoreAllMocks());

  it.each([
    { ci_state: 'none', sync_ci_required: true, after_sync: false, disabled: false },
    { ci_state: 'pending', sync_ci_required: false, after_sync: true, disabled: true },
  ] as const)('prüft den Merge nach dem Abgleich bei CI-Status $ci_state', async (state) => {
    vi.spyOn(api, 'searchPromptLogs').mockResolvedValue({
      items: [], total: 0, limit: 20, offset: 0, available_models: [], available_purposes: [],
    });
    vi.spyOn(api, 'getSuperpowersSkills').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskWorktree').mockRejectedValue(new Error('Kein Worktree'));
    vi.spyOn(api, 'getTaskWorktreePreview').mockRejectedValue(new Error('Keine Vorschau'));
    vi.spyOn(api, 'getExecutionRuns').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskFreshness').mockRejectedValue(new Error('Kein Abgleich'));
    vi.spyOn(api, 'getTaskPullRequest').mockResolvedValue({
      exists: true, number: 42, url: '', state: 'open', merged: false, mergeable: true,
      ci_description: '', message: '', approved: !state.sync_ci_required, ...state,
    });
    vi.spyOn(api, 'getTaskMergeCheck').mockResolvedValue({
      enabled: true, ok_to_merge: true, requires_override: false, allow_override: false, hard_block_reason: null,
      task_release: null, blockers: [], earlier_open_releases: [], merged_overlaps: [], reasons: [],
    });
    render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t1" taskTitle="Abgleich" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );
    const merge = await screen.findByRole('button', { name: 'PR mergen & schließen' });
    expect(merge.hasAttribute('disabled')).toBe(state.disabled);
  });

  it('bietet Freigabelinks für eine bereite APEX-Einzelvorschau an', async () => {
    vi.spyOn(api, 'searchPromptLogs').mockResolvedValue({
      items: [], total: 0, limit: 20, offset: 0, available_models: [], available_purposes: [],
    });
    vi.spyOn(api, 'getSuperpowersSkills').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskWorktree').mockRejectedValue(new Error('Kein Worktree'));
    vi.spyOn(api, 'getTaskWorktreePreview').mockRejectedValue(new Error('Keine Vorschau'));
    vi.spyOn(api, 'getExecutionRuns').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskFreshness').mockRejectedValue(new Error('Kein Abgleich'));
    vi.spyOn(api, 'getTaskMergeCheck').mockRejectedValue(new Error('Kein Merge-Check'));
    vi.spyOn(api, 'getTaskPullRequest').mockResolvedValue({
      exists: true, number: 42, url: '', state: 'open', merged: false, mergeable: true,
      ci_state: 'success', ci_description: '', message: '', apex_preview_available: true,
      apex_preview: {
        app_id: 9100, status: 'ready', url: 'https://preview.test/ords/f?p=9100', commit_sha: 'a'.repeat(40),
        message: '',
      },
    });
    const list = vi.spyOn(api, 'listPreviewShares').mockResolvedValue([]);

    render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t1" taskTitle="APEX-Story" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('button', { name: 'Freigabelinks' }));
    expect(await screen.findByRole('button', { name: 'Link erstellen' })).toBeVisible();
    expect(list).toHaveBeenCalledWith('pr', 't1');
  });

  it('zeigt bei einer harten Release-Sperre den Releaseplan-Hinweis und sperrt den Merge', async () => {
    vi.spyOn(api, 'searchPromptLogs').mockResolvedValue({
      items: [],
      total: 0,
      limit: 20,
      offset: 0,
      available_models: [],
      available_purposes: [],
    });
    vi.spyOn(api, 'getSuperpowersSkills').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskWorktree').mockRejectedValue(new Error('Kein Worktree'));
    vi.spyOn(api, 'getTaskWorktreePreview').mockRejectedValue(new Error('Keine Vorschau'));
    vi.spyOn(api, 'getExecutionRuns').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskFreshness').mockRejectedValue(new Error('Kein Abgleich'));
    vi.spyOn(api, 'getTaskPullRequest').mockResolvedValue({
      exists: true,
      number: 42,
      url: '',
      state: 'open',
      merged: false,
      mergeable: true,
      ci_state: 'success',
      ci_description: '',
      message: '',
      preview: { status: 'ready', message: '' },
    });
    vi.spyOn(api, 'getTaskMergeCheck').mockResolvedValue({
      enabled: true,
      ok_to_merge: false,
      requires_override: false,
      allow_override: false,
      hard_block_reason: 'Nur das aktive Release v1.1.0 kann zum Merge freigegeben werden.',
      task_release: null,
      blockers: [],
      earlier_open_releases: [],
      merged_overlaps: [],
      reasons: [],
    });

    render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t1" taskTitle="Späteres Feature" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );

    expect(await screen.findByText(/Nur das aktive Release v1\.1\.0.*Releaseplan die Reihenfolge/)).toBeVisible();
    expect(screen.getByRole('button', { name: 'PR mergen & schließen' })).toBeDisabled();
    expect(screen.getByRole('link', { name: 'Oberfläche ansehen' }))
      .toHaveAttribute('href', '/api/v1/ai/worker/worktree/t1/pr/preview');
    expect(screen.queryByRole('button', { name: /Bewusst vorziehen/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/in den Systemeinstellungen deaktiviert/)).not.toBeInTheDocument();
  });

  it('zeigt Belegung der Vorschau-Plätze und erlaubt statischen Start sowie Start mit Backend', async () => {
    vi.spyOn(api, 'searchPromptLogs').mockResolvedValue({
      items: [], total: 0, limit: 20, offset: 0, available_models: [], available_purposes: [],
    });
    vi.spyOn(api, 'getSuperpowersSkills').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskWorktree').mockResolvedValue({
      supported: true, exists: true, worktree_path: '/wt/tw-303', branch: 'ai/tw-303',
      base_branch: 'main', has_changes: true, changed_files: ['a.tsx'], diff_stat: '', diff: '',
      diff_truncated: false, message: 'OK',
    });
    vi.spyOn(api, 'getTaskWorktreePreview').mockResolvedValue({
      supported: true, success: true, running: false, active_for_task: false,
      slug: '', branch: '', mode: '', preview_url: '', backend_url: '', message: 'Keine Preview für tw-303 aktiv.',
      capacity: {
        static_used: 2, static_max: 6, static_ttl_hours: 48,
        backend_used: 0, backend_max: 1, backend_ttl_hours: 4,
      },
      slots: [],
    });
    vi.spyOn(api, 'getExecutionRuns').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskFreshness').mockRejectedValue(new Error('Kein Abgleich'));
    vi.spyOn(api, 'getTaskPullRequest').mockResolvedValue({
      exists: false, number: null, url: '', state: '', merged: false, mergeable: null, ci_state: 'none', ci_description: '', message: '',
    });

    render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t1" taskTitle="Klick-Dummy" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );

    expect(await screen.findByText(/Statisch: 2\/6/)).toBeVisible();
    expect(screen.getByRole('button', { name: 'Auf Test-Stage testen (Preview)' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Mit Gerätesimulator testen' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Mit Backend testen' })).toBeVisible();
  });

  it('zeigt in der PR-Ansicht geprüften Commit, Zeitpunkt, Vergleich, fehlgeschlagenen Job und Link zum CI-Lauf', async () => {
    vi.spyOn(api, 'searchPromptLogs').mockResolvedValue({
      items: [], total: 0, limit: 20, offset: 0, available_models: [], available_purposes: [],
    });
    vi.spyOn(api, 'getSuperpowersSkills').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskWorktree').mockRejectedValue(new Error('Kein Worktree'));
    vi.spyOn(api, 'getTaskWorktreePreview').mockRejectedValue(new Error('Keine Vorschau'));
    vi.spyOn(api, 'getExecutionRuns').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskFreshness').mockRejectedValue(new Error('Kein Abgleich'));
    vi.spyOn(api, 'getTaskMergeCheck').mockRejectedValue(new Error('Kein Merge-Check'));
    vi.spyOn(api, 'getTaskPullRequest').mockResolvedValue({
      exists: true,
      number: 42,
      url: 'http://forgejo.test/team/tw/pulls/42',
      state: 'open',
      merged: false,
      mergeable: true,
      ci_state: 'failure',
      ci_description: 'Fehlgeschlagen: CI / backend-tests',
      ci_details: {
        sha: '9f8e7d6c22222222222222222222222222222222',
        sha7: '9f8e7d6',
        checked_at: '2026-12-20T14:20:00Z',
        failed_job: 'CI / backend-tests',
        failed_jobs: ['CI / backend-tests'],
        run_url: 'http://forgejo.test/team/tw/actions/runs/61',
        previous_sha: '1a2b3c4d11111111111111111111111111111111',
        previous_sha7: '1a2b3c4',
        same_as_last_failure: false,
        stand_label: 'neuer Stand',
      },
      message: '',
    });

    render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t1" taskTitle="CI-Fehler prüfen" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );

    const details = await screen.findByTestId('ci-status-details');
    expect(details).toHaveTextContent('9f8e7d6');
    expect(details).toHaveTextContent('20.12.2026 15:20');
    expect(details).toHaveTextContent('neuer Stand');
    expect(details).toHaveTextContent('CI / backend-tests');
    expect(screen.getByRole('link', { name: /CI-Lauf öffnen/ })).toHaveAttribute(
      'href',
      'http://forgejo.test/team/tw/actions/runs/61',
    );
  });

  it('verwendet keine hartcodierte private IP für den Preview-Link, wenn keine Preview-URL und kein Worker-Host gesetzt sind', async () => {
    vi.spyOn(api, 'searchPromptLogs').mockResolvedValue({
      items: [], total: 0, limit: 20, offset: 0, available_models: [], available_purposes: [],
    });
    vi.spyOn(api, 'getSuperpowersSkills').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskWorktree').mockResolvedValue({
      supported: true, exists: true, worktree_path: '/wt/tw-423', branch: 'ai/tw-423',
      base_branch: 'main', has_changes: true, changed_files: ['a.tsx'], diff_stat: '', diff: '',
      diff_truncated: false, message: 'OK',
    });
    vi.spyOn(api, 'getTaskWorktreePreview').mockResolvedValue({
      supported: true, success: true, running: true, active_for_task: true,
      slug: 'tw-423', branch: 'ai/tw-423', mode: 'static', preview_url: '', backend_url: '',
      message: 'Preview läuft',
    });
    vi.spyOn(api, 'getExecutionRuns').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskFreshness').mockRejectedValue(new Error('Kein Abgleich'));
    vi.spyOn(api, 'getTaskPullRequest').mockResolvedValue({
      exists: false, number: null, url: '', state: '', merged: false, mergeable: null, ci_state: 'none', ci_description: '', message: '',
    });

    render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t1" taskTitle="Neutrale Preview" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );

    expect(await screen.findByText('Preview läuft')).toBeVisible();
    expect(screen.queryByRole('link', { name: /Preview öffnen/ })).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('192.168.');
  });
});

describe('Kommentare als Prompt-Kontext (TW-513)', () => {
  afterEach(() => vi.restoreAllMocks());

  it('ist bei jedem Öffnen abgewählt, auch nach einem Lauf mit Haken, und geht als include_comments mit', async () => {
    vi.spyOn(api, 'searchPromptLogs').mockResolvedValue({
      items: [], total: 0, limit: 20, offset: 0, available_models: [], available_purposes: [],
    });
    vi.spyOn(api, 'getSuperpowersSkills').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskWorktree').mockRejectedValue(new Error('Kein Worktree'));
    vi.spyOn(api, 'getTaskWorktreePreview').mockRejectedValue(new Error('Keine Vorschau'));
    vi.spyOn(api, 'getExecutionRuns').mockResolvedValue([]);
    vi.spyOn(api, 'getTaskFreshness').mockRejectedValue(new Error('Kein Abgleich'));
    vi.spyOn(api, 'getTaskMergeCheck').mockRejectedValue(new Error('Kein Merge-Check'));
    vi.spyOn(api, 'getTaskPullRequest').mockRejectedValue(new Error('Kein PR'));
    const execute = vi.spyOn(api, 'executeWorkerCli').mockResolvedValue({
      success: false, cli: 'agy', model: '', output: '', duration_ms: 0, error: 'Stopp im Test',
    });
    const dialog = (visible: boolean) => (
      <MemoryRouter>
        <AiAssistantModal visible={visible} taskId="t1" taskTitle="Story" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>
    );

    const { rerender } = render(dialog(true));
    const box = await screen.findByLabelText('Kommentare als Prompt-Kontext mitgeben');
    expect(box).not.toBeChecked();
    fireEvent.click(box);
    expect(screen.getByLabelText('Kommentare als Prompt-Kontext mitgeben')).toBeChecked();
    fireEvent.click(screen.getByRole('button', { name: 'KI-Umsetzung starten' }));
    await vi.waitFor(() => expect(execute).toHaveBeenCalledTimes(1));
    expect(execute.mock.calls[0][0]).toMatchObject({ include_comments: true });

    rerender(dialog(false));
    rerender(dialog(true));
    expect(await screen.findByLabelText('Kommentare als Prompt-Kontext mitgeben')).not.toBeChecked();
    fireEvent.click(await screen.findByRole('button', { name: 'KI-Umsetzung starten' }));
    await vi.waitFor(() => expect(execute).toHaveBeenCalledTimes(2));
    expect(execute.mock.calls[1][0]).toMatchObject({ include_comments: false });
  });
});
