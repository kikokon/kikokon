import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { Concept } from '../types';

const apiMock = vi.hoisted(() => ({ searchConceptFiles: vi.fn(), setConceptContextPaths: vi.fn() }));
const notify = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notify }));

import { ConceptFilePicker, ConceptFilesRead } from './ConceptFilePicker';

const concept = { id: 'c1', context_paths: ['docs/betrieb.md'] } as unknown as Concept;

function renderPicker(c: Concept = concept, onConcept = vi.fn()) {
  render(
    <PrimeReactProvider>
      <ConceptFilePicker concept={c} working={false} onConcept={onConcept} />
    </PrimeReactProvider>,
  );
  return onConcept;
}

const search = (text: string) => {
  const input = screen.getByRole('combobox');
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: text } });
};

describe('ConceptFilePicker', () => {
  beforeEach(() => vi.clearAllMocks());

  it('sucht einen Ordner und speichert ihn zur bisherigen Auswahl dazu', async () => {
    apiMock.searchConceptFiles.mockResolvedValue({ items: ['deploy/waechter/'], message: '' });
    const saved = { ...concept, context_paths: ['docs/betrieb.md', 'deploy/waechter/'] };
    apiMock.setConceptContextPaths.mockResolvedValue(saved);
    const onConcept = renderPicker();
    expect(screen.getByText('docs/betrieb.md')).toBeInTheDocument();
    search('wächter');
    fireEvent.click(await screen.findByText('deploy/waechter/'));
    await waitFor(() =>
      expect(apiMock.setConceptContextPaths).toHaveBeenCalledWith('c1', ['docs/betrieb.md', 'deploy/waechter/']),
    );
    expect(apiMock.searchConceptFiles).toHaveBeenCalledWith('c1', 'wächter');
    await waitFor(() => expect(onConcept).toHaveBeenCalledWith(saved));
  });

  it('zeigt den Grund, wenn keine Dateiliste da ist', async () => {
    apiMock.searchConceptFiles.mockResolvedValue({ items: [], message: 'Dateiliste nicht abrufbar' });
    renderPicker();
    search('metrics');
    expect(await screen.findByText('Dateiliste nicht abrufbar')).toBeInTheDocument();
  });

  it('nimmt höchstens acht Einträge an', async () => {
    apiMock.searchConceptFiles.mockResolvedValue({ items: ['neu.md'], message: '' });
    renderPicker({ ...concept, context_paths: Array.from({ length: 8 }, (_, i) => `docs/${i}.md`) } as Concept);
    search('neu');
    fireEvent.click(await screen.findByText('neu.md'));
    await waitFor(() => expect(notify.warn).toHaveBeenCalled());
    expect(apiMock.setConceptContextPaths).not.toHaveBeenCalled();
  });
});

describe('ConceptFilesRead', () => {
  it('zeigt gelesene, gekürzte und nicht gelesene Dateien der letzten Runde', () => {
    render(
      <ConceptFilesRead
        job={{
          status: 'DONE',
          repo_files: [{ path: 'docs/betrieb.md', cut: false }, { path: 'backend/metrics.py', cut: true }],
          repo_missing: ['docs/alt.md'],
          repo_requested: ['backend/metrics.py', 'tafel'],
        }}
      />,
    );
    expect(screen.getByText('Letzte Runde: 2 Dateien aus dem Projekt-Repo gelesen')).toBeInTheDocument();
    expect(screen.getByText('Von der KI nachgefordert: backend/metrics.py, tafel')).toBeInTheDocument();
    expect(screen.getByText('docs/betrieb.md')).toBeInTheDocument();
    expect(screen.getByText('backend/metrics.py (nur der Anfang)')).toBeInTheDocument();
    expect(screen.getByText('docs/alt.md (gewählt, aber nicht gelesen)')).toBeInTheDocument();
  });

  it('zeigt nichts ohne Repo-Dateien', () => {
    const { container } = render(<ConceptFilesRead job={{ status: 'DONE' }} />);
    expect(container).toBeEmptyDOMElement();
  });
});
