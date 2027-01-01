import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ThreadHistory } from './ThreadHistory';

const mocks = vi.hoisted(() => ({ getComments: vi.fn() }));
vi.mock('../api/client', () => ({ api: mocks }));

const entry = (id: string, content: string) => ({
  id, content, author_name: 'KIKokon', is_ai_agent: true, agent_name: 'KIKokon', mentioned_usernames: [], created_at: '2026-12-02T10:00:00Z',
});

describe('Verlauf des Threads (TW-796)', () => {
  beforeEach(() => vi.clearAllMocks());

  it('zeigt Freigaben im Einzelbetrieb mit Person und Zeit', async () => {
    mocks.getComments.mockResolvedValue([entry('1', 'Einzelbetrieb: anna hat die Peer-Review freigegeben, ohne zweite Person.')]);
    render(<ThreadHistory threadId="thread-1" />);
    expect(await screen.findByText(/Einzelbetrieb: anna hat/)).toBeInTheDocument();
    expect(screen.getByRole('list', { name: 'Verlauf' })).toHaveTextContent(/2026/);
    expect(mocks.getComments).toHaveBeenCalledWith({ thread_id: 'thread-1' });
  });

  it('bleibt ohne Einträge unsichtbar und meldet einen Ladefehler', async () => {
    mocks.getComments.mockResolvedValueOnce([]);
    const { container, rerender } = render(<ThreadHistory threadId="thread-1" />);
    await waitFor(() => expect(mocks.getComments).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
    mocks.getComments.mockRejectedValueOnce(new Error('weg'));
    rerender(<ThreadHistory threadId="thread-2" />);
    expect(await screen.findByText('Der Verlauf konnte nicht geladen werden.')).toBeInTheDocument();
  });
});
