import React from 'react';
import { Card } from 'primereact/card';
import { Tag } from 'primereact/tag';
import { Message } from 'primereact/message';
import { ProgressBar } from 'primereact/progressbar';
import { Link } from 'react-router-dom';
import type {
  DashboardAiRunItem,
  DashboardAutomationItem,
  DashboardCard,
  DashboardOverview,
  DashboardQueueItem,
  DashboardReleaseItem,
} from '../types';
import { formatDateTime } from '../utils/dateTime';
import { formatDuration } from '../utils/runDisplay';

/** TW-411: Statuskarten des Dashboards – Automatik, KI-Läufe, Warteschlange und nächste Releases. */

const PHASE_LABELS: Record<string, string> = {
  LAEUFT: 'Läuft',
  WARTET_AUF_ANTWORT: 'Wartet auf Antwort',
  WARTET: 'Wartet',
};
const STATUS_LABELS: Record<
  string,
  { label: string; severity: 'success' | 'warning' | 'danger' | 'info' | 'secondary' }
> = {
  PENDING: { label: 'Läuft', severity: 'info' },
  SUCCESS: { label: 'Erfolgreich', severity: 'success' },
  WARNING: { label: 'Mit Warnungen', severity: 'warning' },
  FAILED: { label: 'Fehlgeschlagen', severity: 'danger' },
  CANCELLED: { label: 'Abgebrochen', severity: 'secondary' },
};
const LOAD_ERROR = 'Diese Karte konnte nicht geladen werden.';

function formatDate(value: string | null): string {
  if (!value) return '';
  const [year, month, day] = value.split('-');
  return day && month && year ? `${day}.${month}.${year}` : value;
}

function withProject(path: string, projectId: string | null): string {
  if (!projectId) return path;
  return `${path}${path.includes('?') ? '&' : '?'}project_id=${encodeURIComponent(projectId)}`;
}

interface StatusCardProps<T> {
  title: string;
  icon: string;
  testId: string;
  card: DashboardCard<T> | null;
  failed: boolean;
  emptyText: string;
  allLink: string;
  renderItem: (item: T) => React.ReactNode;
  itemKey: (item: T) => string;
}

function StatusCard<T>({
  title, icon, testId, card, failed, emptyText, allLink, renderItem, itemKey,
}: StatusCardProps<T>) {
  const error = failed ? LOAD_ERROR : card?.error || '';
  const items = card?.items ?? [];
  return (
    <Card className="shadow-1 border-1 surface-border h-full" data-testid={testId}>
      <div className="flex align-items-center justify-content-between mb-2 gap-2">
        <span className="font-bold text-900 flex align-items-center gap-2">
          <i className={`pi ${icon} text-purple-600`} />
          {title}
          {card && !error ? <span className="text-500 text-sm font-normal">({card.total})</span> : null}
        </span>
        <Link to={allLink} className="tw-touch-target inline-flex align-items-center gap-1 text-xs text-purple-700 no-underline white-space-nowrap">
          alle anzeigen <i className="pi pi-arrow-right text-xs" />
        </Link>
      </div>
      {error ? (
        <Message severity="warn" text={error} className="w-full justify-content-start" />
      ) : card === null ? (
        <div className="p-3 text-center text-500 text-sm">Wird geladen …</div>
      ) : items.length === 0 ? (
        <div className="p-3 text-center text-500 text-sm">{emptyText}</div>
      ) : (
        <div className="flex flex-column gap-2">
          {items.map((item) => (
            <React.Fragment key={itemKey(item)}>{renderItem(item)}</React.Fragment>
          ))}
        </div>
      )}
    </Card>
  );
}

const rowClass =
  'p-2 border-round surface-50 hover:surface-100 border-1 surface-border no-underline block text-sm';

const AutomationRow: React.FC<{ item: DashboardAutomationItem }> = ({ item }) => (
  <Link
    to={item.route}
    className={`${rowClass} ${item.halted ? 'border-orange-400 bg-orange-50' : ''}`}
    data-testid={item.halted ? 'automation-halted' : 'automation-row'}
    title={item.halted && item.halt_reason ? item.halt_reason : undefined}
  >
    <div className="flex justify-content-between align-items-center gap-2">
      <span className="font-semibold text-900 overflow-hidden text-overflow-ellipsis">
        {item.kind_label}: {item.target_label}
      </span>
      <Tag value={item.halted ? 'Hält an' : 'Läuft'} severity={item.halted ? 'warning' : 'info'} />
    </div>
    <div className="text-xs text-500 mt-1 flex justify-content-between gap-2">
      <span>{item.step_label || '–'}{item.worker_name && ` · läuft auf Worker ${item.worker_name}`}</span>
      <span className="white-space-nowrap">seit {formatDateTime(item.created_at)}</span>
    </div>
  </Link>
);

const AiRunRow: React.FC<{ item: DashboardAiRunItem }> = ({ item }) => {
  const status = STATUS_LABELS[item.status] ?? { label: item.status, severity: 'info' as const };
  const label = item.running ? PHASE_LABELS[item.phase] || 'Läuft' : status.label;
  return (
    <Link to={item.route} className={rowClass}>
      <div className="flex justify-content-between align-items-center gap-2">
        <span className="font-semibold text-900 overflow-hidden text-overflow-ellipsis">{item.task_label}</span>
        <Tag value={label} severity={item.running ? 'info' : status.severity} />
      </div>
      <div className="text-xs text-500 mt-1 flex justify-content-between gap-2">
        <span>Dauer {formatDuration(item.duration_ms / 1000)}{item.worker_name && ` · läuft auf Worker ${item.worker_name}`}</span>
        <span className="white-space-nowrap">
          {item.running ? 'gestartet ' : 'beendet '}
          {formatDateTime(item.running ? item.started_at || item.created_at : item.finished_at)}
        </span>
      </div>
    </Link>
  );
};

const QueueRow: React.FC<{ item: DashboardQueueItem }> = ({ item }) => (
  <Link to={item.route} className={rowClass}>
    <div className="flex justify-content-between align-items-center gap-2">
      <span className="font-semibold text-900 overflow-hidden text-overflow-ellipsis">
        {item.position && `#${item.position} `}{item.task_label}
      </span>
      <span className="text-xs text-500 white-space-nowrap">wartet {formatDuration(item.wait_minutes * 60)}</span>
    </div>
    <div className="text-xs text-500 mt-1">
      {item.source_label}
      {item.position && ` · ${item.worker_name ? `Worker ${item.worker_name}` : 'nächster passender Worker'}`}
      {item.wait_reason && <span className="block">{item.wait_reason}</span>}
    </div>
  </Link>
);

const ReleaseRow: React.FC<{ item: DashboardReleaseItem }> = ({ item }) => (
  <Link to={item.route} className={rowClass}>
    <div className="flex justify-content-between align-items-center gap-2">
      <span className="font-semibold text-900 overflow-hidden text-overflow-ellipsis">
        {item.version} – {item.title}
      </span>
      <Tag value={item.status_label} severity="secondary" />
    </div>
    <div className="text-xs text-500 mt-1">
      {item.target_date
        ? `Ziel: ${formatDate(item.target_date)} (${item.target_date_kind === 'SOFT' ? 'unverbindlich' : 'fix'})`
        : 'Kein Zieldatum'}
    </div>
    {item.progress_percent === null ? (
      <div className="text-xs text-500 mt-1">keine Tasks</div>
    ) : (
      <div className="mt-1">
        <ProgressBar value={item.progress_percent} showValue={false} style={{ height: '6px' }} />
        <div className="text-xs text-500 mt-1">
          {item.progress_percent} % ({item.done_tasks} von {item.total_tasks} Tasks)
        </div>
      </div>
    )}
  </Link>
);

interface DashboardStatusCardsProps {
  data: DashboardOverview | null;
  failed: boolean;
  projectId: string | null;
}

export const DashboardStatusCards: React.FC<DashboardStatusCardsProps> = ({ data, failed, projectId }) => (
  <div className="grid">
    <div className="col-12 lg:col-6">
      <StatusCard
        title="Automatikläufe"
        icon="pi-cog"
        testId="card-automation"
        card={data?.automation ?? null}
        failed={failed}
        emptyText="Keine laufenden Automatikläufe"
        allLink={withProject('/ai?tab=automation', projectId)}
        itemKey={(i) => `${i.kind}-${i.id}`}
        renderItem={(i) => <AutomationRow item={i} />}
      />
    </div>
    <div className="col-12 lg:col-6">
      <StatusCard
        title="KI-Läufe"
        icon="pi-sparkles"
        testId="card-ai-runs"
        card={data?.ai_runs ?? null}
        failed={failed}
        emptyText="Keine KI-Läufe in den letzten 24 Stunden"
        allLink={withProject('/ai?tab=runs', projectId)}
        itemKey={(i) => i.id}
        renderItem={(i) => <AiRunRow item={i} />}
      />
    </div>
    <div className="col-12 lg:col-6">
      <StatusCard
        title="Warteschlange"
        icon="pi-hourglass"
        testId="card-queue"
        card={data?.queue ?? null}
        failed={failed}
        emptyText="Nichts in der Warteschlange"
        allLink={withProject('/ai?tab=automation', projectId)}
        itemKey={(i) => i.id}
        renderItem={(i) => <QueueRow item={i} />}
      />
    </div>
    <div className="col-12 lg:col-6">
      <StatusCard
        title="Nächste Releases"
        icon="pi-flag"
        testId="card-releases"
        card={data?.releases ?? null}
        failed={failed}
        emptyText="Keine offenen Releases"
        allLink={projectId ? `/projects?project=${projectId}` : '/projects'}
        itemKey={(i) => i.id}
        renderItem={(i) => <ReleaseRow item={i} />}
      />
    </div>
  </div>
);
