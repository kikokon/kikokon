import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { TaskFlowView } from './TaskFlowView';

const seen = vi.hoisted(() => ({ props: null as any }));
vi.mock('./MermaidDiagram', () => ({
  MermaidDiagram: (props: any) => {
    seen.props = props;
    return <div data-testid="diagram">{props.ariaLabel}</div>;
  },
}));

describe('TaskFlowView (TW-100)', () => {
  it('zeigt ohne Task die allgemeine Übersicht mit allen Schritten', () => {
    render(<TaskFlowView />);
    expect(screen.getByTestId('diagram')).toHaveTextContent('Ablauf eines Tasks in KIKokon');
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(screen.getByText('Schärfung:')).toBeInTheDocument();
    expect(screen.getAllByText(/entscheidet immer der PO/).length).toBeGreaterThan(0);
    expect(seen.props.nodes.BEREIT.fill).toBeUndefined();
  });

  it('markiert am Task den aktuellen Schritt und sagt, worauf er wartet', () => {
    render(
      <TaskFlowView
        task={{ task_key: 'TW-150', title: 'Filter', status: 'IN_PROGRESS', is_paused: false, has_active_ai_run: false, has_ai_result: true, links: [], release_version: 'DRAFT-2' } as any}
      />,
    );
    const status = screen.getByRole('status');
    expect(status).toHaveTextContent('TW-150 steht bei: KI fertig, wartet auf Freigabe');
    expect(status).toHaveTextContent('Darauf wartet er:');
    expect(status).toHaveTextContent('Davor: KI-Umsetzung läuft. Danach: Freigegeben (Pull-Request).');
    expect(seen.props.nodes.KIFERTIG).toMatchObject({ fill: '#fde68a', strokeWidth: 3 });
    expect(seen.props.nodes.KIFERTIG.title).toMatch(/^Hier steht der Task\./);
    expect(seen.props.nodes.BEREIT.fill).toBeUndefined();
  });
});
