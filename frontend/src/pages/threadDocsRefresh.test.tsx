import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import type { Project, ProjectThread } from '../types';

// Kleiner Server im Speicher: Jede Abfrage liefert neue Objekte mit dem gespeicherten Stand
const server = vi.hoisted(() => ({ thread: {} as Record<string, unknown> }));
const notify = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
const api = vi.hoisted(() => {
  const known: Record<string, unknown> = {};
  return new Proxy(known, {
    get: (target, name: string) => (target[name] ??= vi.fn().mockResolvedValue([])),
  }) as Record<string, ReturnType<typeof vi.fn>>;
});

vi.mock('../api/client', () => ({ api }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notify }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({ currentUser: { id: 1, username: 'morgan', display_name: 'Morgan', role: 'PRODUCT_OWNER', avatar_color: '#6142C4' } }),
}));
vi.mock('../components/AttachmentPanel', () => ({ AttachmentPanel: () => null }));
vi.mock('../components/MarkdownViewer', () => ({ MarkdownViewer: ({ content }: { content?: string }) => <div>{content}</div> }));

import { ProjectProvider } from '../context/ProjectContext';
import { ProjectsPage } from './ProjectsPage';
import { SpecsPage } from './SpecsPage';

const projects = (): Project[] => [
  {
    id: 'p1', name: 'Vorhaben', description: '', git_url: '', repo_path: '', status: 'ACTIVE', is_self: false,
    stages: [], applications: [], threads: [{ ...server.thread } as unknown as ProjectThread],
  } as Project,
];

const show = (page: React.ReactNode) =>
  render(
    <PrimeReactProvider>
      <MemoryRouter>
        <ProjectProvider>{page}</ProjectProvider>
      </MemoryRouter>
    </PrimeReactProvider>
  );

const docsDialog = () => screen.findByRole('dialog', { name: /Doku, Runbook/ });
const handbookSwitch = async () => within(await docsDialog()).getByRole('switch', { name: 'Im öffentlichen Handbuch' });
const closeDocs = async () => {
  fireEvent.click(within(await docsDialog()).getByRole('button', { name: 'Schließen' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: /Doku, Runbook/ })).toBeNull());
};

describe('Doku-Dialog zeigt nach dem Speichern den neuen Stand', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    server.thread = {
      id: 't1', thread_key: 'TH-1', project_id: 'p1', title: 'Rollen', description: '', objective: '', status: 'COMPLETED',
      phase: 'SPECIFICATION', priority: 'MEDIUM', tags: [], task_count: 0, completed_task_count: 0,
      documentation_markdown: 'Alter Text', public_handbook: false,
    };
    api.getProjects.mockImplementation(async () => projects());
    api.getProjectsPaged.mockImplementation(async () => ({ total: 1, limit: 24, offset: 0, items: projects() }));
    api.getPipelineStatus.mockResolvedValue({
      latest_build: null, total_builds: 0, success_rate_percent: 100, current_commit_sha: 'initial', is_deployed: true,
    });
    api.updateThreadHandbook.mockImplementation(async (_p: string, _t: string, value: boolean) => {
      server.thread = { ...server.thread, public_handbook: value };
      return { public_handbook: value };
    });
  });

  const switchCloseReopen = async (open: () => Promise<void>, reloads: ReturnType<typeof vi.fn>) => {
    await open();
    const before = reloads.mock.calls.length;
    fireEvent.click(await handbookSwitch());
    await waitFor(() => expect(notify.success).toHaveBeenCalledWith(expect.stringContaining('Handbuch')));
    await waitFor(() => expect(reloads.mock.calls.length).toBeGreaterThan(before));
    await act(async () => {});
    await closeDocs();
    await open();
    expect(await handbookSwitch()).toBeChecked();
  };

  it('auf der Seite Spezifikationen', async () => {
    show(<SpecsPage />);
    await switchCloseReopen(async () => {
      fireEvent.click(await screen.findByRole('button', { name: 'Spec / Doku' }));
    }, api.getProjects);
  });

  it('auf der Seite Projekte, ohne Eingaben im Thread-Dialog zu verwerfen', async () => {
    show(<ProjectsPage />);
    fireEvent.click(await screen.findByRole('button', { name: /^Bearbeiten \(inkl\. Doku/ }));
    const dialog = await screen.findByRole('dialog', { name: /Feature-Thread bearbeiten/ });
    fireEvent.change(within(dialog).getByDisplayValue('Rollen'), { target: { value: 'Rollen neu' } });
    await switchCloseReopen(async () => {
      fireEvent.click(within(dialog).getByText('Doku & Runbook'));
    }, api.getProjectsPaged);
    expect(within(dialog).getByDisplayValue('Rollen neu')).toBeInTheDocument();
  });
});
