import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { PreviewSharesButton } from './PreviewSharesButton';

const { list, create, revoke } = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  revoke: vi.fn(),
}));
vi.mock('../api/client', () => ({
  api: { listPreviewShares: list, createPreviewShare: create, revokePreviewShare: revoke },
}));

describe('PreviewSharesButton', () => {
  it('zeigt den neuen Link einmalig und widerruft die Freigabe', async () => {
    const share = { id: 'share-1', customer_label: 'Pilot', expires_at: '2099-01-02T10:00:00Z', revoked_at: null };
    const url = 'http://preview.test/#tw-feedback=example';
    list.mockResolvedValueOnce([]);
    create.mockResolvedValue({ ...share, url });
    revoke.mockResolvedValue({ revoked: true, revoked_at: '2098-01-01T10:00:00Z' });
    render(<PreviewSharesButton kind="stage" targetId="stage-1" />);
    fireEvent.click(screen.getByRole('button', { name: 'Freigabelinks' }));
    const dialog = within(await screen.findByRole('dialog'));
    await dialog.findByText('Keine Freigabelinks vorhanden.');
    fireEvent.change(dialog.getByLabelText('Kundenbezeichnung'), { target: { value: 'Pilot' } });
    fireEvent.change(dialog.getByLabelText('Gültig bis'), { target: { value: '2099-01-02T10:00' } });
    fireEvent.click(dialog.getByRole('button', { name: 'Link erstellen' }));
    expect(await dialog.findByDisplayValue(url)).toBeInTheDocument();
    expect(create).toHaveBeenCalledWith('stage', 'stage-1', {
      customer_label: 'Pilot', expires_at: new Date('2099-01-02T10:00').toISOString(),
    });
    const revokeBtn = dialog.getByRole('button', { name: 'Freigabe für Pilot widerrufen' });
    await waitFor(() => expect(revokeBtn).toBeEnabled());
    fireEvent.click(revokeBtn);
    await waitFor(() => expect(dialog.queryByRole('button', { name: 'Freigabe für Pilot widerrufen' })).toBeNull());
    expect(dialog.getByText('Widerrufen')).toBeInTheDocument();
    expect(dialog.queryByDisplayValue(url)).toBeNull();
    expect(revoke).toHaveBeenCalledWith('share-1');
  });
});
