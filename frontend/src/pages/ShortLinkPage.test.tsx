import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';

const readFile = (path: string) =>
  (
    globalThis as unknown as {
      process: { getBuiltinModule: (id: string) => { readFileSync: (p: string, enc: string) => string } };
    }
  ).process
    .getBuiltinModule('node:fs')
    .readFileSync(path, 'utf8');

const apiMock = vi.hoisted(() => ({ resolveShortLink: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));

import { ShortLinkPage } from './ShortLinkPage';

const TASK = { kind: 'TASK', id: 't1', label: 'TW-7', title: 'Beleg drucken', context: 'Kasse', route: '/tasks?task=t1' };
const release = (id: string, context: string) => ({
  kind: 'RELEASE', id, label: 'DRAFT-1', title: `Los ${id}`, context, route: `/projects?project=${context}&release=${id}`,
});

const Target = () => {
  const { pathname, search } = useLocation();
  return <p>{`Ziel ${pathname}${search}`}</p>;
};

const open = (path: string) =>
  render(
    <PrimeReactProvider>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/tasks" element={<Target />} />
          <Route path="/projects" element={<Target />} />
          <Route path="*" element={<ShortLinkPage />} />
        </Routes>
      </MemoryRouter>
    </PrimeReactProvider>,
  );

beforeEach(() => vi.clearAllMocks());

it('leitet bei genau einem Treffer sofort weiter', async () => {
  apiMock.resolveShortLink.mockResolvedValue([TASK]);
  open('/tw-7');
  expect(await screen.findByText('Ziel /tasks?task=t1')).toBeInTheDocument();
  expect(apiMock.resolveShortLink).toHaveBeenCalledWith('tw-7');
});

it('bietet bei mehreren Treffern eine Auswahl mit Projekt und Titel an', async () => {
  apiMock.resolveShortLink.mockResolvedValue([release('r1', 'Kasse'), release('r2', 'Lager')]);
  open('/DRAFT-1');
  expect(await screen.findByRole('link', { name: /Kasse.*Los r1/ })).toHaveAttribute('href', '/projects?project=Kasse&release=r1');
  expect(screen.getByRole('link', { name: /Lager.*Los r2/ })).toBeInTheDocument();
});

it('fragt Kürzel mit Projekt vollständig ab', async () => {
  apiMock.resolveShortLink.mockResolvedValue([release('r1', 'Kasse')]);
  open('/KASSE/DRAFT-1');
  expect(await screen.findByText('Ziel /projects?project=Kasse&release=r1')).toBeInTheDocument();
  expect(apiMock.resolveShortLink).toHaveBeenCalledWith('KASSE/DRAFT-1');
});

it('meldet unbekannte Kürzel und Ladefehler verständlich', async () => {
  apiMock.resolveShortLink.mockResolvedValue([]);
  const { unmount } = open('/TW-999');
  expect(await screen.findByText(/„TW-999“ wurde nicht gefunden/)).toBeInTheDocument();
  const homeLink = screen.getByRole('link', { name: 'Zur Übersicht' });
  expect(homeLink).toHaveAttribute('href', '/');
  expect(homeLink).toHaveClass('tw-touch-target', 'inline-flex');
  unmount();
  apiMock.resolveShortLink.mockRejectedValue(new Error('Server nicht erreichbar'));
  open('/TW-7');
  expect(await screen.findByText(/Server nicht erreichbar/)).toBeInTheDocument();
});

it('sperrt alle Seitennamen im Backend als Kürzel', () => {
  const app = readFile('src/App.tsx');
  const pages = [...app.matchAll(/path="\/([a-z-]+)"/g)].map((m) => m[1].toUpperCase());
  const reserved = new Set(readFile('../backend/apps/projects/short_links.py').split(/\s+/));
  // Namen mit Bindestrich oder mehr als 10 Zeichen lässt die Formatregel ohnehin nicht zu
  const possible = pages.filter((name) => /^[A-Z][A-Z0-9]{1,9}$/.test(name));
  expect(possible.length).toBeGreaterThan(5);
  expect(possible.filter((name) => !reserved.has(name))).toEqual([]);
});
