import { beforeAll, describe, expect, it } from 'vitest';
import { decorateNodes, findNodeElement, renderMermaid, sanitizeSvg } from './MermaidDiagram';
import { TASK_FLOW_CODE, TASK_FLOW_STEPS } from '../utils/taskFlow';
import { buildReleaseDiagram, nodeMetaForTasks } from '../utils/releaseDiagram';
import { buildApplicationMap, nodeMetaForApplications } from '../utils/applicationMap';
import { KIKOKON_FLOW_CODE } from '../utils/kikokonFlow';

// jsdom misst keine Schrift. Mit festen Maßen zeichnet die echte Bibliothek trotzdem ein vollständiges SVG,
// an dem sich prüfen lässt, ob unsere Knoten-Zuordnung zur ausgelieferten Version passt.
beforeAll(() => {
  const proto = (window as any).SVGElement.prototype;
  proto.getBBox = () => ({ x: 0, y: 0, width: 120, height: 24 });
  proto.getComputedTextLength = () => 120;
  proto.getTotalLength = () => 100;
  proto.getPointAtLength = () => ({ x: 0, y: 0 });
});

describe('MermaidDiagram mit der echten Bibliothek', () => {
  it('zeichnet den Task-Ablauf und findet jeden Schritt als Knoten wieder', async () => {
    const svg = await renderMermaid('tw-test-flow', TASK_FLOW_CODE);
    const host = document.createElement('div');
    host.innerHTML = svg;
    expect(host.querySelector('svg')).not.toBeNull();
    for (const step of TASK_FLOW_STEPS) {
      expect(findNodeElement(host, step.id), step.id).not.toBeNull();
    }
    expect(findNodeElement(host, 'BLOCKIERT')).not.toBeNull();
    // Lange Beschriftungen bricht die Bibliothek um; geprüft wird deshalb wortweise
    for (const word of ['Bereit', 'Schärfung', 'Freigabe', 'Geschlossen']) expect(host.textContent, word).toContain(word);
    expect(svg).not.toContain('foreignObject');
  }, 60000);

  it('färbt Knoten und macht sie anklickbar, ohne dass der Diagrammtext etwas ausführen kann', async () => {
    const code = 'flowchart LR\n  TW12["Filter"] --> TW13["Suche"]';
    const svg = await renderMermaid('tw-test-nodes', code);
    const host = document.createElement('div');
    host.innerHTML = svg;
    let clicked = 0;
    decorateNodes(host, { TW12: { fill: 'rgb(1, 2, 3)', title: 'offen', onClick: () => { clicked += 1; } } });
    const node = findNodeElement(host, 'TW12')!;
    expect(node.getAttribute('role')).toBe('link');
    expect((node.querySelector('rect, polygon, path') as SVGElement).style.fill).toBe('rgb(1, 2, 3)');
    node.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    expect(clicked).toBe(1);
  }, 60000);

  it('filtert das fertige SVG: Skripte, Ereignis-Attribute und eingebettetes HTML fallen heraus', async () => {
    const dirty =
      '<svg xmlns="http://www.w3.org/2000/svg"><style>.a{fill:red}</style><script>alert(1)</script>' +
      '<g class="node" id="x-flowchart-TW1-0" onclick="alert(2)"><rect width="10" height="10" onload="alert(3)"/>' +
      '<foreignObject><img src="x" onerror="alert(4)"/></foreignObject><a href="javascript:alert(5)"><text>TW-1</text></a></g></svg>';
    const clean = await sanitizeSvg(dirty);
    expect(clean).not.toMatch(/<script|onclick|onload|onerror|foreignObject|javascript:/i);
    expect(clean).toContain('id="x-flowchart-TW1-0"');
    expect(clean).toContain('<style>');
    expect(clean).toContain('TW-1');
  });

  it('zeichnet das automatische Release-Diagramm samt Blocker aus einem anderen Release (TW-111)', async () => {
    const tasks = [
      { id: 'a', task_key: 'TW-12', task_number: 12, title: 'Datenmodell (Kern): Teil 1/2 & Rest', status: 'CLOSED', release_id: 'r1', links: [{ link_type: 'BLOCKS', direction: 'OUTGOING', related_task_id: 'b' }] },
      { id: 'b', task_key: 'TW-13', task_number: 13, title: 'Filter', status: 'IN_PROGRESS', release_id: 'r1', links: [{ link_type: 'BLOCKS', direction: 'INCOMING', related_task_id: 'c' }] },
      { id: 'c', task_key: 'TW-7', task_number: 7, title: 'Vorarbeit', status: 'TODO', release_id: 'r0', links: [] },
    ] as any;
    const code = buildReleaseDiagram(tasks.slice(0, 2), tasks);
    const svg = await renderMermaid('tw-test-release', code);
    const host = document.createElement('div');
    host.innerHTML = svg;
    decorateNodes(host, nodeMetaForTasks(code, tasks));
    for (const id of ['TW12', 'TW13', 'TW7']) expect(findNodeElement(host, id), id).not.toBeNull();
    expect(findNodeElement(host, 'TW1')).toBeNull(); // TW1 ist nicht TW12
    expect((findNodeElement(host, 'TW13')!.querySelector('rect, polygon, path') as SVGElement).style.fill).toBe('rgb(219, 234, 254)');
    expect(host.textContent).toContain('Datenmodell');
  }, 60000);

  it('zeichnet die Abhängigkeitskarte: bestätigte und vorgeschlagene Pfeile, Namen mit Sonderzeichen', async () => {
    const app = (id: string, name: string, criticality: string) => ({ id, name, criticality, service_type: 'APPLICATION', lifecycle_status: 'IN_OPERATION' }) as any;
    const apps = [app('shop', 'Shop "Neu" (v2) & Co.', 'CRITICAL'), app('idp', 'Keycloak [IdP]', 'HIGH'), ...Array.from({ length: 10 }, (_, i) => app(`d${i}`, `Dienst ${i}`, 'LOW'))];
    const deps = [
      { source_id: 'shop', target_id: 'idp', kind: 'AUTHENTICATES_VIA', status: 'CONFIRMED', embedded_version: '' },
      { source_id: 'shop', target_id: 'd9', kind: 'EMBEDS', status: 'PROPOSED', embedded_version: '2.1' },
      ...Array.from({ length: 9 }, (_, i) => ({ source_id: `d${i}`, target_id: `d${i + 1}`, kind: 'USES', status: 'CONFIRMED', embedded_version: '' })),
    ] as any;
    const map = buildApplicationMap(apps, deps, { includeProposed: true });
    const svg = await renderMermaid('tw-test-appmap', map.code);
    const host = document.createElement('div');
    host.innerHTML = svg;
    decorateNodes(host, nodeMetaForApplications(map, apps, { focusId: 'shop' }));
    // Zwölf Knoten: APP1 darf nicht mit APP10 bis APP12 verwechselt werden
    for (const id of Object.values(map.nodeIds)) expect(findNodeElement(host, id), id).not.toBeNull();
    const shop = findNodeElement(host, map.nodeIds.shop)!;
    expect(shop.textContent).toContain('Shop');
    expect((shop.querySelector('rect, polygon, path') as SVGElement).style.fill).toBe('rgb(254, 226, 226)');
    expect(findNodeElement(host, map.nodeIds.d0)).not.toBe(findNodeElement(host, map.nodeIds.d9));
    expect(host.textContent).toContain('authentifiziert');
    expect(host.textContent).toContain('2.1');
  }, 60000);

  it('zeichnet den Überblick „So arbeitet KIKokon“', async () => {
    const svg = await renderMermaid('tw-test-overview', KIKOKON_FLOW_CODE);
    const host = document.createElement('div');
    host.innerHTML = svg;
    for (const id of ['Q1', 'K4', 'F1', 'M6', 'R4', 'L1', 'X4']) expect(findNodeElement(host, id), id).not.toBeNull();
    for (const text of ['Idee und Anliegen', 'Ausliefern und Betreiben', 'Leitplanken', 'Human-in-the-Loop', 'Hotfix-Release']) {
      expect(host.textContent, text).toContain(text);
    }
  }, 60000);

  it('meldet fehlerhaften Diagrammtext als Fehler', async () => {
    await expect(renderMermaid('tw-test-bad', 'flowchart LR\n  A[ --> ')).rejects.toBeTruthy();
  }, 60000);
});
