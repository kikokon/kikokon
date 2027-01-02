import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import type { Application, Project } from '../types';

const SAMPLE_APPS: Application[] = [
  {
    id: 'app-portal',
    name: 'Bürgerportal',
    description: 'Web-Portal',
    service_type: 'APPLICATION',
    lifecycle_status: 'IN_OPERATION',
    criticality: 'CRITICAL',
    business_owner: '',
    technical_owner: 'morgan',
    git_url: '',
    repo_path: '',
    handbook_url: '',
    external_id: '',
    origin: 'MANUAL',
    project_count: 1,
    created_at: '2026-12-02T10:00:00Z',
    updated_at: '2026-12-02T10:00:00Z',
  },
  {
    id: 'app-login',
    name: 'Login-Modul',
    description: 'OIDC-Modul',
    service_type: 'MODULE',
    lifecycle_status: 'IN_OPERATION',
    criticality: 'HIGH',
    business_owner: '',
    technical_owner: 'morgan',
    git_url: '',
    repo_path: '',
    handbook_url: '',
    external_id: '',
    origin: 'MANUAL',
    project_count: 1,
    created_at: '2026-12-02T10:00:00Z',
    updated_at: '2026-12-02T10:00:00Z',
  },
];

const SAMPLE_PROJECTS: Project[] = [
  {
    id: 'proj-plain',
    name: 'Klassisches Vorhaben',
    description: 'Ohne verknüpfte Anwendungen',
    git_url: '',
    repo_path: '',
    status: 'ACTIVE',
    is_self: false,
    stages: [],
    threads: [],
    applications: [],
  },
  {
    id: 'proj-linked',
    name: 'Relaunch Portal',
    description: 'Mit zwei Anwendungen',
    git_url: '',
    repo_path: '',
    status: 'ACTIVE',
    is_self: false,
    stages: [],
    threads: [],
    applications: [
      { id: 'app-portal', name: 'Bürgerportal', lifecycle_status: 'IN_OPERATION', is_primary: true },
      { id: 'app-login', name: 'Login-Modul', lifecycle_status: 'IN_OPERATION', is_primary: false },
    ],
  },
];

const apiMock = vi.hoisted(() => ({
  listPlanningSessions: vi.fn().mockResolvedValue([]),
  getProjectsPaged: vi.fn(),
  getProject: vi.fn(),
  publishHandbook: vi.fn(),
  getTask: vi.fn(),
  getTasks: vi.fn(),
  getProjectReleases: vi.fn(),
  getReleaseSemverPreview: vi.fn(),
  assignReleaseTasks: vi.fn(),
  createApplication: vi.fn(),
  createProject: vi.fn(),
  updateProject: vi.fn(),
  getApplications: vi.fn(),
  getApplication: vi.fn(),
  getApplicationReleases: vi.fn(),
  getProjectApplicationLinks: vi.fn(),
  setProjectApplicationLinks: vi.fn(),
  addStage: vi.fn(),
  updateStage: vi.fn(),
  getPipelineStatus: vi.fn(),
  getSbomComponents: vi.fn(),
  downloadSbom: vi.fn(),
}));

const userMock = vi.hoisted(() => ({ role: 'PRODUCT_OWNER' }));

const notifyMock = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
  warn: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({
    projects: SAMPLE_PROJECTS,
    activeProjectId: null,
    activeProject: null,
    setActiveProjectId: vi.fn(),
    refreshProjects: vi.fn(),
  }),
}));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({
    currentUser: { id: 1, username: 'morgan', display_name: 'Morgan', role: userMock.role, avatar_color: '#6142C4' },
  }),
}));

import { ProjectsPage } from './ProjectsPage';

describe('ProjectsPage Anwendungs-Verknüpfung (TW-84)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    userMock.role = 'PRODUCT_OWNER';
    apiMock.getProjectsPaged.mockResolvedValue({
      total: SAMPLE_PROJECTS.length,
      limit: 24,
      offset: 0,
      items: SAMPLE_PROJECTS,
    });
    apiMock.getApplications.mockResolvedValue(SAMPLE_APPS);
    apiMock.getProjectApplicationLinks.mockResolvedValue(SAMPLE_PROJECTS[1].applications);
    apiMock.createProject.mockResolvedValue({
      id: 'proj-new',
      name: 'Neues Portal-Projekt',
      description: '',
      git_url: '',
      repo_path: '',
      status: 'ACTIVE',
      is_self: false,
      stages: [],
      threads: [],
      applications: [],
    });
    apiMock.setProjectApplicationLinks.mockResolvedValue([]);
    apiMock.getPipelineStatus.mockResolvedValue({
      latest_build: null, total_builds: 0, success_rate_percent: 100, current_commit_sha: 'initial', is_deployed: true,
    });
  });

  it('öffnet den Releaseplan aus der Task-Übergabe mit einer ungespeicherten Vorauswahl', async () => {
    const task = { id: 'task-117', task_key: 'TW-117', title: 'Release-Gate', status: 'TODO', project_id: 'proj-plain' };
    apiMock.getTask.mockResolvedValue(task);
    apiMock.getProject.mockResolvedValue(SAMPLE_PROJECTS[0]);
    apiMock.getTasks.mockResolvedValue([task]);
    apiMock.getProjectReleases.mockResolvedValue([]);
    apiMock.getReleaseSemverPreview.mockResolvedValue({ current_highest: 'keine', next_patch: 'v1.0.1', next_minor: 'v1.0.0', next_major: 'v1.0.0', code_version: '' });

    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects?project=proj-plain&releasePlanTask=task-117']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    expect(await screen.findByRole('dialog', { name: /Releaseplan.*Klassisches Vorhaben/ })).toBeVisible();
    expect(screen.getByRole('checkbox', { name: /TW-117.*Release-Gate/ })).toBeChecked();
    expect(screen.getByText(/Im Reiter „Planungssitzung“ kannst du diesen Task/)).toBeVisible();
    expect(apiMock.assignReleaseTasks).not.toHaveBeenCalled();
  });

  it('öffnet über einen Kurzlink den Releaseplan mit dem gewählten Release', async () => {
    const rel = (id: string, title: string) => ({ id, title, version: id, status: 'PLANNED', release_notes_user: `Bericht ${id}`, created_at: '2026-12-02T10:00:00Z', tasks: [], tasks_total: 0, tasks_merged: 0 });
    apiMock.getTasks.mockResolvedValue([]);
    apiMock.getProjectReleases.mockResolvedValue([rel('DRAFT-1', 'Erstes'), rel('DRAFT-2', 'Zweites')]);
    apiMock.getReleaseSemverPreview.mockResolvedValue({ current_highest: 'keine', next_patch: 'v1.0.1', next_minor: 'v1.0.0', next_major: 'v1.0.0', code_version: '' });
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects?project=proj-plain&release=DRAFT-2']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );
    expect(await screen.findByRole('dialog', { name: /Releaseplan.*Klassisches Vorhaben/ })).toBeVisible();
    expect(await screen.findByDisplayValue('Bericht DRAFT-2')).toBeInTheDocument();
  });

  it('speichert das Kürzel eines Projekts', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter><ProjectsPage /></MemoryRouter>
      </PrimeReactProvider>
    );
    fireEvent.click(await screen.findByRole('button', { name: /Neues Projekt/ }));
    fireEvent.change(await screen.findByPlaceholderText('z. B. Transkription POC'), { target: { value: 'Kasse' } });
    fireEvent.change(screen.getByLabelText('Kürzel'), { target: { value: 'kasse' } });
    fireEvent.click(screen.getByRole('button', { name: 'Anlegen' }));
    await waitFor(() => expect(apiMock.createProject).toHaveBeenCalledWith(expect.objectContaining({ short_key: 'KASSE' })));
  });

  it('zeigt einen unpassenden Repo-Pfad am Feld statt als Hinweis am Rand (TW-889)', async () => {
    apiMock.createProject.mockRejectedValueOnce(
      Object.assign(new Error('API Fehler (422)'), { code: 'repo_path_invalid', detail: 'Der Repo-Pfad muss absolut sein.' })
    );
    render(
      <PrimeReactProvider>
        <MemoryRouter><ProjectsPage /></MemoryRouter>
      </PrimeReactProvider>
    );
    fireEvent.click(await screen.findByRole('button', { name: /Neues Projekt/ }));
    fireEvent.change(await screen.findByPlaceholderText('z. B. Transkription POC'), { target: { value: 'Kasse' } });
    const field = screen.getByLabelText('Lokaler Repo-Pfad (Worker)');
    fireEvent.change(field, { target: { value: 'kasse' } });
    fireEvent.click(screen.getByRole('button', { name: 'Anlegen' }));
    expect(await screen.findByText('Der Repo-Pfad muss absolut sein.')).toBeInTheDocument();
    expect(notifyMock.error).not.toHaveBeenCalled();
    fireEvent.change(field, { target: { value: '/srv/repos/kasse' } });
    expect(screen.queryByText('Der Repo-Pfad muss absolut sein.')).not.toBeInTheDocument();
  });

  it('zeigt im Releaseplan die effektive Ziel-Anwendung einer Task-Übergabe', async () => {
    apiMock.getTask.mockResolvedValue({
      id: 'task-117', task_key: 'TW-117', title: 'Release-Gate', status: 'TODO', project_id: 'proj-linked',
    });
    apiMock.getProject.mockResolvedValue(SAMPLE_PROJECTS[1]);
    apiMock.getApplication.mockResolvedValue(SAMPLE_APPS[1]);
    apiMock.getTasks.mockResolvedValue([]);
    apiMock.getApplicationReleases.mockResolvedValue([{ id: 'release-login', title: 'Login-Release', version: '2.0.0', status: 'PLANNED', tasks: [], tasks_total: 0, tasks_merged: 0 }]);

    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects?project=proj-linked&releasePlanTask=task-117&releasePlanApplication=app-login']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    expect(await screen.findByRole('dialog', { name: /Releaseplan.*Login-Modul/ })).toBeVisible();
    expect(screen.getByRole('checkbox', { name: /TW-117.*Release-Gate/ })).toBeChecked();
    expect(await screen.findByRole('button', { name: /2.0.0.*Login-Release/ })).toBeVisible();
    expect(apiMock.getProjectReleases).not.toHaveBeenCalled();
    expect(apiMock.assignReleaseTasks).not.toHaveBeenCalled();
  });

  it('rendert Projektkarten ohne Anwendungen unverändert und zeigt Chips inkl. Hauptanwendung nur bei Verknüpfung', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    expect(await screen.findByText('Klassisches Vorhaben')).toBeTruthy();
    expect(screen.getByText('Relaunch Portal')).toBeTruthy();

    // Karte ohne Anwendungen hat keinen Anwendungs-Block
    expect(screen.queryByTestId('project-apps-proj-plain')).toBeNull();

    // Karte mit Anwendungen zeigt Hauptanwendung hervorgehoben + Nebenanwendung
    const linkedAppsBlock = screen.getByTestId('project-apps-proj-linked');
    expect(linkedAppsBlock.textContent).toContain('Bürgerportal (Hauptanwendung)');
    expect(linkedAppsBlock.textContent).toContain('Login-Modul');

    // Pipeline-Status je Projekt (TW-384); ohne Builds keine irreführende 100-%-Quote
    const pipeline = await screen.findByTestId('pipeline-status-proj-linked');
    await waitFor(() => expect(pipeline.textContent).toContain('Noch keine Builds'));
    expect(pipeline.textContent).not.toContain('Erfolgsquote');
    expect(apiMock.getPipelineStatus).toHaveBeenCalledWith({ applicationId: undefined, projectId: 'proj-linked' });
  });

  it('zeigt abweichende Repo-Pfade nur am betroffenen Projekt (TW-808)', async () => {
    const hint = 'Der Repo-Pfad des Projekts (/srv/repos/a) weicht vom Pfad der Hauptanwendung ab.';
    apiMock.getProjectsPaged.mockResolvedValue({
      total: 2, limit: 24, offset: 0,
      items: [SAMPLE_PROJECTS[0], { ...SAMPLE_PROJECTS[1], repo_path_hint: hint }],
    });
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    expect((await screen.findByTestId('repo-path-hint-proj-linked')).textContent).toContain(hint);
    expect(screen.queryByTestId('repo-path-hint-proj-plain')).toBeNull();
  });

  it('öffnet per Klick auf „n Komponenten“ die SBOM-Liste; ohne Liste bleibt es bei den Kennzahlen (TW-470)', async () => {
    apiMock.getProjectsPaged.mockResolvedValue({
      total: 2,
      limit: 24,
      offset: 0,
      items: [
        { ...SAMPLE_PROJECTS[0], sbom_components_total: 7, sbom_scanner: 'trivy', sbom_has_components: false },
        { ...SAMPLE_PROJECTS[1], sbom_components_total: 2, sbom_scanner: 'cyclonedx', sbom_has_components: true },
      ],
    });
    apiMock.getSbomComponents.mockResolvedValue({
      owner_kind: 'project',
      owner_id: 'proj-linked',
      owner_name: 'Relaunch Portal',
      commit_sha: 'abc1234def',
      scanner: 'cyclonedx',
      sbom_format: 'CycloneDX 1.5',
      updated_at: '2026-12-20T10:00:00Z',
      has_document: false,
      components: [
        { name: 'react', version: '19.0.0', type: 'library', license: 'MIT', purl: 'pkg:npm/react@19.0.0', vulnerabilities: [] },
        {
          name: 'lodash', version: '4.17.20', type: 'library', license: 'MIT', purl: 'pkg:npm/lodash@4.17.20',
          vulnerabilities: [{ id: 'CVE-2026-4242', severity: 'HIGH' }],
        },
      ],
    });
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    expect(await screen.findByText('7 Komponenten')).toBeTruthy();
    // Nur das Projekt mit gespeicherter Liste bekommt den Link
    const links = screen.getAllByTestId('sbom-components-link');
    expect(links).toHaveLength(1);
    expect(links[0].textContent).toContain('2 Komponenten');

    fireEvent.click(links[0]);
    await waitFor(() => expect(apiMock.getSbomComponents).toHaveBeenCalledWith('project', 'proj-linked'));
    const dialog = await screen.findByTestId('sbom-components-dialog');
    expect(await screen.findByText('lodash')).toBeTruthy();
    expect(dialog.textContent).toContain('react');
    expect(dialog.textContent).toContain('19.0.0');
    expect(dialog.textContent).toContain('MIT');
    expect(dialog.textContent).toContain('CVE-2026-4242 · Hoch');
  });

  it('öffnet per Klick auf die Lizenz-Hinweise die gefilterte Liste, über „Komponenten“ danach wieder alle', async () => {
    apiMock.getProjectsPaged.mockResolvedValue({
      total: 2, limit: 24, offset: 0,
      items: [
        { ...SAMPLE_PROJECTS[0], sbom_components_total: 7, sbom_license_issues: 3, sbom_has_components: false },
        { ...SAMPLE_PROJECTS[1], sbom_components_total: 2, sbom_license_issues: 1, sbom_has_components: true },
      ],
    });
    apiMock.getSbomComponents.mockResolvedValue({
      owner_kind: 'project', owner_id: 'proj-linked', owner_name: 'Relaunch Portal', commit_sha: '', scanner: '',
      sbom_format: '', updated_at: null, has_document: false,
      components: [
        { name: 'react', version: '19.0.0', type: 'library', license: 'MIT', purl: '', license_issue: false, vulnerabilities: [] },
        { name: 'altpaket', version: '0.1.0', type: 'library', license: '', purl: '', license_issue: true, vulnerabilities: [] },
      ],
    });
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );
    expect(await screen.findByText('3 Lizenz-Hinweis(e)')).toBeTruthy();
    const notice = screen.getByTestId('sbom-license-issues-link'); // nur das Projekt mit gespeicherter Liste
    expect(notice.textContent).toContain('1 Lizenz-Hinweis(e)');
    fireEvent.click(notice);
    expect(await screen.findByText('altpaket')).toBeTruthy();
    expect(screen.getByText('Hinweis: keine Lizenzangabe im Paket')).toBeVisible();
    expect(screen.queryByText('react')).toBeNull();

    fireEvent.click(within(screen.getByRole('dialog', { name: /SBOM-Komponenten/ })).getByRole('button', { name: 'Close' }));
    await waitFor(() => expect(screen.queryByTestId('sbom-components-dialog')).toBeNull());
    fireEvent.click(screen.getByTestId('sbom-components-link'));
    expect(await screen.findByText('react')).toBeTruthy();
    expect(screen.getByRole('checkbox', { name: 'Nur Lizenz-Hinweise' })).not.toBeChecked();
  });

  it('wählt bei einer einzelnen ausgewählten Anwendung automatisch diese als Hauptanwendung und legt nach gescheiterter Verknüpfung kein zweites Projekt an', async () => {
    apiMock.setProjectApplicationLinks.mockRejectedValueOnce(new Error('Verknüpfung fehlgeschlagen'));

    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    expect(await screen.findByText('Klassisches Vorhaben')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Neues Projekt' }));

    const nameInput = await screen.findByPlaceholderText('z. B. Transkription POC');
    fireEvent.change(nameInput, { target: { value: 'Neues Portal-Projekt' } });

    // MultiSelect öffnen und genau eine Anwendung auswählen
    const multiLabel = await screen.findByText('Anwendungen auswählen (optional)');
    fireEvent.click(multiLabel);

    const appOption = await screen.findByText('Bürgerportal');
    fireEvent.click(appOption);

    fireEvent.click(screen.getByRole('button', { name: 'Anlegen' }));

    await waitFor(() => {
      expect(apiMock.createProject).toHaveBeenCalled();
      expect(apiMock.setProjectApplicationLinks).toHaveBeenCalledWith('proj-new', {
        application_ids: ['app-portal'],
        primary_id: 'app-portal',
      });
      expect(notifyMock.error).toHaveBeenCalledWith(
        expect.stringMatching(/Projekt ist gespeichert.*Verknüpfung fehlgeschlagen.*kein zweites Projekt/)
      );
    });

    // Erneutes Speichern aktualisiert das bereits angelegte Projekt
    apiMock.updateProject.mockResolvedValueOnce({ ...SAMPLE_PROJECTS[0], id: 'proj-new' });
    fireEvent.change(nameInput, { target: { value: 'Portal-Projekt' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Speichern' }));
    await waitFor(() => expect(apiMock.setProjectApplicationLinks).toHaveBeenCalledTimes(2));
    expect(apiMock.updateProject).toHaveBeenCalledWith('proj-new', expect.objectContaining({ name: 'Portal-Projekt' }));
    expect(apiMock.setProjectApplicationLinks).toHaveBeenLastCalledWith('proj-new', {
      application_ids: ['app-portal'],
      primary_id: 'app-portal',
    });
    expect(apiMock.createProject).toHaveBeenCalledTimes(1);

    // Ein danach neu geöffneter Dialog legt wieder ein eigenes Projekt an
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Speichern' })).toBeNull());
    fireEvent.click(screen.getByRole('button', { name: 'Neues Projekt' }));
    fireEvent.change(await screen.findByPlaceholderText('z. B. Transkription POC'), { target: { value: 'Zweites' } });
    fireEvent.click(screen.getByRole('button', { name: 'Anlegen' }));
    await waitFor(() => expect(apiMock.createProject).toHaveBeenCalledTimes(2));
  });

  const renderPage = () =>
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

  it('legt aus dem Projektdialog bei leerem Katalog eine Anwendung an, wählt sie aus und behält die Eingaben', async () => {
    apiMock.getApplications.mockResolvedValue([]);
    apiMock.createApplication.mockResolvedValue({ ...SAMPLE_APPS[0], id: 'app-new', name: 'Hausportal' });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Neues Projekt' }));
    const nameInput = await screen.findByPlaceholderText('z. B. Transkription POC');
    fireEvent.change(nameInput, { target: { value: 'Mein Vorhaben' } });

    // Abbrechen schließt nur den Unterdialog
    fireEvent.click(screen.getByRole('button', { name: 'Neue Anwendung' }));
    const first = await screen.findByRole('dialog', { name: 'Neue Anwendung anlegen' });
    fireEvent.click(within(first).getByRole('button', { name: 'Abbrechen' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Neue Anwendung anlegen' })).toBeNull());
    expect(nameInput).toHaveValue('Mein Vorhaben');
    expect(apiMock.createApplication).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Neue Anwendung' }));
    fireEvent.change(await screen.findByLabelText('Name *'), { target: { value: ' Hausportal ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Anwendung anlegen' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Neue Anwendung anlegen' })).toBeNull());
    expect(apiMock.createApplication).toHaveBeenCalledWith(expect.objectContaining({ name: 'Hausportal' }));
    expect(nameInput).toHaveValue('Mein Vorhaben');

    fireEvent.click(screen.getByRole('button', { name: 'Anlegen' }));
    await waitFor(() => expect(apiMock.setProjectApplicationLinks).toHaveBeenCalledWith('proj-new', {
      application_ids: ['app-new'],
      primary_id: 'app-new',
    }));
    expect(apiMock.createProject).toHaveBeenCalledWith(expect.objectContaining({ name: 'Mein Vorhaben' }));
  });

  it('ergänzt beim Bearbeiten die neue Anwendung und behält die Hauptanwendung', async () => {
    apiMock.createApplication.mockResolvedValue({ ...SAMPLE_APPS[0], id: 'app-new', name: 'Hausportal' });
    apiMock.updateProject.mockResolvedValue(SAMPLE_PROJECTS[1]);
    renderPage();
    await screen.findByText('Relaunch Portal');
    fireEvent.click(screen.getAllByRole('button', { name: 'Projekt bearbeiten' })[1]);
    fireEvent.click(await screen.findByRole('button', { name: 'Neue Anwendung' }));
    fireEvent.change(await screen.findByLabelText('Name *'), { target: { value: 'Hausportal' } });
    fireEvent.click(screen.getByRole('button', { name: 'Anwendung anlegen' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Neue Anwendung anlegen' })).toBeNull());
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
    await waitFor(() => expect(apiMock.setProjectApplicationLinks).toHaveBeenCalledWith('proj-linked', {
      application_ids: ['app-portal', 'app-login', 'app-new'],
      primary_id: 'app-portal',
    }));
  });

  it.each(['ADMIN', 'PRODUCT_OWNER', 'DEVELOPER'])('Handbuch-PR für %s', async (role) => {
    userMock.role = role;
    const project = { ...SAMPLE_PROJECTS[0], git_url: 'https://git.example.org/team/projekt.git' };
    apiMock.getProjectsPaged.mockResolvedValue({ total: 1, limit: 24, offset: 0, items: [project] });
    apiMock.publishHandbook.mockResolvedValue({ message: 'Keine Änderungen am Handbuch.' });
    renderPage();
    await screen.findByText(project.name);
    const action = { name: 'Handbuch ins Repository übernehmen' };
    if (role === 'DEVELOPER') {
      expect(screen.queryByRole('button', action)).toBeNull();
      return;
    }
    expect(screen.queryByRole('status')).toBeNull();
    fireEvent.click(screen.getByRole('button', action));
    expect(apiMock.publishHandbook).toHaveBeenCalledWith(project.id);
    expect(await screen.findByText('Keine Änderungen am Handbuch.')).toBeVisible();
  });

  it('zeigt den PR-Link nach erfolgreicher Handbuch-Übernahme', async () => {
    userMock.role = 'PRODUCT_OWNER';
    const project = { ...SAMPLE_PROJECTS[0], git_url: 'https://git.example.org/team/projekt.git' };
    apiMock.getProjectsPaged.mockResolvedValue({ total: 1, limit: 24, offset: 0, items: [project] });
    apiMock.publishHandbook.mockResolvedValue({
      message: 'Handbuch aktualisieren',
      url: 'https://git.example.org/team/projekt/pulls/7',
    });
    renderPage();
    await screen.findByText(project.name);
    fireEvent.click(screen.getByRole('button', { name: 'Handbuch ins Repository übernehmen' }));
    const link = await screen.findByRole('link', { name: 'Pull-Request „Handbuch aktualisieren“ öffnen' });
    expect(link).toHaveAttribute('href', 'https://git.example.org/team/projekt/pulls/7');
  });

  it('zeigt „Neue Anwendung“ nicht ohne Recht zum Anlegen', async () => {
    userMock.role = 'DEVELOPER';
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Neues Projekt' }));
    await screen.findByPlaceholderText('z. B. Transkription POC');
    expect(screen.queryByRole('button', { name: 'Neue Anwendung' })).toBeNull();
  });

  it('zeigt den Dummy-Modus an der Stage-Karte und erlaubt die Konfiguration inkl. Prod-Sperre im StageDialog', async () => {
    const projectWithStages: Project = {
      ...SAMPLE_PROJECTS[0],
      stages: [
        {
          id: 'st-test',
          name: 'Test Pi',
          stage_type: 'staging',
          role: 'TEST',
          dummy_mode: 'list',
          dummy_task_numbers: [300, 301],
          deployed_image: '',
          target_url: '',
          docker_image: '',
          portainer_webhook_url: '',
          is_active: true,
          is_current: false,
          order: 1,
        },
      ],
    };
    apiMock.getProjectsPaged.mockResolvedValueOnce({
      total: 1,
      limit: 24,
      offset: 0,
      items: [projectWithStages],
    });
    apiMock.updateStage.mockResolvedValue({ ...projectWithStages.stages[0], dummy_mode: 'all', dummy_task_numbers: [] });

    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    expect(await screen.findByText('Dummy: TW-300, TW-301')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Stage Test Pi bearbeiten' }));
    const modeDropdown = document.getElementById('stage-dummy-mode')!.closest('.p-dropdown')!;
    fireEvent.click(modeDropdown);
    fireEvent.click(await screen.findByRole('option', { name: 'Alle Tasks (auf Test-Stage aktiv)', hidden: true }));
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));

    await waitFor(() => {
      expect(apiMock.updateStage).toHaveBeenCalledWith(
        'proj-plain',
        'st-test',
        expect.objectContaining({ dummy_mode: 'all', dummy_task_numbers: [] })
      );
    });
  });

  it('sperrt den Dummy-Modus auf Produktions-Stages und setzt ihn auf off zurück', async () => {
    const projectWithProd: Project = {
      ...SAMPLE_PROJECTS[0],
      stages: [
        {
          id: 'st-prod',
          name: 'Prod Pi',
          stage_type: 'production',
          role: 'PROD',
          dummy_mode: 'off',
          dummy_task_numbers: [],
          deployed_image: '',
          target_url: '',
          docker_image: '',
          portainer_webhook_url: '',
          is_active: true,
          is_current: true,
          order: 2,
        },
      ],
    };
    apiMock.getProjectsPaged.mockResolvedValueOnce({
      total: 1,
      limit: 24,
      offset: 0,
      items: [projectWithProd],
    });

    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    expect(await screen.findByText('Prod Pi')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Stage Prod Pi bearbeiten' }));
    expect(await screen.findByText(/Produktion: Klick-Dummy ist auf Produktions-Stages immer aus/)).toBeInTheDocument();
    const modeDropdown = document.getElementById('stage-dummy-mode')!.closest('.p-dropdown')!;
    expect(modeDropdown).toHaveAttribute('data-p-disabled', 'true');
  });

  it('versieht Repo- und Stage-Adressen mit tw-touch-target und inline-flex (TW-586)', async () => {
    const projectWithUrls: Project = {
      ...SAMPLE_PROJECTS[0],
      git_url: 'https://git.example.org/example-org/serviceportal.git',
      stages: [
        {
          id: 'st-test-url',
          name: 'Test',
          stage_type: 'staging',
          role: 'TEST',
          dummy_mode: 'off',
          dummy_task_numbers: [],
          deployed_image: '',
          target_url: 'https://test.example.org',
          docker_image: '',
          portainer_webhook_url: '',
          is_active: true,
          is_current: false,
          order: 1,
        },
      ],
    };
    apiMock.getProjectsPaged.mockResolvedValueOnce({
      total: 1,
      limit: 24,
      offset: 0,
      items: [projectWithUrls],
    });

    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/projects']}>
          <ProjectsPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    const repoLink = await screen.findByRole('link', { name: 'https://git.example.org/example-org/serviceportal.git' });
    expect(repoLink).toHaveClass('tw-touch-target', 'inline-flex');
    const stageLink = screen.getByRole('link', { name: 'https://test.example.org' });
    expect(stageLink).toHaveClass('tw-touch-target', 'inline-flex');
  });
});
