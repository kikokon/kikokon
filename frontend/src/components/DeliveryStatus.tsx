import { useEffect, useState } from 'react';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import type { DeliveryStep, TaskDelivery } from '../types';

interface Props {
  /** Lädt die Auslieferung selbst, wenn keine Daten mitgegeben werden. */
  taskId?: string;
  delivery?: TaskDelivery | null;
  /** Ändert sich dieser Wert (z. B. der Task-Status), wird neu geladen. */
  refreshKey?: string;
}

const SEVERITY: Record<DeliveryStep['state'], 'success' | 'info' | 'warning' | 'secondary'> = {
  CONFIRMED: 'success',
  PENDING: 'info',
  UNVERIFIED: 'warning',
  STALE: 'warning',
  NONE: 'secondary',
};

const ICON: Record<DeliveryStep['state'], string> = {
  CONFIRMED: 'pi pi-check',
  PENDING: 'pi pi-clock',
  UNVERIFIED: 'pi pi-question-circle',
  STALE: 'pi pi-refresh',
  NONE: 'pi pi-minus',
};

/**
 * Auslieferung in drei getrennten Zuständen: gemergt, auf Test bestätigt, auf Prod bestätigt.
 * Jeder Zustand kommt aus einem Nachweis; ein geschlossener Task allein belegt nichts davon.
 */
export function DeliveryStatus({ taskId, delivery, refreshKey }: Props) {
  const [loaded, setLoaded] = useState<TaskDelivery | null>(null);

  useEffect(() => {
    if (delivery !== undefined || !taskId) return undefined;
    let cancelled = false;
    api
      .getTaskDelivery(taskId)
      .then((data) => !cancelled && setLoaded(data))
      .catch(() => !cancelled && setLoaded(null));
    return () => {
      cancelled = true;
    };
  }, [taskId, delivery, refreshKey]);

  const data = delivery ?? loaded;
  if (!data?.merged || !data.test || !data.prod) return null;
  const steps: Array<[string, DeliveryStep]> = [
    ['Merge', data.merged],
    ['Test', data.test],
    ['Prod', data.prod],
  ];

  return (
    <div className="flex flex-column gap-1 text-xs" data-testid="delivery-status">
      <div className="flex flex-wrap align-items-center gap-2" aria-label="Auslieferung">
        <span className="font-bold text-700">Auslieferung</span>
        {steps.map(([name, step]) => (
          <Tag
            key={name}
            value={step.label}
            severity={SEVERITY[step.state]}
            icon={ICON[step.state]}
            className="text-xs"
            title={step.detail}
            data-testid={`delivery-${name.toLowerCase()}`}
            data-state={step.state}
          />
        ))}
        {data.release_version && <span className="text-600">Release {data.release_version}</span>}
      </div>
      {data.note && (
        <small className="text-orange-800 flex align-items-center gap-1">
          <i className="pi pi-info-circle" />
          {data.note}
        </small>
      )}
    </div>
  );
}
