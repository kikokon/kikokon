import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { Task, UrgentChangePreview } from '../types';

const apiMock = vi.hoisted(() => ({
  previewUrgentChange: vi.fn(), applyUrgentChange: vi.fn(),
  previewApplicationUrgentChange: vi.fn(), applyApplicationUrgentChange: vi.fn(),
}));
vi.mock('../api/client', () => ({ api: apiMock }));
// Das Dropdown von PrimeReact ist in jsdom schwer zu bedienen: ein schlichtes select genügt für den Ablauf
vi.mock('primereact/dropdown', () => ({
  Dropdown: ({ value, options, onChange, 'aria-label': label }: { value: string; options: Array<{ label: string; value: string }>; onChange: (e: { value: string }) => void; 'aria-label'?: string }) => (
    <select aria-label={label} value={value} onChange={(e) => onChange({ value: e.target.value })}>
      <option value="">–</option>
      {options.map((o) => (
        <option key={o.value} value={o.value}>
          {o.label}
        </option>
      ))}
    </select>
  ),
}));

import { UrgentChangePanel } from './UrgentChangePanel';

const row = (key: string, title: string, on_main = false) => ({ task_id: key, task_key: key, title, status: 'TODO', pr_number: null, on_main });

const PREVIEW: UrgentChangePreview = {
  release_id: 'rel-a',
  release_version: '1.5.0',
  task: row('TW-9', 'Dringender Fix'),
  recommendation: 'CUT',
  reason: '1 Task(s) von 1.5.0 liegen schon auf main. Der Zieltermin von 1.5.0 ist fix (20.12.2026).',
  target_date_fixed: true,
  advance: { moving: [row('TW-9', 'Dringender Fix')], waiting: [row('TW-2', 'Offener PR')], to_sync: [row('TW-2', 'Offener PR')], note: '1.5.0 rückt nach hinten.' },
  cut: { a1: [row('TW-1', 'Gemergt', true), row('TW-9', 'Dringender Fix')], a2: [row('TW-2', 'Offener PR')], to_sync: [row('TW-2', 'Offener PR')], note: 'A1 behält das Gemergte.' },
  shifted_releases: [{ release_id: 'rel-b', version: '1.6.0', order: 2 }],
};

const TASKS = [
  { id: 't9', task_key: 'TW-9', title: 'Dringender Fix', status: 'TODO' },
  { id: 't1', task_key: 'TW-1', title: 'Gemergt', status: 'REVIEW', forgejo_pr_merged: true },
  { id: 't0', task_key: 'TW-0', title: 'Erledigt', status: 'CLOSED' },
] as unknown as Task[];

function renderPanel(status = 'PLANNED', applicationContext = false) {
  const onFeedback = vi.fn();
  const onChanged = vi.fn();
  render(
    <PrimeReactProvider>
      <UrgentChangePanel projectId={applicationContext ? undefined : 'p1'} applicationId={applicationContext ? 'a1' : undefined} release={{ id: 'rel-a', version: '1.5.0', status: status as never }} tasks={TASKS} onFeedback={onFeedback} onChanged={onChanged} />
    </PrimeReactProvider>,
  );
  return { onFeedback, onChanged };
}

describe('UrgentChangePanel (TW-124)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.previewUrgentChange.mockResolvedValue(PREVIEW);
  });

  it('bietet nur offene Tasks an und zeigt die Vorschau mit Empfehlung, ohne etwas zu ändern', async () => {
    renderPanel();
    const select = screen.getByLabelText('Dringender Task');
    expect(within(select).getByText('TW-9 · Dringender Fix')).toBeInTheDocument();
    expect(within(select).queryByText('TW-1 · Gemergt')).not.toBeInTheDocument();
    expect(within(select).queryByText('TW-0 · Erledigt')).not.toBeInTheDocument();

    fireEvent.change(select, { target: { value: 't9' } });
    fireEvent.click(screen.getByRole('button', { name: 'Vorschau' }));
    await waitFor(() => expect(apiMock.previewUrgentChange).toHaveBeenCalledWith('p1', 'rel-a', 't9'));

    expect(await screen.findByText('Empfehlung: Schnitt.')).toBeInTheDocument();
    const cut = screen.getByTestId('urgent-CUT');
    expect(within(cut).getByText('empfohlen')).toBeInTheDocument();
    expect(cut).toHaveTextContent('Bleibt in 1.5.0 (A1): TW-1, TW-9');
    expect(cut).toHaveTextContent('Wandert ins neue Release (A2): TW-2');
    expect(cut).toHaveTextContent('Danach mit main abgleichen: TW-2');
    expect(screen.getByTestId('urgent-ADVANCE')).toHaveTextContent('Wartet in 1.5.0: TW-2');
    expect(screen.getByText('Rückt eine Stelle nach hinten: 1.6.0')).toBeInTheDocument();
    expect(apiMock.applyUrgentChange).not.toHaveBeenCalled();
  });

  it('führt den Schnitt erst nach Bestätigung aus und meldet das Ergebnis', async () => {
    apiMock.applyUrgentChange.mockResolvedValue({ action: 'CUT', new_release_id: 'rel-a2', new_version: '1.5.1', release_order: 1, new_order: 2 });
    const { onFeedback, onChanged } = renderPanel();
    fireEvent.change(screen.getByLabelText('Dringender Task'), { target: { value: 't9' } });
    fireEvent.click(screen.getByRole('button', { name: 'Vorschau' }));

    fireEvent.click(await screen.findByRole('button', { name: 'Schnitt …' }));
    expect(apiMock.applyUrgentChange).not.toHaveBeenCalled();
    fireEvent.change(await screen.findByLabelText(/Version des neuen Release/), { target: { value: '1.5.1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Jetzt schneiden' }));

    await waitFor(() => expect(apiMock.applyUrgentChange).toHaveBeenCalledWith('p1', 'rel-a', { task_id: 't9', action: 'CUT', version: '1.5.1' }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(onFeedback).toHaveBeenCalledWith(expect.stringContaining('der Rest liegt in 1.5.1'));
  });

  it('zieht vor, wenn der PO sich dafür entscheidet, und zeigt Serverfehler an', async () => {
    apiMock.applyUrgentChange.mockRejectedValue(new Error('Die Version 1.6.0 gibt es bereits.'));
    const { onChanged } = renderPanel();
    fireEvent.change(screen.getByLabelText('Dringender Task'), { target: { value: 't9' } });
    fireEvent.click(screen.getByRole('button', { name: 'Vorschau' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Vorziehen …' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Jetzt vorziehen' }));

    await waitFor(() => expect(apiMock.applyUrgentChange).toHaveBeenCalledWith('p1', 'rel-a', { task_id: 't9', action: 'ADVANCE', version: '' }));
    expect(await screen.findByText('Die Version 1.6.0 gibt es bereits.')).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('erscheint nicht an einem ausgerollten Release', () => {
    renderPanel('DEPLOYED_PROD');
    expect(screen.queryByTestId('urgent-change')).not.toBeInTheDocument();
  });

  it('verwendet im Anwendungskontext Vorschau und Bestätigung der Anwendung', async () => {
    apiMock.previewApplicationUrgentChange.mockResolvedValue(PREVIEW);
    apiMock.applyApplicationUrgentChange.mockResolvedValue({ new_version: '1.4.1' });
    const { onChanged } = renderPanel('PLANNED', true);
    fireEvent.change(screen.getByLabelText('Dringender Task'), { target: { value: 't9' } });
    fireEvent.click(screen.getByRole('button', { name: 'Vorschau' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Vorziehen …' }));
    expect(apiMock.previewApplicationUrgentChange).toHaveBeenCalledWith('a1', 'rel-a', 't9');
    expect(apiMock.applyApplicationUrgentChange).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: 'Jetzt vorziehen' }));
    await waitFor(() => expect(apiMock.applyApplicationUrgentChange).toHaveBeenCalledWith('a1', 'rel-a', { task_id: 't9', action: 'ADVANCE', version: '' }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledOnce());
    expect(apiMock.previewUrgentChange).not.toHaveBeenCalled();
    expect(apiMock.applyUrgentChange).not.toHaveBeenCalled();
  });
});
