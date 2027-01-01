import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { ProjectRelease } from '../types';
import { ReleaseHistoryDetailDialog } from './ReleaseHistoryDetailDialog';

const RELEASE: ProjectRelease = {
  id: 'r1',
  project_id: 'p1',
  release_kind: 'HOTFIX',
  version: 'v1.4.1',
  title: 'Dezember-Hotfix',
  order: null,
  target_date: '2026-12-01',
  goal: 'Login wieder stabil',
  target_date_kind: 'FIXED',
  constraints: 'Keine Migration',
  target_branch: 'hotfix/v1.4.1',
  stage_deployments: [
    {
      stage_id: 's1', stage_name: 'Prod', stage_role: 'PROD', status: 'CONFIRMED',
      image_refs: {}, deployed_image: 'ghcr.io/x/backend:abc', deployed_at: '2026-12-02T10:00:00Z',
      worker_update: { state: 'KEPT', commit: 'a'.repeat(40), message: `Worker bleibt auf ${'a'.repeat(40)}, weil Hotfix.` },
    },
    {
      stage_id: 's2', stage_name: 'APEX-Test', status: 'UNVERIFIED',
      image_refs: { 'apex-commit': 'a'.repeat(40), 'apex-app-version': 'v1.4.0' },
      deployed_image: '', deployed_at: '2026-12-01T09:00:00Z',
    },
  ],
  status: 'DEPLOYED_PROD',
  release_notes_user: 'Anmeldung klappt wieder.',
  git_tag: 'v1.4.1',
  deployed_test_at: '2026-12-01T09:00:00Z',
  deployed_prod_at: '2026-12-02T10:00:00Z',
  prod_commit_sha: 'b'.repeat(40),
  rollback: { at: '2026-12-05T08:00:00Z', from_commit: 'c'.repeat(40), by: 'morgan' },
  backmerge: { state: 'MERGED', number: 42, url: 'http://forgejo/pr/42' },
  tasks_total: 2,
  tasks_merged: 1,
  tasks_done: 1,
  tasks: [
    { id: 't1', task_key: 'TW-7', title: 'Login fixen', status: 'DONE', category: 'BUGFIX', forgejo_pr_number: 7, forgejo_pr_url: 'http://forgejo/pr/7', forgejo_pr_merged: true },
    { id: 't2', title: 'Doku nachziehen', status: 'REVIEW', category: 'BUGFIX', forgejo_pr_number: 8, forgejo_pr_merged: false },
  ],
  created_at: '2026-11-30T08:00:00Z',
  updated_at: '2026-12-05T08:00:00Z',
};

function renderDialog(release: ProjectRelease | null = RELEASE) {
  render(
    <PrimeReactProvider>
      <ReleaseHistoryDetailDialog release={release} onHide={vi.fn()} />
    </PrimeReactProvider>,
  );
}

describe('ReleaseHistoryDetailDialog (TW-193)', () => {
  it('zeigt Stammdaten, Tasks mit PR-Stand, Nachweise, Notes und Rückweg-Hinweise', () => {
    renderDialog();
    expect(screen.getByText('Login wieder stabil')).toBeInTheDocument();
    expect(screen.getByText('Keine Migration')).toBeInTheDocument();
    expect(screen.getByText('Hotfix')).toBeInTheDocument();
    expect(screen.getByText('hotfix/v1.4.1')).toBeInTheDocument();
    expect(screen.getByText('b'.repeat(12))).toBeInTheDocument();

    const tasks = screen.getAllByTestId('history-task');
    expect(within(tasks[0]).getByText('gemergt')).toBeInTheDocument();
    expect(within(tasks[0]).getByTestId('history-task-key')).toHaveTextContent('TW-7');
    expect(within(tasks[1]).queryByTestId('history-task-key')).toBeNull();
    expect(within(tasks[0]).getByRole('link', { name: 'PR #7' })).toHaveAttribute('href', 'http://forgejo/pr/7');
    expect(within(tasks[1]).getByText('nicht gemergt')).toBeInTheDocument();

    const stages = screen.getAllByTestId('history-stage');
    expect(within(stages[0]).getByText('bestätigt')).toBeInTheDocument();
    expect(within(stages[0]).getByText(`Worker bleibt auf ${'a'.repeat(40)}, weil Hotfix.`)).toBeInTheDocument();
    expect(within(stages[1]).getByText('⚠ ohne Nachweis')).toBeInTheDocument();
    expect(within(stages[1]).getByText('a'.repeat(12))).toBeInTheDocument();
    expect(within(stages[1]).getByText('v1.4.0')).toBeInTheDocument();

    expect(screen.getByText('Anmeldung klappt wieder.')).toBeInTheDocument();
    expect(screen.getByTestId('history-rollback')).toHaveTextContent('morgan');
    expect(screen.getByTestId('history-backmerge')).toHaveTextContent('gemergt');
  });

  it('bietet ohne Projekt/Anwendung nur Kopieren an (nur lesend, TW-418)', () => {
    renderDialog();
    const dialog = screen.getByRole('dialog');
    const actionButtons = within(dialog)
      .queryAllByRole('button')
      .filter((b) => !/close|schließen/i.test(b.getAttribute('aria-label') || ''));
    expect(actionButtons.map((b) => b.textContent)).toEqual(['Bericht kopieren']);
    expect(within(dialog).queryByRole('button', { name: 'Per KI erzeugen' })).not.toBeInTheDocument();
  });

  it('lässt den Rückweg-Abschnitt weg, wenn es keinen gab', () => {
    renderDialog({ ...RELEASE, rollback: {}, backmerge: {} });
    expect(screen.queryByTestId('history-rollback')).not.toBeInTheDocument();
    expect(screen.queryByTestId('history-backmerge')).not.toBeInTheDocument();
  });

  it('ist geschlossen ohne Release', () => {
    renderDialog(null);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
