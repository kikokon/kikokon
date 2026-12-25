import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { BuildProfileHint } from './BuildProfileHint';

const getRepoHealth = vi.fn();
vi.mock('../api/client', () => ({ api: { getRepoHealth: (id: string) => getRepoHealth(id) } }));

describe('BuildProfileHint (TW-230)', () => {
  beforeEach(() => getRepoHealth.mockReset());

  it('zeigt das vom Worker gemeldete Profil und die Abweichungswarnung', async () => {
    getRepoHealth.mockResolvedValue({
      supported: true,
      base_branch: 'main',
      build_profile: 'jakarta-angular',
      project_build_profile: '',
      build_profile_warning: 'In den Prüfbefehlen des Projekts fehlt tw-verify-jakarta-angular.',
    });
    render(<BuildProfileHint projectId="p1" />);
    expect(await screen.findByText('jakarta-angular')).toBeInTheDocument();
    expect(screen.getByText(/fehlt tw-verify-jakarta-angular/)).toBeInTheDocument();
    expect(getRepoHealth).toHaveBeenCalledWith('p1');
  });

  it('zeigt ohne Repo-Profil die Projektkonfiguration ohne Warnung', async () => {
    getRepoHealth.mockResolvedValue({ supported: true, build_profile: '', build_profile_warning: '' });
    render(<BuildProfileHint projectId="p1" />);
    expect(await screen.findByText('kein Profil (Projektkonfiguration)')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('bleibt leer, wenn der Worker kein Profil meldet (schläft oder ältere Routen)', async () => {
    getRepoHealth.mockResolvedValue({ supported: false, message: 'Worker schläft' });
    const { container } = render(<BuildProfileHint projectId="p1" />);
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
  });
});
