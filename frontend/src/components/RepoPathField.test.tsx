import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import RepoPathField, { repoPathError } from './RepoPathField';

describe('RepoPathField (TW-889)', () => {
  it('zeigt die Meldung am Feld und gibt Eingaben weiter', () => {
    const onChange = vi.fn();
    render(<RepoPathField id="pfad" value="relativ" error="Der Repo-Pfad muss absolut sein." placeholder="z. B. /srv/x" onChange={onChange} />);
    expect(screen.getByText('Der Repo-Pfad muss absolut sein.')).toBeInTheDocument();
    const field = screen.getByPlaceholderText('z. B. /srv/x');
    expect(field).toHaveAttribute('aria-invalid', 'true');
    fireEvent.change(field, { target: { value: '/srv/y' } });
    expect(onChange).toHaveBeenCalledWith('/srv/y');
  });

  it('erkennt nur die Meldung zum Repo-Pfad', () => {
    expect(repoPathError({ code: 'repo_path_invalid', detail: 'Unpassend' })).toBe('Unpassend');
    expect(repoPathError({ code: 'csrf_failed', detail: 'x' })).toBe('');
    expect(repoPathError(new Error('x'))).toBe('');
    expect(repoPathError(undefined)).toBe('');
  });
});
