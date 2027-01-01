import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { ApiError } from '../api/client';
import { ReleaseGateProvider } from '../context/ReleaseGateContext';
import type { Concept } from '../types';

const concept: Concept = {
  id: 'c1',
  thread_key: 'TH-20',
  project_id: 'p1',
  project_name: 'KIKokon',
  title: 'Rollen & Katalog',
  status: 'ACTIVE',
  ai_provider: 'litellm',
  ai_model: 'claude-sonnet',
  ai_model_resolved: 'anthropic.claude-sonnet-4-5',
  message_count: 2,
  plan_applied: false,
  updated_at: '2026-11-30T19:00:00Z',
  objective: 'Ziel',
  description: '',
  documentation_markdown: '',
  conversation_summary: '',
  is_paused: false,
  project_has_repo: false,
  plan_draft: {},
  messages: [
    { id: 'm1', role: 'USER', author_name: 'Morgan', content: 'Start', model_name: '', duration_ms: 0, summarized: false, created_at: '2026-11-30T19:00:00Z' },
    {
      id: 'm2', role: 'ASSISTANT', author_name: 'KI', model_name: 'anthropic.claude-sonnet-4-5', duration_ms: 10, summarized: false, created_at: '2026-11-30T19:00:05Z',
      content: 'Welche Anbindung?\n```questions\n[{"question": "OIDC wie?", "options": ["Proxy", "Direkt"]}]\n```',
    },
  ],
};

const apiMock = vi.hoisted(() => ({
  getProjects: vi.fn(),
  getProject: vi.fn(),
  getTasks: vi.fn(),
  getProjectReleases: vi.fn(),
  updateTask: vi.fn(),
  executeConceptAction: vi.fn(),
  listConcepts: vi.fn(),
  getConcept: vi.fn(),
  getAttachments: vi.fn(),
  sendConceptMessage: vi.fn(),
  retryConcept: vi.fn(),
  archiveConcept: vi.fn(),
  deleteConcept: vi.fn(),
  saveConceptPlanDraft: vi.fn(),
  checkConceptPlan: vi.fn(),
  setConceptTargetStructure: vi.fn(),
  getApplications: vi.fn().mockResolvedValue([]),
}));

vi.mock('../api/client', async (importOriginal) => ({ ...await importOriginal<typeof import('../api/client')>(), api: apiMock }));
vi.mock('../context/ToastContext', () => ({
  useNotify: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }),
}));

import { ConceptWorkspace } from './ConceptWorkspace';

describe('ConceptWorkspace', () => {
  beforeEach(() => {
    apiMock.getProjects.mockResolvedValue([{ id: 'p1', name: 'KIKokon' }]);
    apiMock.listConcepts.mockResolvedValue([concept]);
    apiMock.getConcept.mockResolvedValue(concept);
    apiMock.getAttachments.mockResolvedValue([]);
    apiMock.sendConceptMessage.mockResolvedValue(concept);
    apiMock.getProjectReleases.mockResolvedValue([]);
  });

  it('wiederholt die letzte Frage mit mehr Kontext', async () => {
    const withRepo: Concept = { ...concept, project_has_repo: true };
    apiMock.getConcept.mockResolvedValue(withRepo);
    apiMock.retryConcept.mockResolvedValue({ ...withRepo, job: { status: 'RUNNING', kind: 'retry' } });
    render(<MemoryRouter><ConceptWorkspace /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Mit mehr Kontext wiederholen' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/ersetzt die bisherige Antwort/)).toBeInTheDocument();
    expect(within(dialog).getByLabelText(/Dateien und Ordner mitgeben/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Frage wiederholen' }));
    await waitFor(() => expect(apiMock.retryConcept).toHaveBeenCalledWith('c1'));
    expect(await screen.findByTestId('concept-job-running')).toHaveTextContent('mit mehr Kontext');
  });

  it('bietet die Wiederholung ohne Projekt-Repo nicht an', async () => {
    render(<MemoryRouter><ConceptWorkspace /></MemoryRouter>);
    await screen.findByText(/Welche Anbindung/);
    expect(screen.queryByRole('button', { name: 'Mit mehr Kontext wiederholen' })).toBeNull();
  });

  it('ordnet einem vom Lagebild gestarteten KI-Abgleich den richtigen Task zu und wiederholt den Aufruf', async () => {
    const withAction: Concept = {
      ...concept,
      messages: [
        concept.messages[0],
        { ...concept.messages[1], actions: [{ type: 'sync', task: 'TW-117' }] },
      ],
    };
    apiMock.getConcept.mockResolvedValue(withAction);
    apiMock.getProject.mockResolvedValue({ id: 'p1', applications: [] });
    apiMock.getProjectReleases.mockResolvedValue([{ id: 'r1', title: 'Release', version: '2.0.0', status: 'READY' }]);
    apiMock.getTasks.mockResolvedValue([
      { id: 'other', project_id: 'p1', task_number: 118 },
      { id: 'task-117', project_id: 'p1', task_number: 117 },
    ]);
    apiMock.updateTask.mockResolvedValue({ id: 'task-117', release_id: 'r1' });
    apiMock.executeConceptAction.mockRejectedValueOnce(new ApiError(409, 'Release erforderlich', 'release_required'))
      .mockResolvedValueOnce({ concept: withAction, ok: true, message: 'Abgleich gestartet' });

    render(
      <MemoryRouter>
        <ReleaseGateProvider><ConceptWorkspace initialProjectId="p1" /></ReleaseGateProvider>
      </MemoryRouter>,
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Ausführen' }));
    const confirmation = await screen.findByRole('dialog', { name: 'Aktion ausführen?' });
    fireEvent.click(within(confirmation).getByRole('button', { name: 'Ausführen' }));
    const gate = await screen.findByRole('dialog', { name: 'Release erforderlich' });
    fireEvent.click(await within(gate).findByRole('button', { name: 'Release auswählen' }));
    fireEvent.click(await screen.findByRole('option', { name: '2.0.0 · Release', hidden: true }));
    fireEvent.click(within(gate).getByRole('button', { name: 'Zuordnen und fortfahren' }));

    await waitFor(() => expect(apiMock.executeConceptAction).toHaveBeenCalledTimes(2));
    expect(apiMock.executeConceptAction.mock.calls).toEqual([['c1', 'm2', 0], ['c1', 'm2', 0]]);
    expect(apiMock.updateTask).toHaveBeenCalledExactlyOnceWith('task-117', { release_id: 'r1' });
  });

  const planThreads = [
    {
      key: 'A', title: 'Rollen', objective: '', description: '', priority: 'MEDIUM' as const, depends_on: [],
      tasks: [{ key: 'A1', title: 'Modell', description: '', acceptance_criteria: [], required_skill: 'none', category: 'GENERAL', story_points: 3, depends_on: [] }],
    },
  ];

  it('zeigt die Ziel-Struktur im Plan-Entwurf und speichert sie mit dem Entwurf', async () => {
    const withDraft: Concept = {
      ...concept,
      plan_draft: { draft: { summary_markdown: '', target_structure_markdown: 'Backend in backend/apps/roles/', threads: planThreads } },
    };
    apiMock.getConcept.mockResolvedValue(withDraft);
    apiMock.saveConceptPlanDraft.mockResolvedValue(withDraft);
    render(
      <MemoryRouter>
        <ConceptWorkspace initialProjectId="p1" />
      </MemoryRouter>,
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Umsetzungsplan' }));
    const field = within(await screen.findByTestId('plan-target-structure')).getByRole('textbox') as HTMLTextAreaElement;
    expect(field.value).toBe('Backend in backend/apps/roles/');
    expect(screen.queryByRole('button', { name: 'Ziel-Struktur speichern' })).toBeNull();
    fireEvent.change(field, { target: { value: 'Alles nach backend/apps/katalog/' } });
    fireEvent.click(screen.getByRole('button', { name: /Entwurf speichern|Änderungen speichern|Speichern/ }));
    await waitFor(() => expect(apiMock.saveConceptPlanDraft).toHaveBeenCalled());
    expect(apiMock.saveConceptPlanDraft.mock.calls[0][1].target_structure_markdown).toBe('Alles nach backend/apps/katalog/');
  });

  it('zeigt Release-Entwurf, Warnungen und Ziel-Anwendung und prüft die Dateipfade auf Knopfdruck', async () => {
    const threads = [{ ...planThreads[0], tasks: [{ ...planThreads[0].tasks[0], kind: 'PRUEFUNG' as const, application: 'infra-inventar' }] }];
    const withDraft: Concept = {
      ...concept,
      plan_draft: {
        draft: { summary_markdown: '', release: { version: '', title: 'Rollen', goal: 'Ansicht je Rolle' }, threads },
        check: {
          paths_checked: false,
          unchecked: [],
          warnings: [{ task_key: 'A1', kind: 'UNKNOWN_APPLICATION', path: '', message: 'A1: Anwendung „x“ gehört nicht zum Projekt.' }],
        },
      },
    };
    apiMock.getConcept.mockResolvedValue(withDraft);
    apiMock.checkConceptPlan.mockResolvedValue({
      ...withDraft,
      plan_draft: {
        ...withDraft.plan_draft,
        check: { paths_checked: true, unchecked: ['infra-inventar'], warnings: [{ task_key: 'A1', kind: 'NOT_FOUND', path: 'a/b.py', message: 'A1: `a/b.py` gibt es nicht.' }] },
      },
    });
    apiMock.saveConceptPlanDraft.mockResolvedValue(withDraft);
    render(
      <MemoryRouter>
        <ConceptWorkspace initialProjectId="p1" />
      </MemoryRouter>,
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Umsetzungsplan' }));
    const release = await screen.findByTestId('plan-release');
    expect((within(release).getByLabelText('Release-Titel') as HTMLInputElement).value).toBe('Rollen');
    expect((within(release).getByLabelText('Release-Ziel') as HTMLInputElement).value).toBe('Ansicht je Rolle');
    const task = screen.getByTestId('plan-thread-A');
    expect(within(task).getByText('Prüfaufgabe')).toBeTruthy();
    expect(within(task).getByText('infra-inventar')).toBeTruthy();
    const check = screen.getByTestId('plan-check');
    expect(within(check).getByText('A1: Anwendung „x“ gehört nicht zum Projekt.')).toBeTruthy();
    expect(within(check).getByText('Dateipfade noch nicht gegen die Repos geprüft.')).toBeTruthy();

    fireEvent.click(within(check).getByRole('button', { name: 'Dateipfade prüfen' }));
    await waitFor(() => expect(apiMock.checkConceptPlan).toHaveBeenCalledWith('c1'));
    expect(await within(check).findByText('A1: `a/b.py` gibt es nicht.')).toBeTruthy();
    expect(within(check).getByText(/Dateiliste nicht abrufbar für: infra-inventar/)).toBeTruthy();

    // Ein geänderter Entwurf muss erst gespeichert werden, sonst prüft der Server den alten Stand.
    fireEvent.change(within(release).getByLabelText('Release-Version'), { target: { value: 'v1.5.0' } });
    expect((within(check).getByRole('button', { name: 'Dateipfade prüfen' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: /Entwurf speichern|Änderungen speichern|Speichern/ }));
    await waitFor(() => expect(apiMock.saveConceptPlanDraft).toHaveBeenCalled());
    expect(apiMock.saveConceptPlanDraft.mock.calls[0][1].release).toEqual({ version: 'v1.5.0', title: 'Rollen', goal: 'Ansicht je Rolle' });
  });

  it('übernimmt den Plan wahlweise in ein vorhandenes, noch nicht deployetes Release', async () => {
    const withDraft: Concept = {
      ...concept,
      plan_draft: { draft: { summary_markdown: '', release: { version: '', title: 'Rollen', goal: '' }, threads: planThreads } },
    };
    apiMock.getConcept.mockResolvedValue(withDraft);
    apiMock.saveConceptPlanDraft.mockResolvedValue(withDraft);
    apiMock.getProjectReleases.mockResolvedValue([
      { id: 'r1', title: 'Sommer', version: 'v1.9.0', status: 'PLANNED' },
      { id: 'r2', title: 'Live', version: 'v1.8.0', status: 'DEPLOYED_PROD' },
    ]);
    render(
      <MemoryRouter>
        <ConceptWorkspace initialProjectId="p1" />
      </MemoryRouter>,
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Umsetzungsplan' }));
    const release = await screen.findByTestId('plan-release');
    await waitFor(() => expect(apiMock.getProjectReleases).toHaveBeenCalledWith('p1'));
    fireEvent.click(within(release).getByTestId('plan-release-target').querySelector('.p-dropdown-trigger') as Element);
    const panel = await waitFor(() => {
      const found = document.querySelector('.p-dropdown-panel');
      if (!found) throw new Error('Dropdown ist nicht offen');
      return found as HTMLElement;
    });
    expect(within(panel).queryByText(/v1\.8\.0/)).toBeNull();
    fireEvent.click(within(panel).getByText('v1.9.0 · Sommer'));
    // Bei vorhandenem Release entfallen Version, Titel und Ziel der Neuanlage
    await waitFor(() => expect(within(release).queryByLabelText('Release-Titel')).toBeNull());
    expect(within(release).getByText(/ans Ende der vorhandenen Reihenfolge/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Entwurf speichern|Änderungen speichern|Speichern/ }));
    await waitFor(() => expect(apiMock.saveConceptPlanDraft).toHaveBeenCalled());
    expect(apiMock.saveConceptPlanDraft.mock.lastCall?.[1].release.release_id).toBe('r1');
  });

  it('ändert die Ziel-Struktur nach der Übernahme direkt am Konzept', async () => {
    const applied: Concept = {
      ...concept,
      plan_applied: true,
      target_structure: 'Backend in backend/apps/roles/',
      plan_draft: { applied: true, draft: { summary_markdown: '', target_structure_markdown: 'Backend in backend/apps/roles/', threads: planThreads } },
      plan_tasks: [],
    };
    apiMock.getConcept.mockResolvedValue(applied);
    apiMock.setConceptTargetStructure.mockResolvedValue({ ...applied, target_structure: 'Neu' });
    render(
      <MemoryRouter>
        <ConceptWorkspace initialProjectId="p1" />
      </MemoryRouter>,
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Umsetzungsplan ✓' }));
    const field = within(await screen.findByTestId('plan-target-structure')).getByRole('textbox') as HTMLTextAreaElement;
    expect(field.value).toBe('Backend in backend/apps/roles/');
    const save = screen.getByRole('button', { name: 'Ziel-Struktur speichern' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(field, { target: { value: ' Neu ' } });
    fireEvent.click(save);
    await waitFor(() => expect(apiMock.setConceptTargetStructure).toHaveBeenCalledWith('c1', 'Neu'));
  });

  it('zeigt festes Modell, Verlauf und klickbare Rückfrage-Optionen', async () => {
    render(
      <MemoryRouter>
        <ConceptWorkspace initialProjectId="p1" />
      </MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByTestId('concept-model').textContent).toContain('anthropic.claude-sonnet-4-5'));
    expect(screen.getByText('Welche Anbindung?')).toBeTruthy();
    expect(screen.queryByText(/```questions/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Proxy' }));
    const input = screen.getByPlaceholderText(/Deine Nachricht/) as HTMLTextAreaElement;
    expect(input.value).toBe('OIDC wie? → Proxy');
    fireEvent.click(screen.getByRole('button', { name: /Senden/ }));
    await waitFor(() => expect(apiMock.sendConceptMessage).toHaveBeenCalledWith('c1', 'OIDC wie? → Proxy', false));
  });

  it('nimmt den Repo-Kontext standardmäßig mit, wenn das Projekt ein Repo hat', async () => {
    const withRepo: Concept = { ...concept, project_has_repo: true };
    apiMock.getConcept.mockResolvedValue(withRepo);
    apiMock.sendConceptMessage.mockResolvedValue(withRepo);
    render(
      <MemoryRouter>
        <ConceptWorkspace initialProjectId="p1" />
      </MemoryRouter>,
    );
    await waitFor(() => expect((screen.getByLabelText('Repo-Kontext einbeziehen') as HTMLInputElement).checked).toBe(true));
    fireEvent.change(screen.getByPlaceholderText(/Deine Nachricht/), { target: { value: 'Prüf das bitte' } });
    fireEvent.click(screen.getByRole('button', { name: /Senden/ }));
    await waitFor(() => expect(apiMock.sendConceptMessage).toHaveBeenCalledWith('c1', 'Prüf das bitte', true));
  });

  it('zeigt eine laufende Hintergrund-Runde und holt die Antwort per Nachfragen ab', async () => {
    const running: Concept = {
      ...concept,
      job: { status: 'RUNNING', kind: 'message', input: 'Wie weiter?', actor: 'Morgan', started_at: '2026-12-01T06:30:00Z' },
    };
    const done: Concept = {
      ...concept,
      job: { status: 'DONE', kind: 'message' },
      messages: [
        ...concept.messages,
        { id: 'm3', role: 'USER', author_name: 'Morgan', content: 'Wie weiter?', model_name: '', duration_ms: 0, summarized: false, created_at: '2026-12-01T06:30:00Z' },
        { id: 'm4', role: 'ASSISTANT', author_name: 'KI', content: 'Mit Teil A.', model_name: 'm', duration_ms: 5, summarized: false, created_at: '2026-12-01T06:31:00Z' },
      ],
    };
    apiMock.getConcept.mockResolvedValueOnce(running).mockResolvedValue(done);
    vi.useFakeTimers();
    try {
      await act(async () => {
        render(
          <MemoryRouter>
            <ConceptWorkspace initialProjectId="p1" />
          </MemoryRouter>,
        );
        await Promise.resolve();
      });
      expect(screen.getByTestId('concept-job-running')).toBeTruthy();
      expect(screen.getByText('Wie weiter?')).toBeTruthy();
      expect((screen.getByRole('button', { name: /Senden/ }) as HTMLButtonElement).disabled).toBe(true);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3500);
      });
      expect(screen.getByText('Mit Teil A.')).toBeTruthy();
      expect(screen.queryByTestId('concept-job-running')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('bietet nach fehlgeschlagener Runde den Text erneut an', async () => {
    apiMock.getConcept.mockResolvedValue({
      ...concept,
      job: { status: 'FAILED', kind: 'message', input: 'Nochmal bitte', error: 'Modellwechsel erkannt', error_code: 409 },
    });
    render(
      <MemoryRouter>
        <ConceptWorkspace initialProjectId="p1" />
      </MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByTestId('concept-job-failed').textContent).toContain('Modellwechsel erkannt'));
    fireEvent.click(screen.getByRole('button', { name: /Text wieder ins Eingabefeld/ }));
    expect((screen.getByPlaceholderText(/Deine Nachricht/) as HTMLTextAreaElement).value).toBe('Nochmal bitte');
  });

  it('archiviert ein Konzept und lädt die Liste ohne Archivierte neu', async () => {
    apiMock.archiveConcept.mockResolvedValue({ ...concept, archived: true });
    render(
      <MemoryRouter>
        <ConceptWorkspace initialProjectId="p1" />
      </MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByRole('button', { name: /Archivieren/ })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /Archivieren/ }));
    await waitFor(() => expect(apiMock.archiveConcept).toHaveBeenCalledWith('c1', true));
    await waitFor(() => expect(apiMock.listConcepts).toHaveBeenLastCalledWith('p1', false));
  });
});
