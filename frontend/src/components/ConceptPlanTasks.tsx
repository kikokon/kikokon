import { useNavigate } from 'react-router-dom';
import { Button } from 'primereact/button';
import { Tag } from 'primereact/tag';
import type { Concept } from '../types';

const FINISHED = new Set(['DONE', 'CLOSED', 'WONT_DO']);

/** Konzept-Tag wie im Backend (concept_service.concept_tag), z. B. „konzept-th30“. */
export function conceptTag(threadKey: string): string {
  const key = (threadKey || '').toLowerCase().replace(/-/g, '');
  return key ? `konzept-${key}` : 'aus-konzept';
}

/** Nach der Plan-Übernahme: alle angelegten Tasks in Umsetzungsreihenfolge, mit Status und offenen Vorgängern. */
export function ConceptPlanTasks({ concept }: { concept: Concept }) {
  const navigate = useNavigate();
  const rows = concept.plan_tasks ?? [];
  if (rows.length === 0) return null;
  const tag = conceptTag(concept.thread_key);
  const done = rows.filter((r) => FINISHED.has(r.status)).length;

  return (
    <div className="flex flex-column gap-2">
      <div className="flex flex-wrap align-items-center justify-content-between gap-2">
        <div className="font-semibold text-sm">
          Umsetzungsreihenfolge ({done}/{rows.length} erledigt)
        </div>
        <Button
          type="button"
          size="small"
          text
          icon="pi pi-filter"
          label={`Alle Tasks anzeigen (#${tag})`}
          onClick={() => navigate(`/tasks?tag=${encodeURIComponent(tag)}`)}
        />
      </div>
      <ol className="m-0 pl-0 flex flex-column gap-1" style={{ listStyle: 'none' }}>
        {rows.map((r) => {
          const finished = FINISHED.has(r.status);
          return (
            <li key={r.id} className="flex flex-wrap align-items-center gap-2 text-sm p-1 border-round surface-50">
              <span className="font-mono text-xs text-600" style={{ minWidth: '2.5rem' }}>
                {typeof r.plan_step === 'number' ? `#${r.plan_step}` : '–'}
                {r.plan_key ? ` ${r.plan_key}` : ''}
              </span>
              <button
                type="button"
                className={`p-link text-left ${finished ? 'line-through text-500' : 'text-primary'}`}
                onClick={() => navigate(`/tasks?task=${r.id}`)}
              >
                {r.task_key ? `${r.task_key} · ` : ''}
                {r.title}
              </button>
              <Tag value={r.status} severity={finished ? 'success' : r.status === 'IN_PROGRESS' ? 'info' : 'secondary'} />
              {!finished && r.waiting_for.length > 0 && (
                <span className="text-xs text-orange-700">wartet auf {r.waiting_for.join(', ')}</span>
              )}
            </li>
          );
        })}
      </ol>
    </div>
  );
}
