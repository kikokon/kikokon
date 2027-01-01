import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { beforeEach, describe, expect, it, vi } from 'vitest';

// Die Bibliothek ist ersetzt: Hier geht es um Ansicht und Bedienung, nicht ums Zeichnen
// (das prüft MermaidDiagram.real.test.tsx mit der echten Bibliothek).
const SVG = '<svg viewBox="0 0 2000 400" style="max-width: 2000px"><g class="node" id="x-flowchart-TW12-0"><rect width="10" height="10"/><text>Modell</text></g></svg>';
vi.mock('mermaid', () => ({
  default: { initialize: vi.fn(), parse: vi.fn().mockResolvedValue(true), render: vi.fn().mockResolvedValue({ svg: SVG }) },
}));
const view = vi.hoisted(() => ({ downloadBlob: vi.fn(), svgToPng: vi.fn() }));
vi.mock('../utils/diagramView', async (original) => ({
  ...(await original<typeof import('../utils/diagramView')>()),
  downloadBlob: view.downloadBlob,
  svgToPng: view.svgToPng,
}));

import { MermaidDiagram } from './MermaidDiagram';

const onNode = vi.fn();
function renderDiagram() {
  render(
    <PrimeReactProvider>
      <MermaidDiagram code="flowchart LR\n  TW12 --> B" nodes={{ TW12: { fill: '#dcfce7', onClick: onNode } }} ariaLabel="Prozessdiagramm des Releases 1.0" />
    </PrimeReactProvider>,
  );
}
const svgEl = () => screen.getAllByTestId('mermaid-host')[0].querySelector('svg') as SVGSVGElement;
const zoomText = () => screen.getAllByTestId('diagram-zoom')[0].textContent;
async function drawn() {
  await waitFor(() => expect(svgEl()).not.toBeNull());
  await waitFor(() => expect(screen.getByRole('button', { name: 'Vergrößern' })).toBeEnabled());
}

describe('MermaidDiagram: Zoom, Verschieben, Vollbild, Speichern', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    view.svgToPng.mockResolvedValue(new Blob(['png'], { type: 'image/png' }));
  });

  it('zoomt über die Knöpfe und kehrt mit „Einpassen“ zurück', async () => {
    renderDiagram();
    await drawn();
    // Ohne Layout (Test) gilt beim Einpassen die Originalgröße
    expect(zoomText()).toBe('100 %');
    expect(svgEl().style.width).toBe('2000px');
    expect(svgEl().style.maxWidth).toBe('none');
    expect(screen.getByRole('button', { name: 'Einpassen' })).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: 'Vergrößern' }));
    await waitFor(() => expect(zoomText()).toBe('125 %'));
    expect(svgEl().style.width).toBe('2500px');
    fireEvent.click(screen.getByRole('button', { name: 'Verkleinern' }));
    fireEvent.click(screen.getByRole('button', { name: 'Verkleinern' }));
    await waitFor(() => expect(zoomText()).toBe('80 %'));
    expect(svgEl().style.width).toBe('1600px');

    fireEvent.click(screen.getByRole('button', { name: 'Einpassen' }));
    await waitFor(() => expect(svgEl().style.width).toBe('2000px'));
    fireEvent.click(screen.getByRole('button', { name: 'Verkleinern' }));
    fireEvent.click(screen.getByRole('button', { name: 'Originalgröße (100 %)' }));
    await waitFor(() => expect(zoomText()).toBe('100 %'));
  });

  it('zoomt mit Strg+Mausrad und lässt gewöhnliches Scrollen in Ruhe', async () => {
    renderDiagram();
    await drawn();
    const host = screen.getByTestId('mermaid-host');
    fireEvent.wheel(host, { deltaY: -100 });
    expect(zoomText()).toBe('100 %');
    fireEvent.wheel(host, { deltaY: -100, ctrlKey: true });
    await waitFor(() => expect(zoomText()).toBe('125 %'));
    fireEvent.wheel(host, { deltaY: 100, ctrlKey: true });
    await waitFor(() => expect(zoomText()).toBe('100 %'));
  });

  it('verschiebt beim Ziehen und löst danach keinen Klick auf den Knoten aus; ein echter Klick kommt an', async () => {
    renderDiagram();
    await drawn();
    const host = screen.getByTestId('mermaid-host');
    const node = host.querySelector('g.node') as SVGGElement;

    fireEvent.pointerDown(node, { button: 0, clientX: 300, clientY: 100 });
    fireEvent.pointerMove(window, { clientX: 220, clientY: 90 });
    expect(host.scrollLeft).toBe(80);
    expect(host.scrollTop).toBe(10);
    fireEvent.pointerUp(window);
    fireEvent.click(node);
    expect(onNode).not.toHaveBeenCalled();

    // Kleines Zittern beim Klicken zählt nicht als Ziehen
    fireEvent.pointerDown(node, { button: 0, clientX: 300, clientY: 100 });
    fireEvent.pointerMove(window, { clientX: 302, clientY: 101 });
    fireEvent.pointerUp(window);
    fireEvent.click(node);
    expect(onNode).toHaveBeenCalledTimes(1);
  });

  it('öffnet die Großansicht mit eigenem Zoom und ohne weiteren Vollbild-Knopf', async () => {
    renderDiagram();
    await drawn();
    fireEvent.click(screen.getByRole('button', { name: 'Vollbild' }));
    const dialog = await screen.findByRole('dialog');
    await waitFor(() => expect(dialog.querySelector('svg')).not.toBeNull());
    expect(screen.getAllByRole('button', { name: 'Vollbild' })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: 'Vergrößern' })).toHaveLength(2);
    // Knoten bleiben auch dort anklickbar
    await waitFor(() => expect((dialog.querySelector('g.node') as SVGGElement).style.cursor).toBe('pointer'));
    fireEvent.click(dialog.querySelector('g.node') as SVGGElement);
    expect(onNode).toHaveBeenCalledTimes(1);
  });

  it('speichert als SVG und als PNG mit sprechendem Dateinamen', async () => {
    renderDiagram();
    await drawn();
    fireEvent.click(screen.getByRole('button', { name: 'Als Bild speichern (SVG)' }));
    await waitFor(() => expect(view.downloadBlob).toHaveBeenCalledTimes(1));
    const [svgBlob, svgName] = view.downloadBlob.mock.calls[0];
    expect(svgBlob.type).toContain('image/svg+xml');
    expect(svgName).toMatch(/^prozessdiagramm-des-releases-1-0-\d{4}-\d{2}-\d{2}\.svg$/);

    fireEvent.click(screen.getByRole('button', { name: 'Als Bild speichern (PNG)' }));
    await waitFor(() => expect(view.downloadBlob).toHaveBeenCalledTimes(2));
    expect(view.svgToPng).toHaveBeenCalledWith(expect.stringContaining('fill="#FFFFFF"'), { width: 2000, height: 400 });
    expect(view.downloadBlob.mock.calls[1][1]).toMatch(/\.png$/);
  });

  it('meldet in der Seite, wenn das PNG nicht entsteht', async () => {
    view.svgToPng.mockRejectedValue(new Error('Das Diagramm ließ sich nicht in ein Bild umwandeln.'));
    renderDiagram();
    await drawn();
    fireEvent.click(screen.getByRole('button', { name: 'Als Bild speichern (PNG)' }));
    expect(await screen.findByText(/ließ sich nicht in ein Bild umwandeln\. Als SVG lässt es sich meist trotzdem speichern\./)).toBeInTheDocument();
    expect(view.downloadBlob).not.toHaveBeenCalled();
  });
});
