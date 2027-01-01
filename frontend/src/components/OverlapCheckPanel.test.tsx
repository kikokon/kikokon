import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { Task, TaskOverlapState } from '../types';

const apiMock = vi.hoisted(() => ({
  getTaskOverlap: vi.fn(),
  analyzeTaskOverlap: vi.fn(),
  decideTaskOverlap: vi.fn(),
  getWorkerQuota: vi.fn(),
}));

const notifyMock = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
  warn: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));

import { OverlapCheckPanel } from './OverlapCheckPanel';

const SAMPLE_TASK: Task = {
  id: 'task-1',
  task_number: 91,
  task_key: 'TW-91',
  title: 'Stufe 3 testen',
  description: '',
  status: 'TODO',
  priority: 'MEDIUM',
  category: 'BACKEND_SERVICE',
  required_skill: 'none',
  device_target: '',
  story_points: 3,
  tags: [],
  created_at: '2026-12-02T05:00:00Z',
  updated_at: '2026-12-02T05:00:00Z',
};

describe('OverlapCheckPanel (Stufe 3 merged_overlaps)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('zeigt inzwischen nach main übernommene Tasks mit gleicher Berührungsfläche als Warnhinweis an', async () => {
    const state: TaskOverlapState = {
      enabled: true,
      allow_parallel: true,
      surface: {
        status: 'DONE',
        files: ['backend/apps/tasks/router.py'],
        symbols: [],
        note: '',
        error: '',
        analyzed_at: '2026-12-02T04:00:00Z',
        run_id: null,
      },
      blockers: [],
      overlaps: [],
      merged_overlaps: [
        {
          task_id: 'task-0',
          task_key: 'TW-90',
          title: 'Vorheriger Router-Umbau',
          status: 'CLOSED',
          release_version: 'v1.4.0',
          files: ['backend/apps/tasks/router.py'],
          symbols: [],
          merged_at: '2026-12-02T04:30:00Z',
        },
      ],
      unresolved_task_ids: [],
      decision: {},
      needs_analysis: false,
      can_start: true,
    };
    apiMock.getTaskOverlap.mockResolvedValue(state);
    const onCanStart = vi.fn();

    render(
      <PrimeReactProvider>
        <OverlapCheckPanel task={SAMPLE_TASK} onCanStartChange={onCanStart} onResolvedWithoutStart={vi.fn()} />
      </PrimeReactProvider>
    );

    expect(await screen.findByText(/TW-90 · Vorheriger Router-Umbau/)).toBeTruthy();
    expect(screen.getByText('in main übernommen')).toBeTruthy();
    expect(screen.getByText(/Vor dem PR-Merge bitte mit main abgleichen/)).toBeTruthy();
    expect(onCanStart).toHaveBeenCalledWith(true);
  });
});

describe('OverlapCheckPanel (Doku-Dateien als Hinweis)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('zeigt gemeinsame Doku-Dateien als Hinweis und lässt den Start zu', async () => {
    const state: TaskOverlapState = {
      enabled: true,
      allow_parallel: true,
      surface: { status: 'DONE', files: ['README.md'], symbols: [], note: '', error: '', analyzed_at: null, run_id: null },
      blockers: [],
      overlaps: [],
      doc_hints: [
        {
          task_id: 'task-2',
          task_key: 'TW-135',
          title: 'Proxy absichern',
          status: 'IN_PROGRESS',
          release_version: null,
          files: ['README.md'],
          doc_files: ['README.md'],
          hint_only: true,
          symbols: [],
          source: 'Analyse',
        },
      ],
      merged_overlaps: [],
      unresolved_task_ids: [],
      decision: {},
      needs_analysis: false,
      can_start: true,
    };
    apiMock.getTaskOverlap.mockResolvedValue(state);
    const onCanStart = vi.fn();

    render(
      <PrimeReactProvider>
        <OverlapCheckPanel task={SAMPLE_TASK} onCanStartChange={onCanStart} onResolvedWithoutStart={vi.fn()} />
      </PrimeReactProvider>
    );

    expect(await screen.findByText(/TW-135 · Proxy absichern/)).toBeTruthy();
    expect(screen.getByText('nur Doku gemeinsam')).toBeTruthy();
    expect(screen.getByText(/Kein Hindernis: README.md/)).toBeTruthy();
    expect(onCanStart).toHaveBeenCalledWith(true);
  });
});

describe('OverlapCheckPanel (Modellwahl)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  const failedState: TaskOverlapState = {
    enabled: true,
    allow_parallel: true,
    surface: {
      status: 'FAILED',
      files: [],
      symbols: [],
      note: '',
      error: 'Kontingent von Antigravity CLI erschöpft (Reset in 59h36m59s) – bitte ein anderes Modell wählen.',
      analyzed_at: null,
      run_id: null,
    },
    blockers: [],
    overlaps: [],
    merged_overlaps: [],
    unresolved_task_ids: [],
    decision: {},
    needs_analysis: true,
    can_start: false,
  };

  it('fragt das Kontingent für den Zweck der Analyse ab', async () => {
    apiMock.getTaskOverlap.mockResolvedValue(failedState);
    render(
      <PrimeReactProvider>
        <OverlapCheckPanel task={SAMPLE_TASK} onResolvedWithoutStart={vi.fn()} />
      </PrimeReactProvider>,
    );
    await waitFor(() => expect(apiMock.getWorkerQuota).toHaveBeenCalledWith(expect.any(String), 'ANALYSIS'));
  });

  it('zeigt den echten Fehler und startet die Prüfung mit dem Routen-Profil (Claude)', async () => {
    apiMock.getTaskOverlap.mockResolvedValue(failedState);
    apiMock.analyzeTaskOverlap.mockResolvedValue({ ...failedState, surface: { ...failedState.surface, status: 'RUNNING' } });

    render(
      <PrimeReactProvider>
        <OverlapCheckPanel task={SAMPLE_TASK} onCanStartChange={vi.fn()} onResolvedWithoutStart={vi.fn()} />
      </PrimeReactProvider>
    );

    expect(await screen.findByText(/Kontingent von Antigravity CLI erschöpft/)).toBeTruthy();
    expect(screen.getAllByText('Claude Code CLI').length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole('button', { name: /Erneut prüfen/ }));
    await waitFor(() => expect(apiMock.analyzeTaskOverlap).toHaveBeenCalledWith('task-1', 'worker-claude', false, false));
  });

  it('gibt „Nur dieses Profil“ an die Prüfung weiter', async () => {
    apiMock.getTaskOverlap.mockResolvedValue({ ...failedState, surface: { ...failedState.surface, status: 'NONE', error: '' } });
    apiMock.analyzeTaskOverlap.mockResolvedValue({ ...failedState, surface: { ...failedState.surface, status: 'RUNNING' } });

    render(
      <PrimeReactProvider>
        <OverlapCheckPanel task={SAMPLE_TASK} onCanStartChange={vi.fn()} onResolvedWithoutStart={vi.fn()} />
      </PrimeReactProvider>
    );

    fireEvent.click(await screen.findByLabelText(/Nur dieses Profil/));
    fireEvent.click(screen.getByRole('button', { name: /Überschneidung prüfen/ }));
    await waitFor(() => expect(apiMock.analyzeTaskOverlap).toHaveBeenCalledWith('task-1', 'worker-claude', true, false));
  });

  it('versucht es nach einer Kontingentpause mit demselben Profil erneut', async () => {
    const paused = {
      ...failedState,
      surface: {
        ...failedState.surface,
        error: 'Kontingent von Antigravity CLI erschöpft (Reset in 59h36m59s) – Kontingentpause: Das Profil ist für diese Prüfung festgelegt, bitte später erneut versuchen.',
        profile_id: 'worker-agy',
        fixed_profile: true,
        quota_pause: true,
      },
    };
    apiMock.getTaskOverlap.mockResolvedValue(paused);
    apiMock.analyzeTaskOverlap.mockResolvedValue({ ...paused, surface: { ...paused.surface, status: 'RUNNING', quota_pause: false } });

    render(
      <PrimeReactProvider>
        <OverlapCheckPanel task={SAMPLE_TASK} onCanStartChange={vi.fn()} onResolvedWithoutStart={vi.fn()} />
      </PrimeReactProvider>
    );

    expect(await screen.findByText(/Kontingentpause/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Erneut versuchen/ }));
    // Nicht das vorausgewählte Routen-Profil (Claude), sondern das Profil der Pause
    await waitFor(() => expect(apiMock.analyzeTaskOverlap).toHaveBeenCalledWith('task-1', 'worker-agy', true, false));
  });
});

describe('OverlapCheckPanel (Prüfen und danach starten)', () => {
  const base: TaskOverlapState = {
    enabled: true,
    allow_parallel: true,
    auto_start: true,
    surface: { status: 'NONE', files: [], symbols: [], note: '', error: '', analyzed_at: null, run_id: null },
    blockers: [],
    overlaps: [],
    merged_overlaps: [],
    unresolved_task_ids: [],
    decision: {},
    needs_analysis: true,
    can_start: false,
  };
  const show = (onResolved = vi.fn()) =>
    render(
      <PrimeReactProvider>
        <OverlapCheckPanel task={SAMPLE_TASK} onCanStartChange={vi.fn()} onResolvedWithoutStart={onResolved} />
      </PrimeReactProvider>,
    );

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('startet die Analyse mit gemerktem Start und schließt den Dialog', async () => {
    apiMock.getTaskOverlap.mockResolvedValue(base);
    apiMock.analyzeTaskOverlap.mockResolvedValue({
      ...base,
      surface: { ...base.surface, status: 'RUNNING', pending_start: true },
    });
    const onResolved = vi.fn();
    show(onResolved);
    fireEvent.click(await screen.findByRole('button', { name: 'Prüfen und danach starten' }));
    await waitFor(() => expect(apiMock.analyzeTaskOverlap).toHaveBeenCalledWith('task-1', 'worker-claude', false, true));
    await waitFor(() => expect(onResolved).toHaveBeenCalled());
    expect(notifyMock.info.mock.calls[0][0]).toContain('wechselt der Task selbst');
  });

  it('die einfache Prüfung merkt keinen Start', async () => {
    apiMock.getTaskOverlap.mockResolvedValue(base);
    apiMock.analyzeTaskOverlap.mockResolvedValue({ ...base, surface: { ...base.surface, status: 'RUNNING' } });
    const onResolved = vi.fn();
    show(onResolved);
    fireEvent.click(await screen.findByRole('button', { name: 'Überschneidung prüfen (KI)' }));
    await waitFor(() => expect(apiMock.analyzeTaskOverlap).toHaveBeenCalledWith('task-1', 'worker-claude', false, false));
    expect(onResolved).not.toHaveBeenCalled();
    // Die Analyse läuft jetzt: Der Start lässt sich nachträglich anhängen.
    expect(await screen.findByRole('button', { name: 'Nach der Prüfung selbst starten' })).toBeTruthy();
  });

  it('zeigt den gemerkten Start und den Grund, wenn er nicht ausgeführt wurde', async () => {
    apiMock.getTaskOverlap.mockResolvedValue({ ...base, surface: { ...base.surface, status: 'RUNNING', pending_start: true } });
    const { unmount } = show();
    expect(await screen.findByTestId('overlap-pending-start')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Nach der Prüfung selbst starten' })).toBeNull();
    unmount();

    apiMock.getTaskOverlap.mockResolvedValue({
      ...base,
      needs_analysis: false,
      surface: { ...base.surface, status: 'DONE', start_note: 'Überschneidung mit TW-90 ist noch nicht entschieden.' },
    });
    show();
    expect((await screen.findByTestId('overlap-start-note')).textContent).toContain('TW-90');
  });

  it('bietet den Schritt nicht an, wenn er ausgeschaltet ist oder ein Vorgänger offen ist', async () => {
    apiMock.getTaskOverlap.mockResolvedValue({ ...base, auto_start: false });
    const { unmount } = show();
    expect(await screen.findByRole('button', { name: 'Überschneidung prüfen (KI)' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Prüfen und danach starten' })).toBeNull();
    unmount();

    apiMock.getTaskOverlap.mockResolvedValue({
      ...base,
      blockers: [{ task_id: 't0', task_key: 'TW-90', title: 'Vorher', status: 'IN_PROGRESS' }],
    });
    show();
    expect(await screen.findByRole('button', { name: 'Überschneidung prüfen (KI)' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Prüfen und danach starten' })).toBeNull();
  });
});

describe('OverlapCheckPanel (Nachbesserung)', () => {
  const done: TaskOverlapState = {
    enabled: true,
    allow_parallel: true,
    surface: { status: 'DONE', files: ['backend/a.py'], symbols: [], note: '', error: '', analyzed_at: null, run_id: null },
    blockers: [],
    overlaps: [],
    merged_overlaps: [],
    unresolved_task_ids: [],
    decision: {},
    needs_analysis: false,
    can_start: true,
  };
  const show = (task: Task) =>
    render(
      <PrimeReactProvider>
        <OverlapCheckPanel task={task} onCanStartChange={vi.fn()} onResolvedWithoutStart={vi.fn()} />
      </PrimeReactProvider>,
    );

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('sagt beim Zurückholen aus dem Review, dass ohne neue Prüfung gestartet wird', async () => {
    apiMock.getTaskOverlap.mockResolvedValue({
      ...done,
      rework: { eligible: true, active: false, added_files: [], note: '' },
    });
    show({ ...SAMPLE_TASK, status: 'REVIEW' });
    expect((await screen.findByTestId('overlap-rework-start')).textContent).toContain('ohne neue Überschneidungsprüfung');
    expect(screen.queryByTestId('overlap-rework-note')).toBeNull();
  });

  it('zeigt das Ergebnis der Nachprüfung, wenn der Lauf die Berührungsfläche vergrößert hat', async () => {
    apiMock.getTaskOverlap.mockResolvedValue({
      ...done,
      rework: {
        eligible: false,
        active: true,
        added_files: ['backend/b.py'],
        note: 'Die Nachbesserung hat 1 weitere Datei(en) geändert. Dabei gibt es eine Überschneidung mit TW-90.',
      },
    });
    show({ ...SAMPLE_TASK, status: 'IN_PROGRESS' });
    expect((await screen.findByTestId('overlap-rework-note')).textContent).toContain('TW-90');
    expect(screen.queryByTestId('overlap-rework-start')).toBeNull();
  });

  it('bleibt ohne Hinweis, wenn es keine Nachbesserung ist', async () => {
    apiMock.getTaskOverlap.mockResolvedValue({ ...done, rework: { eligible: false, active: false, added_files: [], note: '' } });
    show(SAMPLE_TASK);
    await screen.findByText('Überschneidung mit anderen Tasks');
    expect(screen.queryByTestId('overlap-rework-start')).toBeNull();
    expect(screen.queryByTestId('overlap-rework-note')).toBeNull();
  });
});
