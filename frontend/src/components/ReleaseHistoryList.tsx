import { useState } from 'react';
import { Button } from 'primereact/button';
import type { ProjectRelease } from '../types';
import { promoteDate } from '../utils/releaseHistory';
import { MarkdownViewer } from './MarkdownViewer';

/** Ausgerollte Releases in der übergebenen Reihenfolge, Texte und Tasks zugeklappt (TW-851). */
export function ReleaseHistoryList({ releases, onDetails }: { releases: ProjectRelease[]; onDetails: (id: string) => void }) {
  const [open, setOpen] = useState<string[]>([]);
  const toggle = (id: string) => setOpen((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]));

  return (
    <ul className="list-none m-0 p-0 flex flex-column gap-2" aria-label="Release-Historie">
      {releases.map((release) => {
        const expanded = open.includes(release.id);
        const contentId = `release-history-${release.id}`;
        return (
          <li key={release.id} data-testid="history-release" className="bg-white border-1 surface-border border-round p-3 flex flex-column gap-2">
            <div className="flex flex-wrap align-items-baseline gap-2" style={{ overflowWrap: 'anywhere' }}>
              <span className="font-mono font-bold text-sm text-900 white-space-nowrap">{release.version}</span>
              <span className="font-semibold text-sm text-800">{release.title}</span>
            </div>
            <div className="flex flex-wrap align-items-center gap-2 text-xs text-600">
              <span className="white-space-nowrap">
                {release.deployed_prod_at ? `Auf Prod am ${promoteDate(release)}` : promoteDate(release)}
              </span>
              <span className="white-space-nowrap">{release.tasks_total === 1 ? '1 Task' : `${release.tasks_total} Tasks`}</span>
              <span className="flex flex-wrap gap-1 sm:ml-auto">
                {(release.release_notes_user || release.tasks.length > 0) && (
                  <Button type="button" size="small" text icon={expanded ? 'pi pi-chevron-up' : 'pi pi-chevron-down'} label="Texte und Tasks"
                    aria-label={`Texte und Tasks zu Release ${release.version}`} aria-expanded={expanded} aria-controls={contentId}
                    onClick={() => toggle(release.id)} />
                )}
                <Button type="button" size="small" text icon="pi pi-eye" label="Details" aria-label={`Details zu Release ${release.version}`}
                  onClick={() => onDetails(release.id)} />
              </span>
            </div>
            <div id={contentId} hidden={!expanded}>
              {expanded && (
                <>
                  {release.release_notes_user && <MarkdownViewer content={release.release_notes_user} />}
                  {release.tasks.length > 0 && <div className="text-xs font-bold text-800 mt-3 mb-1">Enthaltene Tasks</div>}
                  {release.tasks.length > 0 && (
                    <ul className="m-0 pl-4 flex flex-column gap-1 text-xs text-800" aria-label={`Tasks in Release ${release.version}`}>
                      {release.tasks.map((task) => (
                        <li key={task.id} style={{ overflowWrap: 'anywhere' }}>
                          {task.task_key && <span className="font-mono white-space-nowrap">{task.task_key}</span>} {task.title}
                        </li>
                      ))}
                    </ul>
                  )}
                </>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}
