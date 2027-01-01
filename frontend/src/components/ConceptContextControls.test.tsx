import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { Concept } from '../types';

const apiMock = vi.hoisted(() => ({
  getApplications: vi.fn(),
  setConceptRelated: vi.fn(),
  verifyConceptOpenPoints: vi.fn(),
}));
vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({
  useNotify: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }),
}));

import { ConceptContextControls } from './ConceptContextControls';

const concept = {
  id: 'c1',
  related_application_ids: [],
  open_check_points: ['Ob ein Smart Meter hängt.', 'Wie die Home-App angesteuert wird.'],
} as unknown as Concept;

describe('ConceptContextControls', () => {
  it('startet den Prüfauftrag für die offenen Punkte', async () => {
    apiMock.getApplications.mockResolvedValue([{ id: 'a1', name: 'Heizungs-App', git_url: '' }]);
    const running = { ...concept, job: { status: 'RUNNING', kind: 'verify' } } as Concept;
    apiMock.verifyConceptOpenPoints.mockResolvedValue(running);
    const onConcept = vi.fn();
    render(
      <PrimeReactProvider>
        <ConceptContextControls concept={concept} working={false} onConcept={onConcept} />
      </PrimeReactProvider>,
    );
    fireEvent.click(screen.getByRole('button', { name: /Offene Prüfpunkte prüfen \(2\)/ }));
    await waitFor(() => expect(apiMock.verifyConceptOpenPoints).toHaveBeenCalledWith('c1'));
    expect(onConcept).toHaveBeenCalledWith(running);
  });

  it('zeigt keinen Prüfknopf ohne offene Punkte', () => {
    apiMock.getApplications.mockResolvedValue([]);
    render(
      <PrimeReactProvider>
        <ConceptContextControls concept={{ ...concept, open_check_points: [] }} working={false} onConcept={vi.fn()} />
      </PrimeReactProvider>,
    );
    expect(screen.queryByRole('button', { name: /Offene Prüfpunkte/ })).toBeNull();
  });

  it('zeigt, was von den verwandten Repos in der letzten Runde mitging', () => {
    apiMock.getApplications.mockResolvedValue([]);
    const related_repos = [
      { name: 'Portal', status: 'ok', reason: '', files: ['db/schema.sql'] },
      { name: 'Archiv', status: 'cut', reason: '', files: ['a.java', 'b.java'] },
      { name: 'Alt', status: 'unreadable', reason: 'HTTP 404', files: [] },
    ];
    render(
      <PrimeReactProvider>
        <ConceptContextControls
          concept={{ ...concept, job: { status: 'DONE', related_repos } } as Concept}
          working={false}
          onConcept={vi.fn()}
        />
      </PrimeReactProvider>,
    );
    expect(screen.getByText('Letzte Runde, Portal: Dateibaum und 1 Datei mitgegeben')).toBeInTheDocument();
    expect(screen.getByText(/Archiv: gekürzt mitgegeben \(2 Dateien\)/)).toBeInTheDocument();
    expect(screen.getByText(/Alt: nicht lesbar: HTTP 404/)).toBeInTheDocument();
  });

  it('nennt den Grund, wenn die letzte Runde ohne das Projekt-Repo lief', () => {
    apiMock.getApplications.mockResolvedValue([]);
    const job = { status: 'DONE', repo_unavailable: 'Worker konnte das Repo nicht klonen: Ziel nicht freigegeben.' };
    render(
      <PrimeReactProvider>
        <ConceptContextControls concept={{ ...concept, job } as Concept} working={false} onConcept={vi.fn()} />
      </PrimeReactProvider>,
    );
    expect(screen.getByText(/Letzte Runde ohne das Projekt-Repo beantwortet.*Ziel nicht freigegeben/)).toBeInTheDocument();
  });
});
