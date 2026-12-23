import type { Task } from '../types';
import type { DiagramNodeMeta } from '../components/MermaidDiagram';

type DiagramTask = Pick<Task, 'id' | 'task_key' | 'task_number' | 'title' | 'status' | 'links' | 'release_id'>;

const STATUS_LABEL: Record<string, string> = {
  TODO: 'Bereit', REFINEMENT: 'Schärfung', IN_PROGRESS: 'In Arbeit', REVIEW: 'Review / Test', APPROVED: 'Freigegeben (PR)',
  BLOCKED: 'Blockiert', DONE: 'Erledigt', CLOSED: 'Geschlossen', WONT_DO: 'Verworfen',
};

/** Farben je Status: offen grau, in Arbeit blau, in Prüfung gelb, erledigt grün, blockiert rot. */
export const STATUS_STYLE: Record<string, { fill: string; stroke: string; group: string }> = {
  TODO: { fill: '#f1f5f9', stroke: '#64748b', group: 'offen' },
  REFINEMENT: { fill: '#ede9fe', stroke: '#7c3aed', group: 'in Schärfung' },
  IN_PROGRESS: { fill: '#dbeafe', stroke: '#2563eb', group: 'in Arbeit' },
  APPROVED: { fill: '#fef3c7', stroke: '#b45309', group: 'in Prüfung' },
  REVIEW: { fill: '#fef3c7', stroke: '#b45309', group: 'in Prüfung' },
  DONE: { fill: '#dcfce7', stroke: '#15803d', group: 'erledigt' },
  CLOSED: { fill: '#dcfce7', stroke: '#15803d', group: 'erledigt' },
  BLOCKED: { fill: '#fee2e2', stroke: '#b91c1c', group: 'blockiert' },
  WONT_DO: { fill: '#e5e7eb', stroke: '#6b7280', group: 'verworfen' },
};

export const DIAGRAM_LEGEND = [
  { label: 'offen', ...STATUS_STYLE.TODO },
  { label: 'in Schärfung', ...STATUS_STYLE.REFINEMENT },
  { label: 'in Arbeit', ...STATUS_STYLE.IN_PROGRESS },
  { label: 'in Prüfung', ...STATUS_STYLE.REVIEW },
  { label: 'erledigt', ...STATUS_STYLE.DONE },
  { label: 'blockiert', ...STATUS_STYLE.BLOCKED },
];

/** Knoten-ID eines Tasks im Diagrammtext: `TW12` für TW-12 (ein Bindestrich wäre dort ein Pfeil). */
export function nodeIdForTask(task: Pick<Task, 'task_key' | 'task_number'>): string {
  const number = task.task_number ?? Number((task.task_key || '').replace(/\D/g, ''));
  return number ? `TW${number}` : '';
}

/** Beschriftung ohne Zeichen, die im Diagrammtext eine Bedeutung haben. */
function label(text: string): string {
  const clean = (text || '').replace(/["`<>{}[\]|#;]/g, ' ').replace(/\s+/g, ' ').trim();
  return clean.length > 60 ? `${clean.slice(0, 57)}…` : clean;
}

/**
 * Das automatische Diagramm eines Releases: jeder Task ein Knoten, jede Abhängigkeit („blockiert“) ein Pfeil.
 * Blocker aus anderen Releases erscheinen gestrichelt angebunden, damit man sieht, worauf das Release wartet.
 */
export function buildReleaseDiagram(releaseTasks: DiagramTask[], allTasks: DiagramTask[]): string {
  const inRelease = new Map(releaseTasks.map((t) => [t.id, t]));
  const byId = new Map(allTasks.map((t) => [t.id, t]));
  const lines = ['flowchart LR'];
  const outside = new Map<string, DiagramTask>();
  const edges = new Set<string>();

  for (const task of [...releaseTasks].sort((a, b) => (a.task_number ?? 0) - (b.task_number ?? 0))) {
    const id = nodeIdForTask(task);
    if (!id) continue;
    lines.push(`  ${id}["${task.task_key || id}: ${label(task.title)}"]`);
    for (const link of task.links ?? []) {
      if (link.link_type !== 'BLOCKS') continue;
      const other = byId.get(link.related_task_id);
      if (!other) continue;
      const otherId = nodeIdForTask(other);
      if (!otherId) continue;
      const external = !inRelease.has(other.id);
      if (external) outside.set(other.id, other);
      const [from, to] = link.direction === 'OUTGOING' ? [id, otherId] : [otherId, id];
      edges.add(`  ${from} ${external ? '-.->' : '-->'} ${to}`);
    }
  }
  for (const task of outside.values()) {
    lines.push(`  ${nodeIdForTask(task)}(["${task.task_key}: ${label(task.title)} (anderes Release)"])`);
  }
  lines.push(...[...edges].sort());
  if (lines.length === 1) lines.push('  LEER["Diesem Release sind noch keine Tasks zugeordnet"]');
  return lines.join('\n');
}

/** Alle Task-Knoten, die im Diagrammtext vorkommen (auch in einem von Hand geschriebenen). */
export function diagramTaskNodeIds(code: string): string[] {
  return [...new Set((code.match(/\bTW\d+\b/g) ?? []))];
}

/** Was KIKokon über die Knoten weiß: Farbe nach Status, Hinweis, Sprung zum Task. */
export function nodeMetaForTasks(code: string, allTasks: DiagramTask[], onOpen?: (task: DiagramTask) => void): Record<string, DiagramNodeMeta> {
  const byNode = new Map(allTasks.map((t) => [nodeIdForTask(t), t]));
  const meta: Record<string, DiagramNodeMeta> = {};
  for (const nodeId of diagramTaskNodeIds(code)) {
    const task = byNode.get(nodeId);
    if (!task) {
      meta[nodeId] = { fill: '#ffffff', stroke: '#b91c1c', title: `${nodeId.replace('TW', 'TW-')}: Diesen Task gibt es nicht (mehr).` };
      continue;
    }
    const style = STATUS_STYLE[task.status] ?? STATUS_STYLE.TODO;
    meta[nodeId] = {
      fill: style.fill,
      stroke: style.stroke,
      strokeWidth: 2,
      title: `${task.task_key}: ${task.title} – ${STATUS_LABEL[task.status] ?? task.status}`,
      onClick: onOpen ? () => onOpen(task) : undefined,
    };
  }
  return meta;
}
