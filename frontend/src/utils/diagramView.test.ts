import { describe, expect, it } from 'vitest';
import { FIT_MIN_SCALE, PNG_MAX_EDGE, ZOOM_MAX, ZOOM_MIN, diagramFileName, exportableSvg, fitScale, naturalSize, pngScale, stepZoom } from './diagramView';

function svg(viewBox: string | null, inner = '<g class="node"><rect/></g>'): SVGSVGElement {
  const host = document.createElement('div');
  host.innerHTML = `<svg ${viewBox === null ? '' : `viewBox="${viewBox}"`} style="max-width: 100%; width: 300px">${inner}</svg>`;
  return host.querySelector('svg') as SVGSVGElement;
}

describe('Diagramm-Ansicht', () => {
  it('liest die Originalgröße aus der viewBox', () => {
    expect(naturalSize(svg('0 0 2400 320.5'))).toEqual({ width: 2400, height: 320.5 });
    expect(naturalSize(svg('-8,-8,100,50'))).toEqual({ width: 100, height: 50 });
    for (const bad of [null, '', '0 0 0 10', '0 0 a b', '1 2 3']) expect(naturalSize(svg(bad))).toBeNull();
    expect(naturalSize(null)).toBeNull();
  });

  it('passt an die Breite ein, aber nie größer als das Original und nie kleiner als lesbar', () => {
    expect(fitScale(1200, 800)).toBe(1);
    expect(fitScale(1200, 1500)).toBeCloseTo(0.8);
    expect(fitScale(1200, 6000)).toBe(FIT_MIN_SCALE);
    expect(fitScale(0, 6000)).toBe(1);
  });

  it('zoomt in Stufen und bleibt in den Grenzen', () => {
    expect(stepZoom(1, 1)).toBe(1.25);
    expect(stepZoom(1, -1)).toBe(0.8);
    expect(stepZoom(stepZoom(0.6, 1), -1)).toBeCloseTo(0.6);
    let z = 1;
    for (let i = 0; i < 30; i += 1) z = stepZoom(z, 1);
    expect(z).toBe(ZOOM_MAX);
    for (let i = 0; i < 60; i += 1) z = stepZoom(z, -1);
    expect(z).toBe(ZOOM_MIN);
  });

  it('bildet einen Dateinamen aus Bezeichnung und Datum', () => {
    const day = new Date(2026, 11, 8);
    expect(diagramFileName('Prozessdiagramm des Releases 1.4.0 „Größer“', 'png', day)).toBe('prozessdiagramm-des-releases-1-4-0-groesser-2026-12-08.png');
    expect(diagramFileName('  ', 'svg', day)).toBe('diagramm-2026-12-08.svg');
    expect(diagramFileName('?!', 'svg', day)).toBe('diagramm-2026-12-08.svg');
  });

  it('exportiert in Originalgröße mit weißem Grund und lässt die Ansicht unberührt', () => {
    const source = svg('-8 -8 400 200');
    const exported = exportableSvg(source)!;
    expect(exported.size).toEqual({ width: 400, height: 200 });
    expect(exported.markup).toContain('xmlns="http://www.w3.org/2000/svg"');
    expect(exported.markup).toMatch(/width="400"/);
    expect(exported.markup).toMatch(/<rect x="-8" y="-8" width="400" height="200" fill="#FFFFFF"/);
    expect(exported.markup).not.toContain('300px');
    expect(source.style.width).toBe('300px');
    expect(source.querySelectorAll('rect')).toHaveLength(1);
    expect(exportableSvg(svg(null))).toBeNull();
  });

  it('rechnet das PNG dreifach hoch, solange es nicht zu groß wird', () => {
    expect(pngScale({ width: 800, height: 400 })).toBe(3);
    expect(pngScale({ width: 16000, height: 400 })).toBe(PNG_MAX_EDGE / 16000);
  });
});
