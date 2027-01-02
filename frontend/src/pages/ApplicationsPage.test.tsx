import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { disabledChanges } from '../test-utils/disabledChanges';
import { MemoryRouter } from 'react-router-dom';
import type { Application } from '../types';

const SAMPLE_APPS: Application[] = [
  {
    id: 'app-1',
    name: 'Login-Modul',
    description: 'Wiederverwendbares OIDC-Login-Modul',
    dummy_profile: 'WEB_MOCK',
    service_type: 'MODULE',
    lifecycle_status: 'IN_OPERATION',
    criticality: 'HIGH',
    business_owner: 'IAM-Team',
    technical_owner: 'morgan',
    git_url: '',
    repo_path: '',
    handbook_url: '',
    external_id: 'MOD-01',
    origin: 'MANUAL',
    project_count: 2,
    created_at: '2026-12-02T10:00:00Z',
    updated_at: '2026-12-02T10:00:00Z',
  },
  {
    id: 'app-2',
    name: 'Bürgerportal',
    description: 'Web-Portal',
    service_type: 'APPLICATION',
    lifecycle_status: 'IN_DEVELOPMENT',
    criticality: 'CRITICAL',
    business_owner: '',
    technical_owner: 'alex',
    git_url: '',
    repo_path: '',
    handbook_url: '',
    external_id: '',
    origin: 'IMPORT',
    project_count: 1,
    created_at: '2026-12-02T10:00:00Z',
    updated_at: '2026-12-02T10:00:00Z',
  },
];

const apiMock = vi.hoisted(() => ({
  getReleaseSemverPreview: vi.fn(),
  assignReleaseVersion: vi.fn(),
  getApplications: vi.fn(),
  getApplication: vi.fn(),
  getAllApplicationDependencies: vi.fn(),
  createTask: vi.fn(),
  createApplication: vi.fn(),
  updateApplication: vi.fn(),
  startEapScan: vi.fn(),
  getEapScan: vi.fn(),
  getApplicationDependencies: vi.fn(),
  createApplicationDependency: vi.fn(),
  setApplicationDependencyStatus: vi.fn(),
  importInventoryMarkdown: vi.fn(),
  syncForgejoInventory: vi.fn(),
  getApplicationStages: vi.fn(),
  createApplicationStage: vi.fn(),
  updateApplicationStage: vi.fn(),
  deployApplicationStage: vi.fn(),
  getApplicationReleases: vi.fn(),
  getTasks: vi.fn(),
  createApplicationRelease: vi.fn(),
  assignApplicationReleaseTasks: vi.fn(),
  generateApplicationReleaseNotesDraft: vi.fn(),
  deployApplicationRelease: vi.fn(),
  getApplicationUsage: vi.fn(),
  getDesignGuides: vi.fn(),
  getImplementationTemplates: vi.fn(),
  suggestImplementationTemplates: vi.fn(),
  getSuperpowersSkills: vi.fn(),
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
vi.mock('../context/UserContext', () => ({
  useUser: () => ({
    currentUser: { id: 4, username: 'admin-test', display_name: 'Admin', role: 'ADMIN', avatar_color: '#4b5563' },
    users: [],
    setCurrentUser: vi.fn(),
    refreshUsers: vi.fn(),
  }),
}));

import { ApplicationsPage } from './ApplicationsPage';

describe('ApplicationsPage (/applications)', () => {
  it('speichert das Bestand-EAP-Profil mit der gewählten Java-Version', async () => {
    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Login-Modul bearbeiten' }));
    fireEvent.change(await screen.findByLabelText('Build-Profil'), { target: { value: 'bestand-eap' } });
    fireEvent.change(screen.getByLabelText('Java-Version'), { target: { value: '21' } });
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
    await waitFor(() => expect(apiMock.updateApplication).toHaveBeenCalledWith(
      'app-1', expect.objectContaining({ eap_build: { tool: 'gradle', java: 21, server: 'eap', version: '8.0' } })
    ));
  }, 20000);

  it('übernimmt einen Repo-Vorschlag erst nach Bestätigung und lässt unbekannte Versionen offen', async () => {
    apiMock.getApplications.mockResolvedValue([{ ...SAMPLE_APPS[0], repo_path: '/repos/portal' }]);
    apiMock.startEapScan.mockResolvedValue({ state: 'RUNNING' });
    apiMock.getEapScan.mockResolvedValue({ state: 'DONE', config: { tool: 'maven', java: 11, server: 'tomcat' } });
    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Login-Modul bearbeiten' }));
    fireEvent.change(await screen.findByLabelText('Build-Profil'), { target: { value: 'bestand-eap' } });
    fireEvent.click(screen.getByRole('button', { name: 'Aus Repo erkennen' }));
    const accept = await screen.findByRole('button', { name: /Übernehmen · maven/ }, { timeout: 5000 });
    expect(apiMock.getEapScan).toHaveBeenCalledWith('app-1');
    expect(screen.getByLabelText('Java-Version')).toHaveValue('17');
    fireEvent.click(accept);
    expect(screen.getByLabelText('Java-Version')).toHaveValue('11');
    expect(screen.getByLabelText('Server-Version')).toHaveValue('');
    expect(apiMock.updateApplication).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('Lokaler Repo-Pfad Worker (optional)'), { target: { value: '/repos/neu' } });
    expect(screen.queryByRole('button', { name: 'Aus Repo erkennen' })).toBeNull();
  }, 20000);

  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getReleaseSemverPreview.mockResolvedValue(
      { current_highest: 'v2.3.1', next_patch: 'v2.3.2', next_minor: 'v2.4.0', next_major: 'v3.0.0', code_version: '' });
    apiMock.getApplications.mockResolvedValue(SAMPLE_APPS);
    apiMock.getApplicationDependencies.mockResolvedValue({
      outgoing: [],
      incoming: [
        {
          id: 'dep-1',
          source_id: 'app-2',
          source_name: 'Bürgerportal',
          target_id: 'app-1',
          target_name: 'Login-Modul',
          kind: 'EMBEDS',
          embedded_version: '2.3.1',
          description: '',
          status: 'PROPOSED',
          origin: 'THREAD',
          evidence: [],
          last_seen_at: null,
          created_at: '2026-12-02T10:00:00Z',
          updated_at: '2026-12-02T10:00:00Z',
        },
      ],
    });
    apiMock.setApplicationDependencyStatus.mockResolvedValue({});
    apiMock.getApplicationStages.mockResolvedValue([
      {
        id: 'stage-prod',
        name: 'Produktion Pi',
        stage_type: 'production',
        target_url: 'http://192.0.2.221:8008',
        docker_image: '',
        portainer_webhook_url: 'https://portainer.local/webhook/1',
        current_release_version: '2.3.0',
        is_active: true,
        is_current: true,
        order: 1,
      },
    ]);
    apiMock.getApplicationReleases.mockResolvedValue([
      {
        id: 'rel-1',
        project_id: null,
        application_id: 'app-1',
        release_kind: 'PATCH',
        version: '2.3.1',
        title: 'Security-Patch Token-Refresh',
        order: 1,
        target_date: '2026-12-10',
        status: 'READY',
        release_notes_user: 'Fehler beim Refresh behoben.',
        git_tag: 'v2.3.1',
        tasks_total: 1,
        tasks_merged: 1,
        tasks_done: 1,
        tasks: [],
        created_at: '2026-12-02T10:00:00Z',
        updated_at: '2026-12-02T10:00:00Z',
      },
    ]);
    apiMock.getApplicationUsage.mockResolvedValue({
      application_id: 'app-1',
      application_name: 'Login-Modul',
      from_date: null,
      to_date: null,
      total_prompts: 12,
      total_runs: 4,
      total_tasks_with_ai: 3,
      total_tokens: 48500,
      total_duration_ms: 12000,
      avg_duration_ms: 3000,
      estimated_cost_eur: 1.45,
      last_activity_at: '2026-12-02T11:00:00Z',
      total_story_points: 21,
      completed_story_points: 13,
      releases_count: 2,
      patch_releases_count: 1,
      backend_tests_total: 40,
      backend_tests_passed: 40,
      backend_coverage_percent: 88.5,
      frontend_tests_total: 15,
      frontend_tests_passed: 15,
      frontend_coverage_percent: 84.0,
      sbom_components_total: 120,
      sbom_vuln_critical: 0,
      sbom_vuln_high: 1,
      sbom_vuln_medium: 2,
      sbom_vuln_low: 0,
      sbom_scanner: 'trivy',
      by_person: [],
      by_model: [],
      by_purpose: [],
      by_project: [
        {
          project_id: 'proj-1',
          project_name: 'IAM-Modernisierung',
          prompts_count: 10,
          runs_count: 3,
          tokens: 40000,
          duration_ms: 9000,
          estimated_cost_eur: 1.2,
          story_points_total: 21,
          story_points_done: 13,
        },
      ],
      involved_projects: [
        {
          project_id: 'proj-2',
          project_name: 'Bürgerportal-Relaunch',
          status: 'ACTIVE',
        },
      ],
    });
    apiMock.getDesignGuides.mockResolvedValue([
      {
        id: 'dg-1',
        name: 'Landesdesign Musterland',
        description: '',
        penpot_ref: 'http://192.0.2.183:9001',
        tokens_version: '1.0',
        tokens_json: {},
        tokens_filename: '',
        tokens_updated_at: null,
        created_at: '2026-12-16T12:00:00Z',
        updated_at: '2026-12-16T12:00:00Z',
      },
    ]);
    apiMock.getImplementationTemplates.mockResolvedValue([
      {
        id: 'tpl-1',
        name: 'Landesdesign mit Angular Material/CDK',
        description: '',
        design_guide_id: 'dg-1',
        design_guide_name: 'Landesdesign Musterland',
        dummy_profile: 'WEB_MOCK',
        technology: 'jakarta-angular',
        git_url: 'http://192.0.2.221:3030/team/demo-verzeichnis-jakarta.git',
        repo_path: '/home/runner/repos/demo-verzeichnis-jakarta',
        template_path: 'docs/landesdesign',
        skill_id: 'jakarta-angular',
        component_library: 'Angular Material / CDK',
        pinned_commit: 'ede0f177a3b2d481a0f4f1e063194f07af6e94ec',
        status: 'APPROVED',
        created_at: '2026-12-16T12:00:00Z',
        updated_at: '2026-12-16T12:00:00Z',
      },
    ]);
    apiMock.suggestImplementationTemplates.mockResolvedValue([]);
    apiMock.getPipelineStatus.mockResolvedValue({
      latest_build: {
        id: 'b1', commit_sha: 'abcdef1234', commit_message: 'fix', branch: 'main',
        workflow_name: 'CI', status: 'FAILURE', deployed_to_pi: false, image_tag: '',
        duration_seconds: 10, task_count: 0, created_at: '2026-12-18T10:00:00Z', updated_at: '2026-12-18T10:00:00Z',
      },
      total_builds: 4,
      success_rate_percent: 75,
      current_commit_sha: 'abcdef1234',
      is_deployed: false,
    });
    apiMock.getSuperpowersSkills.mockResolvedValue([]);
    apiMock.updateApplication.mockResolvedValue(SAMPLE_APPS[0]);
    apiMock.deployApplicationStage.mockResolvedValue({
      success: true,
      message: 'Webhook ausgelöst',
      stage_name: 'Produktion Pi',
      project_name: 'Login-Modul',
    });
    apiMock.createApplicationRelease.mockResolvedValue({
      id: 'rel-2',
      project_id: null,
      application_id: 'app-1',
      release_kind: 'PATCH',
      version: '2.3.2',
      title: 'Hotfix Header-Validierung',
      order: null,
      target_date: null,
      status: 'PLANNED',
      release_notes_user: '',
      git_tag: '2.3.2',
      tasks_total: 0,
      tasks_merged: 0,
      tasks_done: 0,
      tasks: [],
      created_at: '2026-12-02T12:00:00Z',
      updated_at: '2026-12-02T12:00:00Z',
    });
  });

  it('zeigt Anwendungen mit deutschen Lifecycle-Tags und lädt beim Aufklappen Abhängigkeiten inkl. Bestätigen-Button', async () => {
    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );

    expect(await screen.findByText('Login-Modul')).toBeTruthy();
    expect(screen.getByText('Bürgerportal')).toBeTruthy();
    expect(screen.getByText('In Betrieb')).toBeTruthy();
    expect(screen.getByText('In Entwicklung')).toBeTruthy();

    // Erste Zeile aufklappen -> zeigt Modul-Einbindung mit Version + Bestätigen-Button
    const expandButtons = document.querySelectorAll('.p-row-toggler');
    expect(expandButtons.length).toBeGreaterThan(0);
    fireEvent.click(expandButtons[0]);

    expect(await screen.findByText('Bürgerportal (2.3.1)')).toBeTruthy();
    const confirmBtn = await screen.findByRole('button', { name: 'Bestätigen' });
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(apiMock.setApplicationDependencyStatus).toHaveBeenCalledWith('dep-1', 'CONFIRMED');
    });
  });

  it('fragt vor dem Ausrollen eines Entwurfs auf Prod nach der Versionsnummer (TW-895)', async () => {
    const [sample] = await apiMock.getApplicationReleases();
    const [stage] = await apiMock.getApplicationStages();
    apiMock.getApplicationStages.mockResolvedValue([{ ...stage, role: 'PROD' }]);
    const draft = { ...sample, version: 'DRAFT-7', deployed_prod_at: null };
    apiMock.getApplicationReleases.mockResolvedValue([draft]);
    apiMock.assignReleaseVersion.mockResolvedValue({ ...draft, version: 'v2.5.0' });
    apiMock.deployApplicationRelease.mockResolvedValue({ success: true, message: 'ok' });
    render(<PrimeReactProvider><MemoryRouter><ApplicationsPage /></MemoryRouter></PrimeReactProvider>);
    await screen.findByText('Login-Modul');
    fireEvent.click(document.querySelectorAll('.p-row-toggler')[0]);
    fireEvent.click(await screen.findByRole('button', { name: 'Ausrollen' }));
    expect(await screen.findByRole('button', { name: 'Jetzt promoten' })).toBeDisabled();
    expect(apiMock.deployApplicationRelease).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('Eigene Nummer'), { target: { value: 'v2.5.0' } });
    fireEvent.click(screen.getByRole('button', { name: 'Vergeben' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Jetzt promoten' })).toBeEnabled());
    expect(apiMock.assignReleaseVersion).toHaveBeenCalledWith({ kind: 'application', id: 'app-1' }, draft.id, { custom_version: 'v2.5.0' });
    fireEvent.click(screen.getByRole('button', { name: 'Jetzt promoten' }));
    await waitFor(() => expect(apiMock.deployApplicationRelease).toHaveBeenCalledWith('app-1', draft.id, expect.any(String), false));
  });

  it('gibt den Promote nach der Vergabe erst frei, wenn der Vergleich mit dem Code fertig ist (TW-895)', async () => {
    const [sample] = await apiMock.getApplicationReleases();
    const [stage] = await apiMock.getApplicationStages();
    apiMock.getApplicationStages.mockResolvedValue([{ ...stage, role: 'PROD' }]);
    const draft = { ...sample, version: 'DRAFT-7', deployed_prod_at: null };
    apiMock.getApplicationReleases.mockResolvedValue([draft]);
    apiMock.assignReleaseVersion.mockResolvedValue({ ...draft, version: 'v2.5.0' });
    render(<PrimeReactProvider><MemoryRouter><ApplicationsPage /></MemoryRouter></PrimeReactProvider>);
    await screen.findByText('Login-Modul');
    fireEvent.click(document.querySelectorAll('.p-row-toggler')[0]);
    fireEvent.click(await screen.findByRole('button', { name: 'Ausrollen' }));
    const button = await screen.findByRole('button', { name: 'Jetzt promoten' });
    fireEvent.change(screen.getByLabelText('Eigene Nummer'), { target: { value: 'v2.5.0' } });
    let answer: (preview: object) => void = () => undefined;
    apiMock.getReleaseSemverPreview.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const changes = disabledChanges(button);
    fireEvent.click(screen.getByRole('button', { name: 'Vergeben' }));
    await waitFor(() => expect(screen.queryByTestId('release-number-form')).not.toBeInTheDocument());
    expect(button).toBeDisabled();
    expect(changes()).toBe(0);
    answer({ code_version: '2.5.0' });
    await waitFor(() => expect(button).toBeEnabled());
  });

  it('warnt auch bei einer vergebenen Nummer, wenn im Code eine andere Version steht (TW-895)', async () => {
    const [sample] = await apiMock.getApplicationReleases();
    const [stage] = await apiMock.getApplicationStages();
    apiMock.getApplicationStages.mockResolvedValue([{ ...stage, role: 'PROD' }]);
    apiMock.getReleaseSemverPreview.mockResolvedValue(
      { current_highest: 'keine', next_patch: 'v1.0.1', next_minor: 'v1.0.0', next_major: 'v1.0.0', code_version: '2.3.0' });
    apiMock.deployApplicationRelease.mockResolvedValue({ success: true, message: 'ok' });
    render(<PrimeReactProvider><MemoryRouter><ApplicationsPage /></MemoryRouter></PrimeReactProvider>);
    await screen.findByText('Login-Modul');
    fireEvent.click(document.querySelectorAll('.p-row-toggler')[0]);
    fireEvent.click(await screen.findByRole('button', { name: 'Ausrollen' }));
    expect(await screen.findByText(/Im Code des Zielstands steht Version 2\.3\.0/)).toBeVisible();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Jetzt promoten' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Jetzt promoten' }));
    await waitFor(() => expect(apiMock.deployApplicationRelease).toHaveBeenCalledWith('app-1', sample.id, expect.any(String), false));
  });

  it.each([['DRAFT-3', false], ['v1.0.0', true]])('fragt bei %s ohne Zeitpunkt auf Prod: %s (TW-895)', async (version, asks) => {
    const [sample] = await apiMock.getApplicationReleases();
    const [stage] = await apiMock.getApplicationStages();
    apiMock.getApplicationStages.mockResolvedValue([{ ...stage, role: 'PROD' }]);
    apiMock.getApplicationReleases.mockResolvedValue([{ ...sample, version, status: 'DEPLOYED_PROD', deployed_prod_at: null }]);
    apiMock.deployApplicationRelease.mockResolvedValue({ success: true, message: 'ok' });
    render(<PrimeReactProvider><MemoryRouter><ApplicationsPage /></MemoryRouter></PrimeReactProvider>);
    await screen.findByText('Login-Modul');
    fireEvent.click(document.querySelectorAll('.p-row-toggler')[0]);
    fireEvent.click(await screen.findByRole('button', { name: 'Ausrollen' }));
    if (asks) expect(await screen.findByRole('button', { name: 'Jetzt promoten' })).toBeVisible();
    else await waitFor(() => expect(apiMock.deployApplicationRelease).toHaveBeenCalled());
    expect(apiMock.deployApplicationRelease).toHaveBeenCalledTimes(asks ? 0 : 1);
  });

  it('öffnet den Releaseplan direkt für das ausgewählte Patch-Release', async () => {
    apiMock.getTasks.mockResolvedValue([]);
    render(<PrimeReactProvider><MemoryRouter><ApplicationsPage /></MemoryRouter></PrimeReactProvider>);
    await screen.findByText('Login-Modul');
    fireEvent.click(document.querySelectorAll('.p-row-toggler')[0]);
    fireEvent.click(await screen.findByRole('button', { name: /Releaseplan.*2.3.1/ }));
    expect(await screen.findByRole('dialog', { name: /Releaseplan.*Login-Modul/ })).toBeVisible();
    expect(await screen.findByRole('button', { name: 'Release bearbeiten' })).toBeVisible();
    expect(await screen.findByTestId('release-process-diagram')).toBeVisible();
    expect(apiMock.getTasks).toHaveBeenCalledWith({ application_id: 'app-1' });
  });

  it('zeigt im Detailbereich Stages, Releases und Lebenszyklus-Statistiken und legt ein Patch-Release mit Typ PATCH vorausgewählt an', async () => {
    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );

    expect(await screen.findByText('Login-Modul')).toBeTruthy();
    const expandButtons = document.querySelectorAll('.p-row-toggler');
    fireEvent.click(expandButtons[0]);

    // Stages, bestehendes Patch-Release und Lifecycle-Kennzahlen sichtbar
    expect((await screen.findAllByText('Produktion Pi')).length).toBeGreaterThan(0);
    expect(await screen.findByText('Security-Patch Token-Refresh')).toBeTruthy();
    expect(await screen.findByText('13 / 21 SP')).toBeTruthy();

    // Pipeline-Status der aufgeklappten Anwendung (TW-384)
    const pipeline = await screen.findByTestId('pipeline-status-app-1');
    expect(apiMock.getPipelineStatus).toHaveBeenCalledWith({ applicationId: 'app-1', projectId: undefined });
    await waitFor(() => expect(pipeline.textContent).toContain('Letzter Build: Fehlgeschlagen'));
    expect(pipeline.textContent).toContain('Erfolgsquote 75% (4 Builds)');
    expect(await screen.findByText('Bürgerportal-Relaunch')).toBeTruthy();

    // Stage-Deploy direkt an der Anwendung auslösen
    const deployStageBtn = screen.getByRole('button', { name: 'Stage Produktion Pi deployen' });
    fireEvent.click(deployStageBtn);
    await waitFor(() => {
      expect(apiMock.deployApplicationStage).toHaveBeenCalledWith('app-1', 'stage-prod');
    });

    // Patch-Release-Dialog öffnen -> Typ PATCH ist vorausgewählt
    const openPatchBtn = screen.getByRole('button', { name: 'Patch-Release anlegen' });
    fireEvent.click(openPatchBtn);

    expect((await screen.findAllByText('Patch-Release (Wartung)')).length).toBeGreaterThan(0);
    fireEvent.change(screen.getByLabelText('Version (optional, leer = Entwurf)'), {
      target: { value: '2.3.2' },
    });
    fireEvent.change(screen.getByLabelText('Titel *'), {
      target: { value: 'Hotfix Header-Validierung' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Release anlegen' }));

    await waitFor(() => {
      expect(apiMock.createApplicationRelease).toHaveBeenCalledWith('app-1', {
        version: '2.3.2',
        title: 'Hotfix Header-Validierung',
        release_kind: 'PATCH',
        target_date: null,
        project_id: null,
        release_notes_user: '',
      });
    });
  });

  it('zeigt ohne gespeicherte Liste nur die SBOM-Kennzahl und öffnet mit Liste die Komponenten (TW-470)', async () => {
    const view = render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );
    expect(await screen.findByText('Login-Modul')).toBeTruthy();
    fireEvent.click(document.querySelectorAll('.p-row-toggler')[0]);
    expect(await screen.findByText('120 Komp.')).toBeTruthy();
    expect(screen.queryByTestId('sbom-components-link-app-1')).toBeNull();
    view.unmount();

    apiMock.getApplicationUsage.mockResolvedValue({
      ...(await apiMock.getApplicationUsage()),
      sbom_has_components: true,
      sbom_source_kind: 'project',
      sbom_source_id: 'proj-1',
    });
    apiMock.getSbomComponents.mockResolvedValue({
      owner_kind: 'project',
      owner_id: 'proj-1',
      owner_name: 'IAM-Modernisierung',
      commit_sha: 'feedbee',
      scanner: 'trivy',
      sbom_format: 'CycloneDX 1.5',
      updated_at: null,
      has_document: true,
      components: [
        { name: 'keycloak-js', version: '26.0.0', type: 'library', license: 'Apache-2.0', purl: 'pkg:npm/keycloak-js@26.0.0',
          vulnerabilities: [{ id: 'CVE-2026-7777', severity: 'CRITICAL' }] },
      ],
    });
    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );
    expect(await screen.findByText('Login-Modul')).toBeTruthy();
    fireEvent.click(document.querySelectorAll('.p-row-toggler')[0]);
    fireEvent.click(await screen.findByTestId('sbom-components-link-app-1'));
    await waitFor(() => expect(apiMock.getSbomComponents).toHaveBeenCalledWith('project', 'proj-1'));
    expect(await screen.findByText('keycloak-js')).toBeTruthy();
    expect(screen.getByText('Apache-2.0')).toBeTruthy();
    expect(screen.getByText('CVE-2026-7777 · Kritisch')).toBeTruthy();
  });

  it('legt über „Reparatur“ einen Bugfix-Task direkt an der Anwendung an (ohne Projekt)', async () => {
    apiMock.createTask.mockResolvedValue({ id: 't-1', task_key: 'TW-200', title: '[Login-Modul] Login 500' });
    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );
    expect(await screen.findByText('Login-Modul')).toBeTruthy();
    fireEvent.click(screen.getByLabelText('Login-Modul reparieren'));
    fireEvent.change(await screen.findByLabelText('Was ist kaputt?'), { target: { value: 'Login 500' } });
    fireEvent.click(screen.getByText('Task anlegen & öffnen'));
    await waitFor(() => expect(apiMock.createTask).toHaveBeenCalled());
    const payload = apiMock.createTask.mock.calls[0][0];
    expect(payload.application_id).toBe('app-1');
    expect(payload.project_id).toBeNull();
    expect(payload.title).toBe('[Login-Modul] Login 500');
  });

  it('synchronisiert INVENTAR.md per 1-Klick direkt aus Forgejo', async () => {
    apiMock.syncForgejoInventory.mockResolvedValue({
      created: 2,
      updated: 38,
      dependencies: 1,
      applications_found: 40,
      dry_run: false,
      source_git_url: 'http://192.0.2.221:3030/team/infra-inventar.git',
      source_file: 'INVENTAR.md',
    });
    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );

    expect(await screen.findByText('Login-Modul')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Aus Forgejo synchronisieren' }));
    await waitFor(() => {
      expect(apiMock.syncForgejoInventory).toHaveBeenCalledWith({ dry_run: false });
    });
  });

  it('öffnet die Abhängigkeitskarte und springt von dort zur Anwendung im Katalog', async () => {
    apiMock.getAllApplicationDependencies.mockResolvedValue([
      { id: 'd1', source_id: 'app-2', target_id: 'app-1', kind: 'EMBEDS', status: 'CONFIRMED', embedded_version: '1.2' },
    ]);
    render(
      <MemoryRouter>
        <ApplicationsPage />
      </MemoryRouter>
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Abhängigkeitskarte' }));
    expect(await screen.findByText(/2 Anwendungen, 1 Abhängigkeit\./)).toBeInTheDocument();
    expect(apiMock.getAllApplicationDependencies).toHaveBeenCalledTimes(1);

    // Mittelpunkt wählen, dann in den Katalog springen
    fireEvent.click(document.getElementById('map-focus')!.closest('.p-dropdown')!);
    fireEvent.click(await screen.findByRole('option', { name: 'Bürgerportal' }));
    fireEvent.click(await screen.findByRole('button', { name: '„Bürgerportal“ im Katalog öffnen' }));
    await waitFor(() => expect(apiMock.getApplications).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'Bürgerportal' })));
    await waitFor(() => expect(apiMock.getApplicationDependencies).toHaveBeenCalledWith('app-2'));
    await waitFor(() => expect(screen.queryByText(/2 Anwendungen, 1 Abhängigkeit\./)).not.toBeInTheDocument());
  });

  it('lädt Vorschläge nach Design Guide und Profil im Anwendungsdialog und übernimmt die Empfehlung', async () => {
    apiMock.suggestImplementationTemplates.mockResolvedValue([
      {
        template: {
          id: 'tpl-1',
          name: 'Landesdesign mit Angular Material/CDK',
          description: '',
          design_guide_id: 'dg-1',
          design_guide_name: 'Landesdesign Musterland',
          dummy_profile: 'WEB_MOCK',
          technology: 'jakarta-angular',
          git_url: 'http://192.0.2.221:3030/team/demo-verzeichnis-jakarta.git',
          repo_path: '/home/runner/repos/demo-verzeichnis-jakarta',
          template_path: 'docs/landesdesign',
          skill_id: 'jakarta-angular',
          component_library: 'Angular Material / CDK',
          pinned_commit: 'ede0f177a3b2d481a0f4f1e063194f07af6e94ec',
          status: 'APPROVED',
          created_at: '2026-12-16T12:00:00Z',
          updated_at: '2026-12-16T12:00:00Z',
        },
        score: 6,
        match_reasons: ['Design Guide passt', 'Klick-Dummy-Profil passt'],
        is_recommended: true,
      },
    ]);

    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );

    expect(await screen.findByText('Login-Modul')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Login-Modul bearbeiten' }));

    await waitFor(() => expect(document.getElementById('app-design-guide')).toBeTruthy());
    fireEvent.click(document.getElementById('app-design-guide')!.closest('.p-dropdown')!);
    fireEvent.click(await screen.findByRole('option', { name: 'Landesdesign Musterland', hidden: true }));

    await waitFor(() => {
      expect(apiMock.suggestImplementationTemplates).toHaveBeenCalledWith(
        expect.objectContaining({ design_guide_id: 'dg-1' })
      );
    });

    fireEvent.click(await screen.findByRole('button', { name: 'Vorschlag übernehmen' }));
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));

    await waitFor(() => {
      expect(apiMock.updateApplication).toHaveBeenCalledWith(
        'app-1',
        expect.objectContaining({
          design_guide_id: 'dg-1',
          implementation_template_id: 'tpl-1',
        })
      );
    });
  });

  it('zeigt das Klick-Dummy-Profil in der Übersicht und erlaubt Dummy-Modus an Anwendungs-Stages', async () => {
    apiMock.getApplicationStages.mockResolvedValue([
      {
        id: 'stage-test',
        name: 'Teststage',
        stage_type: 'staging',
        role: 'TEST',
        dummy_mode: 'list',
        dummy_task_numbers: [306],
        deployed_image: '',
        target_url: 'http://192.0.2.183:3088',
        docker_image: '',
        portainer_webhook_url: '',
        is_active: true,
        is_current: false,
        order: 1,
      },
    ]);
    apiMock.updateApplicationStage.mockResolvedValue({});

    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );

    expect(await screen.findByText('Login-Modul')).toBeTruthy();
    expect(screen.getByText('Web-Mock')).toBeInTheDocument();

    const expandButtons = document.querySelectorAll('.p-row-toggler');
    fireEvent.click(expandButtons[0]);

    expect(await screen.findByText('Dummy: TW-306')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Stage Teststage bearbeiten' }));
    const modeDropdown = document.getElementById('stage-dummy-mode')!.closest('.p-dropdown')!;
    fireEvent.click(modeDropdown);
    fireEvent.click(await screen.findByRole('option', { name: 'Alle Tasks (auf Test-Stage aktiv)', hidden: true }));
    fireEvent.click(screen.getByRole('button', { name: 'Stage speichern' }));

    await waitFor(() => {
      expect(apiMock.updateApplicationStage).toHaveBeenCalledWith(
        'app-1',
        'stage-test',
        expect.objectContaining({ dummy_mode: 'all', dummy_task_numbers: [] })
      );
    });
  });

  it('erlaubt die Angabe einer Home-Assistant-Testinstanz beim Klick-Dummy-Profil Gerätesimulation', async () => {
    apiMock.updateApplication.mockResolvedValue({});

    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );

    expect(await screen.findByText('Login-Modul')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Login-Modul bearbeiten' }));

    expect(screen.queryByLabelText('Home-Assistant-Testinstanz (optional)')).not.toBeInTheDocument();

    const profileDropdown = document.getElementById('app-dummy-profile')!.closest('.p-dropdown')!;
    fireEvent.click(profileDropdown);
    fireEvent.click(await screen.findByRole('option', { name: 'Gerätesimulation', hidden: true }));

    const haInput = await screen.findByLabelText('Home-Assistant-Testinstanz (optional)');
    fireEvent.change(haInput, { target: { value: 'http://192.0.2.221:8123' } });
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));

    await waitFor(() => {
      expect(apiMock.updateApplication).toHaveBeenCalledWith(
        'app-1',
        expect.objectContaining({
          dummy_profile: 'DEVICE_SIM',
          simulator_ha_url: 'http://192.0.2.221:8123',
        })
      );
    });
  });

  it('zeigt bei unbekannten Token-Summen „unbekannt“ statt 0 an', async () => {
    const baseUsage = await apiMock.getApplicationUsage();
    apiMock.getApplicationUsage.mockResolvedValue({
      ...baseUsage,
      total_tokens: null,
      estimated_cost_eur: null,
      by_project: [{ ...baseUsage.by_project[0], tokens: null, estimated_cost_eur: null }],
    });

    render(
      <MemoryRouter>
        <PrimeReactProvider>
          <ApplicationsPage />
        </PrimeReactProvider>
      </MemoryRouter>
    );

    expect(await screen.findByText('Login-Modul')).toBeTruthy();
    const expandButtons = document.querySelectorAll('.p-row-toggler');
    fireEvent.click(expandButtons[0]);

    expect((await screen.findAllByText('unbekannt')).length).toBeGreaterThanOrEqual(2);
    expect(await screen.findByText(/IAM-Modernisierung: Tokens unbekannt/)).toBeTruthy();
  });

  it('öffnet über einen Kurzlink die Anwendung und ihr Release', async () => {
    apiMock.getApplication.mockResolvedValue(SAMPLE_APPS[0]);
    apiMock.getTasks.mockResolvedValue([]);
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/applications?application=app-1&release=rel-1']}><ApplicationsPage /></MemoryRouter>
      </PrimeReactProvider>
    );
    expect(await screen.findByRole('dialog', { name: /Releaseplan.*Login-Modul/ })).toBeVisible();
    expect(apiMock.getApplication).toHaveBeenCalledWith('app-1');
    await waitFor(() => expect(apiMock.getApplicationDependencies).toHaveBeenCalledWith('app-1'));
  });

  it('speichert das Kürzel einer Anwendung', async () => {
    apiMock.updateApplication.mockResolvedValue(SAMPLE_APPS[0]);
    render(
      <PrimeReactProvider>
        <MemoryRouter><ApplicationsPage /></MemoryRouter>
      </PrimeReactProvider>
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Login-Modul bearbeiten' }));
    fireEvent.change(await screen.findByLabelText('Kürzel'), { target: { value: 'login' } });
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
    await waitFor(() => expect(apiMock.updateApplication).toHaveBeenCalledWith('app-1', expect.objectContaining({ short_key: 'LOGIN' })));
  });

  it('gibt dem Aufklapp-Pfeil tw-touch-target und einen lesbaren Namen statt der ID (TW-586)', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter><ApplicationsPage /></MemoryRouter>
      </PrimeReactProvider>
    );
    expect(await screen.findByText('Login-Modul')).toBeTruthy();
    const expander = document.querySelector('.p-row-toggler') as HTMLElement | null;
    expect(expander).not.toBeNull();
    expect(expander).toHaveClass('tw-touch-target');
    const ariaLabel = expander?.getAttribute('aria-label') || '';
    expect(ariaLabel).toContain('Login-Modul');
    expect(ariaLabel).not.toContain('app-1');
  });

  it('nutzt .tw-toggle-bar für die Ansichts-Umschaltleiste (TW-584)', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter><ApplicationsPage /></MemoryRouter>
      </PrimeReactProvider>
    );
    expect(await screen.findByText('Login-Modul')).toBeTruthy();

    const toggleBar = screen.getByRole('button', { name: 'Katalog' }).parentElement;
    expect(toggleBar).not.toBeNull();
    expect(toggleBar).toHaveClass('tw-toggle-bar');
    expect(screen.getByRole('button', { name: 'Design Guides & Vorlagen' }).parentElement).toBe(toggleBar);
    expect(screen.getByRole('button', { name: 'Entwurfsbilder' }).parentElement).toBe(toggleBar);
  });

  it('rendert die Katalog-Tabelle als gestapelte Karten unter 576 px mit mobiler Sortierung und funktionierendem Aufklappen (TW-587)', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter><ApplicationsPage /></MemoryRouter>
      </PrimeReactProvider>
    );
    expect(await screen.findByText('Login-Modul')).toBeTruthy();

    const tableRoot = document.querySelector('.p-datatable');
    expect(tableRoot).toHaveClass('p-datatable-responsive-stack');

    const columnTitles = Array.from(document.querySelectorAll('.p-datatable-tbody .p-column-title')).map((el) =>
      el.textContent?.trim(),
    );
    expect(columnTitles).toContain('Name');
    expect(columnTitles).toContain('Lifecycle');

    // Alle Zeilenaktionen bleiben erreichbar
    expect(screen.getByRole('button', { name: 'Login-Modul reparieren' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Login-Modul bearbeiten' })).toBeInTheDocument();

    // Mobile Sortierung sortiert die Zeilen nach Name (Bürgerportal vor Login-Modul)
    const sortDropdown = screen.getByRole('button', { name: 'Sortierung: Anwendungen' });
    fireEvent.click(sortDropdown);
    const nameOpt = Array.from(document.querySelectorAll('.p-dropdown-panel .p-dropdown-item')).find(
      (el) => el.textContent?.trim() === 'Name',
    );
    expect(nameOpt).toBeTruthy();
    fireEvent.click(nameOpt as Element);

    const rowsAfterAsc = Array.from(document.querySelectorAll('.p-datatable-tbody > tr'));
    expect(rowsAfterAsc[0].textContent).toContain('Bürgerportal');
    expect(rowsAfterAsc[1].textContent).toContain('Login-Modul');

    // Aufklappen der Zeile funktioniert im Stack-Layout weiter
    const toggler = document.querySelector('.p-row-toggler') as HTMLElement | null;
    expect(toggler).not.toBeNull();
    fireEvent.click(toggler as HTMLElement);
    expect(await screen.findByText(/Stages \(/)).toBeInTheDocument();
  });
});
