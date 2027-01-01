import { useState } from 'react';
import { Button } from 'primereact/button';
import { Message } from 'primereact/message';
import { TabPanel, TabView } from 'primereact/tabview';
import { api } from '../api/client';
import type { RoadmapDraft, RoadmapDraftPullRequest } from '../types';
import { MarkdownViewer } from './MarkdownViewer';
import { findingText } from './PublicRoadmapPanel';

const SECTION_LABELS: Record<string, string> = { now: 'Jetzt', next: 'Als Nächstes', later: 'Später', ideas: 'Ideen' };

/**
 * TW-510: Entwurf für docs/roadmap.md und docs/roadmap.de.md aus offenen Releases, Backlog-Themen und Konzepten.
 * Nutzt nur Titel und öffentliche Kurzbeschreibungen. Der Vorschlag landet als Pull-Request; gemergt wird von Hand.
 */
export function RoadmapDraftPanel({ projectId, projectName }: { projectId: string | null; projectName?: string }) {
  const [draft, setDraft] = useState<RoadmapDraft | null>(null);
  const [pr, setPr] = useState<RoadmapDraftPullRequest | null>(null);
  const [busy, setBusy] = useState<'' | 'load' | 'pr'>('');
  const [error, setError] = useState('');

  const run = async (kind: 'load' | 'pr') => {
    if (!projectId) return;
    setBusy(kind);
    setError('');
    try {
      if (kind === 'load') {
        setPr(null);
        setDraft(await api.getRoadmapDraft(projectId));
      } else {
        setPr(await api.proposeRoadmapDraft(projectId));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy('');
    }
  };

  if (!projectId) {
    return <Message severity="info" text="Für den Roadmap-Entwurf zuerst oben ein aktives Projekt wählen." />;
  }

  const counts = draft
    ? Object.entries(draft.counts)
        .map(([key, n]) => `${SECTION_LABELS[key] ?? key}: ${n}`)
        .join(', ')
    : '';

  return (
    <div className="flex flex-column gap-2" data-testid="roadmap-draft">
      <div className="flex gap-2 flex-wrap">
        <Button
          type="button"
          label="Roadmap-Entwurf erzeugen"
          icon="pi pi-file-edit"
          size="small"
          outlined
          loading={busy === 'load'}
          onClick={() => void run('load')}
        />
        {draft?.ok && (
          <Button
            type="button"
            label="Als Pull-Request vorschlagen"
            icon="pi pi-send"
            size="small"
            loading={busy === 'pr'}
            disabled={!!pr}
            onClick={() => void run('pr')}
          />
        )}
      </div>
      <small className="text-600">
        Projekt {projectName || ''}: offene Releases, Backlog-Themen und Konzept-Threads. Verwendet werden nur Titel und
        öffentliche Kurzbeschreibungen. Der Pull-Request wird von einem Menschen geprüft, übersetzt und gemergt.
      </small>
      {error && <Message severity="error" text={error} />}
      {pr && (
        <Message
          severity="success"
          content={
            <span>
              Pull-Request {pr.number ? `#${pr.number}` : ''} auf Zweig <code style={{ overflowWrap: 'anywhere' }}>{pr.branch}</code> angelegt.{' '}
              {pr.url && (
                <a href={pr.url} target="_blank" rel="noreferrer">
                  Öffnen
                </a>
              )}
            </span>
          }
        />
      )}
      {draft && (
        <>
          {draft.ok ? (
            <Message severity="success" text={`Filter ohne Treffer – ${counts}.`} />
          ) : (
            <div className="flex flex-column gap-1" data-testid="roadmap-draft-findings">
              <Message severity="error" text="Der Entwurf enthält interne Angaben und kann so nicht vorgeschlagen werden:" />
              {draft.findings.map((f) => (
                <Message key={`${f.line}:${f.column}:${f.match}`} severity="warn" text={`${findingText(f)} – ${f.text}`} />
              ))}
            </div>
          )}
          <TabView>
            {Object.entries(draft.files).map(([path, content]) => (
              <TabPanel key={path} header={path}>
                <div className="border-1 surface-border border-round p-2">
                  <MarkdownViewer content={content} maxHeight="24rem" />
                </div>
              </TabPanel>
            ))}
          </TabView>
        </>
      )}
    </div>
  );
}
