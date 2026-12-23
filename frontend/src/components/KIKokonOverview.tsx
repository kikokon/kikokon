import { KIKOKON_FLOW_CODE, KIKOKON_FLOW_LEGEND } from '../utils/kikokonFlow';
import { MermaidDiagram } from './MermaidDiagram';

/**
 * Überblick „So arbeitet KIKokon“: von der Idee bis zum Betrieb, mit den Stellen, an denen ein Mensch
 * entscheidet, den Leitplanken und dem Kontext, aus dem die KI arbeitet.
 */
export function KIKokonOverview() {
  return (
    <div className="flex flex-column gap-3 text-sm" data-testid="kikokon-overview">
      <p className="m-0 text-700">
        Vier Phasen führen von der Idee bis zum Betrieb. Die KI analysiert, schlägt vor und setzt um; an jeder Weiche
        entscheidet ein Mensch. Darunter stehen die Leitplanken, die in jeder Phase gelten, und der Kontext, aus dem die KI arbeitet.
      </p>
      <MermaidDiagram code={KIKOKON_FLOW_CODE} ariaLabel="So arbeitet KIKokon" />
      <div className="flex flex-wrap gap-3 text-xs" aria-label="Legende">
        {KIKOKON_FLOW_LEGEND.map((entry) => (
          <span key={entry.label} className="flex align-items-center gap-1">
            <span
              style={{
                width: '0.9rem',
                height: '0.9rem',
                background: entry.fill,
                border: `2px ${entry.dashed ? 'dashed' : 'solid'} ${entry.stroke}`,
                borderRadius: 3,
              }}
            />
            {entry.label}
          </span>
        ))}
      </div>
      <p className="m-0 text-700">
        Der Kreis schließt sich im Betrieb: Eine Störung oder ein neuer Wunsch kommt als Ticket zurück in den Service Desk;
        was nicht warten kann, läuft als Hotfix-Release auf dem Stand, der auf Prod ist. Wie ein einzelner Task durch die
        Status läuft, zeigt der Abschnitt darunter.
      </p>
    </div>
  );
}
