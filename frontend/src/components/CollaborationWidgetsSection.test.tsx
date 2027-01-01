import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CollaborationWidgetsSection } from './CollaborationWidgetsSection';
import { api } from '../api/client';

const notify = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notify }));
vi.mock('../api/client', () => ({
  api: { getWidgets: vi.fn(), createWidget: vi.fn(), updateWidget: vi.fn() },
}));

const widget = { id: 'w1', widget_type: 'CHECKLIST', title: 'Definition of Done', content_data: { items: [] }, author_name: 'Morgan' } as any;

describe('CollaborationWidgetsSection – Widget anlegen (TW-65)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getWidgets).mockResolvedValue([]);
  });

  const open = async () => {
    render(<CollaborationWidgetsSection threadId="th1" />);
    // Erst klicken, wenn die Liste geladen ist: Beim Laden wechselt die Ansicht den Knopf aus
    await waitFor(() => expect(screen.queryByText('Lade Widgets...')).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getByRole('button', { name: 'Widget hinzufügen' })).toHaveClass('p-button-text'));
    fireEvent.click(screen.getByRole('button', { name: 'Widget hinzufügen' }));
    return screen.findByLabelText('Titel des Widgets');
  };

  it('sagt bei leerem Titel, was fehlt, statt still nichts zu tun', async () => {
    const title = await open();
    fireEvent.click(screen.getByRole('button', { name: 'Widget speichern' }));
    expect(await screen.findByText(/Bitte einen Titel eingeben/)).toBeInTheDocument();
    expect(title).toHaveAttribute('aria-invalid', 'true');
    expect(api.createWidget).not.toHaveBeenCalled();
    fireEvent.change(title, { target: { value: 'Checkliste' } });
    expect(screen.queryByText(/Bitte einen Titel eingeben/)).not.toBeInTheDocument();
  });

  it('legt das Widget an, bestätigt es und zeigt es danach in der Liste', async () => {
    vi.mocked(api.createWidget).mockResolvedValue(widget);
    const title = await open();
    fireEvent.change(title, { target: { value: '  Definition of Done ' } });
    vi.mocked(api.getWidgets).mockResolvedValue([widget]);
    fireEvent.click(screen.getByRole('button', { name: 'Widget speichern' }));
    await waitFor(() => expect(api.createWidget).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.createWidget).mock.calls[0][0]).toMatchObject({ thread_id: 'th1', title: 'Definition of Done' });
    await waitFor(() => expect(notify.success).toHaveBeenCalledWith('Widget „Definition of Done“ wurde angelegt.'));
    expect(await screen.findByText('Definition of Done')).toBeInTheDocument();
  });

  it('bleibt offen, wenn die Liste während der Eingabe fertig lädt (vorher verschwand der Dialog)', async () => {
    let finish: (v: any[]) => void = () => undefined;
    vi.mocked(api.getWidgets).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    render(<CollaborationWidgetsSection threadId="th1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Widget hinzufügen' }));
    const title = await screen.findByLabelText('Titel des Widgets');
    fireEvent.change(title, { target: { value: 'Während des Ladens getippt' } });
    finish([]);
    await waitFor(() => expect(api.getWidgets).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.getByLabelText('Titel des Widgets')).toHaveValue('Während des Ladens getippt');
    expect(screen.getByRole('button', { name: 'Widget speichern' })).toBeInTheDocument();
  });

  it('meldet einen Fehler sichtbar und lässt den Dialog mit der Eingabe offen', async () => {
    vi.mocked(api.createWidget).mockRejectedValue(new Error('HTTP 500'));
    const title = await open();
    fireEvent.change(title, { target: { value: 'Checkliste' } });
    fireEvent.click(screen.getByRole('button', { name: 'Widget speichern' }));
    await waitFor(() => expect(notify.error).toHaveBeenCalledWith('Widget nicht gespeichert: HTTP 500'));
    expect(screen.getByLabelText('Titel des Widgets')).toHaveValue('Checkliste');
    expect(notify.success).not.toHaveBeenCalled();
  });
});
