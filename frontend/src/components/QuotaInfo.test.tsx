import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import type { WorkerQuota } from '../types';

const apiMock = vi.hoisted(() => ({ getWorkerQuota: vi.fn() as ReturnType<typeof vi.fn> | undefined }));
vi.mock('../api/client', () => ({ api: apiMock }));

import { formatDateTime } from '../utils/dateTime';
import { currentQuota, quotaText } from '../utils/quota';
import { ProfileQuotaHint, QuotaList } from './QuotaInfo';

const MINUTE = 60_000;

function row(overrides: Partial<WorkerQuota> = {}): WorkerQuota {
  return {
    worker_name: 'A', cli: 'codex', label: 'Codex CLI', window_minutes: 300, status: 'ok', used_percent: 16,
    resets_at: new Date(Date.now() + 60 * MINUTE).toISOString(),
    reported_at: new Date(Date.now() - 3 * MINUTE).toISOString(),
    ...overrides,
  };
}

describe('Kontingent (TW-745)', () => {
  beforeEach(() => {
    apiMock.getWorkerQuota = vi.fn().mockResolvedValue([]);
  });

  it('zeigt 5-Stunden- und Wochenwert in Prozent mit Rücksetzzeit und Stand', () => {
    const five = row({ status: 'exhausted', used_percent: 100 });
    const week = row({ window_minutes: 10080 });
    render(<QuotaList quota={[five, week]} />);
    expect(screen.getByText(
      `Codex CLI · 5 Stunden: 100 % verbraucht, erschöpft bis ${formatDateTime(five.resets_at)} · Stand vor 3 Min.`,
    )).toBeInTheDocument();
    expect(screen.getByText(
      `Codex CLI · Woche: 16 % verbraucht, Rücksetzung ${formatDateTime(week.resets_at)} · Stand vor 3 Min.`,
    )).toBeInTheDocument();
  });

  it('nennt ohne gemeldeten Prozentwert nur die Erschöpfung', () => {
    const agy = row({ cli: 'agy', label: 'agy', window_minutes: null, status: 'exhausted', used_percent: null });
    expect(quotaText(agy)).toBe(`agy · Kontingent: erschöpft bis ${formatDateTime(agy.resets_at)} · Stand vor 3 Min.`);
    const claude = row({ cli: 'claude', label: 'Claude', used_percent: null });
    expect(quotaText(claude)).toContain('5 Stunden: verfügbar, Rücksetzung');
    expect(quotaText(claude) + quotaText(agy)).not.toContain('%');
  });

  it('verwirft Werte ab der Rücksetzzeit', () => {
    const value = row();
    const reset = new Date(value.resets_at).getTime();
    expect(currentQuota([value], reset - 1)).toEqual([value]);
    expect(currentQuota([value], reset)).toEqual([]);
    const { container } = render(<QuotaList quota={[row({ resets_at: new Date(Date.now() - 1).toISOString() })]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('blendet einen Wert genau zur Rücksetzzeit aus, auch ohne neue Abfrage', () => {
    vi.useFakeTimers();
    try {
      const { container } = render(<QuotaList quota={[row({ resets_at: new Date(Date.now() + 5000).toISOString() })]} />);
      act(() => { vi.advanceTimersByTime(4000); });
      expect(container).not.toBeEmptyDOMElement();
      act(() => { vi.advanceTimersByTime(1000); });
      expect(container).toBeEmptyDOMElement();
    } finally {
      vi.useRealTimers();
    }
  });

  it('nennt den Worker nur, wenn mehrere melden', async () => {
    apiMock.getWorkerQuota = vi.fn().mockResolvedValue([row(), row({ worker_name: 'B' })]);
    render(<ProfileQuotaHint profileId="worker-codex" />);
    expect(await screen.findByText(/^A: Codex CLI/)).toBeInTheDocument();
    expect(screen.getByText(/^B: Codex CLI/)).toBeInTheDocument();
    expect(apiMock.getWorkerQuota).toHaveBeenCalledWith('worker-codex', 'IMPLEMENTATION');
  });

  it('zeigt beim Profilwechsel nie den Stand des vorigen Profils', async () => {
    apiMock.getWorkerQuota = vi.fn().mockResolvedValueOnce([row()]).mockReturnValueOnce(new Promise(() => {}));
    const { rerender, container } = render(<ProfileQuotaHint profileId="worker-codex" />);
    await screen.findByText(/^Codex CLI/);
    rerender(<ProfileQuotaHint profileId="worker-claude" />);
    expect(container).toBeEmptyDOMElement();
  });

  it('bleibt ohne Meldung, bei einem Fehler und ohne Schnittstelle leer', async () => {
    for (const mock of [vi.fn().mockResolvedValue([]), vi.fn().mockRejectedValue(new Error('offline')), undefined]) {
      apiMock.getWorkerQuota = mock;
      const { container, unmount } = render(<ProfileQuotaHint profileId="" />);
      if (mock) await waitFor(() => expect(mock).toHaveBeenCalledWith('', 'IMPLEMENTATION'));
      await Promise.resolve();
      expect(container).toBeEmptyDOMElement();
      unmount();
    }
  });
});
