import type { Application, ApplicationDependency } from '../types';
import { criticalityLabel, dependencyKindLabel, lifecycleLabel, serviceTypeLabel } from './applications';
import type { DiagramNodeMeta } from '../components/MermaidDiagram';

/**
 * Abhängigkeitskarte der Anwendungen: baut aus Katalog und Abhängigkeiten den Diagrammtext (Mermaid).
 * Ein Pfeil zeigt von der Anwendung, die etwas braucht, zu der, die es liefert.
 */

type MapApplication = Pick<Application, 'id' | 'name' | 'service_type' | 'criticality' | 'lifecycle_status'>;
type MapDependency = Pick<ApplicationDependency, 'source_id' | 'target_id' | 'kind' | 'status' | 'embedded_version'>;

export interface ApplicationMapOptions {
  /** Auch vorgeschlagene, noch nicht bestätigte Abhängigkeiten zeigen (gestrichelt) */
  includeProposed?: boolean;
  /** Anwendungen ohne jede Abhängigkeit mitzeichnen */
  includeUnconnected?: boolean;
  /** Nur diese Anwendung mit allem, was sie braucht, und allem, was von ihr abhängt */
  focusId?: string;
}

export interface ApplicationMap {
  code: string;
  /** Knoten-ID im Diagramm je Anwendung */
  nodeIds: Record<string, string>;
  applicationCount: number;
  dependencyCount: number;
  /** Zu viele Pfeile für ein lesbares Bild – die Seite rät dann zum Mittelpunkt */
  tooLarge: boolean;
}

/** Ab so vielen Pfeilen wird das Bild unlesbar (und Mermaid bricht bei 500 ab). */
export const MAP_EDGE_LIMIT = 300;

/** Farben nach Kritikalität: Je wichtiger die Anwendung, desto kräftiger der Rahmen. */
export const CRITICALITY_STYLE: Record<string, { fill: string; stroke: string }> = {
  CRITICAL: { fill: '#fee2e2', stroke: '#b91c1c' },
  HIGH: { fill: '#ffedd5', stroke: '#c2410c' },
  MEDIUM: { fill: '#fef9c3', stroke: '#a16207' },
  LOW: { fill: '#f1f5f9', stroke: '#64748b' },
};

export const MAP_LEGEND = (['CRITICAL', 'HIGH', 'MEDIUM', 'LOW'] as const).map((key) => ({
  label: criticalityLabel(key),
  ...CRITICALITY_STYLE[key],
}));

function label(text: string): string {
  const clean = (text || '').replace(/["`<>{}[\]|#;()]/g, ' ').replace(/\s+/g, ' ').trim();
  return clean.length > 48 ? `${clean.slice(0, 45)}…` : clean;
}

/** Alles, was von `start` aus über `edges` erreichbar ist (ohne `start` selbst zu verlieren). */
function reach(start: string, edges: Map<string, string[]>): Set<string> {
  const seen = new Set([start]);
  const queue = [start];
  while (queue.length) {
    for (const next of edges.get(queue.pop() as string) || []) {
      if (!seen.has(next)) {
        seen.add(next);
        queue.push(next);
      }
    }
  }
  return seen;
}

export function buildApplicationMap(
  applications: MapApplication[],
  dependencies: MapDependency[],
  options: ApplicationMapOptions = {},
): ApplicationMap {
  const sorted = [...applications].sort((a, b) => a.name.localeCompare(b.name, 'de'));
  const known = new Set(sorted.map((a) => a.id));
  let deps = dependencies.filter(
    (d) =>
      known.has(d.source_id) &&
      known.has(d.target_id) &&
      (d.status === 'CONFIRMED' || (d.status === 'PROPOSED' && options.includeProposed)),
  );

  let visible: Set<string>;
  if (options.focusId && known.has(options.focusId)) {
    const down = new Map<string, string[]>();
    const up = new Map<string, string[]>();
    for (const d of deps) {
      down.set(d.source_id, [...(down.get(d.source_id) || []), d.target_id]);
      up.set(d.target_id, [...(up.get(d.target_id) || []), d.source_id]);
    }
    const needs = reach(options.focusId, down);
    const neededBy = reach(options.focusId, up);
    visible = new Set([...needs, ...neededBy]);
    // Nur Pfeile entlang der beiden Ketten – nicht quer zwischen Vorgängern und Nachfolgern
    deps = deps.filter(
      (d) => (needs.has(d.source_id) && needs.has(d.target_id)) || (neededBy.has(d.source_id) && neededBy.has(d.target_id)),
    );
  } else if (options.includeUnconnected) {
    visible = known;
  } else {
    visible = new Set(deps.flatMap((d) => [d.source_id, d.target_id]));
  }

  const shown = sorted.filter((a) => visible.has(a.id));
  const nodeIds: Record<string, string> = {};
  shown.forEach((app, index) => {
    nodeIds[app.id] = `APP${index + 1}`;
  });

  const lines = ['flowchart LR'];
  for (const app of shown) {
    lines.push(`  ${nodeIds[app.id]}["${label(app.name) || 'Ohne Namen'}"]`);
  }
  for (const d of deps) {
    const text = label(`${dependencyKindLabel(d.kind)}${d.embedded_version ? ` ${d.embedded_version}` : ''}${d.status === 'PROPOSED' ? ' ?' : ''}`);
    const arrow = d.status === 'PROPOSED' ? `-. "${text}" .->` : `-- "${text}" -->`;
    lines.push(`  ${nodeIds[d.source_id]} ${arrow} ${nodeIds[d.target_id]}`);
  }
  return {
    code: lines.join('\n'),
    nodeIds,
    applicationCount: shown.length,
    dependencyCount: deps.length,
    tooLarge: deps.length > MAP_EDGE_LIMIT,
  };
}

/** Farbe, Hinweistext und Klick je Knoten. */
export function nodeMetaForApplications(
  map: ApplicationMap,
  applications: MapApplication[],
  options: { focusId?: string; onOpen?: (applicationId: string) => void } = {},
): Record<string, DiagramNodeMeta> {
  const meta: Record<string, DiagramNodeMeta> = {};
  for (const app of applications) {
    const nodeId = map.nodeIds[app.id];
    if (!nodeId) continue;
    const style = CRITICALITY_STYLE[app.criticality] ?? CRITICALITY_STYLE.LOW;
    meta[nodeId] = {
      fill: style.fill,
      stroke: style.stroke,
      strokeWidth: app.id === options.focusId ? 4 : 2,
      title: `${app.name} – ${serviceTypeLabel(app.service_type)}, ${lifecycleLabel(app.lifecycle_status)}, Kritikalität ${criticalityLabel(app.criticality)}`,
      onClick: options.onOpen ? () => options.onOpen?.(app.id) : undefined,
    };
  }
  return meta;
}
