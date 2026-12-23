import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';

const getTask = vi.hoisted(() => vi.fn(() => Promise.resolve({})));
const getApplications = vi.hoisted(() => vi.fn(() => Promise.resolve([] as any[])));
const getProjects = vi.hoisted(() => vi.fn(() => Promise.resolve([] as any[])));
const getProjectReleases = vi.hoisted(() => vi.fn(() => Promise.resolve([] as any[])));
const getApplicationReleases = vi.hoisted(() => vi.fn(() => Promise.resolve([] as any[])));
const getTasks = vi.hoisted(() => vi.fn(() => Promise.resolve([] as any[])));
const getTaskLinks = vi.hoisted(() => vi.fn(() => Promise.resolve([] as any[])));
const createTaskLink = vi.hoisted(() => vi.fn(() => Promise.resolve({})));
const deleteTaskLink = vi.hoisted(() => vi.fn(() => Promise.resolve({ success: true })));
const changeDummyPhase = vi.hoisted(() => vi.fn());
vi.mock('../api/client', () => ({
  api: new Proxy(
    {},
    {
      get: (_t, key) => {
        if (key === 'getTask') return getTask;
        if (key === 'getApplications') return getApplications;
        if (key === 'getProjects') return getProjects;
        if (key === 'getProjectReleases') return getProjectReleases;
        if (key === 'getApplicationReleases') return getApplicationReleases;
        if (key === 'getTasks') return getTasks;
        if (key === 'getTaskLinks') return getTaskLinks;
        if (key === 'createTaskLink') return createTaskLink;
        if (key === 'deleteTaskLink') return deleteTaskLink;
        if (key === 'changeDummyPhase') return changeDummyPhase;
        return () => Promise.resolve([]);
      },
    },
  ),
}));
vi.mock('../context/ToastContext', () => ({
  useNotify: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }),
}));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: {} }) }));
vi.mock('./CommentStream', () => ({ CommentStream: () => null }));
vi.mock('./AttachmentPanel', () => ({ AttachmentPanel: () => null }));
vi.mock('./ThreadDialog', () => ({ ThreadDialog: () => null }));
vi.mock('./DuplicateTaskDialog', () => ({ DuplicateTaskDialog: () => null }));

import { TaskDialog } from './TaskDialog';

import { fireEvent, waitFor } from '@testing-library/react';

const base = {
  id: 't114', task_key: 'TW-114', title: 'Modell', description: '', status: 'APPROVED', priority: 'MEDIUM',
  category: 'BACKEND_SERVICE', required_skill: 'none', tags: [], story_points: 1,
} as any;

describe('TaskDialog – Speichern', () => {
  it('schaltet die Freigabe erst nach dem Merge frei und startet danach eine neue Runde', async () => {
    const dummy = {
      ...base,
      ui_phase: 'DUMMY',
      status: 'REVIEW',
      forgejo_pr_number: 123,
      forgejo_pr_url: 'https://forgejo.test/pulls/123',
      forgejo_pr_merged: true,
      dummy_state: { round: 2 },
    };
    const implementation = {
      ...base,
      ui_phase: 'UMSETZUNG',
      status: 'TODO',
      dummy_state: { archived_prs: [{ number: 123 }], approved_by: 'po', round: 2 },
    };
    const newRound = { ...base, ui_phase: 'DUMMY', status: 'TODO', dummy_state: { round: 3 } };
    const onSelectTask = vi.fn();
    const props = { visible: true, onHide: vi.fn(), onSave: vi.fn(), onSelectTask };
    changeDummyPhase.mockResolvedValueOnce(implementation).mockResolvedValueOnce(newRound);
    const { rerender } = render(<TaskDialog {...props} task={{ ...dummy, forgejo_pr_merged: false }} />);

    const phaseBar = await screen.findByTestId('dummy-phase-bar');
    expect(within(phaseBar).getByText('Klick-Dummy')).toBeInTheDocument();
    expect(within(phaseBar).getByText(/Runde 2/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Ausblenden' }));
    expect(await screen.findByText('Oberfläche prüfen')).toBeInTheDocument();
    expect(within(phaseBar).getByRole('button', { name: 'Dummy freigeben' })).toBeDisabled();
    expect(within(phaseBar).queryByRole('button', { name: 'Zurück an Dummy' })).not.toBeInTheDocument();

    rerender(<TaskDialog {...props} task={dummy} />);
    expect(within(phaseBar).getByText('Stand: Beim Kunden')).toBeInTheDocument();
    expect(within(phaseBar).getByRole('button', { name: 'Zurück an Dummy' })).toBeEnabled();

    fireEvent.click(within(phaseBar).getByRole('button', { name: 'Dummy freigeben' }));
    await waitFor(() => expect(onSelectTask).toHaveBeenLastCalledWith(implementation));
    expect(changeDummyPhase).toHaveBeenLastCalledWith(base.id, 'approve');

    rerender(<TaskDialog {...props} task={implementation} />);
    const implBar = await screen.findByTestId('dummy-phase-bar');
    expect(within(implBar).getByText('Umsetzung')).toBeInTheDocument();
    expect(within(implBar).getByText(/Dummy-PR #123/)).toBeInTheDocument();
    expect(within(implBar).getByText(/Freigegeben von po/)).toBeInTheDocument();
    expect(await screen.findByText('Dummy freigegeben')).toBeInTheDocument();

    const returnBtn = within(implBar).getByRole('button', { name: 'Zurück an Dummy' });
    await waitFor(() => expect(returnBtn).toBeEnabled());
    fireEvent.click(returnBtn);
    await waitFor(() => expect(onSelectTask).toHaveBeenLastCalledWith(newRound));
    expect(changeDummyPhase).toHaveBeenLastCalledWith(base.id, 'return');
  });

  it('belegt UI-Tasks für Anwendungen mit Dummy-Profil vor und speichert das Abwählen', async () => {
    getApplications.mockResolvedValue([{ id: 'app-dummy', name: 'Portal', dummy_profile: 'WEB_MOCK' }]);
    getProjects.mockResolvedValue([]);
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave}
      initialValues={{ title: 'Neuer Task', application_id: 'app-dummy', category: 'FRONTEND_UI' }} />);
    const phaseSelect = document.getElementById('taskUiPhase')!.closest('.p-dropdown')!;
    await waitFor(() => expect(phaseSelect.querySelector('.p-dropdown-label')).toHaveTextContent('Klick-Dummy zuerst'));

    const offsetParent = vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
    try {
      fireEvent.click(phaseSelect);
      fireEvent.click(await screen.findByRole('option', { name: 'Ohne Dummy umsetzen' }));
    } finally {
      offsetParent.mockRestore();
    }
    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ ui_phase: '' }), []));
  });

  it('ermöglicht beim Anlegen eines Tasks die Auswahl der Klick-Dummy-Phase', async () => {
    getApplications.mockResolvedValue([]);
    getProjects.mockResolvedValue([]);
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave} initialValues={{ title: 'Neuer Dummy-Task' }} />);

    const phaseSelect = document.getElementById('taskUiPhase')!.closest('.p-dropdown')!;
    const offsetParent = vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
    try {
      fireEvent.click(phaseSelect);
      const listbox = await screen.findByRole('listbox', { name: 'Klick-Dummy-Phase' });
      fireEvent.click(within(listbox).getByRole('option', { name: 'Klick-Dummy zuerst' }));
    } finally {
      offsetParent.mockRestore();
    }

    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0].ui_phase).toBe('DUMMY');
  });

  it('aktualisiert die Status-Bezeichnungen sofort, wenn ein bestehender Task auf Klick-Dummy umgestellt wird', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave} task={{ ...base, ui_phase: '', status: 'TODO' }} />);

    const statusDropdown = document.querySelector('[aria-label="Status"]')!.closest('.p-dropdown')!;
    expect(statusDropdown.querySelector('.p-dropdown-label')).toHaveTextContent('To Do (Bereit)');

    const phaseSelect = document.getElementById('taskUiPhase')!.closest('.p-dropdown')!;
    const offsetParent = vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
    try {
      fireEvent.click(phaseSelect);
      const listbox = await screen.findByRole('listbox', { name: 'Klick-Dummy-Phase' });
      fireEvent.click(within(listbox).getByRole('option', { name: 'Klick-Dummy zuerst' }));
    } finally {
      offsetParent.mockRestore();
    }

    await waitFor(() => {
      expect(statusDropdown.querySelector('.p-dropdown-label')).toHaveTextContent('Neu');
    });
  });

  it('schickt einen unveränderten Status nicht mit (veralteter Dialog setzt nichts zurück)', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave} task={base} />);
    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0]).not.toHaveProperty('status');
    expect(onSave.mock.calls[0][0]).not.toHaveProperty('release_id');
    expect(onSave.mock.calls[0][0].title).toBe('Modell');
  });

  it('schickt den Status bei neuen Tasks mit', async () => {
    getApplications.mockResolvedValue([]);
    getProjects.mockResolvedValue([]);
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave} initialValues={{ title: 'Neu' }} />);
    fireEvent.click(screen.getByRole('button', { name: /Speichern|Erstellen|Anlegen/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0].status).toBe('TODO');
  });

  it('erlaubt Auswahl einer abweichenden Ziel-Anwendung am Projekt-Task inkl. Repo-Override-Hinweis', async () => {
    getProjects.mockResolvedValue([
      {
        id: 'proj-1',
        name: 'Gerätesteuerung',
        applications: [{ id: 'app-main', name: 'geraetesteuerung-ordner', lifecycle_status: 'IN_OPERATION', is_primary: true }],
      },
    ]);
    getApplications.mockResolvedValue([
      { id: 'app-main', name: 'geraetesteuerung-ordner', git_url: 'http://forgejo/r1.git' },
      { id: 'app-hof', name: 'hof-notfall', git_url: 'http://forgejo/hof-notfall.git' },
    ]);
    const onSave = vi.fn().mockResolvedValue(true);
    render(
      <TaskDialog
        visible
        onHide={() => undefined}
        onSave={onSave}
        task={{ ...base, project_id: 'proj-1', application_id: 'app-hof', application_name: 'hof-notfall' }}
      />
    );

    const hint = await screen.findByTestId('task-repo-override-hint');
    expect(hint.textContent).toContain('hof-notfall');

    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0].application_id).toBe('app-hof');
    expect(onSave.mock.calls[0][0].project_id).toBe('proj-1');
  });
});

describe('TaskDialog – Release-Zuordnung (TW-249)', () => {
  const planned = { id: 'planned', version: 'v1.1', title: 'Geplant', status: 'PLANNED' };
  const ready = { id: 'ready', version: 'v1.2', title: 'Bereit', status: 'READY' };
  const test = { id: 'test', version: 'v1.0', title: 'Auf Test', status: 'DEPLOYED_TEST' };
  const prod = { id: 'prod', version: 'v0.9', title: 'Auf Prod', status: 'DEPLOYED_PROD' };

  const openReleaseDropdown = async () => {
    const trigger = screen.getByRole('button', { name: 'Release' });
    // jsdom has no layout. PrimeReact treats a null offsetParent as a hidden overlay.
    const offsetParent = vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
    try {
      fireEvent.click(trigger);
      expect(trigger).toHaveAttribute('aria-expanded', 'true');
      const listbox = await screen.findByRole('listbox', { name: 'Release' });
      expect(listbox).toBeVisible();
      return within(listbox);
    } finally {
      offsetParent.mockRestore();
    }
  };

  it('zeigt offene Projekt-Releases und speichert den Wechsel', async () => {
    getProjectReleases.mockResolvedValueOnce([planned, ready, test, prod]);
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave}
      task={{ ...base, project_id: 'proj-1', release_id: planned.id }} />);

    expect(await screen.findByText('v1.1 · Geplant', { selector: '.p-dropdown-label' })).toBeVisible();
    expect(getProjectReleases).toHaveBeenCalledWith('proj-1');
    const options = await openReleaseDropdown();
    expect(options.getByRole('option', { name: 'v1.1 · Geplant', selected: true })).toBeVisible();
    expect(options.queryByRole('option', { name: /Auf Test|Auf Prod/ })).not.toBeInTheDocument();
    fireEvent.click(options.getByRole('option', { name: 'v1.2 · Bereit' }));
    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ release_id: ready.id }), []));
  });

  it('lädt Releases der Ziel-Anwendung und speichert „Kein Release“ als null', async () => {
    getProjectReleases.mockClear();
    getApplicationReleases.mockResolvedValueOnce([planned, prod]);
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave}
      task={{ ...base, project_id: 'proj-1', application_id: 'app-hof', release_id: prod.id }} />);

    expect(await screen.findByText(prod.version, { selector: '.p-dropdown-label' })).toBeVisible();
    expect(getApplicationReleases).toHaveBeenCalledWith('app-hof');
    expect(getProjectReleases).not.toHaveBeenCalled();
    const options = await openReleaseDropdown();
    expect(options.getByRole('option', { name: prod.version, selected: true })).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(options.getByRole('option', { name: 'Kein Release' }));
    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ release_id: null }), []));
  });
});

describe('TaskDialog – Pflichtfeld Titel (TW-101)', () => {
  it('sagt beim Speichern ohne Titel, was fehlt, statt still nichts zu tun', async () => {
    getApplications.mockResolvedValue([]);
    getProjects.mockResolvedValue([]);
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave} />);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));

    expect(await screen.findByText(/Bitte einen Titel eingeben/)).toBeInTheDocument();
    expect(screen.getByText('Nicht gespeichert: Der Titel fehlt.')).toBeInTheDocument();
    const title = screen.getByLabelText(/Titel/);
    expect(title).toHaveAttribute('aria-invalid', 'true');
    expect(title).toHaveFocus();
    expect(onSave).not.toHaveBeenCalled();

    // Nur Leerzeichen zählen nicht als Titel
    fireEvent.change(title, { target: { value: '   ' } });
    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByText(/Bitte einen Titel eingeben/)).toBeInTheDocument();

    // Sobald ein Titel dasteht, verschwindet der Hinweis und Speichern geht
    fireEvent.change(title, { target: { value: 'Neuer Task' } });
    expect(screen.queryByText(/Bitte einen Titel eingeben/)).not.toBeInTheDocument();
    expect(title).toHaveAttribute('aria-invalid', 'false');
    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave.mock.calls[0][0].title).toBe('Neuer Task');
  });
});

describe('TaskDialog – Abhängigkeiten (TW-154)', () => {
  const other = { id: 't139', task_key: 'TW-139', task_number: 139, title: 'Datenmodell', status: 'IN_PROGRESS', project_id: 'proj-1' } as any;
  const foreign = { id: 't7', task_key: 'TW-7', task_number: 7, title: 'Fremdes Projekt', status: 'TODO', project_id: 'proj-2' } as any;
  const current = { ...base, id: 't150', task_key: 'TW-150', project_id: 'proj-1' };

  const openDropdown = async (testId: string) => {
    const root = (document.querySelector(`[data-testid="${testId}"]`) as HTMLElement).closest('.p-dropdown') as HTMLElement;
    fireEvent.click(root.querySelector('.p-dropdown-trigger') as Element);
    await waitFor(() => expect(document.querySelector('.p-dropdown-panel')).not.toBeNull());
    return Array.from(document.querySelectorAll('.p-dropdown-panel .p-dropdown-item')) as HTMLElement[];
  };
  const choose = async (testId: string, option: RegExp) => {
    const items = await openDropdown(testId);
    const hit = items.find((el) => option.test(el.textContent || ''));
    if (!hit) throw new Error(`Option ${option} fehlt: ${items.map((el) => el.textContent).join(' | ')}`);
    fireEvent.click(hit);
    await waitFor(() => expect(document.querySelector('.p-dropdown-panel')).toBeNull());
  };

  it('legt „hängt ab von“ als Gegenrichtung an und zeigt Nummer, Status und offene Blocker', async () => {
    getProjects.mockResolvedValue([]);
    getApplications.mockResolvedValue([]);
    getTasks.mockResolvedValue([other, foreign, current]);
    getTaskLinks.mockResolvedValue([]);
    const onSelectTask = vi.fn();
    render(<TaskDialog visible onHide={() => undefined} onSave={vi.fn()} task={current} onSelectTask={onSelectTask} />);
    await waitFor(() => expect(getTaskLinks).toHaveBeenCalledWith('t150'));

    // Zielauswahl: nur das eigene Projekt, bis „Alle Projekte“ angehakt ist
    const items = await openDropdown('link-target');
    expect(items.map((el) => el.textContent).join(' | ')).toContain('TW-139 · Datenmodell');
    expect(items.map((el) => el.textContent).join(' | ')).not.toContain('TW-7');
    fireEvent.click(items.find((el) => /TW-139/.test(el.textContent || '')) as HTMLElement);

    getTaskLinks.mockResolvedValue([
      { id: 'l1', direction: 'INCOMING', link_type: 'BLOCKS', relation_label: 'wird blockiert von', related_task_id: 't139', related_task_key: 'TW-139', related_task_title: 'Datenmodell', related_task_status: 'IN_PROGRESS', created_at: '' },
    ]);
    fireEvent.click(screen.getByRole('button', { name: 'Verknüpfen' }));
    // Vorauswahl ist „hängt ab von“: gespeichert wird „TW-139 blockiert TW-150“
    await waitFor(() => expect(createTaskLink).toHaveBeenCalledWith('t139', 't150', 'BLOCKS'));

    const section = await screen.findByTestId('task-links');
    await waitFor(() => expect(section.textContent).toContain('TW-139'));
    expect(section.textContent).toContain('wird blockiert von');
    expect(section.textContent).toContain('In Bearbeitung');
    expect(await screen.findByText(/Hängt ab von: TW-139 „Datenmodell“/)).toBeInTheDocument();

    fireEvent.click(screen.getByTitle('Diesen Task öffnen'));
    expect(onSelectTask).toHaveBeenCalledWith(other);
    fireEvent.click(screen.getByRole('button', { name: 'Beziehung zu TW-139 entfernen' }));
    await waitFor(() => expect(deleteTaskLink).toHaveBeenCalledWith('t150', 'l1'));
  });

  it('legt „blockiert“ in der eigenen Richtung an und bezieht auf Wunsch alle Projekte ein', async () => {
    createTaskLink.mockClear();
    getTasks.mockResolvedValue([other, foreign, current]);
    getTaskLinks.mockResolvedValue([]);
    render(<TaskDialog visible onHide={() => undefined} onSave={vi.fn()} task={current} />);
    await waitFor(() => expect(getTaskLinks).toHaveBeenCalled());
    fireEvent.click(screen.getByLabelText('Alle Projekte einbeziehen'));
    await choose('link-relation', /^blockiert$/);
    await choose('link-target', /TW-7 · Fremdes Projekt/);
    fireEvent.click(screen.getByRole('button', { name: 'Verknüpfen' }));
    await waitFor(() => expect(createTaskLink).toHaveBeenCalledWith('t150', 't7', 'BLOCKS'));
  });

  it('merkt Abhängigkeiten eines neuen Tasks vor und schickt sie beim Anlegen mit', async () => {
    createTaskLink.mockClear();
    getTasks.mockResolvedValue([other, foreign]);
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave} initialValues={{ title: 'Neu' }} />);
    await waitFor(() => expect(getTasks).toHaveBeenCalled());
    await choose('link-target', /TW-139 · Datenmodell/);
    fireEvent.click(screen.getByRole('button', { name: 'Vormerken' }));
    expect(await screen.findByText(/Vorgemerkte Beziehungen entstehen beim Speichern/)).toBeInTheDocument();
    expect(screen.getByTestId('task-links').textContent).toContain('TW-139');
    expect(createTaskLink).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0].pending_links).toEqual([{ other_task_id: 't139', relation: 'BLOCKED_BY' }]);
  });
});

describe('TaskDialog – Art des Tasks', () => {
  it('legt neue Tasks als Umsetzung an', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave} initialValues={{ title: 'Neu' }} />);
    fireEvent.click(screen.getByRole('button', { name: /Speichern|Erstellen|Anlegen/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0].task_kind).toBe('UMSETZUNG');
  });

  it('behält eine Prüfaufgabe und erklärt, was das heißt', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave} task={{ ...base, task_kind: 'PRUEFUNG' }} />);
    expect(screen.getByTestId('task-kind-field').textContent).toContain('Abschluss ohne Pull-Request');
    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0].task_kind).toBe('PRUEFUNG');
  });

  it('stellt eine Umsetzung auf Prüfaufgabe um', async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    render(<TaskDialog visible onHide={() => undefined} onSave={onSave} task={base} />);
    const field = screen.getByTestId('task-kind-field');
    expect(field.textContent).not.toContain('Abschluss ohne Pull-Request');
    fireEvent.click(field.querySelector('.p-dropdown-trigger') as Element);
    const panel = await waitFor(() => {
      const found = document.querySelector('.p-dropdown-panel');
      if (!found) throw new Error('Dropdown ist nicht offen');
      return found as HTMLElement;
    });
    fireEvent.click(Array.from(panel.querySelectorAll('li')).find((li) => li.textContent?.includes('Prüfaufgabe')) as Element);
    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(onSave.mock.calls[0][0].task_kind).toBe('PRUEFUNG');
  });
});

describe('TaskDialog – Statusbezeichnung (TW-324)', () => {
  it('zeigt für DONE einheitlich „Erledigt“ im Auswahl-Dropdown und bei eingeklappten Details', async () => {
    render(
      <TaskDialog
        visible
        onHide={() => undefined}
        onSave={vi.fn()}
        task={{ ...base, ui_phase: '', status: 'DONE' }}
      />,
    );

    const statusDropdown = document.querySelector('[aria-label="Status"]')!.closest('.p-dropdown')!;
    expect(statusDropdown.querySelector('.p-dropdown-label')).toHaveTextContent(/^Erledigt$/);

    const offsetParent = vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
    try {
      fireEvent.click(statusDropdown);
      const panel = await waitFor(() => {
        const found = document.querySelector('.p-dropdown-panel');
        if (!found) throw new Error('Dropdown ist nicht offen');
        return found as HTMLElement;
      });
      expect(within(panel).getByRole('option', { name: 'Erledigt', hidden: true })).toBeInTheDocument();
      expect(within(panel).queryByRole('option', { name: /Abgeschlossen \(Erledigt\)/, hidden: true })).not.toBeInTheDocument();
      expect(within(panel).getByRole('option', { name: 'Geschlossen (in main)', hidden: true })).toBeInTheDocument();
      const optionLabels = within(panel)
        .getAllByRole('option', { hidden: true })
        .map((el) => el.textContent?.trim());
      expect(optionLabels).toEqual([
        'To Do (Bereit)',
        'Spezifikation / Schärfung',
        'In Bearbeitung',
        'Freigegeben (Rollout)',
        'Review / Test',
        'Blockiert',
        'Erledigt',
        'Geschlossen (in main)',
        "Verworfen (Won't Do)",
      ]);
    } finally {
      offsetParent.mockRestore();
    }

    fireEvent.click(screen.getByRole('button', { name: 'Ausblenden' }));
    expect(await screen.findByText('Eigenschaften ausgeblendet')).toBeInTheDocument();
    expect(screen.getByText('Erledigt', { selector: 'strong' })).toBeInTheDocument();
  });
});
