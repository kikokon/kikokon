import { Tag } from 'primereact/tag';
import type { CiDetails } from '../types';
import { formatDateTime } from '../utils/dateTime';
import { CiLogExcerptView } from './CiLogExcerptView';

interface Props {
  details: CiDetails;
  emphasis?: 'failure' | 'neutral';
}

function safeHttpUrl(raw: string | undefined): string {
  const value = (raw ?? '').trim();
  return /^https?:\/\//i.test(value) ? value : '';
}

/**
 * Zeigt geprüften CI-Commit (sha7 + Zeitpunkt), Vergleich zum letzten Fehler,
 * fehlgeschlagenen Job, Auszug aus dem Job-Log (TW-514) und Link zum Forgejo-Lauf (TW-403).
 */
export function CiStatusDetails({ details, emphasis = 'neutral' }: Props) {
  const stamp = details.checked_at ? formatDateTime(details.checked_at) : '';
  const jobs = details.failed_jobs.length > 0
    ? details.failed_jobs
    : details.failed_job
      ? [details.failed_job]
      : [];
  const runUrl = safeHttpUrl(details.run_url);

  const excerpt = details.log_excerpt ?? null;

  if (!details.sha7 && !jobs.length && !runUrl && !details.stand_label && !excerpt) {
    return null;
  }

  const boxClass = emphasis === 'failure'
    ? 'p-2 border-round bg-red-50 border-1 border-red-200 flex flex-column gap-1 text-xs min-w-0'
    : 'p-2 border-round bg-white border-1 surface-border flex flex-column gap-1 text-xs min-w-0';

  return (
    <div className={boxClass} data-testid="ci-status-details" style={{ overflowWrap: 'anywhere' }}>
      <div className="flex flex-wrap align-items-center gap-2">
        {details.sha7 && (
          <span>
            Geprüfter Stand: <code className="font-semibold">{details.sha7}</code>
          </span>
        )}
        {stamp && stamp !== '–' && <span className="text-600">{stamp}</span>}
        {details.stand_label && (
          <Tag
            value={details.stand_label}
            severity={details.same_as_last_failure ? 'danger' : 'info'}
            title={
              details.same_as_last_failure === false && details.previous_sha7
                ? `Zuvor fehlgeschlagen: ${details.previous_sha7}`
                : undefined
            }
          />
        )}
      </div>
      {jobs.length > 0 && (
        <div style={{ overflowWrap: 'anywhere' }}>
          <span className="text-700">{jobs.length === 1 ? 'Fehlgeschlagener Job: ' : 'Fehlgeschlagene Jobs: '}</span>
          <span className="font-semibold">{jobs.join(', ')}</span>
        </div>
      )}
      {excerpt && <CiLogExcerptView excerpt={excerpt} />}
      {runUrl && (
        <div>
          <a href={runUrl} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-primary font-semibold">
            CI-Lauf öffnen ↗
          </a>
        </div>
      )}
    </div>
  );
}
