import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { AgentExecutionRun } from '../types';

const apiMock = vi.hoisted(() => ({
  acknowledgeRunIncidents: vi.fn(),
  createIncidentFollowup: vi.fn(),
  getExecutionRun: vi.fn(),
  getExecutionRuns: vi.fn(),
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
    const buttons = screen.getAllByRole('button', { name: 'Folgetask anlegen' });
    fireEvent.click(buttons[buttons.length - 1]);
    await waitFor(() =>
      expect(apiMock.createIncidentFollowup).toHaveBeenCalledWith('run-1', { title: 'Seed-Daten prüfen', description: '## Anlass\nLauf run-1' }),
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
    expect(container.querySelector('[data-testid="run-incident"]')).toBeNull();
  });
});

describe('TaskIncidentNotices', () => {
  beforeEach(() => vi.clearAllMocks());

  it('lädt nur Läufe mit offenen Zwischenfällen des Tasks', async () => {
    apiMock.getExecutionRuns.mockResolvedValue([RUN]);
    wrap(<TaskIncidentNotices taskId="task-1" />);
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(apiMock.getExecutionRuns).toHaveBeenCalledWith({ task_id: 'task-1', open_incidents: true });
  });

  it('bleibt leer ohne Zwischenfälle', async () => {
    apiMock.getExecutionRuns.mockResolvedValue([]);
    const { container } = wrap(<TaskIncidentNotices taskId="task-1" />);
    await waitFor(() => expect(apiMock.getExecutionRuns).toHaveBeenCalled());
    expect(container.querySelector('[data-testid="task-incidents"]')).toBeNull();
  });
});
