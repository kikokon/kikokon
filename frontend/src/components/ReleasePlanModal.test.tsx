import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import type { Application, Project, TaskLink } from '../types';
import { resetInstanceTimeZone, setInstanceTimeZone } from '../utils/timeZone';

const apiMock = vi.hoisted(() => ({
  getProjectReleases: vi.fn(),
  createProjectRelease: vi.fn(),
  getApplicationReleases: vi.fn(),
  updateProjectRelease: vi.fn(),
  updateApplicationRelease: vi.fn(),
  deleteProjectRelease: vi.fn(),
  deleteApplicationRelease: vi.fn(),
  assignApplicationReleaseTasks: vi.fn(),
  generateApplicationReleaseNotesDraft: vi.fn(),
  getTasks: vi.fn(),
  getReleaseSemverPreview: vi.fn(),
  assignReleaseVersion: vi.fn(),
  assignReleaseTasks: vi.fn(),
  getReleaseGate: vi.fn(),
  listPlanningSessions: vi.fn(),
  saveReleaseOrder: vi.fn(),
  getReleaseAutomation: vi.fn(),
  startReleaseAutomation: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));

vi.mock('../api/client', async () => {
  const actual = await vi.importActual<typeof import('../api/client')>('../api/client');
  return { ApiError: actual.ApiError, api: apiMock };
});
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('./MermaidDiagram', () => ({
  MermaidDiagram: ({ code }: { code: string }) => <pre data-testid="diagram-code">{code}</pre>,
}));

import { ReleasePlanModal } from './ReleasePlanModal';

// Titel in der Zuordnungsliste (die Umsetzungsreihenfolge aus TW-340 zeigt dieselben Titel noch einmal)
const PICK = { selector: 'label span' };

const PROJECT = { id: 'p1', name: 'KIKokon', stages: [], threads: [], applications: [] } as unknown as Project;
const T1 = { id: 't1', project_id: 'p1', task_key: 'TW-1', task_number: 1, title: 'Eins', status: 'REVIEW', category: 'BACKEND_API', links: [] };
const T2 = { id: 't2', project_id: 'p1', task_key: 'TW-2', task_number: 2, title: 'Zwei', status: 'TODO', category: 'BACKEND_API', links: [] };
const RELEASE = {
  id: 'r1', project_id: 'p1', version: 'DRAFT-12', title: 'Draft', status: 'PLANNED', release_kind: 'FEATURE',
  tasks: [T1], tasks_total: 1, tasks_merged: 0, stage_deployments: [], release_notes_user: '', target_structure: '',
  process_diagram: '', order: null, created_at: '2026-12-12T08:00:00Z', updated_at: '2026-12-12T08:00:00Z',
};

describe('ReleasePlanModal – Release aus Basis vorbefüllen (TW-355)', () => {
  const base = { ...RELEASE, version: '1.0.0', release_notes_user: 'Änderungsbericht' };

  beforeEach(() => {
    vi.resetAllMocks();
    apiMock.getTasks.mockResolvedValue([T1, T2]);
    apiMock.getReleaseSemverPreview.mockResolvedValue({ current_highest: 'keine', next_patch: 'v1.0.1', next_minor: 'v1.0.0', next_major: 'v1.0.0', code_version: '' });
    apiMock.getReleaseGate.mockResolvedValue(null);
  });

  it.each([false, true])('sendet alle Daten gemeinsam und erhält bei Ablehnung die Eingaben (geschützt: %s)', async (protectedBase) => {
    const source = protectedBase ? { ...base, status: 'DEPLOYED_PROD' } : base;
    const created = { ...base, id: 'r2', version: '1.0.1' };
    apiMock.getProjectReleases.mockResolvedValue([source]);
    if (protectedBase) {
      apiMock.createProjectRelease.mockRejectedValue(new Error('Release 1.0.0 ist bereits auf Prod ausgerollt.'));
    } else {
      apiMock.createProjectRelease.mockImplementation(async () => {
        apiMock.getProjectReleases.mockResolvedValue([{ ...base, tasks: [], tasks_total: 0 }, created]);
        return created;
      });
    }
    const onUpdated = vi.fn();
    render(<PrimeReactProvider><MemoryRouter>
      <ReleasePlanModal visible onHide={vi.fn()} project={PROJECT} onUpdated={onUpdated} />
    </MemoryRouter></PrimeReactProvider>);

    const dropdown = (await screen.findByText('Keins (leer starten)', { selector: 'span' })).closest('.p-dropdown')!;
    const offsetParent = vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
    try {
      fireEvent.click(dropdown);
      const options = await screen.findByRole('listbox', { hidden: true });
      fireEvent.click(within(options).getByRole('option', { name: '1.0.0 · Draft (1 Tasks)', hidden: true }));
    } finally {
      offsetParent.mockRestore();
    }
    fireEvent.click(screen.getByRole('button', { name: 'Release anlegen' }));
    await waitFor(() => expect(apiMock.createProjectRelease).toHaveBeenCalledWith('p1', expect.objectContaining({
      version: '1.0.1', title: 'Draft', task_ids: ['t1'], release_notes_user: 'Änderungsbericht',
    })));
    if (protectedBase) {
      expect(await screen.findByText(/Fehler beim Anlegen: Release 1.0.0 ist bereits auf Prod ausgerollt/)).toBeVisible();
      expect(screen.getByPlaceholderText('Version (leer = Entwurf)')).toHaveValue('1.0.1');
      expect(screen.getByPlaceholderText(/Release-Titel/)).toHaveValue('Draft');
      expect(onUpdated).not.toHaveBeenCalled();
    } else {
      expect(await screen.findByText('Release 1.0.1 angelegt und aus 1.0.0 vorbefüllt.')).toBeVisible();
      expect(screen.getByPlaceholderText(/Release-Titel/)).toHaveValue('');
      await waitFor(() => expect(onUpdated).toHaveBeenCalledOnce());
    }
    expect(apiMock.assignReleaseTasks).not.toHaveBeenCalled();
    expect(apiMock.updateProjectRelease).not.toHaveBeenCalled();
  });
});

describe('ReleasePlanModal – Tasks zuordnen (TW-227)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getProjectReleases.mockResolvedValue([RELEASE]);
    apiMock.getTasks.mockResolvedValue([T1, T2]);
    apiMock.getReleaseSemverPreview.mockResolvedValue({ current_highest: 'keine', next_patch: 'v1.0.1', next_minor: 'v1.0.0', next_major: 'v1.0.0', code_version: '' });
    apiMock.getReleaseGate.mockResolvedValue(null);
    apiMock.listPlanningSessions.mockResolvedValue([]);
    apiMock.assignReleaseTasks.mockResolvedValue({ ...RELEASE, added_task_keys: ['TW-2'], removed_task_keys: ['TW-1'] });
  });

  it('sendet die Auswahl ausdrücklich mit mode=replace und meldet hinzugefügte und gelöste Tasks', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter>
          <ReleasePlanModal visible onHide={vi.fn()} project={PROJECT} />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    const save = await screen.findByRole('button', { name: 'Zuordnung speichern' });
    fireEvent.click(await screen.findByText('Eins', PICK));
    fireEvent.click(screen.getByText('Zwei'));
    fireEvent.click(save);

    await waitFor(() => expect(apiMock.assignReleaseTasks).toHaveBeenCalledWith('p1', 'r1', ['t2'], 'replace'));
    await waitFor(() =>
      expect(notifyMock.success).toHaveBeenCalledWith('Hinzugefügt: TW-2 · Gelöst: TW-1', 'Tasks zugeordnet')
    );
  });
});

const APPLICATION = { id: 'a1', name: 'Login' } as Application;
const PATCH = { ...RELEASE, project_id: null, application_id: 'a1', version: '2.0.1', title: 'Patch', release_kind: 'PATCH' };

describe('Task-Auswahl für Anwendungsreleases (TW-354)', () => {
  const linkedProject: Project = {
    ...PROJECT,
    applications: [{ id: APPLICATION.id, name: APPLICATION.name, lifecycle_status: 'IN_OPERATION', is_primary: true }],
  };
  const direct = { ...T1, id: 'direct', task_key: 'TW-3', task_number: 3, title: 'Projektlos', project_id: null, application_id: 'a1' };
  const related = { ...T2, id: 'related', task_key: 'TW-4', task_number: 4, title: 'Weiteres Hauptprojekt', project_id: 'p2' };
  const explicit = { ...T2, id: 'explicit', task_key: 'TW-5', task_number: 5, title: 'Explizites Anwendungsziel', project_id: 'p3', application_id: 'a1' };
  const foreign = { ...T2, id: 'foreign', task_key: 'TW-6', task_number: 6, title: 'Andere Ziel-Anwendung', application_id: 'a2' };
  const appRelease = { ...PATCH, id: 'app-release', tasks: [direct] };

  beforeEach(() => {
    vi.resetAllMocks();
    apiMock.getTasks.mockImplementation(async (params) => params.application_id === 'a1'
      ? [T1, T2, direct, related, explicit]
      : [T1, T2, foreign]);
    apiMock.getReleaseSemverPreview.mockResolvedValue({ current_highest: 'keine', next_patch: 'v1.0.1', next_minor: 'v1.0.0', next_major: 'v1.0.0', code_version: '' });
    apiMock.getReleaseGate.mockResolvedValue(null);
    apiMock.getProjectReleases.mockResolvedValue([appRelease, RELEASE]);
    apiMock.getApplicationReleases.mockResolvedValue([appRelease, RELEASE]);
  });

  it('bietet im Projektkontext alle passenden Anwendungstasks einmalig an und speichert sie', async () => {
    apiMock.assignReleaseTasks.mockResolvedValue({ ...appRelease, tasks: [direct, related, explicit], added_task_keys: ['TW-4', 'TW-5'], removed_task_keys: [] });
    render(<PrimeReactProvider><MemoryRouter>
      <ReleasePlanModal visible onHide={vi.fn()} project={linkedProject} initialReleaseId={appRelease.id} />
    </MemoryRouter></PrimeReactProvider>);

    const assigned = within((await screen.findByText('Projektlos', PICK)).closest('label')!).getByRole('checkbox');
    await waitFor(() => expect(assigned).toBeChecked());
    expect(apiMock.getTasks).toHaveBeenCalledWith({ project_id: 'p1' });
    expect(apiMock.getTasks).toHaveBeenCalledWith({ application_id: 'a1' });
    expect(screen.getAllByText('Eins', PICK)).toHaveLength(1);
    expect(screen.queryByText('Andere Ziel-Anwendung')).not.toBeInTheDocument();
    fireEvent.click(within(screen.getByText('Weiteres Hauptprojekt').closest('label')!).getByRole('checkbox'));
    fireEvent.click(within(screen.getByText('Explizites Anwendungsziel').closest('label')!).getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: 'Zuordnung speichern' }));
    await waitFor(() => expect(apiMock.assignReleaseTasks).toHaveBeenCalledWith('p1', appRelease.id, ['direct', 'related', 'explicit'], 'replace'));
  });

  it('zeichnet auch projektübergreifend zugeordnete Tasks und ihre Abhängigkeiten einmalig', async () => {
    const outside = { ...related, id: 'outside', task_key: 'TW-7', task_number: 7, title: 'Externe Abhängigkeit', release_id: 'r2' };
    const link = (task: typeof T1, direction: TaskLink['direction']): TaskLink => ({
      id: `link-${task.id}`, link_type: 'BLOCKS', direction,
      relation_label: direction === 'INCOMING' ? 'Hängt ab von' : 'Blockiert',
      related_task_id: task.id, related_task_title: task.title, related_task_status: task.status,
      created_at: RELEASE.created_at,
    });
    const local = { ...T1, release_id: appRelease.id, links: [
      link(related, 'OUTGOING'),
      link(foreign, 'INCOMING'),
    ] };
    const assigned = [
      local,
      { ...direct, release_id: appRelease.id, links: [link(outside, 'INCOMING')] },
      { ...related, release_id: appRelease.id },
      { ...explicit, release_id: appRelease.id },
    ];
    apiMock.getTasks.mockImplementation(async (params) => params.application_id === 'a1'
      ? [...assigned, T2, outside]
      : [local, T2, foreign]);
    apiMock.getProjectReleases.mockResolvedValue([{ ...appRelease, tasks: assigned, tasks_total: assigned.length }]);
    render(<PrimeReactProvider><MemoryRouter>
      <ReleasePlanModal visible onHide={vi.fn()} project={linkedProject} />
    </MemoryRouter></PrimeReactProvider>);

    const diagram = within(await screen.findByTestId('release-process-diagram')).getByTestId('diagram-code');
    expect(diagram.textContent).toContain('TW3["TW-3: Projektlos"]');
    expect(diagram.textContent).toContain('TW4["TW-4: Weiteres Hauptprojekt"]');
    expect(diagram.textContent).toContain('TW5["TW-5: Explizites Anwendungsziel"]');
    expect(diagram.textContent?.match(/TW1\["TW-1: Eins"\]/g)).toHaveLength(1);
    expect(diagram.textContent).toContain('TW1 --> TW4');
    expect(diagram.textContent).toContain('TW6 -.-> TW1');
    expect(diagram.textContent).toContain('TW7 -.-> TW3');
    expect(diagram.textContent).not.toContain('TW2');
  });

  it('bietet das Prozessdiagramm im Anwendungskontext an und speichert Änderungen über das Anwendungsrelease', async () => {
    const outside = { ...related, id: 'outside', task_key: 'TW-7', task_number: 7, title: 'Externe Abhängigkeit', release_id: 'r2' };
    const link: TaskLink = {
      id: 'link-outside', link_type: 'BLOCKS', direction: 'INCOMING', relation_label: 'Hängt ab von',
      related_task_id: outside.id, related_task_title: outside.title, related_task_status: outside.status,
      created_at: RELEASE.created_at,
    };
    const assignedDirect = { ...direct, release_id: appRelease.id, links: [link] };
    const assignedRelated = { ...related, release_id: appRelease.id };
    const customDiagram = 'flowchart LR\n  START(["Anfrage"]) --> TW3\n  TW3 --> TW4';
    const currentRelease = { ...appRelease, tasks: [assignedDirect, assignedRelated], tasks_total: 2 };
    apiMock.getTasks.mockResolvedValue([assignedDirect, assignedRelated, outside]);
    apiMock.getApplicationReleases.mockResolvedValue([currentRelease]);
    apiMock.updateApplicationRelease.mockImplementation(async (_appId, _relId, data) => {
      const updated = { ...currentRelease, process_diagram: data.process_diagram ?? '' };
      apiMock.getApplicationReleases.mockResolvedValue([updated]);
      return updated;
    });
    const onUpdated = vi.fn();
    render(<PrimeReactProvider><MemoryRouter>
      <ReleasePlanModal visible onHide={vi.fn()} project={null} planningApplication={APPLICATION} onUpdated={onUpdated} />
    </MemoryRouter></PrimeReactProvider>);

    const panel = await screen.findByTestId('release-process-diagram');
    const diagram = within(panel).getByTestId('diagram-code');
    expect(diagram.textContent).toContain('TW3["TW-3: Projektlos"]');
    expect(diagram.textContent).toContain('TW4["TW-4: Weiteres Hauptprojekt"]');
    expect(diagram.textContent).toContain('TW7 -.-> TW3');

    fireEvent.click(within(panel).getByRole('button', { name: 'Als Text bearbeiten' }));
    fireEvent.change(within(panel).getByLabelText('Diagrammtext (Mermaid)'), { target: { value: customDiagram } });
    fireEvent.click(within(panel).getByRole('button', { name: 'Diagramm speichern' }));

    await waitFor(() => expect(apiMock.updateApplicationRelease).toHaveBeenCalledWith('a1', appRelease.id, { process_diagram: customDiagram }));
    expect(apiMock.updateProjectRelease).not.toHaveBeenCalled();
    expect(await screen.findByText('Prozessdiagramm gespeichert.')).toBeVisible();
    await waitFor(() => expect(onUpdated).toHaveBeenCalledOnce());
  });

  it.each(['Projekt', 'Anwendung'])('bietet dringende Anwendungstasks im Kontext %s an', async (context) => {
    const props = context === 'Projekt' ? { project: linkedProject } : { project: null, planningApplication: APPLICATION };
    render(<PrimeReactProvider><MemoryRouter>
      <ReleasePlanModal visible onHide={vi.fn()} {...props} initialReleaseId={appRelease.id} />
    </MemoryRouter></PrimeReactProvider>);

    const panel = await screen.findByTestId('urgent-change');
    const dropdown = within(panel).getByText('Dringenden Task wählen', { selector: 'span' }).closest('.p-dropdown')!;
    const offsetParent = vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
    try {
      fireEvent.click(dropdown);
      const options = await screen.findByRole('listbox', { hidden: true });
      for (const task of [direct, related, explicit]) {
        expect(within(options).getByRole('option', { name: `${task.task_key} · ${task.title}`, hidden: true })).toBeInTheDocument();
      }
      expect(within(options).queryByRole('option', { name: /Andere Ziel-Anwendung/, hidden: true })).not.toBeInTheDocument();
    } finally {
      offsetParent.mockRestore();
    }
  });

  it.each(['Projekt', 'Anwendung'])('grenzt ein altes projektspezifisches Release im Kontext %s weiterhin korrekt ein', async (context) => {
    const props = context === 'Projekt' ? { project: linkedProject } : { project: null, planningApplication: APPLICATION };
    render(<PrimeReactProvider><MemoryRouter>
      <ReleasePlanModal visible onHide={vi.fn()} {...props} initialReleaseId={appRelease.id} />
    </MemoryRouter></PrimeReactProvider>);

    expect(await screen.findByText('Weiteres Hauptprojekt')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: /Draft/ }));
    expect(screen.getByText('Projektlos', PICK)).toBeVisible();
    expect(screen.getByText('Explizites Anwendungsziel')).toBeVisible();
    expect(screen.getByText('Zwei')).toBeVisible();
    expect(screen.queryByText('Weiteres Hauptprojekt')).not.toBeInTheDocument();
    expect(screen.queryByText('Andere Ziel-Anwendung')).not.toBeInTheDocument();
  });
});

const contexts = [
  { name: 'Projekt', owner: 'p1', props: { project: PROJECT }, release: RELEASE,
    list: apiMock.getProjectReleases, update: apiMock.updateProjectRelease, remove: apiMock.deleteProjectRelease },
  { name: 'Anwendung', owner: 'a1', props: { project: null, planningApplication: APPLICATION }, release: PATCH,
    list: apiMock.getApplicationReleases, update: apiMock.updateApplicationRelease, remove: apiMock.deleteApplicationRelease },
];

describe.each(contexts)('Releasepflege im Kontext $name', ({ owner, props, release, list, update, remove }) => {
  const onUpdated = vi.fn();
  const open = () => render(
    <PrimeReactProvider><MemoryRouter>
      <ReleasePlanModal visible onHide={vi.fn()} onUpdated={onUpdated} {...props} />
    </MemoryRouter></PrimeReactProvider>
  );

  beforeEach(() => {
    vi.resetAllMocks();
    list.mockResolvedValue([release]);
    apiMock.getTasks.mockResolvedValue([T1, T2]);
    apiMock.getReleaseSemverPreview.mockResolvedValue({ current_highest: 'keine', next_patch: 'v1.0.1', next_minor: 'v1.0.0', next_major: 'v1.0.0', code_version: '' });
    apiMock.getReleaseGate.mockResolvedValue(null);
  });

  it('ändert den Titel ohne Versionswechsel und aktualisiert die Übersicht', async () => {
    open();
    fireEvent.click(await screen.findByRole('button', { name: 'Release bearbeiten' }));
    const dialog = screen.getByRole('dialog', { name: /Release bearbeiten/ });
    expect(within(dialog).getByLabelText('Titel')).toHaveValue(release.title);
    fireEvent.change(within(dialog).getByLabelText('Titel'), { target: { value: 'Neuer Titel' } });
    update.mockImplementation(async () => {
      const updated = { ...release, title: 'Neuer Titel' };
      list.mockResolvedValue([updated]);
      return updated;
    });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Speichern' }));
    await waitFor(() => expect(update).toHaveBeenCalledWith(owner, release.id, expect.objectContaining({ title: 'Neuer Titel', order: null })));
    expect(update.mock.calls[0][2]).not.toHaveProperty('version');
    expect(await screen.findByRole('button', { name: /Neuer Titel/ })).toHaveTextContent(release.version);
    expect(onUpdated).toHaveBeenCalled();
  });

  it('verlangt eine Bestätigung, erlaubt Abbruch und aktualisiert nach Löschung', async () => {
    open();
    fireEvent.click(await screen.findByRole('button', { name: 'Release löschen' }));
    const dialog = screen.getByRole('dialog', { name: /Release löschen/ });
    expect(dialog).toHaveTextContent(release.title);
    expect(dialog).toHaveTextContent(/Tasks bleiben erhalten/);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Abbrechen' }));
    expect(remove).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: 'Release löschen' }));
    remove.mockImplementation(async () => {
      list.mockResolvedValue([]);
      return { success: true };
    });
    fireEvent.click(within(screen.getByRole('dialog', { name: /Release löschen/ })).getByRole('button', { name: 'Release löschen' }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith(owner, release.id));
    expect(await screen.findByText(/Aktuell kein offenes Release/)).toBeVisible();
    expect(onUpdated).toHaveBeenCalled();
  });

  it('zeigt den Schutzgrund eines ausgerollten Releases an', async () => {
    list.mockResolvedValue([{ ...release, status: 'DEPLOYED_TEST', delete_block_reason: 'Release wurde bereits ausgerollt.' }]);
    open();
    expect(await screen.findByRole('button', { name: 'Release löschen' })).toBeDisabled();
    expect(screen.getByText('Release wurde bereits ausgerollt.')).toBeVisible();
    expect(remove).not.toHaveBeenCalled();
  });

  it('behält bei einem Löschfehler die Auswahl und zeigt den Backend-Grund', async () => {
    remove.mockRejectedValue(new Error('Release ist Basis eines anderen Releases.'));
    open();
    fireEvent.click(await screen.findByRole('button', { name: 'Release löschen' }));
    fireEvent.click(within(screen.getByRole('dialog', { name: /Release löschen/ })).getByRole('button', { name: 'Release löschen' }));
    expect(await screen.findByText(/Release ist Basis eines anderen Releases/)).toBeVisible();
    // Der Knopf „Patch → …“ vergibt eine Nummer und ist hier nicht gemeint.
    expect(screen.getByRole('button', { name: (name) => name.includes(release.title) && !name.includes('→') })).toBeVisible();
    expect(onUpdated).not.toHaveBeenCalled();
  });
});

it('sucht, ersetzt Task-Zuordnungen und speichert den generierten Bericht im Anwendungskontext', async () => {
  vi.resetAllMocks();
  apiMock.getReleaseSemverPreview.mockResolvedValue({ current_highest: 'keine', next_patch: 'v1.0.1', next_minor: 'v1.0.0', next_major: 'v1.0.0', code_version: '' });
  apiMock.getApplicationReleases.mockResolvedValue([PATCH]);
  apiMock.getTasks.mockResolvedValue([T1, T2]);
  apiMock.assignApplicationReleaseTasks.mockImplementation(async () => {
    const updated = { ...PATCH, tasks: [T2] };
    apiMock.getApplicationReleases.mockResolvedValue([updated]);
    return { ...updated, added_task_keys: ['TW-2'], removed_task_keys: ['TW-1'] };
  });
  apiMock.generateApplicationReleaseNotesDraft.mockImplementation(async () => {
    const updated = { ...PATCH, tasks: [T2], release_notes_user: 'Vorschlag' };
    apiMock.getApplicationReleases.mockResolvedValue([updated]);
    return updated;
  });
  apiMock.updateApplicationRelease.mockResolvedValue(PATCH);
  render(<PrimeReactProvider><MemoryRouter>
    <ReleasePlanModal visible onHide={vi.fn()} project={null} planningApplication={APPLICATION} />
  </MemoryRouter></PrimeReactProvider>);
  const save = await screen.findByRole('button', { name: 'Zuordnung speichern' });
  expect(apiMock.getTasks).toHaveBeenCalledWith({ application_id: 'a1' });
  const assigned = within(screen.getByText('Eins', PICK).closest('label')!).getByRole('checkbox');
  await waitFor(() => expect(assigned).toBeChecked());
  fireEvent.click(assigned);
  expect(assigned).not.toBeChecked();
  fireEvent.change(screen.getByPlaceholderText(/Suche/), { target: { value: 'TW-2' } });
  expect(screen.queryByText('Eins', PICK)).not.toBeInTheDocument();
  fireEvent.click(within(screen.getByText('Zwei').closest('label')!).getByRole('checkbox'));
  fireEvent.click(save);
  await waitFor(() => expect(apiMock.assignApplicationReleaseTasks).toHaveBeenCalledWith('a1', 'r1', ['t2'], 'replace'));
  await screen.findByText('Task-Zuordnung für das Release gespeichert.');
  fireEvent.click(await screen.findByRole('button', { name: 'Vorschlag generieren' }));
  // Erst nach dem Neuladen ist „Speichern“ wieder klickbar (busy).
  await screen.findByText('Enduser-Änderungsbericht als Vorschlag erstellt.');
  const editor = await screen.findByDisplayValue('Vorschlag');
  fireEvent.change(editor, { target: { value: 'Bearbeiteter Bericht' } });
  const report = screen.getByText(/Leicht lesbarer Enduser-Änderungsbericht/).closest('.surface-card')!;
  fireEvent.click(within(report as HTMLElement).getByRole('button', { name: 'Speichern' }));
  await waitFor(() => expect(apiMock.updateApplicationRelease).toHaveBeenCalledWith('a1', 'r1', { release_notes_user: 'Bearbeiteter Bericht' }));
  expect(apiMock.generateApplicationReleaseNotesDraft).toHaveBeenCalledWith('a1', 'r1');
  expect(apiMock.getProjectReleases).not.toHaveBeenCalled();
});

describe('ReleasePlanModal – Umsetzungsreihenfolge (TW-340)', () => {
  const ordered = {
    ...RELEASE, tasks_total: 2, order_version: 'v1',
    tasks: [
      { ...T2, release_position: 1, order_conflicts: ['Wartet auf TW-1, das im Release erst an Position 2 folgt.'] },
      { ...T1, release_position: 2, order_conflicts: [] },
    ],
  };

  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getProjectReleases.mockResolvedValue([ordered]);
    apiMock.getTasks.mockResolvedValue([{ ...T1, thread_key: 'TH-7' }, T2]);
    apiMock.getReleaseSemverPreview.mockResolvedValue({ current_highest: 'keine', next_patch: 'v1.0.1', next_minor: 'v1.0.0', next_major: 'v1.0.0', code_version: '' });
    apiMock.getReleaseGate.mockResolvedValue(null);
    apiMock.listPlanningSessions.mockResolvedValue([]);
  });

  it('zeigt die gespeicherte Reihenfolge mit Konflikt und übernimmt das gespeicherte Ergebnis', async () => {
    const saved = { ...ordered, order_version: 'v2', tasks: [{ ...ordered.tasks[1], release_position: 1 }, { ...ordered.tasks[0], release_position: 2, order_conflicts: [] }] };
    apiMock.saveReleaseOrder.mockResolvedValue(saved);
    const onUpdated = vi.fn();
    render(<PrimeReactProvider><MemoryRouter>
      <ReleasePlanModal visible onHide={vi.fn()} project={PROJECT} onUpdated={onUpdated} />
    </MemoryRouter></PrimeReactProvider>);

    const rows = await screen.findAllByTestId('release-order-row');
    expect(rows.map((row) => within(row).getByTestId('release-order-key').textContent)).toEqual(['TW-2', 'TW-1']);
    expect(within(rows[0]).getByText(/Wartet auf TW-1/)).toBeInTheDocument();
    expect(within(rows[1]).getByText('TH-7')).toBeInTheDocument();

    await waitFor(() => expect(screen.getByRole('button', { name: 'TW-1 nach oben' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'TW-1 nach oben' }));
    expect(screen.getByRole('button', { name: 'Reihenfolge speichern' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: 'Reihenfolge speichern' }));
    await waitFor(() => expect(apiMock.saveReleaseOrder).toHaveBeenCalledWith('p1', 'r1', { task_ids: ['t1', 't2'], order_version: 'v1' }));
    await waitFor(() => expect(onUpdated).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByText(/Wartet auf TW-1/)).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Reihenfolge speichern' })).toBeDisabled();
  });
});

describe('ReleasePlanModal – Release-Automatiklauf (TW-349)', () => {
  const automation = {
    release_id: 'r1', version: 'DRAFT-12', can_start: true, block_reason: '',
    default_profile: { id: 'worker-opus', name: 'Claude Opus' }, available_profiles: [],
    tasks: [{ task_id: 't1', task_key: 'TW-1', title: 'Eins', status: 'REVIEW', waiting_for: [], state: 'next' }],
    checkpoints: [], run: null,
  };

  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getTasks.mockResolvedValue([T1, T2]);
    apiMock.getReleaseSemverPreview.mockResolvedValue({ current_highest: 'keine', next_patch: 'v1.0.1', next_minor: 'v1.0.0', next_major: 'v1.0.0', code_version: '' });
    apiMock.getReleaseGate.mockResolvedValue(null);
    apiMock.listPlanningSessions.mockResolvedValue([]);
    apiMock.getReleaseAutomation.mockResolvedValue(automation);
  });

  it.each([
    ['Projekt', undefined],
    ['Anwendung', { id: 'a1', name: 'KIKokon' } as unknown as Application],
  ])('startet den Lauf direkt im Releaseplan (%s-Release)', async (_label, application) => {
    apiMock.getProjectReleases.mockResolvedValue([RELEASE]);
    apiMock.getApplicationReleases.mockResolvedValue([{ ...RELEASE, application_id: 'a1' }]);
    apiMock.startReleaseAutomation.mockResolvedValue({
      ...automation, can_start: false,
      run: {
        id: 'rrun-1', release_id: 'r1', state: 'ACTIVE', profile_id: '', profile_name: 'Route', only_profile: false,
        merge_rule: 'MANUAL', target_task_id: null, target_task_key: '', target_task_title: '', target_problem: '',
        pause_requested: false, current_task_id: 't1', current_task_key: 'TW-1', current_task_title: 'Eins',
        current_run_id: null, current_step_label: 'Umsetzung', halt_code: '', halt_reason: '', halt_actions: [],
        progress: { done: 0, total: 1 }, skipped_task_ids: [], build_gate: null, history: [], triggered_by: 'po',
        created_at: '2026-12-19T08:00:00Z', updated_at: '2026-12-19T08:00:00Z',
      },
    });
    render(<PrimeReactProvider><MemoryRouter>
      <ReleasePlanModal visible onHide={vi.fn()} project={PROJECT} planningApplication={application} initialReleaseId="r1" />
    </MemoryRouter></PrimeReactProvider>);

    const panel = await screen.findByTestId('release-automation');
    await waitFor(() => expect(apiMock.getReleaseAutomation).toHaveBeenCalledWith('r1'));
    fireEvent.click(await within(panel).findByRole('button', { name: 'Automatiklauf starten' }));
    await waitFor(() => expect(apiMock.startReleaseAutomation).toHaveBeenCalledWith('r1', expect.objectContaining({ merge_rule: 'MANUAL' })));
    expect(await within(panel).findByRole('button', { name: 'Nach diesem Task anhalten' })).toBeInTheDocument();
  });
});

describe('ReleasePlanModal – Gesamt-Changelog (TW-258)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getProjectReleases.mockResolvedValue([{
      ...RELEASE, version: '1.0.0', title: 'Erstes', status: 'DEPLOYED_PROD',
      tasks: [T1, { ...T2, task_key: '' }], tasks_total: 2,
    }]);
    apiMock.getTasks.mockResolvedValue([]);
    apiMock.getReleaseSemverPreview.mockResolvedValue({ current_highest: 'keine', next_patch: 'v1.0.1', next_minor: 'v1.0.0', next_major: 'v1.0.0', code_version: '' });
    apiMock.getReleaseGate.mockResolvedValue(null);
    apiMock.listPlanningSessions.mockResolvedValue([]);
  });

  it('nennt die TW-Schlüssel der Tasks vor dem Titel', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    render(<PrimeReactProvider><MemoryRouter>
      <ReleasePlanModal visible onHide={vi.fn()} project={PROJECT} />
    </MemoryRouter></PrimeReactProvider>);

    fireEvent.click(await screen.findByRole('button', { name: 'Release-Historie (1)' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Gesamt-Changelog kopieren' }));

    await waitFor(() => expect(writeText).toHaveBeenCalledOnce());
    const md = writeText.mock.calls[0][0] as string;
    expect(md).toContain('- TW-1: Eins');
    expect(md).toContain('- Zwei');
    expect(md).not.toContain(': Zwei');
  });

  describe('Reihenfolge, Datum und Texte (TW-851)', () => {
    const NOTES = '## Neu\n\n- Erster Punkt\n- **Wichtiger** Punkt';
    const deployed = (id: string, version: string, order: number, deployed_prod_at: string | null, extra = {}) =>
      ({ ...RELEASE, id, version, title: `Titel ${version}`, order, status: 'DEPLOYED_PROD', deployed_prod_at, target_date: '2026-11-30', ...extra });
    const RELEASES = [
      deployed('ohne-a', '0.1.0', 1, null, { created_at: '2026-10-01T08:00:00Z' }),
      deployed('alt', '1.0.0', 2, '2026-12-18T10:00:00Z'),
      deployed('ohne-b', '0.2.0', 3, null, { created_at: '2026-10-02T08:00:00Z' }),
      deployed('neu', '1.2.0', 9, '2026-12-30T23:30:00Z', { release_notes_user: NOTES, tasks: [T1, T2], tasks_total: 2 }),
      deployed('mitte', '1.1.0', 0, '2026-12-28T10:00:00.123456Z'),
    ];
    const ORDER = ['1.2.0', '1.1.0', '1.0.0', '0.2.0', '0.1.0'];

    const openHistory = async (props: Partial<Parameters<typeof ReleasePlanModal>[0]> = {}) => {
      render(<PrimeReactProvider><MemoryRouter>
        <ReleasePlanModal visible onHide={vi.fn()} project={PROJECT} {...props} />
      </MemoryRouter></PrimeReactProvider>);
      fireEvent.click(await screen.findByRole('button', { name: 'Release-Historie (5)' }));
      return within(await screen.findByRole('list', { name: 'Release-Historie' })).getAllByTestId('history-release');
    };
    const versions = (items: HTMLElement[]) => items.map((item) => item.textContent?.match(/^\d+\.\d+\.\d+/)?.[0]);

    beforeEach(() => {
      apiMock.getProjectReleases.mockResolvedValue(RELEASES);
      apiMock.getApplicationReleases.mockResolvedValue(RELEASES);
    });

    it('zeigt das zuletzt ausgerollte Release oben, Releases ohne Datum am Ende', async () => {
      expect(versions(await openHistory())).toEqual(ORDER);
    });

    it('sortiert auch im Releaseplan der Anwendung', async () => {
      expect(versions(await openHistory({ project: null, planningApplication: APPLICATION }))).toEqual(ORDER);
    });

    it('nennt den Zeitpunkt des Promotes in Ortszeit statt des Zieldatums', async () => {
      const items = await openHistory();
      expect(items[0]).toHaveTextContent('Auf Prod am 31.12.2026 00:30');
      expect(items[4]).toHaveTextContent('Datum unbekannt');
      expect(items[0]).toHaveTextContent('2 Tasks');
      expect(items[1]).toHaveTextContent('1 Task');
      for (const item of items) expect(item).not.toHaveTextContent(/Zieldatum|2026-11-30|Task\(s\)/);
    });

    it('klappt Texte und Tasks auf und zu und stellt Markdown dar', async () => {
      const [first] = await openHistory();
      const toggle = within(first).getByRole('button', { name: 'Texte und Tasks zu Release 1.2.0' });
      expect(toggle).toHaveAttribute('aria-expanded', 'false');
      expect(within(first).queryByText('Erster Punkt')).toBeNull();
      expect(within(first).queryByText('Eins')).toBeNull();
      fireEvent.click(toggle);
      expect(toggle).toHaveAttribute('aria-expanded', 'true');
      expect(document.getElementById(toggle.getAttribute('aria-controls')!)).toContainElement(within(first).getByText('Erster Punkt'));
      expect(within(first).getByText('Erster Punkt').tagName).toBe('LI');
      expect(within(first).getByText('Wichtiger').tagName).toBe('STRONG');
      expect(within(first).getByRole('heading', { name: 'Neu', level: 2 })).toBeInTheDocument();
      expect(first).toHaveTextContent('TW-1 Eins');
      expect(first).not.toHaveTextContent(/##|\*\*/);
      fireEvent.click(toggle);
      expect(within(first).queryByText('Erster Punkt')).toBeNull();
    });

    it('lässt sich mit Enter öffnen und mit der Leertaste schließen, der Fokus bleibt', async () => {
      const [first] = await openHistory();
      const toggle = within(first).getByRole('button', { name: 'Texte und Tasks zu Release 1.2.0' });
      // jsdom löst aus Tasten keinen Klick aus. Das übernimmt hier press, wie der Browser nur beim fokussierten <button>.
      const press = (key: string) => {
        const target = document.activeElement!;
        const allowed = [fireEvent.keyDown(target, { key }), fireEvent.keyUp(target, { key })].every(Boolean);
        if (allowed && target instanceof HTMLButtonElement) fireEvent.click(target);
      };
      expect(toggle).toBeEnabled();
      expect(toggle.tabIndex).toBe(0);
      act(() => toggle.focus());
      expect(toggle).toHaveFocus();
      press('Enter');
      expect(toggle).toHaveAttribute('aria-expanded', 'true');
      expect(within(first).getByText('Erster Punkt')).toBeVisible();
      expect(toggle).toHaveFocus();
      press(' ');
      expect(toggle).toHaveAttribute('aria-expanded', 'false');
      expect(within(first).queryByText('Erster Punkt')).toBeNull();
      expect(toggle).toHaveFocus();
    });

    it('rechnet in der Zeitzone der Instanz, auch über den Tageswechsel', async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
      setInstanceTimeZone('UTC');
      try {
        const items = await openHistory();
        expect(items[0]).toHaveTextContent('Auf Prod am 30.12.2026 23:30');
        fireEvent.click(screen.getByRole('button', { name: 'Gesamt-Changelog kopieren' }));
        await waitFor(() => expect(writeText).toHaveBeenCalledOnce());
        expect(writeText.mock.calls[0][0]).toContain('## 1.2.0 – Titel 1.2.0 (30.12.2026 23:30)');
      } finally {
        act(() => resetInstanceTimeZone());
      }
    });

    it('kopiert den Changelog in derselben Reihenfolge und mit demselben Datum', async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
      await openHistory();
      fireEvent.click(screen.getByRole('button', { name: 'Gesamt-Changelog kopieren' }));
      await waitFor(() => expect(writeText).toHaveBeenCalledOnce());
      const headings = (writeText.mock.calls[0][0] as string).split('\n').filter((line) => /^## \d/.test(line));
      expect(headings).toEqual([
        '## 1.2.0 – Titel 1.2.0 (31.12.2026 00:30)', '## 1.1.0 – Titel 1.1.0 (28.12.2026 11:00)', '## 1.0.0 – Titel 1.0.0 (18.12.2026 11:00)',
        '## 0.2.0 – Titel 0.2.0 (Datum unbekannt)', '## 0.1.0 – Titel 0.1.0 (Datum unbekannt)',
      ]);
    });
  });

  it('nutzt .tw-toggle-bar für die Reiterleiste im Releaseplan-Dialog (TW-584)', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter>
          <ReleasePlanModal visible onHide={vi.fn()} project={PROJECT} />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    const activeBtn = await screen.findByRole('button', { name: /Aktive Planung/ });
    const toggleBar = activeBtn.parentElement;
    expect(toggleBar).not.toBeNull();
    expect(toggleBar).toHaveClass('tw-toggle-bar');
    expect(screen.getByRole('button', { name: /Release-Historie/ }).parentElement).toBe(toggleBar);
    expect(screen.getByRole('button', { name: 'Planungssitzung' }).parentElement).toBe(toggleBar);
  });
});

it('hält den Promote-Dialog offen, während die vergebene Nummer neu geladen wird (TW-895)', async () => {
  vi.resetAllMocks();
  const draft = { ...RELEASE, version: 'DRAFT-44', deployed_prod_at: null };
  apiMock.getReleaseSemverPreview.mockResolvedValue({ current_highest: 'v1.1.0', next_patch: 'v1.1.1', next_minor: 'v1.2.0', next_major: 'v2.0.0', code_version: '' });
  apiMock.getProjectReleases.mockResolvedValue([draft]);
  apiMock.getTasks.mockResolvedValue([T1, T2]);
  apiMock.getReleaseGate.mockResolvedValue({
    release_id: 'r1', is_active: true, inactive_reason: '', target_branch: 'release', merge_allowed: false, merge_block_reason: '', mergeable_count: 0, tasks: [],
    stages: [{ stage_id: 's1', name: 'echt', role: 'PROD', stage_type: 'production', current_release_version: '', allowed: true, reason: '', note: '' }],
  });
  apiMock.assignReleaseVersion.mockImplementation(async () => {
    apiMock.getProjectReleases.mockResolvedValue([{ ...draft, version: 'v1.2.0' }]);
    return { ...draft, version: 'v1.2.0' };
  });
  render(<PrimeReactProvider><MemoryRouter>
    <ReleasePlanModal visible onHide={vi.fn()} project={PROJECT} />
  </MemoryRouter></PrimeReactProvider>);
  fireEvent.click(await screen.findByRole('button', { name: 'Nach echt promoten' }));
  const dialog = within(await screen.findByRole('dialog', { name: 'Nach echt promoten' }));
  expect(dialog.getByRole('button', { name: 'Jetzt promoten' })).toBeDisabled();
  fireEvent.click(await dialog.findByRole('button', { name: 'Minor → v1.2.0' }));
  await waitFor(() => expect(dialog.getByRole('button', { name: 'Jetzt promoten' })).toBeEnabled());
  expect(screen.getByRole('dialog', { name: 'Nach echt promoten' })).toBeVisible();
  expect(dialog.getByText(/Release v1\.2\.0 wird auf/)).toBeVisible();
});
