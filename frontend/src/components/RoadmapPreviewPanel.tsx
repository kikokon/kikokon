import { useState } from 'react';
import { Button } from 'primereact/button';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import type { RoadmapPreview } from '../types';
import { MarkdownViewer } from './MarkdownViewer';
import { findingText } from './PublicRoadmapPanel';

/** TW-479: Vorschau der ROADMAP.md auf Knopfdruck; Filter-Treffer zeigen die Stelle, herunterladen nur ohne Treffer. */
export function RoadmapPreviewPanel() {
  const [preview, setPreview] = useState<RoadmapPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const load = async () => {
    setBusy(true);
    setError('');
    try {
      setPreview(await api.getRoadmapPreview());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const download = () => {
    if (!preview?.ok) return;
    const url = URL.createObjectURL(new Blob([preview.markdown], { type: 'text/markdown;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'ROADMAP.md';
    link.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="flex flex-column gap-2" data-testid="roadmap-preview">
      <div className="flex gap-2 flex-wrap">
        <Button type="button" label="Vorschau erzeugen" icon="pi pi-eye" size="small" outlined loading={busy} onClick={() => void load()} />
        {preview?.ok && (
          <Button type="button" label="ROADMAP.md herunterladen" icon="pi pi-download" size="small" text onClick={download} />
        )}
      </div>
      {error && <Message severity="error" text={error} />}
      {preview && (
        <>
          {preview.ok ? (
            <Message
              severity="success"
              text={`Filter ohne Treffer: ${preview.release_count} Release(s), ${preview.task_count} Task(s).`}
            />
          ) : (
            <div className="flex flex-column gap-1" data-testid="roadmap-findings">
              <Message severity="error" text="Die Roadmap enthält interne Angaben und wird so nicht geschrieben:" />
              {preview.findings.map((f) => (
                <Message key={`${f.line}:${f.column}:${f.match}`} severity="warn" text={`${findingText(f)} – ${f.text}`} />
              ))}
            </div>
          )}
          <div className="border-1 surface-border border-round p-2">
            <MarkdownViewer content={preview.markdown} maxHeight="24rem" />
          </div>
        </>
      )}
    </div>
  );
}
