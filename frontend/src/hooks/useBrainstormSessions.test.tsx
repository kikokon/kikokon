import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useBrainstormSessions } from './useBrainstormSessions';
import { api } from '../api/client';

vi.mock('../api/client', () => ({
  api: {
    listBrainstormSessions: vi.fn(),
    getBrainstormSession: vi.fn(),
    createBrainstormSession: vi.fn(),
    postBrainstormTurn: vi.fn(),
    retryBrainstormTurn: vi.fn(),
    cancelBrainstormTurn: vi.fn(),
    deleteBrainstormSession: vi.fn(),
  },
}));

const session = (over: Record<string, unknown> = {}) =>
  ({
    id: 's1', title: 'Filter', state: 'IDLE', rounds: 1, project_id: null, thread_id: null, is_archived: false,
    created_by: '', updated_at: '', created_at: '', messages: [], error: '', last_cli: '', run_started_at: null,
    timeout_seconds: 600, ...over,
  }) as any;

describe('useBrainstormSessions (TW-96)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    vi.mocked(api.listBrainstormSessions).mockResolvedValue([session()]);
  });

  it('öffnet die zuletzt genutzte Sitzung wieder, auch nach einem Seitenwechsel', async () => {
    localStorage.setItem('tw_brainstorm_active_session', 's1');
    vi.mocked(api.getBrainstormSession).mockResolvedValue(session({ messages: [{ role: 'user', text: 'Hallo' }] }));
    const { result } = renderHook(() => useBrainstormSessions(true, vi.fn()));
    await waitFor(() => expect(result.current.session?.messages).toHaveLength(1));
    expect(api.getBrainstormSession).toHaveBeenCalledWith('s1');
    expect(result.current.sessions).toHaveLength(1);
  });

  it('fragt den Stand ab, solange die KI arbeitet, und hört danach auf', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      localStorage.setItem('tw_brainstorm_active_session', 's1');
      vi.mocked(api.getBrainstormSession).mockResolvedValue(session({ state: 'RUNNING' }));
      const { result } = renderHook(() => useBrainstormSessions(true, vi.fn()));
      await waitFor(() => expect(result.current.running).toBe(true));
      vi.mocked(api.getBrainstormSession).mockResolvedValue(
        session({ state: 'IDLE', messages: [{ role: 'user', text: 'a' }, { role: 'assistant', text: 'b' }] }),
      );
      await act(async () => {
        await vi.advanceTimersByTimeAsync(4100);
      });
      await waitFor(() => expect(result.current.running).toBe(false));
      expect(result.current.session?.messages).toHaveLength(2);
      const calls = vi.mocked(api.getBrainstormSession).mock.calls.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(9000);
      });
      expect(vi.mocked(api.getBrainstormSession).mock.calls.length).toBe(calls);
    } finally {
      vi.useRealTimers();
    }
  });

  it('legt eine Sitzung an, merkt sie sich und startet eine Runde', async () => {
    vi.mocked(api.listBrainstormSessions).mockResolvedValue([]);
    vi.mocked(api.createBrainstormSession).mockResolvedValue(session({ id: 's2', title: 'Neue Sitzung', rounds: 0 }));
    vi.mocked(api.postBrainstormTurn).mockResolvedValue(session({ id: 's2', state: 'RUNNING' }));
    vi.mocked(api.getBrainstormSession).mockResolvedValue(session({ id: 's2', state: 'RUNNING' }));
    const { result } = renderHook(() => useBrainstormSessions(true, vi.fn()));
    await act(async () => {
      const created = await result.current.create({ project_id: 'p1' });
      await result.current.sendTurn(created.id, { text: 'Los', cli: 'worker-claude' });
    });
    expect(localStorage.getItem('tw_brainstorm_active_session')).toBe('s2');
    expect(result.current.running).toBe(true);
    expect(result.current.sessions.map((s) => s.id)).toEqual(['s2']);
    expect(api.postBrainstormTurn).toHaveBeenCalledWith('s2', { text: 'Los', cli: 'worker-claude' });
  });

  it('vergisst eine gemerkte Sitzung, die es nicht mehr gibt, ohne Fehlermeldung', async () => {
    localStorage.setItem('tw_brainstorm_active_session', 'weg');
    vi.mocked(api.getBrainstormSession).mockRejectedValue(new Error('Not Found'));
    const onError = vi.fn();
    const { result } = renderHook(() => useBrainstormSessions(true, onError));
    await waitFor(() => expect(result.current.activeId).toBe(''));
    expect(localStorage.getItem('tw_brainstorm_active_session')).toBeNull();
    expect(onError).not.toHaveBeenCalled();
  });

  it('lädt nichts, solange der Reiter nicht offen ist', () => {
    renderHook(() => useBrainstormSessions(false, vi.fn()));
    expect(api.listBrainstormSessions).not.toHaveBeenCalled();
  });
});
