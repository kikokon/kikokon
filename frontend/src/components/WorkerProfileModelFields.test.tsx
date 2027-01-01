import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const apiMock = vi.hoisted(() => ({ testWorkerProfile: vi.fn(), getExecutionRun: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));

import { WorkerProfileModelFields } from './WorkerProfileModelFields';
import type { AIWorkerProfile, WorkerModels } from '../types';

const claude: AIWorkerProfile = {
  id: 'worker-claude', name: 'Claude Code CLI', kind: 'CLI', target: 'Worker', adapter: 'claude', enabled: true,
  purposes: ['IMPLEMENTATION'], auth_mode: 'Claude-Konto', model: 'opus',
};
const claudeModels: WorkerModels = {
  cli: 'claude', default: 'opus', supported: true, error: '',
  models: [{ id: 'opus', label: 'Opus (neuestes)' }, { id: 'sonnet', label: 'Sonnet (neuestes)' }],
};

// Das sichtbare, frei beschreibbare Feld eines Dropdowns mit Freitext (das Label zeigt auf ein verstecktes Hilfsfeld)
const editableInput = (index = 0) => document.querySelectorAll('input.p-dropdown-label')[index] as HTMLInputElement;

describe('WorkerProfileModelFields', () => {
  beforeEach(() => {
    apiMock.testWorkerProfile.mockReset();
    apiMock.getExecutionRun.mockReset();
  });

  it('zeigt bei Claude Modell und Ausweichmodell, aber keinen Denkaufwand', () => {
    render(<WorkerProfileModelFields profile={claude} models={claudeModels} unsaved={false} onChange={() => undefined} />);
    expect(screen.getByLabelText('Modell')).toBeTruthy();
    expect(screen.getByLabelText('Ausweichmodell')).toBeTruthy();
    expect(screen.queryByText('Denkaufwand')).toBeNull();
    expect(editableInput().value).toBe('opus');
  });

  it('zeigt bei Codex den Denkaufwand und kein Ausweichmodell', () => {
    render(
      <WorkerProfileModelFields
        profile={{ ...claude, id: 'worker-codex', adapter: 'codex', model: '' }}
        models={{ ...claudeModels, cli: 'codex', default: 'gpt-6.2-sol', models: [] }}
        unsaved={false}
        onChange={() => undefined}
      />
    );
    expect(screen.getByText('Denkaufwand')).toBeTruthy();
    expect(screen.queryByText('Ausweichmodell')).toBeNull();
    // Leeres Modell: Der Platzhalter nennt, was dann gilt
    expect(editableInput().placeholder).toContain('gpt-6.2-sol');
  });

  it('meldet frei eingetragene Modelle weiter', () => {
    const onChange = vi.fn();
    render(<WorkerProfileModelFields profile={claude} models={claudeModels} unsaved={false} onChange={onChange} />);
    fireEvent.input(editableInput(), { target: { value: 'claude-opus-5-5' } });
    expect(onChange).toHaveBeenCalledWith({ model: 'claude-opus-5-5' });
  });

  it('markiert ein Modell, das nicht mehr in der Liste steht', () => {
    render(
      <WorkerProfileModelFields profile={{ ...claude, model: 'opus-alt' }} models={claudeModels} unsaved={false} onChange={() => undefined} />
    );
    expect(screen.getByTestId('model-unknown')).toBeTruthy();
  });

  it('markiert nichts, solange keine Liste geladen ist', () => {
    render(<WorkerProfileModelFields profile={{ ...claude, model: 'irgendwas' }} unsaved={false} onChange={() => undefined} />);
    expect(screen.queryByTestId('model-unknown')).toBeNull();
  });

  it('sperrt den Test bei ungespeicherten Änderungen', () => {
    render(<WorkerProfileModelFields profile={claude} models={claudeModels} unsaved onChange={() => undefined} />);
    expect((screen.getByRole('button', { name: /Profil testen/ }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/zuerst speichern/)).toBeTruthy();
  });

  it('startet den Test und zeigt das tatsächlich verwendete Modell', async () => {
    apiMock.testWorkerProfile.mockResolvedValue({ success: true, run_id: 'r1' });
    apiMock.getExecutionRun.mockResolvedValue({
      id: 'r1', status: 'SUCCESS', summary: 'ok', total_duration_ms: 4200, model_name: 'claude-code-cli · claude-opus-5-5',
    });
    render(<WorkerProfileModelFields profile={claude} models={claudeModels} unsaved={false} onChange={() => undefined} />);
    fireEvent.click(screen.getByRole('button', { name: /Profil testen/ }));
    await waitFor(() => expect(screen.getByTestId('profile-test-result').textContent).toContain('claude-opus-5-5'));
    expect(apiMock.testWorkerProfile).toHaveBeenCalledWith('worker-claude');
  });

  it('zeigt den Fehlertext der CLI bei einem nicht verfügbaren Modell', async () => {
    apiMock.testWorkerProfile.mockResolvedValue({ success: true, run_id: 'r2' });
    apiMock.getExecutionRun.mockResolvedValue({
      id: 'r2', status: 'FAILED', summary: "There's an issue with the selected model (gibt-es-nicht).", total_duration_ms: 900, model_name: 'x',
    });
    render(<WorkerProfileModelFields profile={claude} models={claudeModels} unsaved={false} onChange={() => undefined} />);
    fireEvent.click(screen.getByRole('button', { name: /Profil testen/ }));
    await waitFor(() => expect(screen.getByTestId('profile-test-result').textContent).toContain('issue with the selected model'));
  });

  it('zeigt, warum ein Test nicht startet', async () => {
    apiMock.testWorkerProfile.mockResolvedValue({ success: false, error: 'Profil nicht gefunden.' });
    render(<WorkerProfileModelFields profile={claude} models={claudeModels} unsaved={false} onChange={() => undefined} />);
    fireEvent.click(screen.getByRole('button', { name: /Profil testen/ }));
    await waitFor(() => expect(screen.getByTestId('profile-test-result').textContent).toContain('Profil nicht gefunden'));
    expect(apiMock.getExecutionRun).not.toHaveBeenCalled();
  });
});
