import { act, fireEvent, render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Dropdown } from 'primereact/dropdown';
import { DomHandler } from 'primereact/utils';
import type { ReactNode } from 'react';
import { AppProviders } from './AppProviders';

vi.mock('./api/client', () => ({
  setSessionExpiredHandler: vi.fn(),
  api: {
    getAuthStatus: vi.fn(async () => ({ authenticated: true, username: 'admin', role: 'ADMIN' })),
    getTeamUsers: vi.fn(async () => []),
    getSettings: vi.fn(async () => ({})),
  },
}));

const OPTIONS = [{ label: 'Eins', value: 1 }, { label: 'Zwei', value: 2 }];

/** Öffnet ein Dropdown und scrollt das Dokument, wie es ein Nutzer bei offener Liste tut. */
async function scrollWithOpenDropdown(wrap: (node: ReactNode) => ReactNode) {
  const errors: string[] = [];
  const onError = (event: ErrorEvent) => {
    errors.push(event.message || String(event.error));
    event.preventDefault();
  };
  window.addEventListener('error', onError);
  const onShow = vi.fn();
  const view = render(<>{wrap(<Dropdown value={1} options={OPTIONS} optionLabel="label" optionValue="value" onChange={() => undefined} onShow={onShow} />)}</>);
  try {
    await act(async () => {});
    fireEvent.click(view.container.querySelector('.p-dropdown-trigger') as Element);
    await waitFor(() => expect(document.querySelector('.p-dropdown-panel')).not.toBeNull());
    // Erst nach dem Einblenden hängt PrimeReact den Scroll-Beobachter an
    await waitFor(() => expect(onShow).toHaveBeenCalled(), { timeout: 3000 });
    fireEvent.scroll(document.body);
    await new Promise((resolve) => setTimeout(resolve, 20));
  } finally {
    window.removeEventListener('error', onError);
    view.unmount();
  }
  return errors;
}

describe('AppProviders', () => {
  beforeEach(() => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    // jsdom kennt kein Layout und findet deshalb keine scrollbaren Eltern; im Browser ist es die Seite selbst
    vi.spyOn(DomHandler, 'getScrollableParents').mockReturnValue([document.body]);
  });
  afterEach(() => vi.restoreAllMocks());

  it('lässt sich bei offenem Dropdown scrollen, ohne dass PrimeReact abstürzt', async () => {
    const errors = await scrollWithOpenDropdown((node) => <AppProviders>{node}</AppProviders>);
    expect(errors).toEqual([]);
  });

  it('ohne PrimeReactProvider wirft genau dieser Ablauf den gemeldeten Fehler', async () => {
    // Gegenprobe: Sie belegt, dass der Test oben den Fehler aus dem Log wirklich trifft
    const errors = await scrollWithOpenDropdown((node) => node);
    expect(errors.join(' ')).toContain('hideOverlaysOnDocumentScrolling');
  });
});
