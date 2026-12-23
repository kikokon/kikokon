import React from 'react';
import { formatDateTime } from '../utils/dateTime';

interface RecordTimestampsProps {
  createdAt?: string | null;
  updatedAt?: string | null;
  className?: string;
}

/** Einheitliche Anzeige „Erzeugt“ / „Geändert“ für Tasks und Threads (TW-217). */
export const RecordTimestamps: React.FC<RecordTimestampsProps> = ({ createdAt, updatedAt, className }) => {
  if (!createdAt && !updatedAt) return null;
  return (
    <div className={`flex flex-column gap-1 text-xs text-600 ${className ?? ''}`} data-testid="record-timestamps">
      <span>
        <i className="pi pi-calendar-plus mr-1" />
        Erzeugt: <strong>{formatDateTime(createdAt)}</strong>
      </span>
      <span>
        <i className="pi pi-pencil mr-1" />
        Geändert: <strong>{formatDateTime(updatedAt)}</strong>
      </span>
    </div>
  );
};
