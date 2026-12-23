import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { Concept } from '../types';

const navigateMock = vi.hoisted(() => vi.fn());
vi.mock('react-router-dom', () => ({ useNavigate: () => navigateMock }));

import { ConceptPlanTasks, conceptTag } from './ConceptPlanTasks';

const concept = {
  thread_key: 'TH-30',
  plan_tasks: [
    { id: 't1', task_key: 'TW-140', title: 'Spike Stages', status: 'DONE', plan_key: 'A1', plan_step: 1, thread_key: 'TH-31', waiting_for: [] },
    { id: 't2', task_key: 'TW-141', title: 'Release-Gate', status: 'TODO', plan_key: 'B1', plan_step: 2, thread_key: 'TH-32', waiting_for: ['TW-139'] },
  ],
} as unknown as Concept;

describe('ConceptPlanTasks', () => {
  it('zeigt Tasks in Reihenfolge mit Vorgängern und filtert per Konzept-Tag', () => {
    expect(conceptTag('TH-30')).toBe('konzept-th30');
    render(
      <PrimeReactProvider>
        <ConceptPlanTasks concept={concept} />
      </PrimeReactProvider>,
    );
    expect(screen.getByText('Umsetzungsreihenfolge (1/2 erledigt)')).toBeTruthy();
    expect(screen.getByText('#2 B1')).toBeTruthy();
    expect(screen.getByText('wartet auf TW-139')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Alle Tasks anzeigen/ }));
    expect(navigateMock).toHaveBeenCalledWith('/tasks?tag=konzept-th30');
    fireEvent.click(screen.getByText(/TW-141 · Release-Gate/));
    expect(navigateMock).toHaveBeenCalledWith('/tasks?task=t2');
  });
});
