import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { RoadmapDraftPanel } from './RoadmapDraftPanel';

const apiMock = vi.hoisted(() => ({
  getRoadmapDraft: vi.fn(),
  proposeRoadmapDraft: vi.fn(),
}));
vi.mock('../api/client', () => ({ api: apiMock }));

const draft = (overrides = {}) => ({
  files: { 'docs/ROADMAP.md': '# Roadmap\n\n- **Teams**\n', 'docs/ROADMAP.de.md': '# Roadmap\n\n- **Teams**\n' },
  ok: true,
  findings: [],
  counts: { now: 1, next: 1, later: 0, ideas: 0 },
  ...overrides,
});

describe('RoadmapDraftPanel (TW-510)', () => {
  beforeEach(() => vi.clearAllMocks());

  it('verlangt ein aktives Projekt', () => {
    render(<RoadmapDraftPanel projectId={null} />);
    expect(screen.getByText(/aktives Projekt wählen/)).toBeInTheDocument();
  });

  it('zeigt den Entwurf und schlägt ihn als Pull-Request vor', async () => {
    apiMock.getRoadmapDraft.mockResolvedValue(draft());
    apiMock.proposeRoadmapDraft.mockResolvedValue({ branch: 'roadmap-entwurf-1', number: 7, url: 'https://example.org/pr/7' });
    render(<RoadmapDraftPanel projectId="p1" projectName="Kokon" />);
    fireEvent.click(screen.getByRole('button', { name: 'Roadmap-Entwurf erzeugen' }));
    expect(await screen.findByText(/Filter ohne Treffer – Jetzt: 1, Als Nächstes: 1/)).toBeInTheDocument();
    expect(apiMock.getRoadmapDraft).toHaveBeenCalledWith('p1');
    fireEvent.click(screen.getByRole('button', { name: 'Als Pull-Request vorschlagen' }));
    await waitFor(() => expect(apiMock.proposeRoadmapDraft).toHaveBeenCalledWith('p1'));
    expect(await screen.findByText(/#7/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Als Pull-Request vorschlagen' })).toBeDisabled();
  });

  it('bietet bei Filter-Treffern keinen Pull-Request an', async () => {
    apiMock.getRoadmapDraft.mockResolvedValue(
      draft({
        ok: false,
        findings: [{ line: 3, column: 5, match: '10.0.0.5', reason: 'Private IP-Adresse', source: 'Thread TH-1', text: 'x' }],
      })
    );
    render(<RoadmapDraftPanel projectId="p1" />);
    fireEvent.click(screen.getByRole('button', { name: 'Roadmap-Entwurf erzeugen' }));
    expect(await screen.findByTestId('roadmap-draft-findings')).toHaveTextContent('Private IP-Adresse');
    expect(screen.queryByRole('button', { name: 'Als Pull-Request vorschlagen' })).toBeNull();
  });
});
