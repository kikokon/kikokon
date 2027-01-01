import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { MemoryRouter } from 'react-router-dom';
import type { AgentExecutionRun } from '../types';

const apiMock = vi.hoisted(() => ({
  acknowledgeRunIncidents: vi.fn(),
  createIncidentFollowup: vi.fn(),
  getExecutionRun: vi.fn(),
  getIncidents: vi.fn(),
  acknowledgeIncidents: vi.fn(),
  getTaskReleaseOptions: vi.fn(),
  getIncidentTasks: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));

import { RunIncidentNotice, TaskIncidentNotices } from './RunIncidentNotice';

const RUN: AgentExecutionRun = {
  id: 'run-1',
  task_id: 'task-1',
  title: 'Worker-Umsetzung',
  model_name: 'claude',
  skill_used: 'none',
  status: 'SUCCESS',
  summary: '',
  steps: [],
  total_tokens: 0,
  total_duration_ms: 0,
  created_at: '2026-12-23T10:00:00Z',
  incidents: [
    {
      source: 'report',
      what: 'Heredoc hat README-Zeilen ausgeführt',
      command: 'docker exec kikokon-backend python manage.py seed_demo',
      affected: 'fremder Test-Container',
      assessment: 'gering',
    },
  ],
  has_open_incidents: true,
  incident_followup: { title: 'Zwischenfall aus TW-1 aufarbeiten', description: '## Anlass\nLauf run-1' },
};

const wrap = (ui: React.ReactNode) => render(<PrimeReactProvider>{ui}</PrimeReactProvider>);

describe('RunIncidentNotice', () => {
  beforeEach(() => vi.clearAllMocks());

  it('nennt gleiche Zwischenfälle einmal mit Anzahl', () => {
    const blocked = { source: 'guard' as const, what: 'Nicht freigegeben', command: 'npm sbom', affected: '', assessment: 'Gesperrt, nicht ausgeführt.' };
    wrap(<RunIncidentNotice run={{ ...RUN, incidents: [blocked, { ...blocked, command: 'npm ci' }, blocked, blocked] }} />);
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
    expect(screen.getAllByText('npm sbom')).toHaveLength(1);
    expect(screen.getByText('(3-mal)')).toBeInTheDocument();
  });

  it('zeigt eine deutliche Warnung mit Befehl und bestätigt den Zwischenfall', async () => {
    const acknowledged = { ...RUN, has_open_incidents: false, incidents_acknowledged_at: '2026-12-23T11:00:00Z', incidents_acknowledged_by: 'morgan' };
    apiMock.acknowledgeRunIncidents.mockResolvedValue(acknowledged);
    const onChanged = vi.fn();
    wrap(<RunIncidentNotice run={RUN} onChanged={onChanged} />);
    expect(screen.getByRole('alert')).toHaveTextContent('Zwischenfall im KI-Lauf');
    expect(screen.getByText('docker exec kikokon-backend python manage.py seed_demo')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Als gesehen bestätigen' }));
    await waitFor(() => expect(apiMock.acknowledgeRunIncidents).toHaveBeenCalledWith('run-1'));
    expect(onChanged).toHaveBeenCalledWith(acknowledged);
  });

  it('legt den Folgetask mit vorausgefülltem, editierbarem Titel an', async () => {
    apiMock.createIncidentFollowup.mockResolvedValue({ task_id: 't-2', task_key: 'TW-2', title: 'x' });
    apiMock.getExecutionRun.mockResolvedValue({ ...RUN, incident_followup_task_id: 't-2', incident_followup_task_key: 'TW-2', incident_followup: null });
    const onChanged = vi.fn();
    wrap(<RunIncidentNotice run={RUN} onChanged={onChanged} />);
    fireEvent.click(screen.getByRole('button', { name: 'Folgetask anlegen' }));
    const title = await screen.findByLabelText('Titel');
    expect(title).toHaveValue('Zwischenfall aus TW-1 aufarbeiten');
    expect(screen.getByLabelText('Beschreibung')).toHaveValue('## Anlass\nLauf run-1');
    fireEvent.change(title, { target: { value: 'Seed-Daten prüfen' } });
    fireEvent.click(screen.getByRole('checkbox', { name: /Prüfaufgabe/ }));
    const buttons = screen.getAllByRole('button', { name: 'Folgetask anlegen' });
    fireEvent.click(buttons[buttons.length - 1]);
    await waitFor(() =>
      expect(apiMock.createIncidentFollowup).toHaveBeenCalledWith('run-1', {
        title: 'Seed-Daten prüfen', description: '## Anlass\nLauf run-1', task_kind: 'PRUEFUNG',
      }),
    );
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(notifyMock.success).toHaveBeenCalledWith(expect.stringContaining('TW-2'));
  });

  it('zeigt einen bestätigten Zwischenfall ohne Warnung und ohne Bestätigungsknopf', () => {
    wrap(<RunIncidentNotice run={{ ...RUN, has_open_incidents: false, incidents_acknowledged_by: 'morgan', incidents_acknowledged_at: '2026-12-23T11:00:00Z' }} />);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Als gesehen bestätigen' })).not.toBeInTheDocument();
    expect(screen.getByText(/Bestätigt von morgan/)).toBeInTheDocument();
  });

  it('rendert nichts für einen Lauf ohne Zwischenfall', () => {
    const { container } = wrap(<RunIncidentNotice run={{ ...RUN, incidents: [], has_open_incidents: false }} />);
    const proven = { ...RUN.incidents![0], severity: 'leicht' as const, proof: 'sandbox' as const };
    const second = wrap(<RunIncidentNotice run={{ ...RUN, incidents: [proven] }} />);
    expect(second.container.textContent).toContain('scheiterten nur an der Sandbox');
    second.unmount();
    expect(container.querySelector('[data-testid="run-incident"]')).toBeNull();
  });

  it('bricht lange Pfade ohne Leerzeichen in allen vier Feldern und der Kopfzeile um', () => {
    const longPath =
      'frontend/src/components/sehr_langer_unterordner_ohne_leerzeichen/zwischenfall_anzeige_detailansicht.tsx';
    const longCommand = `npx vitest run ${longPath} --reporter=verbose`;
    wrap(
      <RunIncidentNotice
        run={{
          ...RUN,
          title: 'Worker-Umsetzung-sehr_langer_laufname_ohne_leerzeichen',
          incidents: [
            {
              source: 'report',
              what: `Pfad:${longPath}`,
              command: longCommand,
              affected: longPath,
              assessment: `Prüfen:${longPath}`,
            },
          ],
        }}
      />,
    );

    const notice = screen.getByTestId('run-incident');
    const header = screen.getByText(/Zwischenfall im KI-Lauf/).closest('div');
    expect(header).toHaveClass('flex-wrap');
    expect(header).toHaveStyle({ overflowWrap: 'anywhere' });

    const whatEl = screen.getByText(`Pfad:${longPath}`);
    const commandCode = screen.getByText(longCommand);
    const affectedEl = screen.getByText(`Betroffen: ${longPath}`);
    const assessmentEl = screen.getByText(`Einschätzung: Prüfen:${longPath}`);

    expect(notice).toHaveStyle({ overflowWrap: 'anywhere' });
    expect(whatEl).toHaveStyle({ overflowWrap: 'anywhere' });
    expect(commandCode).toHaveStyle({ overflowWrap: 'anywhere' });
    expect(commandCode.closest('div')).toHaveStyle({ overflowWrap: 'anywhere' });
    expect(affectedEl).toHaveStyle({ overflowWrap: 'anywhere' });
    expect(assessmentEl).toHaveStyle({ overflowWrap: 'anywhere' });
  });
});

describe('TaskIncidentNotices', () => {
  beforeEach(() => vi.clearAllMocks());

  it('zeigt auch gesehene Zwischenfälle und deren Schwere', async () => {
    apiMock.getIncidents.mockResolvedValue({ items: [
      RUN,
      { ...RUN, id: 'run-2', has_open_incidents: false, incidents: [{ ...RUN.incidents![0], severity: 'leicht' }] },
    ], total: 2 });
    wrap(<TaskIncidentNotices taskId="task-1" />);
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.getByText('schwer')).toBeInTheDocument();
    expect(screen.getByText('leicht')).toBeInTheDocument();
    expect(apiMock.getIncidents).toHaveBeenCalledWith(expect.objectContaining({ task_id: 'task-1' }));
  });

  it('bleibt leer ohne Zwischenfälle', async () => {
    apiMock.getIncidents.mockResolvedValue({ items: [], total: 0 });
    const { container } = wrap(<TaskIncidentNotices taskId="task-1" />);
    await waitFor(() => expect(apiMock.getIncidents).toHaveBeenCalled());
    expect(container.querySelector('[data-testid="task-incidents"]')).toBeNull();
  });
});

it('bestätigt die ausgewählten Läufe gemeinsam und lädt die offenen Zwischenfälle neu', async () => {
  apiMock.getTaskReleaseOptions.mockResolvedValue([]);
  apiMock.getIncidentTasks.mockResolvedValue([]);
  apiMock.getIncidents.mockResolvedValueOnce({ items: [RUN, { ...RUN, id: 'run-2' }], total: 2 })
    .mockResolvedValue({ items: [], total: 0 });
  apiMock.acknowledgeIncidents.mockResolvedValue({ acknowledged: 2 });
  wrap(<MemoryRouter><TaskIncidentNotices /></MemoryRouter>);
  fireEvent.click(await screen.findByLabelText('Lauf run-1 auswählen'));
  fireEvent.click(screen.getByLabelText('Lauf run-2 auswählen'));
  fireEvent.click(screen.getByRole('button', { name: 'Auswahl als gesehen bestätigen' }));
  await waitFor(() => expect(apiMock.acknowledgeIncidents).toHaveBeenCalledWith(['run-1', 'run-2']));
  await screen.findByText('Keine Zwischenfälle gefunden.');
  expect(apiMock.getIncidents).toHaveBeenLastCalledWith(expect.objectContaining({ open_only: true }));
});

it('zeigt in der Historie alle Zwischenfälle des Projekts, auch gesehene', async () => {
  apiMock.getTaskReleaseOptions.mockResolvedValue([]);
  apiMock.getIncidentTasks.mockResolvedValue([]);
  apiMock.getIncidents.mockResolvedValue({ items: [{ ...RUN, has_open_incidents: false }], total: 1 });
  wrap(<MemoryRouter><TaskIncidentNotices projectId="p-1" showAll /></MemoryRouter>);
  expect(await screen.findByText(/\(gesehen\)/)).toBeInTheDocument();
  expect(apiMock.getIncidents).toHaveBeenLastCalledWith(expect.objectContaining({ project_id: 'p-1', open_only: false }));
  expect(apiMock.getIncidentTasks).toHaveBeenLastCalledWith('p-1');
});
