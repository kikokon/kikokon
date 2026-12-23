import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { Message } from 'primereact/message';
import { diagramFileName, downloadBlob, exportableSvg, fitScale, naturalSize, stepZoom, svgToPng } from '../utils/diagramView';

/** Was KIKokon über einen Knoten weiß: Farbe, Hinweis, Klick. Schlüssel ist die Knoten-ID im Diagrammtext. */
export interface DiagramNodeMeta {
  fill?: string;
  stroke?: string;
  strokeWidth?: number;
  title?: string;
  onClick?: () => void;
}

interface Props {
  /** Diagramm als Mermaid-Text (z. B. `flowchart LR`). */
  code: string;
  nodes?: Record<string, DiagramNodeMeta>;
  ariaLabel: string;
  className?: string;
  /** Großansicht im Dialog: mehr Höhe, kein weiterer „Vollbild“-Knopf */
  fullscreen?: boolean;
}

/** Ab so vielen Pixeln Bewegung gilt ein Mausklick als Ziehen (und löst keinen Klick auf einen Knoten aus) */
const DRAG_THRESHOLD_PX = 5;

const RENDER_TIMEOUT_MS = 15000;

/** Zeichnet den Text; getrennt gehalten, damit Tests die Bibliothek nicht laden müssen. */
export async function renderMermaid(id: string, code: string): Promise<string> {
  // Erst beim ersten Diagramm laden: Die Bibliothek ist groß und soll den Start der Seite nicht bremsen
  const mermaid = (await import('mermaid')).default;
  mermaid.initialize({
    startOnLoad: false,
    // strict: kein HTML und keine Skripte aus dem Diagrammtext; Klicks hängt KIKokon selbst an
    securityLevel: 'strict',
    theme: 'neutral',
    // Beschriftungen als SVG-Text, nicht als eingebettetes HTML (das der Filter unten ohnehin entfernt).
    // In dieser Version zählt die Angabe auf oberster Ebene; die unter „flowchart“ bleibt für ältere Fassungen.
    htmlLabels: false,
    flowchart: { htmlLabels: false, curve: 'basis' },
    // Fehler als Ausnahme melden statt ein Fehlerbild zu zeichnen; die Meldung zeigt KIKokon selbst
    suppressErrorRendering: true,
  });
  // Erst prüfen, dann zeichnen: Ein Schreibfehler im Diagrammtext wird so sofort gemeldet
  await mermaid.parse(code);
  const drawn = mermaid.render(id, code).then((result) => result.svg);
  const timeout = new Promise<never>((_, reject) =>
    window.setTimeout(() => reject(new Error('Zeitüberschreitung beim Zeichnen.')), RENDER_TIMEOUT_MS),
  );
  return sanitizeSvg(await Promise.race([drawn, timeout]));
}

/**
 * Zweite Sicherung neben dem strict-Modus: Das fertige SVG wird gefiltert, bevor es in die Seite kommt.
 * Skripte, Ereignis-Attribute und eingebettetes HTML fallen heraus.
 */
export async function sanitizeSvg(svg: string): Promise<string> {
  const DOMPurify = (await import('dompurify')).default;
  return DOMPurify.sanitize(svg, {
    USE_PROFILES: { svg: true, svgFilters: true },
    ADD_TAGS: ['style'],
    FORBID_TAGS: ['foreignObject', 'script'],
  });
}

/** Sucht das SVG-Element eines Knotens. Mermaid vergibt IDs wie `<Diagramm>-flowchart-TW12-0`. */
export function findNodeElement(root: ParentNode, nodeId: string): SVGGElement | null {
  const safe = nodeId.replace(/[^A-Za-z0-9_]/g, '');
  if (!safe) return null;
  // Der Bindestrich nach der ID trennt TW1 sauber von TW12
  return root.querySelector<SVGGElement>(`g.node[id*="flowchart-${safe}-"]`);
}

export function decorateNodes(root: ParentNode, nodes: Record<string, DiagramNodeMeta>): Array<() => void> {
  const cleanups: Array<() => void> = [];
  for (const [nodeId, meta] of Object.entries(nodes)) {
    const el = findNodeElement(root, nodeId);
    if (!el) continue;
    const shape = el.querySelector<SVGElement>('rect, polygon, circle, ellipse, path');
    if (shape) {
      if (meta.fill) shape.style.fill = meta.fill;
      if (meta.stroke) shape.style.stroke = meta.stroke;
      if (meta.strokeWidth) shape.style.strokeWidth = `${meta.strokeWidth}px`;
    }
    if (meta.title) {
      const title = document.createElementNS('http://www.w3.org/2000/svg', 'title');
      title.textContent = meta.title;
      el.prepend(title);
    }
    if (meta.onClick) {
      const run = meta.onClick;
      const onKey = (e: Event) => {
        const key = (e as KeyboardEvent).key;
        if (key === 'Enter' || key === ' ') {
          e.preventDefault();
          run();
        }
      };
      el.style.cursor = 'pointer';
      el.setAttribute('tabindex', '0');
      el.setAttribute('role', 'link');
      el.addEventListener('click', run);
      el.addEventListener('keydown', onKey);
      cleanups.push(() => {
        el.removeEventListener('click', run);
        el.removeEventListener('keydown', onKey);
      });
    }
  }
  return cleanups;
}

/**
 * Diagramm aus Mermaid-Text, automatisch angeordnet. KIKokon färbt Knoten und macht sie anklickbar;
 * der Diagrammtext selbst kann nichts ausführen.
 *
 * Ansicht: an die Breite eingepasst (nie kleiner als lesbar, dann scrollbar), Zoom über Knöpfe oder
 * Strg+Mausrad, Verschieben durch Ziehen, Großansicht im Dialog, Speichern als PNG oder SVG.
 */
export function MermaidDiagram({ code, nodes, ariaLabel, className, fullscreen = false }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const id = `tw-diagram-${useId().replace(/[^a-zA-Z0-9]/g, '')}`;
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  /** null = an die Breite einpassen; sonst fester Maßstab (1 = Originalgröße) */
  const [zoom, setZoom] = useState<number | null>(null);
  const [shownScale, setShownScale] = useState(1);
  const [drawn, setDrawn] = useState(0);
  const [expanded, setExpanded] = useState(false);
  const [exportError, setExportError] = useState('');
  const [exporting, setExporting] = useState(false);
  const zoomRef = useRef(zoom);
  zoomRef.current = zoom;
  const scaleRef = useRef(1);
  const latestNodes = useRef(nodes);
  latestNodes.current = nodes;
  // Nur neu zeichnen, wenn sich Text oder Knotenangaben wirklich ändern
  const nodesKey = JSON.stringify(
    Object.entries(nodes ?? {}).map(([k, m]) => [k, m.fill, m.stroke, m.strokeWidth, m.title, Boolean(m.onClick)]),
  );

  /** Setzt die Breite des SVG nach dem gewählten Maßstab; verschoben wird über das Scrollen des Rahmens. */
  const applyScale = useCallback(() => {
    const target = host.current;
    const svgEl = target?.querySelector('svg') as SVGSVGElement | null;
    const size = naturalSize(svgEl);
    if (!target || !svgEl || !size) return;
    const scale = zoomRef.current ?? fitScale(target.clientWidth, size.width);
    svgEl.style.maxWidth = 'none';
    svgEl.style.width = `${Math.round(size.width * scale)}px`;
    svgEl.style.height = 'auto';
    scaleRef.current = scale;
    setShownScale(scale);
  }, []);

  useEffect(() => {
    let cancelled = false;
    let cleanups: Array<() => void> = [];
    const target = host.current;
    if (!target) return undefined;
    setLoading(true);
    setError('');
    renderMermaid(id, code)
      .then((svg) => {
        if (cancelled) return;
        target.innerHTML = svg;
        const svgEl = target.querySelector('svg');
        if (svgEl) {
          svgEl.setAttribute('role', 'img');
          svgEl.setAttribute('aria-label', ariaLabel);
          svgEl.style.maxWidth = '100%';
          svgEl.style.height = 'auto';
          svgEl.style.display = 'block';
        }
        cleanups = decorateNodes(target, latestNodes.current ?? {});
        applyScale();
        setDrawn((n) => n + 1);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        target.innerHTML = '';
        setError(err instanceof Error ? err.message.split('\n')[0] : 'Das Diagramm konnte nicht gezeichnet werden.');
      })
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
      cleanups.forEach((fn) => fn());
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [code, nodesKey, id, ariaLabel]);

  useEffect(() => {
    applyScale();
  }, [zoom, applyScale]);

  // Eingepasst bleibt eingepasst, wenn sich die Breite des Rahmens ändert (Fenster, Dialog, Seitenleiste)
  useEffect(() => {
    const target = host.current;
    if (!target || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(() => {
      if (zoomRef.current === null) applyScale();
    });
    observer.observe(target);
    return () => observer.disconnect();
  }, [applyScale]);

  // Strg+Mausrad (und die Zwei-Finger-Geste am Trackpad, die der Browser so meldet) zoomt;
  // Ziehen mit der Maus verschiebt. Ein Ziehen löst danach keinen Klick auf einen Knoten aus.
  useEffect(() => {
    const target = host.current;
    if (!target) return undefined;
    const onWheel = (event: WheelEvent) => {
      if (!event.ctrlKey && !event.metaKey) return;
      event.preventDefault();
      setZoom(stepZoom(scaleRef.current, event.deltaY < 0 ? 1 : -1));
    };
    let start: { x: number; y: number; left: number; top: number } | null = null;
    let dragged = false;
    const onDown = (event: PointerEvent) => {
      if (event.button !== 0) return;
      start = { x: event.clientX, y: event.clientY, left: target.scrollLeft, top: target.scrollTop };
      dragged = false;
    };
    const onMove = (event: PointerEvent) => {
      if (!start) return;
      const dx = event.clientX - start.x;
      const dy = event.clientY - start.y;
      if (!dragged && Math.hypot(dx, dy) < DRAG_THRESHOLD_PX) return;
      dragged = true;
      target.style.cursor = 'grabbing';
      target.scrollLeft = start.left - dx;
      target.scrollTop = start.top - dy;
    };
    const onUp = () => {
      start = null;
      target.style.cursor = '';
    };
    const onClickCapture = (event: MouseEvent) => {
      if (!dragged) return;
      dragged = false;
      event.stopPropagation();
      event.preventDefault();
    };
    target.addEventListener('wheel', onWheel, { passive: false });
    target.addEventListener('pointerdown', onDown);
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    target.addEventListener('click', onClickCapture, true);
    return () => {
      target.removeEventListener('wheel', onWheel);
      target.removeEventListener('pointerdown', onDown);
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      target.removeEventListener('click', onClickCapture, true);
    };
  }, []);

  const save = async (kind: 'png' | 'svg') => {
    const svgEl = host.current?.querySelector('svg') as SVGSVGElement | null;
    const exported = svgEl ? exportableSvg(svgEl) : null;
    setExportError('');
    if (!exported) {
      setExportError('Es gibt noch kein Diagramm zum Speichern.');
      return;
    }
    setExporting(true);
    try {
      const blob =
        kind === 'svg'
          ? new Blob([exported.markup], { type: 'image/svg+xml;charset=utf-8' })
          : await svgToPng(exported.markup, exported.size);
      downloadBlob(blob, diagramFileName(ariaLabel, kind));
    } catch (err) {
      setExportError(`${(err as Error)?.message || 'Das Bild konnte nicht gespeichert werden.'} Als SVG lässt es sich meist trotzdem speichern.`);
    } finally {
      setExporting(false);
    }
  };

  const ready = drawn > 0 && !error;
  const tool = (icon: string, label: string, onClick: () => void, disabled = false) => (
    <Button
      type="button"
      text
      size="small"
      className="tw-icon-btn"
      icon={icon}
      aria-label={label}
      tooltip={label}
      tooltipOptions={{ position: 'top', showDelay: 400 }}
      disabled={!ready || disabled}
      onClick={onClick}
    />
  );

  return (
    <div className={className}>
      <div className="flex flex-wrap align-items-center gap-1 mb-1" role="toolbar" aria-label={`Ansicht: ${ariaLabel}`}>
        {tool('pi pi-search-minus', 'Verkleinern', () => setZoom(stepZoom(scaleRef.current, -1)))}
        <span className="text-xs text-600 text-center" style={{ minWidth: '3.2rem' }} aria-live="polite" data-testid="diagram-zoom">
          {Math.round(shownScale * 100)} %
        </span>
        {tool('pi pi-search-plus', 'Vergrößern', () => setZoom(stepZoom(scaleRef.current, 1)))}
        <Button type="button" text size="small" label="Einpassen" disabled={!ready || zoom === null} onClick={() => setZoom(null)} />
        <Button type="button" text size="small" label="100 %" aria-label="Originalgröße (100 %)" disabled={!ready || zoom === 1} onClick={() => setZoom(1)} />
        {!fullscreen && tool('pi pi-window-maximize', 'Vollbild', () => setExpanded(true))}
        <span className="flex-1" />
        <Button type="button" text size="small" icon="pi pi-download" label="PNG" aria-label="Als Bild speichern (PNG)" disabled={!ready || exporting} loading={exporting} onClick={() => void save('png')} />
        <Button type="button" text size="small" icon="pi pi-download" label="SVG" aria-label="Als Bild speichern (SVG)" disabled={!ready || exporting} onClick={() => void save('svg')} />
      </div>
      {exportError && <Message severity="warn" className="w-full justify-content-start mb-1" text={exportError} />}
      {loading && <div className="text-sm text-600">Diagramm wird gezeichnet…</div>}
      {error && (
        <>
          <Message severity="warn" className="w-full justify-content-start" text={`Das Diagramm lässt sich nicht zeichnen: ${error}`} />
          <pre className="text-xs surface-100 p-2 border-round overflow-auto mt-2" style={{ whiteSpace: 'pre-wrap' }}>{code}</pre>
        </>
      )}
      <div
        ref={host}
        className="overflow-auto tw-diagram-surface"
        style={{ maxHeight: fullscreen ? 'calc(100vh - 11rem)' : '70vh', cursor: ready ? 'grab' : undefined, touchAction: 'pan-x pan-y', userSelect: 'none' }}
        data-testid="mermaid-host"
      />
      {ready && (
        <small className="text-500 block mt-1">Strg + Mausrad zoomt, Ziehen verschiebt.</small>
      )}
      {!fullscreen && (
        <Dialog
          header={ariaLabel}
          visible={expanded}
          onHide={() => setExpanded(false)}
          maximized
          maximizable={false}
          draggable={false}
          resizable={false}
          dismissableMask
        >
          {expanded && <MermaidDiagram code={code} nodes={nodes} ariaLabel={ariaLabel} fullscreen />}
        </Dialog>
      )}
    </div>
  );
}
