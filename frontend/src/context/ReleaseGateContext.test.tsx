import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AiAssistantModal } from '../components/AiAssistantModal';
import { ApiError, api } from '../api/client';
import type { Project, ProjectRelease, Task } from '../types';
import { ReleaseGateProvider, useReleaseGate } from './ReleaseGateContext';

const task = { id: 'task-1', title: 'Neuer Filter', task_key: 'TW-117', project_id: 'p1' } as Task;
const release = { id: 'r1', version: '2.0.0', title: 'Planung', status: 'READY', tasks: [{ id: 'other' }] } as ProjectRelease;
const gateError = () => new ApiError(409, 'Ein offenes Release ist erforderlich.', 'release_required');

function Action({ draft }: { draft?: Partial<Task> }) {
  const run = useReleaseGate();
  const location = useLocation();
  return <>
    <output>{location.pathname}{location.search}</output>
    <button onClick={() => {
      void run({ taskId: task.id, draft }, (releaseId) =>
        api.updateTask(task.id, { status: 'IN_PROGRESS', ...draft, ...(releaseId && { release_id: releaseId }) })
      ).catch(() => undefined);
    }}>Aktion</button>
  </>;
}

function start(props: Parameters<typeof Action>[0] = {}) {
  render(<MemoryRouter initialEntries={['/tasks']}><ReleaseGateProvider><Action {...props} /></ReleaseGateProvider></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', { name: 'Aktion' }));
}

const getProject = () => vi.spyOn(api, 'getProject').mockResolvedValue({
  id: 'p1', applications: [{ id: 'primary-app', is_primary: true }],
} as Project);

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('Release-Gate', () => {
  it('wiederholt den Statuswechsel mit weiteren Feldern und ändert nur den betroffenen Task', async () => {
    const draft = { thread_id: 'thread-2', description: 'Unveränderter Entwurf', application_id: null };
    vi.spyOn(api, 'getTask').mockResolvedValue({ ...task, application_id: 'target-app' });
    getProject();
    vi.spyOn(api, 'getProjectReleases').mockResolvedValue([
      release,
      { ...release, id: 'old', version: '1.0.0', status: 'DEPLOYED_TEST' },
      { ...release, id: 'other-app', application_id: 'target-app', version: '3.0.0' },
    ]);
    const replace = vi.spyOn(api, 'assignReleaseTasks');
    const update = vi.spyOn(api, 'updateTask').mockRejectedValueOnce(gateError()).mockResolvedValueOnce(task);
    start({ draft });

    const dialog = await screen.findByRole('dialog', { name: 'Release erforderlich' });
    fireEvent.click(await within(dialog).findByRole('button', { name: 'Release auswählen' }));
    expect(screen.queryByRole('option', { name: /[13]\.0\.0/, hidden: true })).toBeNull();
    fireEvent.click(await screen.findByRole('option', { name: /2\.0\.0/, hidden: true }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Zuordnen und fortfahren' }));

    await waitFor(() => expect(update).toHaveBeenCalledTimes(2));
    expect(update).toHaveBeenLastCalledWith(task.id, { status: 'IN_PROGRESS', ...draft, release_id: 'r1' });
    expect(replace).not.toHaveBeenCalled();
  });

  it('legt im Ziel-Anwendungskontext nur ein Release an und wiederholt den KI-Start mit demselben Worker', async () => {
    vi.spyOn(api, 'getTask').mockResolvedValue({ ...task, application_id: 'target-app' });
    vi.spyOn(api, 'getApplicationReleases').mockResolvedValue([]);
    const projectReleases = vi.spyOn(api, 'getProjectReleases');
    const create = vi.spyOn(api, 'createApplicationRelease').mockResolvedValue(release);
    const update = vi.spyOn(api, 'updateTask').mockRejectedValueOnce(new Error('Netzwerkfehler')).mockResolvedValueOnce({ ...task, release_id: release.id });
    const run = vi.spyOn(api, 'executeWorkerCli').mockRejectedValueOnce(gateError()).mockResolvedValueOnce({
      success: true, model: 'Claude', output: 'Fertig', cli: 'claude', duration_ms: 10,
    });
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unbeteiligte API')));
    render(
      <MemoryRouter initialEntries={['/tasks']}>
        <ReleaseGateProvider>
          <AiAssistantModal visible taskId={task.id} taskTitle={task.title}
            onHide={vi.fn()} onSnippetAppended={vi.fn()} />
        </ReleaseGateProvider>
      </MemoryRouter>
    );
    fireEvent.keyDown(screen.getByLabelText('Ausführer'), { key: 'ArrowDown', code: 'ArrowDown' });
    fireEvent.click(await screen.findByRole('option', { name: 'Claude Code CLI (Worker)', hidden: true }));
    fireEvent.click(screen.getByRole('button', { name: 'KI-Umsetzung starten' }));

    fireEvent.change(await screen.findByLabelText('Version'), { target: { value: '2.0.0' } });
    fireEvent.change(screen.getByLabelText('Ziel'), { target: { value: 'Filter ausliefern' } });
    fireEvent.change(screen.getByLabelText('Zieltermin'), { target: { value: '2027-01-20' } });
    fireEvent.keyDown(screen.getByLabelText('Terminart'), { key: 'ArrowDown', code: 'ArrowDown' });
    fireEvent.click(await screen.findByRole('option', { name: 'Fix', hidden: true }));
    fireEvent.click(screen.getByRole('button', { name: 'Anlegen und fortfahren' }));

    expect(await screen.findByText(/Netzwerkfehler/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Zuordnung erneut versuchen' }));

    await waitFor(() => expect(run).toHaveBeenCalledTimes(2));
    expect(run.mock.calls[0][0].cli).toBe('worker-claude');
    expect(run.mock.calls[1]).toEqual(run.mock.calls[0]);
    expect(update).toHaveBeenLastCalledWith(task.id, { release_id: release.id });
    expect(create).toHaveBeenCalledExactlyOnceWith('target-app', {
      version: '2.0.0', title: 'Filter ausliefern', goal: 'Filter ausliefern', target_date: '2027-01-20',
      target_date_kind: 'FIXED', target_branch: 'main', release_kind: 'FEATURE',
    });
    expect(projectReleases).not.toHaveBeenCalled();
  });

  it('übergibt die Task-ID an den Releaseplan ohne Zuordnung oder Wiederholung', async () => {
    vi.spyOn(api, 'getTask').mockResolvedValue(task);
    getProject();
    vi.spyOn(api, 'getProjectReleases').mockResolvedValue([]);
    const update = vi.spyOn(api, 'updateTask').mockRejectedValueOnce(gateError());
    start();

    fireEvent.click(await screen.findByRole('link', { name: 'Planungssitzung starten' }));

    expect(await screen.findByText('/projects?project=p1&releasePlanTask=task-1')).toBeInTheDocument();
    expect(update).toHaveBeenCalledTimes(1);
  });

  it('erkennt einen Schnellanlage-POST mit verlorener Antwort beim Retry wieder', async () => {
    vi.spyOn(api, 'getTask').mockResolvedValue(task);
    getProject();
    vi.spyOn(api, 'getProjectReleases').mockResolvedValueOnce([]).mockResolvedValueOnce([]).mockResolvedValue([release]);
    const create = vi.spyOn(api, 'createProjectRelease').mockRejectedValueOnce(new Error('Antwort verloren'));
    const update = vi.spyOn(api, 'updateTask').mockRejectedValueOnce(gateError()).mockResolvedValueOnce(task);
    start();

    fireEvent.change(await screen.findByLabelText('Version'), { target: { value: release.version } });
    fireEvent.change(screen.getByLabelText('Ziel'), { target: { value: release.title } });
    fireEvent.change(screen.getByLabelText('Zieltermin'), { target: { value: '2027-01-20' } });
    const createButton = screen.getByRole('button', { name: 'Anlegen und fortfahren' });
    fireEvent.click(createButton);
    expect(await screen.findByText(/Antwort verloren/)).toBeVisible();

    fireEvent.click(createButton);
    expect(await screen.findByText(/Version ist bereits vorhanden/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Zuordnen und fortfahren' }));

    await waitFor(() => expect(update).toHaveBeenCalledTimes(2));
    expect(create).toHaveBeenCalledTimes(1);
    expect(update).toHaveBeenLastCalledWith(task.id, { status: 'IN_PROGRESS', release_id: release.id });
  });

  it('erklärt, wenn Projekt und Ziel-Anwendung fehlen', async () => {
    vi.spyOn(api, 'getTask').mockResolvedValue({ ...task, project_id: null });
    const update = vi.spyOn(api, 'updateTask').mockRejectedValueOnce(gateError());
    start();

    expect(await screen.findByText(/weder ein Projekt noch eine Ziel-Anwendung/)).toBeVisible();
    expect(screen.queryByRole('link', { name: 'Planungssitzung starten' })).toBeNull();
    expect(update).toHaveBeenCalledTimes(1);
  });

  it('öffnet bei einem anderen 409 keinen Dialog', async () => {
    const update = vi.spyOn(api, 'updateTask').mockRejectedValueOnce(new ApiError(409, 'Überschneidung'));
    const getTask = vi.spyOn(api, 'getTask');
    start();
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(getTask).not.toHaveBeenCalled();
  });
});
