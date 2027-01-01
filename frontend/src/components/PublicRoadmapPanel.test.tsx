import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { PublicRoadmapPanel } from './PublicRoadmapPanel';
import { RoadmapPreviewPanel } from './RoadmapPreviewPanel';

const apiMock = vi.hoisted(() => ({
  getPublicFields: vi.fn(),
  savePublicFields: vi.fn(),
  startPublicTextSuggestion: vi.fn(),
  discardPublicTextSuggestion: vi.fn(),
  getRoadmapPreview: vi.fn(),
}));
vi.mock('../api/client', () => ({ api: apiMock }));

const role = vi.hoisted(() => ({ value: 'PRODUCT_OWNER' }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({ currentUser: { username: 'u', display_name: 'U', role: role.value } }),
}));

const none = { status: 'NONE', title: '', summary: '', error: '', findings: [] };
const state = (overrides = {}) => ({
  enabled: true,
  application_name: 'Kokon',
  is_public: false,
  public_title: '',
  public_summary: '',
  suggestion: none,
  ...overrides,
});

describe('PublicRoadmapPanel (TW-479)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    role.value = 'PRODUCT_OWNER';
  });

  it('erscheint nicht, wenn die Anwendung nicht freigegeben ist', async () => {
    apiMock.getPublicFields.mockResolvedValue(state({ enabled: false }));
    const { container } = render(<PublicRoadmapPanel kind="task" id="t1" />);
    await waitFor(() => expect(apiMock.getPublicFields).toHaveBeenCalledWith('task', 't1'));
    expect(container).toBeEmptyDOMElement();
  });

  it('übernimmt den KI-Vorschlag erst auf Klick und speichert die Freigabe', async () => {
    apiMock.getPublicFields.mockResolvedValue(
      state({ suggestion: { ...none, status: 'DONE', title: 'Schnellere Suche', summary: 'Die Suche ist schneller.' } })
    );
    apiMock.savePublicFields.mockImplementation(async (_k, _i, data) => state({ ...data }));
    render(<PublicRoadmapPanel kind="release" id="r1" />);
    expect(await screen.findByTestId('public-suggestion')).toHaveTextContent('Die Suche ist schneller.');
    const summary = screen.getByLabelText('Öffentliche Kurzbeschreibung (1–3 Sätze)') as HTMLTextAreaElement;
    expect(summary.value).toBe('');
    fireEvent.click(screen.getByRole('button', { name: 'Übernehmen' }));
    expect(summary.value).toBe('Die Suche ist schneller.');
    fireEvent.click(screen.getByLabelText('Öffentlich (Text geprüft und freigegeben)'));
    fireEvent.click(screen.getByRole('button', { name: 'Öffentlichen Text speichern' }));
    await waitFor(() =>
      expect(apiMock.savePublicFields).toHaveBeenCalledWith('release', 'r1', {
        is_public: true,
        public_title: 'Schnellere Suche',
        public_summary: 'Die Suche ist schneller.',
      })
    );
    expect(await screen.findByText('Gespeichert.')).toBeInTheDocument();
  });

  it('startet den Vorschlag und zeigt Filter-Fehler beim Speichern inline', async () => {
    apiMock.getPublicFields.mockResolvedValue(state());
    apiMock.startPublicTextSuggestion.mockResolvedValue({ ...none, status: 'RUNNING' });
    apiMock.savePublicFields.mockRejectedValue(new Error('Der Text enthält interne Angaben – Sperrwort „Kunde“'));
    render(<PublicRoadmapPanel kind="task" id="t1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Öffentlichen Text vorschlagen' }));
    expect(await screen.findByText('Die KI formuliert einen Vorschlag …')).toBeInTheDocument();
    expect(apiMock.startPublicTextSuggestion).toHaveBeenCalledWith('task', 't1');
    fireEvent.click(screen.getByRole('button', { name: 'Öffentlichen Text speichern' }));
    expect(await screen.findByText(/Sperrwort „Kunde“/)).toBeInTheDocument();
  });

  it('zeigt Entwicklern die Felder nur lesend', async () => {
    role.value = 'DEVELOPER';
    apiMock.getPublicFields.mockResolvedValue(state({ is_public: true, public_summary: 'Text.' }));
    render(<PublicRoadmapPanel kind="task" id="t1" />);
    expect(await screen.findByLabelText('Öffentliche Kurzbeschreibung (1–3 Sätze)')).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Öffentlichen Text vorschlagen' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Öffentlichen Text speichern' })).not.toBeInTheDocument();
  });
});

describe('RoadmapPreviewPanel (TW-479)', () => {
  beforeEach(() => vi.clearAllMocks());

  it('zeigt die Vorschau und bei Treffern die Stelle ohne Download', async () => {
    apiMock.getRoadmapPreview.mockResolvedValue({
      markdown: '# Roadmap\n\n- **Suche**: über 10.0.0.1\n',
      ok: false,
      findings: [{ line: 3, column: 18, match: '10.0.0.1', reason: 'Private IP-Adresse', source: 'Task TW-1', text: '- **Suche**: über 10.0.0.1' }],
      release_count: 0,
      task_count: 1,
    });
    render(<RoadmapPreviewPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Vorschau erzeugen' }));
    expect(await screen.findByTestId('roadmap-findings')).toHaveTextContent(
      'Zeile 3, Spalte 18 (Task TW-1): Private IP-Adresse „10.0.0.1“'
    );
    expect(screen.queryByRole('button', { name: 'ROADMAP.md herunterladen' })).not.toBeInTheDocument();
  });

  it('bietet ohne Treffer den Download an', async () => {
    apiMock.getRoadmapPreview.mockResolvedValue({ markdown: '# Roadmap\n', ok: true, findings: [], release_count: 1, task_count: 2 });
    render(<RoadmapPreviewPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Vorschau erzeugen' }));
    expect(await screen.findByText('Filter ohne Treffer: 1 Release(s), 2 Task(s).')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'ROADMAP.md herunterladen' })).toBeInTheDocument();
  });
});
