import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SkillsManager } from './SkillsManager';
import { api } from '../api/client';

const notify = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notify }));
vi.mock('../api/client', () => ({
  api: {
    listManagedSkills: vi.fn(),
    getSkillLimits: vi.fn(),
    createSkill: vi.fn(),
    updateSkill: vi.fn(),
    resetSkill: vi.fn(),
    deleteSkill: vi.fn(),
    importSkill: vi.fn(),
  },
}));

const builtin = {
  id: 'test-driven-development', name: 'Test-Driven Development (TDD)', phase: 'IMPLEMENTATION', is_implementation_default: true,
  token_weight: '~120 tokens', instruction: 'SKILL: TDD\nErst der Test.', builtin: true, customized: true, source: '', is_enabled: true,
} as any;
const own = {
  id: 'land-standard', name: 'Landesstandard', phase: 'REVIEW', token_weight: '~20 tokens', instruction: 'SKILL: LAND\nHalte die Vorgaben ein.',
  builtin: false, customized: false, source: 'Import: SKILL.md', is_enabled: true, updated_by: 'morgan',
} as any;

describe('SkillsManager (TW-11)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.listManagedSkills).mockResolvedValue([builtin, own]);
    vi.mocked(api.getSkillLimits).mockResolvedValue({ max_instruction_chars: 60, min_instruction_chars: 20 });
  });

  it('zeigt eingebaute und eigene Skills mit ihren Möglichkeiten', async () => {
    render(<SkillsManager />);
    const fixed = await screen.findByTestId('skill-test-driven-development');
    expect(within(fixed).getByText('eingebaut')).toBeInTheDocument();
    expect(within(fixed).getByText('Text angepasst')).toBeInTheDocument();
    expect(within(fixed).getByRole('button', { name: 'Zurücksetzen' })).toBeInTheDocument();
    expect(within(fixed).queryByRole('button', { name: /löschen/ })).not.toBeInTheDocument();
    expect(within(fixed).queryByRole('button', { name: 'Abschalten' })).not.toBeInTheDocument();

    const mine = screen.getByTestId('skill-land-standard');
    expect(within(mine).getByText('eigener Skill')).toBeInTheDocument();
    expect(within(mine).getByText(/Import: SKILL.md · zuletzt geändert von morgan/)).toBeInTheDocument();
    expect(within(mine).getByRole('button', { name: 'Landesstandard löschen' })).toBeInTheDocument();
    expect(within(mine).queryByRole('button', { name: 'Zurücksetzen' })).not.toBeInTheDocument();
  });

  it('ändert bei einem eingebauten Skill nur Name und Text', async () => {
    vi.mocked(api.updateSkill).mockResolvedValue(builtin);
    render(<SkillsManager />);
    fireEvent.click(within(await screen.findByTestId('skill-test-driven-development')).getByRole('button', { name: 'Bearbeiten' }));
    expect(await screen.findByText(/Kennung und Phase sind fest/)).toBeInTheDocument();
    expect(screen.queryByLabelText('Phase')).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Anweisung an die KI/), { target: { value: 'SKILL: TDD\nErst der rote Test, dann der Code.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
    await waitFor(() =>
      expect(api.updateSkill).toHaveBeenCalledWith('test-driven-development', {
        name: 'Test-Driven Development (TDD)', instruction: 'SKILL: TDD\nErst der rote Test, dann der Code.',
      }),
    );
    await waitFor(() => expect(notify.success).toHaveBeenCalled());
  });

  it('legt einen eigenen Skill an, sperrt bei zu langem Text und zeigt Fehler im Dialog', async () => {
    render(<SkillsManager />);
    fireEvent.click(await screen.findByRole('button', { name: 'Eigener Skill' }));
    fireEvent.change(await screen.findByLabelText(/Kennung/), { target: { value: ' Haus-Regeln ' } });
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: 'Hausregeln' } });
    fireEvent.change(screen.getByLabelText(/Anweisung an die KI/), { target: { value: 'x'.repeat(61) } });
    expect(screen.getByText(/61 von höchstens 60 Zeichen/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Speichern' })).toBeDisabled();

    fireEvent.change(screen.getByLabelText(/Anweisung an die KI/), { target: { value: 'SKILL: HAUS\nHalte dich an die Hausregeln.' } });
    vi.mocked(api.createSkill).mockRejectedValueOnce(new Error('Einen Skill mit der Kennung „haus-regeln“ gibt es schon.'));
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
    expect(await screen.findByText(/gibt es schon/)).toBeInTheDocument();
    expect(screen.getByLabelText(/Name/)).toHaveValue('Hausregeln'); // Eingaben bleiben

    vi.mocked(api.createSkill).mockResolvedValueOnce(own);
    fireEvent.click(screen.getByRole('button', { name: 'Speichern' }));
    await waitFor(() => expect(api.createSkill).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.createSkill).mock.calls[1][0]).toEqual({
      id: 'haus-regeln', name: 'Hausregeln', phase: 'ANY', instruction: 'SKILL: HAUS\nHalte dich an die Hausregeln.',
    });
    await waitFor(() => expect(notify.success).toHaveBeenCalledWith('Skill „Hausregeln“ wurde angelegt.'));
  });

  it('importiert den eingefügten Inhalt einer SKILL.md', async () => {
    vi.mocked(api.importSkill).mockResolvedValue(own);
    render(<SkillsManager />);
    fireEvent.click(await screen.findByRole('button', { name: 'SKILL.md importieren' }));
    fireEvent.change(await screen.findByLabelText(/Inhalt der SKILL.md/), { target: { value: '# Review\n\nLies den Diff.' } });
    fireEvent.click(screen.getByLabelText('Gleichnamigen eigenen Skill überschreiben'));
    fireEvent.click(screen.getByRole('button', { name: 'Importieren' }));
    await waitFor(() =>
      expect(api.importSkill).toHaveBeenCalledWith({ markdown: '# Review\n\nLies den Diff.', filename: '', phase: 'ANY', overwrite: true }),
    );
  });

  it('schaltet einen eigenen Skill ab', async () => {
    vi.mocked(api.updateSkill).mockResolvedValue({ ...own, is_enabled: false });
    render(<SkillsManager />);
    fireEvent.click(within(await screen.findByTestId('skill-land-standard')).getByRole('button', { name: 'Abschalten' }));
    await waitFor(() => expect(api.updateSkill).toHaveBeenCalledWith('land-standard', { is_enabled: false }));
    await waitFor(() => expect(notify.success).toHaveBeenCalledWith('„Landesstandard“ ist abgeschaltet.'));
  });
});
