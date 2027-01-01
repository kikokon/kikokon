import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { HotfixPreview } from '../types';

const apiMock = vi.hoisted(() => ({ previewHotfixRelease: vi.fn(), createHotfixRelease: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));

import { HotfixReleaseButton } from './HotfixReleaseButton';

const SHA = 'a'.repeat(40);
const PREVIEW: HotfixPreview = {
  possible: true, reason: '', base_release_id: 'rel-prod', base_version: '1.4.0', base_title: 'Herbst',
  prod_commit_sha: SHA, needs_commit: false, version: '1.4.1', needs_version: false, branch: 'hotfix/1.4.1',
};

function renderButton() {
  const onFeedback = vi.fn();
  const onCreated = vi.fn();
  render(
    <PrimeReactProvider>
      <HotfixReleaseButton projectId="p1" onFeedback={onFeedback} onCreated={onCreated} />
    </PrimeReactProvider>,
  );
  return { onFeedback, onCreated };
}

describe('HotfixReleaseButton (TW-125)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.createHotfixRelease.mockResolvedValue({ id: 'rel-hotfix', version: '1.4.1', target_branch: 'hotfix/1.4.1' });
  });

  it('zeigt Basis, Version und Zweig und legt erst nach Bestätigung an', async () => {
    apiMock.previewHotfixRelease.mockResolvedValue(PREVIEW);
    const { onFeedback, onCreated } = renderButton();

    fireEvent.click(screen.getByRole('button', { name: 'Hotfix-Release' }));
    expect(await screen.findByText('1.4.0')).toBeInTheDocument();
    expect(screen.getByTestId('hotfix-branch')).toHaveTextContent('Zweig: hotfix/1.4.1');
    expect(screen.getByText(`Prod-Commit: ${SHA.slice(0, 12)}`)).toBeInTheDocument();
    expect(apiMock.createHotfixRelease).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Hotfix-Release anlegen' }));
    await waitFor(() =>
      expect(apiMock.createHotfixRelease).toHaveBeenCalledWith('p1', { version: '1.4.1', title: 'Hotfix für 1.4.0', prod_commit_sha: '' }),
    );
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith('rel-hotfix'));
    expect(onFeedback).toHaveBeenCalledWith(expect.stringContaining('hotfix/1.4.1'));
  });

  it('verlangt den Prod-Commit einmal, wenn er am Basis-Release fehlt', async () => {
    apiMock.previewHotfixRelease.mockResolvedValue({ ...PREVIEW, prod_commit_sha: '', needs_commit: true });
    renderButton();

    fireEvent.click(screen.getByRole('button', { name: 'Hotfix-Release' }));
    const input = await screen.findByLabelText('Prod-Commit von 1.4.0');
    const create = screen.getByRole('button', { name: 'Hotfix-Release anlegen' });
    expect(create).toBeDisabled();
    fireEvent.change(input, { target: { value: 'abc123' } });
    expect(create).toBeDisabled(); // kein vollständiger Hash
    fireEvent.change(input, { target: { value: SHA } });
    fireEvent.click(create);
    await waitFor(() => expect(apiMock.createHotfixRelease).toHaveBeenCalledWith('p1', expect.objectContaining({ prod_commit_sha: SHA })));
  });

  it('sperrt bei ungültiger Version und zeigt Gründe und Serverfehler', async () => {
    apiMock.previewHotfixRelease.mockResolvedValue(PREVIEW);
    apiMock.createHotfixRelease.mockRejectedValue(new Error('Der Zweig hotfix/1.4.1 zeigt nicht auf den Prod-Commit.'));
    const { onCreated } = renderButton();

    fireEvent.click(screen.getByRole('button', { name: 'Hotfix-Release' }));
    const version = await screen.findByLabelText('Version (Prod plus Patch)');
    fireEvent.change(version, { target: { value: 'bald' } });
    expect(screen.getByRole('button', { name: 'Hotfix-Release anlegen' })).toBeDisabled();
    expect(screen.getByTestId('hotfix-branch')).toHaveTextContent('Form x.y.z');
    fireEvent.change(version, { target: { value: '1.4.1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Hotfix-Release anlegen' }));
    expect(await screen.findByText('Der Zweig hotfix/1.4.1 zeigt nicht auf den Prod-Commit.')).toBeInTheDocument();
    expect(onCreated).not.toHaveBeenCalled();
  });

  it('sagt, wenn es noch kein ausgerolltes Release als Basis gibt', async () => {
    apiMock.previewHotfixRelease.mockResolvedValue({ possible: false, reason: 'Es gibt noch kein auf Prod ausgerolltes Release als Basis.' });
    renderButton();
    fireEvent.click(screen.getByRole('button', { name: 'Hotfix-Release' }));
    expect(await screen.findByText('Es gibt noch kein auf Prod ausgerolltes Release als Basis.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Hotfix-Release anlegen' })).toBeDisabled();
  });
  it('warnt, wenn auf Prod ein anderer Stand läuft als vermerkt, und zweigt nur auf ausdrücklichen Wunsch vom laufenden ab (TW-172)', async () => {
    apiMock.previewHotfixRelease.mockResolvedValue({
      ...PREVIEW,
      running_commit: 'c'.repeat(40),
      stale: true,
      stale_message: 'Auf Prod läuft ccccccc, vermerkt ist aaaaaaa (Release 1.4.0).',
    });
    renderButton();
    fireEvent.click(screen.getByRole('button', { name: 'Hotfix-Release' }));
    expect(await screen.findByText(/Auf Prod läuft ccccccc, vermerkt ist aaaaaaa/)).toBeInTheDocument();
    expect(screen.queryByText(/^Prod-Commit:/)).not.toBeInTheDocument();
    const create = screen.getByRole('button', { name: 'Hotfix-Release anlegen' });
    expect(create).toBeDisabled();
    fireEvent.click(screen.getByLabelText(/Vom Stand abzweigen, der auf Prod läuft \(cccccccccccc\)/));
    expect(create).toBeEnabled();
    fireEvent.click(create);
    await waitFor(() =>
      expect(apiMock.createHotfixRelease).toHaveBeenCalledWith('p1', {
        version: '1.4.1', title: 'Hotfix für 1.4.0', prod_commit_sha: '', use_running_commit: true,
      }),
    );
  });
});
