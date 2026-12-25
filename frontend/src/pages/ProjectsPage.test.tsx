import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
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
  getTask: vi.fn(),
  getTasks: vi.fn(),
  getProjectReleases: vi.fn(),
  getReleaseSemverPreview: vi.fn(),
  assignReleaseTasks: vi.fn(),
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
    currentUser: { id: 1, username: 'morgan', display_name: 'Morgan', role: 'PRODUCT_OWNER', avatar_color: '#6142C4' },
  }),
}));

import { ProjectsPage } from './ProjectsPage';

describe('ProjectsPage Anwendungs-Verknüpfung (TW-84)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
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
    apiMock.getReleaseSemverPreview.mockResolvedValue(null);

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

  it('wählt bei einer einzelnen ausgewählten Anwendung automatisch diese als Hauptanwendung und meldet Speicherfehler über useNotify', async () => {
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
      expect(notifyMock.error).toHaveBeenCalledWith('Verknüpfung fehlgeschlagen');
    });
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
});
