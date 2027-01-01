import React from 'react';
import type { RunUsageInfo } from '../types';
import { formatDuration } from '../utils/runDisplay';

export const NOT_REPORTED_LABEL = 'nicht gemeldet';

export function formatRunDurationMs(ms?: number | null): string {
  if (typeof ms !== 'number' || !Number.isFinite(ms)) return NOT_REPORTED_LABEL;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return formatDuration(ms / 1000);
}

export function formatTokenCount(value?: number | null): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return NOT_REPORTED_LABEL;
  return value.toLocaleString('de-DE');
}

interface RunUsageSummaryProps {
  info: RunUsageInfo;
  label?: string;
  className?: string;
}

export const RunUsageSummary: React.FC<RunUsageSummaryProps> = ({ info, label, className = '' }) => {
  const modelText =
    typeof info.model === 'string' && info.model.trim() ? info.model.trim() : NOT_REPORTED_LABEL;
  const usage = info.usage ?? null;
  const items: { key: string; label: string; value: string }[] = [
    { key: 'model', label: 'Modell', value: modelText },
    { key: 'duration', label: 'Dauer', value: formatRunDurationMs(info.duration_ms) },
    { key: 'input', label: 'Eingabe', value: formatTokenCount(usage?.input_tokens) },
    { key: 'output', label: 'Ausgabe', value: formatTokenCount(usage?.output_tokens) },
    { key: 'cache_read', label: 'Cache gelesen', value: formatTokenCount(usage?.cache_read_tokens) },
    { key: 'cache_write', label: 'Cache geschrieben', value: formatTokenCount(usage?.cache_write_tokens) },
    { key: 'total', label: 'Tokens gesamt', value: formatTokenCount(usage?.total_tokens) },
  ];

  return (
    <div className={`text-xs text-600 ${className}`.trim()} data-testid="run-usage">
      {label && <div className="font-semibold text-700 mb-1">{label}</div>}
      <div className="flex flex-wrap column-gap-3 row-gap-1">
        {items.map((item) => (
          <span key={item.key}>
            {item.label}: <strong className="text-800">{item.value}</strong>
          </span>
        ))}
      </div>
    </div>
  );
};
