import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { RollbackPreview } from '../types';

const apiMock = vi.hoisted(() => ({ getReleaseRollback: vi.fn(), rollbackRelease: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));

import { ReleaseRollbackPanel } from './ReleaseRollbackPanel';

const PREVIEW: RollbackPreview = {
  possible: true, reason: '', target_version: 'DRAFT-3', target_commit: '8'.repeat(40), running_commit: 'd'.repeat(40),
  tag: '8'.repeat(40), image_exists: true, migrations: [], level: 'NONE',
  level_note: 'Zwischen dem Ziel und dem laufenden Stand gibt es keine Migration.', needs_ack: false,
};

function renderPanel(status = 'DEPLOYED_PROD') {
  const onFeedback = vi.fn();
  const onChanged = vi.fn();
  render(
    <PrimeReactProvider>
      <ReleaseRollbackPanel projectId="p1" release={{ id: 'r3', version: 'DRAFT-3', status } as never} onFeedback={onFeedback} onChanged={onChanged} />
    </PrimeReactProvider>,
  );
  return { onFeedback, onChanged };
}

describe('ReleaseRollbackPanel (TW-176)', () => {
  beforeEach(() => vi.clearAllMocks());

  it('erscheint nur an Releases, die schon auf Prod waren', () => {
    renderPanel('PLANNED');
    expect(screen.queryByRole('button', { name: /Zurück auf dieses Release/ })).not.toBeInTheDocument();
  });

  it('zeigt erst die Vorprüfung und springt erst nach Bestätigung zurück', async () => {
    apiMock.getReleaseRollback.mockResolvedValue(PREVIEW);
    apiMock.rollbackRelease.mockResolvedValue({ success: true, message: 'Prod geht zurück auf Release DRAFT-3.', release_version: 'DRAFT-3', target_commit: PREVIEW.target_commit });
    const { onFeedback, onChanged } = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: /Zurück auf dieses Release/ }));
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText('keine Migration')).toBeInTheDocument();
    expect(within(dialog).getByText(/Datenbank wird nicht zurückgesetzt/)).toBeInTheDocument();
    expect(apiMock.rollbackRelease).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Jetzt zurück auf DRAFT-3' }));
    await waitFor(() => expect(apiMock.rollbackRelease).toHaveBeenCalledWith('p1', 'r3', false));
    expect(onFeedback).toHaveBeenCalledWith('⏳ Prod geht zurück auf Release DRAFT-3.');
    expect(onChanged).toHaveBeenCalled();
  });

  it('verlangt bei kritischen Migrationen eine ausdrückliche Bestätigung', async () => {
    apiMock.getReleaseRollback.mockResolvedValue({
      ...PREVIEW, level: 'WARN', needs_ack: true, level_note: 'Dazwischen liegen Migrationen, mit denen der alte Code nicht sicher zurechtkommt.',
      migrations: [{ path: 'backend/apps/tasks/migrations/0030_x.py', ops: ['RemoveField'], level: 'WARN', notes: ['RemoveField: ändert oder entfernt Bestehendes'] }],
    });
    apiMock.rollbackRelease.mockResolvedValue({ success: true, message: 'ok', release_version: 'DRAFT-3', target_commit: '' });
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: /Zurück auf dieses Release/ }));
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText('tasks/migrations/0030_x.py')).toBeInTheDocument();
    const go = within(dialog).getByRole('button', { name: 'Jetzt zurück auf DRAFT-3' });
    expect(go).toBeDisabled();
    fireEvent.click(within(dialog).getByLabelText(/markierten Migrationen geprüft/));
    expect(go).toBeEnabled();
    fireEvent.click(go);
    await waitFor(() => expect(apiMock.rollbackRelease).toHaveBeenCalledWith('p1', 'r3', true));
  });

  it('nennt den Grund, wenn es nicht geht', async () => {
    apiMock.getReleaseRollback.mockResolvedValue({ ...PREVIEW, possible: false, reason: 'Release DRAFT-3 läuft bereits auf Prod.' });
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: /Zurück auf dieses Release/ }));
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText('Release DRAFT-3 läuft bereits auf Prod.')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Jetzt zurück auf DRAFT-3' })).toBeDisabled();
  });

  it('wartet den Neustart ab, wenn die Antwort beim Rücksprung verloren geht', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      apiMock.getReleaseRollback.mockResolvedValue(PREVIEW);
      apiMock.rollbackRelease.mockRejectedValue(new TypeError('Failed to fetch'));
      const { onFeedback } = renderPanel();
      fireEvent.click(screen.getByRole('button', { name: /Zurück auf dieses Release/ }));
      const dialog = await screen.findByRole('dialog');
      fireEvent.click(await within(dialog).findByRole('button', { name: 'Jetzt zurück auf DRAFT-3' }));
      await waitFor(() => expect(onFeedback).toHaveBeenCalledWith(expect.stringContaining('startet mit dem früheren Stand neu')));
      await vi.advanceTimersByTimeAsync(6000);
      await waitFor(() => expect(onFeedback).toHaveBeenCalledWith(expect.stringContaining('✅ Prod antwortet wieder')));
    } finally {
      vi.useRealTimers();
    }
  });
});
