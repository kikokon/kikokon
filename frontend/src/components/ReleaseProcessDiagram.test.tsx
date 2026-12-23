import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ReleaseProcessDiagram } from './ReleaseProcessDiagram';

const seen = vi.hoisted(() => ({ props: null as any }));
vi.mock('./MermaidDiagram', () => ({
  MermaidDiagram: (props: any) => {
    seen.props = props;
    return <pre data-testid="diagram">{props.code}</pre>;
  },
}));

const apiMock = vi.hoisted(() => ({
  getReleaseDiagramSuggestion: vi.fn(),
  startReleaseDiagramSuggestion: vi.fn(),
  discardReleaseDiagramSuggestion: vi.fn(),
  getApplicationReleaseDiagramSuggestion: vi.fn(),
  startApplicationReleaseDiagramSuggestion: vi.fn(),
  discardApplicationReleaseDiagramSuggestion: vi.fn(),
}));
vi.mock('../api/client', () => ({ api: apiMock }));

const tasks = [
  { id: 't12', task_key: 'TW-12', task_number: 12, title: 'Datenmodell', status: 'CLOSED', release_id: 'r1', links: [{ link_type: 'BLOCKS', direction: 'OUTGOING', related_task_id: 't13' }] },
  { id: 't13', task_key: 'TW-13', task_number: 13, title: 'Filter', status: 'IN_PROGRESS', release_id: 'r1', links: [] },
  { id: 't20', task_key: 'TW-20', task_number: 20, title: 'Anderes Release', status: 'TODO', release_id: 'r2', links: [] },
] as any;
const release = (process_diagram = '') => ({ id: 'r1', version: '1.0.0', title: 'Board', process_diagram });

describe('ReleaseProcessDiagram (TW-111)', () => {
  beforeEach(() => vi.clearAllMocks());

  it('zeigt ohne gespeicherten Text das automatische Diagramm der Tasks dieses Releases', () => {
    const onOpenTask = vi.fn();
    render(<ReleaseProcessDiagram release={release()} tasks={tasks} onSave={vi.fn()} onOpenTask={onOpenTask} />);
    const code = screen.getByTestId('diagram').textContent || '';
    expect(code).toContain('TW12["TW-12: Datenmodell"]');
    expect(code).toContain('TW12 --> TW13');
    expect(code).not.toContain('TW20');
    expect(screen.getByText(/Automatisch aus den Tasks dieses Releases/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Zurück zur automatischen Fassung' })).not.toBeInTheDocument();
    expect(seen.props.nodes.TW13.fill).toBe('#dbeafe');
    seen.props.nodes.TW13.onClick();
    expect(onOpenTask).toHaveBeenCalledWith(tasks[1]);
  });

  it('lässt den Text bearbeiten, zeigt die Vorschau beim Tippen und speichert', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    render(<ReleaseProcessDiagram release={release()} tasks={tasks} onSave={onSave} />);
    fireEvent.click(screen.getByRole('button', { name: 'Als Text bearbeiten' }));
    const field = screen.getByLabelText('Diagrammtext (Mermaid)') as HTMLTextAreaElement;
    expect(field.value).toContain('TW12 --> TW13'); // Ausgangspunkt ist die automatische Fassung
    const own = 'flowchart LR\n  START(["Antrag"]) --> TW12\n  TW12 --> TW13';
    fireEvent.change(field, { target: { value: `  ${own}  ` } });
    expect(screen.getByTestId('diagram').textContent).toContain('START');
    fireEvent.click(screen.getByRole('button', { name: 'Diagramm speichern' }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith(own));
  });

  it('übernimmt nach neuer Task-Zuordnung die aktuelle automatische Fassung in den Editor', () => {
    const onSave = vi.fn();
    const { rerender } = render(<ReleaseProcessDiagram release={release()} tasks={tasks} onSave={onSave} />);
    const updated = tasks.map((task: any) => task.id === 't20' ? { ...task, release_id: 'r1' } : task);
    rerender(<ReleaseProcessDiagram release={release()} tasks={updated} onSave={onSave} />);
    fireEvent.click(screen.getByRole('button', { name: 'Als Text bearbeiten' }));
    expect((screen.getByLabelText('Diagrammtext (Mermaid)') as HTMLTextAreaElement).value).toContain('TW20["TW-20: Anderes Release"]');
  });

  it('zeigt eine gespeicherte Fassung und kehrt auf Wunsch zur automatischen zurück', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    render(<ReleaseProcessDiagram release={release('flowchart LR\n  TW13 --> ABNAHME{"Abnahme?"}')} tasks={tasks} onSave={onSave} />);
    expect(screen.getByTestId('diagram').textContent).toContain('ABNAHME');
    expect(screen.getByText(/Eigene Fassung/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Zurück zur automatischen Fassung' }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith(''));
  });

  it('speichert keinen leeren oder zu langen Text', () => {
    render(<ReleaseProcessDiagram release={release()} tasks={tasks} onSave={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Als Text bearbeiten' }));
    const field = screen.getByLabelText('Diagrammtext (Mermaid)');
    fireEvent.change(field, { target: { value: '   ' } });
    expect(screen.getByRole('button', { name: 'Diagramm speichern' })).toBeDisabled();
    fireEvent.change(field, { target: { value: 'x'.repeat(20001) } });
    expect(screen.getByRole('button', { name: 'Diagramm speichern' })).toBeDisabled();
  });
  describe('Vorschlag der KI', () => {
    const NONE = { status: 'NONE', code: '', error: '', explanation: '' };
    const RUNNING = { ...NONE, status: 'RUNNING', task_count: 2, phase: 'LAEUFT' };
    const DONE = { ...NONE, status: 'DONE', code: 'flowchart LR\n  START --> TW12["Modell"]\n  TW12 --> TW13', explanation: 'Erst das Modell.', model: 'worker-claude-cli' };
    const diagrams = () => screen.getAllByTestId('diagram').map((el) => el.textContent || '');

    beforeEach(() => {
      apiMock.getReleaseDiagramSuggestion.mockResolvedValue(NONE);
      apiMock.discardReleaseDiagramSuggestion.mockResolvedValue(NONE);
      apiMock.getApplicationReleaseDiagramSuggestion.mockResolvedValue(NONE);
      apiMock.discardApplicationReleaseDiagramSuggestion.mockResolvedValue(NONE);
    });

    it('bietet den Knopf nur mit Projekt an und fragt ohne Projekt nichts ab', () => {
      render(<ReleaseProcessDiagram release={release()} tasks={tasks} onSave={vi.fn()} />);
      expect(screen.queryByRole('button', { name: 'Von der KI vorschlagen lassen' })).not.toBeInTheDocument();
      expect(apiMock.getReleaseDiagramSuggestion).not.toHaveBeenCalled();
    });

    it('startet den Lauf, fragt nach und zeigt den Vorschlag neben dem aktuellen Stand – übernommen ist damit nichts', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        const onSave = vi.fn();
        apiMock.startReleaseDiagramSuggestion.mockResolvedValue(RUNNING);
        render(<ReleaseProcessDiagram release={release()} tasks={tasks} onSave={onSave} projectId="p1" />);
        await waitFor(() => expect(apiMock.getReleaseDiagramSuggestion).toHaveBeenCalledWith('p1', 'r1'));
        fireEvent.click(screen.getByRole('button', { name: 'Von der KI vorschlagen lassen' }));
        expect(await screen.findByText(/Die KI entwirft ein Diagramm aus 2 Tasks/)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'KI arbeitet am Vorschlag …' })).toBeDisabled();
        expect(diagrams()).toHaveLength(1);

        apiMock.getReleaseDiagramSuggestion.mockResolvedValue(DONE);
        await act(async () => {
          await vi.advanceTimersByTimeAsync(4100);
        });
        expect(await screen.findByText(/Vorschlag der KI \(worker-claude-cli\) – noch nicht übernommen/)).toBeInTheDocument();
        const [current, proposed] = diagrams();
        expect(current).toContain('TW12 --> TW13');
        expect(current).not.toContain('START');
        expect(proposed).toContain('START --> TW12');
        expect(screen.getByText('Erst das Modell.')).toBeInTheDocument();
        expect(onSave).not.toHaveBeenCalled();
        // Die Abfrage hört auf, sobald der Vorschlag da ist
        const calls = apiMock.getReleaseDiagramSuggestion.mock.calls.length;
        await act(async () => {
          await vi.advanceTimersByTimeAsync(9000);
        });
        expect(apiMock.getReleaseDiagramSuggestion.mock.calls.length).toBe(calls);
      } finally {
        vi.useRealTimers();
      }
    });

    it('übernimmt den Vorschlag erst auf Knopfdruck und räumt ihn danach weg', async () => {
      apiMock.getReleaseDiagramSuggestion.mockResolvedValue(DONE);
      const onSave = vi.fn().mockResolvedValue(true);
      render(<ReleaseProcessDiagram release={release()} tasks={tasks} onSave={onSave} projectId="p1" />);
      fireEvent.click(await screen.findByRole('button', { name: 'Vorschlag übernehmen' }));
      await waitFor(() => expect(onSave).toHaveBeenCalledWith(DONE.code));
      await waitFor(() => expect(apiMock.discardReleaseDiagramSuggestion).toHaveBeenCalledWith('p1', 'r1'));
      await waitFor(() => expect(screen.queryByTestId('diagram-suggestion')).not.toBeInTheDocument());
    });

    it('behält den Vorschlag, wenn das Speichern scheitert', async () => {
      apiMock.getReleaseDiagramSuggestion.mockResolvedValue(DONE);
      const onSave = vi.fn().mockResolvedValue(false);
      render(<ReleaseProcessDiagram release={release()} tasks={tasks} onSave={onSave} projectId="p1" />);
      fireEvent.click(await screen.findByRole('button', { name: 'Vorschlag übernehmen' }));
      await waitFor(() => expect(onSave).toHaveBeenCalled());
      expect(apiMock.discardReleaseDiagramSuggestion).not.toHaveBeenCalled();
      expect(screen.getByTestId('diagram-suggestion')).toBeInTheDocument();
    });

    it('verwirft den Vorschlag, ohne etwas zu speichern, oder gibt ihn in den Texteditor', async () => {
      apiMock.getReleaseDiagramSuggestion.mockResolvedValue(DONE);
      const onSave = vi.fn();
      render(<ReleaseProcessDiagram release={release()} tasks={tasks} onSave={onSave} projectId="p1" />);
      fireEvent.click(await screen.findByRole('button', { name: 'Als Text weiterbearbeiten' }));
      expect((screen.getByLabelText('Diagrammtext (Mermaid)') as HTMLTextAreaElement).value).toBe(DONE.code);
      fireEvent.click(screen.getByRole('button', { name: 'Abbrechen' }));
      fireEvent.click(await screen.findByRole('button', { name: 'Verwerfen' }));
      await waitFor(() => expect(apiMock.discardReleaseDiagramSuggestion).toHaveBeenCalled());
      await waitFor(() => expect(diagrams()).toHaveLength(1));
      expect(onSave).not.toHaveBeenCalled();
    });

    it('zeigt einen gescheiterten Lauf mit Grund und lässt es erneut versuchen', async () => {
      apiMock.getReleaseDiagramSuggestion.mockResolvedValue({ ...NONE, status: 'FAILED', error: 'Die Antwort der KI enthält kein Flussdiagramm (flowchart).' });
      apiMock.startReleaseDiagramSuggestion.mockRejectedValue({ detail: 'Kein Profil für Analyse.' });
      render(<ReleaseProcessDiagram release={release()} tasks={tasks} onSave={vi.fn()} projectId="p1" />);
      expect(await screen.findByText(/Kein Vorschlag: Die Antwort der KI enthält kein Flussdiagramm/)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Erneut versuchen' }));
      expect(await screen.findByText('Kein Profil für Analyse.')).toBeInTheDocument();
    });

    it('verwendet im Anwendungskontext die Vorschlags-Endpunkte der Anwendung', async () => {
      apiMock.getApplicationReleaseDiagramSuggestion.mockResolvedValue(DONE);
      apiMock.startApplicationReleaseDiagramSuggestion.mockResolvedValue(RUNNING);
      const onSave = vi.fn().mockResolvedValue(true);
      render(<ReleaseProcessDiagram release={release()} tasks={tasks} onSave={onSave} applicationId="a1" />);
      await waitFor(() => expect(apiMock.getApplicationReleaseDiagramSuggestion).toHaveBeenCalledWith('a1', 'r1'));
      fireEvent.click(await screen.findByRole('button', { name: 'Vorschlag übernehmen' }));
      await waitFor(() => expect(onSave).toHaveBeenCalledWith(DONE.code));
      await waitFor(() => expect(apiMock.discardApplicationReleaseDiagramSuggestion).toHaveBeenCalledWith('a1', 'r1'));
      const suggestBtn = screen.getByRole('button', { name: 'Von der KI vorschlagen lassen' });
      await waitFor(() => expect(suggestBtn).toBeEnabled());
      fireEvent.click(suggestBtn);
      await waitFor(() => expect(apiMock.startApplicationReleaseDiagramSuggestion).toHaveBeenCalledWith('a1', 'r1'));
      expect(apiMock.getReleaseDiagramSuggestion).not.toHaveBeenCalled();
      expect(apiMock.startReleaseDiagramSuggestion).not.toHaveBeenCalled();
      expect(apiMock.discardReleaseDiagramSuggestion).not.toHaveBeenCalled();
    });
  });
});
