import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const seen = vi.hoisted(() => ({ props: null as any }));
vi.mock('./MermaidDiagram', () => ({
  MermaidDiagram: (props: any) => {
    seen.props = props;
    return <pre data-testid="diagram">{props.code}</pre>;
  },
}));

import { KIKokonOverview } from './KIKokonOverview';
import { KIKOKON_FLOW_CODE } from '../utils/kikokonFlow';

describe('KIKokonOverview', () => {
  it('zeigt die vier Phasen, Leitplanken, Kontext und die Legende', () => {
    render(<KIKokonOverview />);
    const code = screen.getByTestId('diagram').textContent || '';
    expect(code).toBe(KIKOKON_FLOW_CODE);
    for (const phase of ['1 · Idee und Anliegen', '2 · Schärfen und Planen', '3 · Umsetzen und Prüfen', '4 · Ausliefern und Betreiben', 'Leitplanken', 'Kontext']) {
      expect(code).toContain(phase);
    }
    expect(seen.props.ariaLabel).toBe('So arbeitet KIKokon');
    for (const label of ['Ein Mensch entscheidet', 'Die KI arbeitet', 'Regel', 'Kontext']) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
  });

  it('der Diagrammtext kommt ohne Klick-Aktionen, Direktiven und HTML aus', () => {
    expect(KIKOKON_FLOW_CODE).not.toMatch(/^\s*click\b/m);
    expect(KIKOKON_FLOW_CODE).not.toContain('%%');
    expect(KIKOKON_FLOW_CODE).not.toMatch(/<[a-z!/]/i);
  });
});
