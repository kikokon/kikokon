/**
 * Ansicht eines Diagramms: Größe, Zoom-Stufen und Export als Bild.
 * Ohne Bibliothek – das SVG wird über seine Breite skaliert, verschoben wird über das Scrollen des Rahmens.
 */

export interface DiagramSize {
  width: number;
  height: number;
}

export const ZOOM_MIN = 0.1;
export const ZOOM_MAX = 4;
export const ZOOM_STEP = 1.25;
/** Beim Einpassen wird nicht kleiner gezeichnet als so (sonst wäre die Schrift unlesbar); dann lieber scrollen. */
export const FIT_MIN_SCALE = 0.6;
/** Längste Kante eines PNG in Pixeln (Browser begrenzen die Fläche einer Zeichenfläche). */
export const PNG_MAX_EDGE = 8000;

/** Die Größe, in der die Bibliothek das Diagramm angelegt hat (aus der viewBox). */
export function naturalSize(svg: Element | null): DiagramSize | null {
  const parts = (svg?.getAttribute('viewBox') || '').trim().split(/[\s,]+/).map(Number);
  if (parts.length !== 4 || parts.some((n) => !Number.isFinite(n)) || parts[2] <= 0 || parts[3] <= 0) return null;
  return { width: parts[2], height: parts[3] };
}

export function clampZoom(scale: number): number {
  return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, scale));
}

/**
 * Maßstab für „Einpassen“: so breit wie der Rahmen, höchstens Originalgröße, aber nie kleiner als
 * FIT_MIN_SCALE. Ohne bekannte Rahmenbreite (noch nicht im Layout) gilt die Originalgröße.
 */
export function fitScale(containerWidth: number, naturalWidth: number): number {
  if (!(containerWidth > 0) || !(naturalWidth > 0)) return 1;
  return Math.min(1, Math.max(FIT_MIN_SCALE, containerWidth / naturalWidth));
}

/** Nächste Stufe: `direction` > 0 vergrößert, < 0 verkleinert. */
export function stepZoom(scale: number, direction: number): number {
  const next = direction > 0 ? scale * ZOOM_STEP : scale / ZOOM_STEP;
  // Auf ganze Prozent runden, damit die Anzeige nicht zwischen krummen Werten springt
  return clampZoom(Math.round(next * 100) / 100);
}

/** Dateiname aus der Bezeichnung des Diagramms und dem Datum, ohne Sonderzeichen. */
export function diagramFileName(label: string, extension: 'png' | 'svg', date: Date = new Date()): string {
  const slug = (label || 'diagramm')
    .toLowerCase()
    .replace(/ä/g, 'ae')
    .replace(/ö/g, 'oe')
    .replace(/ü/g, 'ue')
    .replace(/ß/g, 'ss')
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 80);
  const day = `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
  return `${slug || 'diagramm'}-${day}.${extension}`;
}

/**
 * Eigenständiges SVG für den Export: Originalgröße, weißer Grund (auch im Dark Mode),
 * ohne die Größenangaben der Bildschirmansicht.
 */
export function exportableSvg(svg: SVGSVGElement): { markup: string; size: DiagramSize } | null {
  const size = naturalSize(svg);
  if (!size) return null;
  const copy = svg.cloneNode(true) as SVGSVGElement;
  copy.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
  copy.setAttribute('width', String(size.width));
  copy.setAttribute('height', String(size.height));
  copy.removeAttribute('style');
  copy.style.backgroundColor = '#FFFFFF';
  const [x, y] = (svg.getAttribute('viewBox') || '0 0').trim().split(/[\s,]+/).map(Number);
  const background = svg.ownerDocument.createElementNS('http://www.w3.org/2000/svg', 'rect');
  background.setAttribute('x', String(x || 0));
  background.setAttribute('y', String(y || 0));
  background.setAttribute('width', String(size.width));
  background.setAttribute('height', String(size.height));
  background.setAttribute('fill', '#FFFFFF');
  copy.insertBefore(background, copy.firstChild);
  return { markup: new XMLSerializer().serializeToString(copy), size };
}

/** Faktor für das PNG: dreifache Auflösung, solange die längste Kante unter PNG_MAX_EDGE bleibt. */
export function pngScale(size: DiagramSize): number {
  return Math.max(0.1, Math.min(3, PNG_MAX_EDGE / Math.max(size.width, size.height)));
}

/** Zeichnet das SVG auf eine Zeichenfläche und liefert das PNG. Nur im Browser. */
export function svgToPng(markup: string, size: DiagramSize): Promise<Blob> {
  return new Promise((resolve, reject) => {
    const scale = pngScale(size);
    const image = new Image();
    image.onload = () => {
      try {
        const canvas = document.createElement('canvas');
        canvas.width = Math.round(size.width * scale);
        canvas.height = Math.round(size.height * scale);
        const ctx = canvas.getContext('2d');
        if (!ctx) throw new Error('Der Browser stellt keine Zeichenfläche bereit.');
        ctx.fillStyle = '#FFFFFF';
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
        canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('Das Bild konnte nicht erzeugt werden.'))), 'image/png');
      } catch (err) {
        reject(err instanceof Error ? err : new Error('Das Bild konnte nicht erzeugt werden.'));
      }
    };
    image.onerror = () => reject(new Error('Das Diagramm ließ sich nicht in ein Bild umwandeln.'));
    image.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(markup)}`;
  });
}

/** Bietet die Datei zum Speichern an (gewöhnlicher Download des Browsers). */
export function downloadBlob(blob: Blob, fileName: string, doc: Document = document): void {
  const url = URL.createObjectURL(blob);
  const link = doc.createElement('a');
  link.href = url;
  link.download = fileName;
  doc.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
