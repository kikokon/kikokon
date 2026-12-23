import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const themeMock = vi.hoisted(() => ({ applyTheme: vi.fn() }));
vi.mock('../utils/theme', async (original) => ({ ...(await original<typeof import('../utils/theme')>()), applyTheme: themeMock.applyTheme }));
vi.mock('../utils/clientLog', () => ({ reportClientLog: vi.fn() }));

import { ThemeProvider, useTheme } from './ThemeContext';
import { brandLogoUrl } from '../utils/branding';
import { reportClientLog } from '../utils/clientLog';

function Probe() {
  const { theme, toggleTheme } = useTheme();
  return (
    <button type="button" onClick={toggleTheme}>
      {theme} {brandLogoUrl({}, theme)}
    </button>
  );
}

describe('ThemeProvider (TW-169)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    themeMock.applyTheme.mockResolvedValue(undefined);
  });

  it('schaltet um, merkt sich die Wahl und wechselt das mitgelieferte Logo', async () => {
    render(<ThemeProvider><Probe /></ThemeProvider>);
    expect(screen.getByRole('button')).toHaveTextContent('light /brand/KIKokon-horizontal-light.svg');
    expect(themeMock.applyTheme).toHaveBeenLastCalledWith('light');
    fireEvent.click(screen.getByRole('button'));
    expect(await screen.findByText('dark /brand/KIKokon-horizontal-dark.svg')).toBeInTheDocument();
    expect(localStorage.getItem('tw_theme')).toBe('dark');
    await waitFor(() => expect(themeMock.applyTheme).toHaveBeenLastCalledWith('dark'));
    fireEvent.click(screen.getByRole('button'));
    expect(await screen.findByText('light /brand/KIKokon-horizontal-light.svg')).toBeInTheDocument();
    expect(localStorage.getItem('tw_theme')).toBe('light');
  });

  it('startet im gemerkten Modus', () => {
    localStorage.setItem('tw_theme', 'dark');
    render(<ThemeProvider><Probe /></ThemeProvider>);
    expect(screen.getByRole('button')).toHaveTextContent('dark');
    expect(themeMock.applyTheme).toHaveBeenCalledWith('dark');
  });

  it('bleibt benutzbar, wenn das dunkle Komponenten-Theme nicht lädt, und meldet es ins Log', async () => {
    themeMock.applyTheme.mockRejectedValue(new Error('offline'));
    localStorage.setItem('tw_theme', 'dark');
    render(<ThemeProvider><Probe /></ThemeProvider>);
    await waitFor(() => expect(reportClientLog).toHaveBeenCalledWith('WARNING', expect.stringContaining('offline'), 'theme'));
    expect(screen.getByRole('button')).toHaveTextContent('dark');
  });

  it('lässt ein eigenes Logo aus den Einstellungen in beiden Modi stehen', () => {
    const own = { brand_logo_data_url: 'data:image/png;base64,AAAA' };
    expect(brandLogoUrl(own, 'dark')).toBe(own.brand_logo_data_url);
    expect(brandLogoUrl(own)).toBe(own.brand_logo_data_url);
  });
});
