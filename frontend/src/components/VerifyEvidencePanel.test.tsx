import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { VerifyEvidencePanel } from './VerifyEvidencePanel';
import { api } from '../api/client';
import type { VerifyEvidence } from '../types';

const notify = { success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() };
vi.mock('../context/ToastContext', () => ({ useNotify: () => notify }));
vi.mock('../api/client', () => ({ api: { getTaskVerify: vi.fn(), startTaskVerify: vi.fn() } }));

const evidence = (over: Partial<VerifyEvidence> = {}): VerifyEvidence => ({
  required: true,
  state: 'missing',
  message: 'Für diesen Stand fehlt der Prüflauf im Worktree.',
  commands: ['npm test'],
  can_start: true,
  allow_override: true,
  run: null,
  ...over,
});

describe('VerifyEvidencePanel', () => {
  beforeEach(() => vi.clearAllMocks());

  it('zeigt den fehlenden Nachweis und startet den Prüflauf', async () => {
    vi.mocked(api.startTaskVerify).mockResolvedValue(evidence({ state: 'running', can_start: false, message: 'Der Prüflauf läuft auf dem Worker.' }));
    render(<VerifyEvidencePanel taskId="t1" evidence={evidence()} onChanged={vi.fn()} />);
    expect(screen.getByText('Prüflauf fehlt')).toBeInTheDocument();
    expect(screen.getByText(/„npm test“/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Prüflauf starten' }));
    expect(api.startTaskVerify).toHaveBeenCalledWith('t1');
    expect(await screen.findByText('Prüflauf läuft')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Prüflauf starten' })).not.toBeInTheDocument();
  });

  it('verlangt für den Merge ohne Nachweis eine Begründung', async () => {
    const merge = vi.fn();
    render(<VerifyEvidencePanel taskId="t1" evidence={evidence({ state: 'no_commands', can_start: false, commands: [] })} onChanged={vi.fn()} onMergeWithoutEvidence={merge} />);
    fireEvent.click(screen.getByRole('button', { name: 'Bewusst ohne Nachweis mergen…' }));
    const confirm = screen.getByRole('button', { name: 'Ohne Nachweis mergen' });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Begründung für den Merge ohne Prüfnachweis/), { target: { value: 'Nur Doku geändert' } });
    await waitFor(() => expect(confirm).toBeEnabled());
    fireEvent.click(confirm);
    expect(merge).toHaveBeenCalledWith('Nur Doku geändert');
  });

  it('bietet bei grünem Prüflauf und bei Release-Tasks keine Ausnahme an', () => {
    const { rerender } = render(
      <VerifyEvidencePanel taskId="t1" evidence={evidence({ state: 'passed', can_start: false })} onChanged={vi.fn()} onMergeWithoutEvidence={vi.fn()} />,
    );
    expect(screen.getByText('Prüflauf grün')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /ohne Nachweis/ })).not.toBeInTheDocument();
    rerender(<VerifyEvidencePanel taskId="t1" evidence={evidence({ state: 'failed', allow_override: false })} onChanged={vi.fn()} onMergeWithoutEvidence={vi.fn()} />);
    expect(screen.getByRole('button', { name: 'Prüflauf erneut starten' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /ohne Nachweis/ })).not.toBeInTheDocument();
  });

  it('zeigt nichts, wenn die CI den Nachweis liefert', () => {
    const { container } = render(<VerifyEvidencePanel taskId="t1" evidence={evidence({ state: 'not_needed', required: false })} onChanged={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });
});
