import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const seen = vi.hoisted(() => ({ props: null as any }));
const apiMock = vi.hoisted(() => ({ getApplications: vi.fn(), getAllApplicationDependencies: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('./MermaidDiagram', () => ({
  MermaidDiagram: (props: any) => {
    seen.props = props;
    return <pre data-testid="diagram">{props.code}</pre>;
  },
}));

import { ApplicationDependencyMap } from './ApplicationDependencyMap';

const app = (id: string, name: string, criticality = 'MEDIUM') => ({ id, name, criticality, service_type: 'APPLICATION', lifecycle_status: 'IN_OPERATION' });
const APPS = [app('shop', 'Shop', 'CRITICAL'), app('idp', 'Keycloak'), app('pi', 'Raspberry Pi'), app('wiki', 'Wiki')];
const DEPS = [
  { id: 'd1', source_id: 'shop', target_id: 'idp', kind: 'AUTHENTICATES_VIA', status: 'CONFIRMED', embedded_version: '' },
  { id: 'd2', source_id: 'wiki', target_id: 'pi', kind: 'RUNS_ON', status: 'PROPOSED', embedded_version: '' },
];

function renderMap(onOpenApplication = vi.fn()) {
  render(
    <PrimeReactProvider>
      <ApplicationDependencyMap onOpenApplication={onOpenApplication} />
    </PrimeReactProvider>,
  );
  return onOpenApplication;
}

describe('ApplicationDependencyMap', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    seen.props = null;
    apiMock.getApplications.mockResolvedValue(APPS);
    apiMock.getAllApplicationDependencies.mockResolvedValue(DEPS);
  });

  it('zeichnet die bestätigten Abhängigkeiten des ganzen Katalogs', async () => {
    renderMap();
    const code = (await screen.findByTestId('diagram')).textContent || '';
    expect(code).toContain('["Shop"]');
    expect(code).toContain('-- "authentifiziert über" -->');
    expect(code).not.toContain('Wiki');
    expect(screen.getByText(/2 Anwendungen, 1 Abhängigkeit\./)).toBeInTheDocument();
    expect(apiMock.getApplications).toHaveBeenCalledWith();
  });

  it('blendet Vorschläge auf Wunsch gestrichelt ein', async () => {
    renderMap();
    await screen.findByTestId('diagram');
    fireEvent.click(screen.getByLabelText('Vorschläge zeigen (1)'));
    await waitFor(() => expect(screen.getByTestId('diagram').textContent).toContain('-. "läuft auf ?" .->'));
    expect(screen.getByText(/4 Anwendungen, 2 Abhängigkeiten\./)).toBeInTheDocument();
  });

  it('stellt per Klick eine Anwendung in den Mittelpunkt und führt von dort in den Katalog', async () => {
    const onOpen = renderMap();
    await screen.findByTestId('diagram');
    expect(screen.queryByRole('button', { name: /im Katalog öffnen/ })).not.toBeInTheDocument();
    const shopNode = Object.values(seen.props.nodes as Record<string, any>).find((n) => n.title.startsWith('Shop'));
    shopNode.onClick();
    expect(await screen.findByText(/Zu sehen ist, was „Shop“ braucht, und was davon abhängt\./)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '„Shop“ im Katalog öffnen' }));
    expect(onOpen).toHaveBeenCalledWith(APPS[0]);
    expect(screen.getByLabelText('Auch Anwendungen ohne Abhängigkeit')).toBeDisabled();
  });

  it('sagt, was zu tun ist, wenn es noch keine Abhängigkeit gibt', async () => {
    apiMock.getAllApplicationDependencies.mockResolvedValue([]);
    renderMap();
    expect(await screen.findByText(/noch keine Abhängigkeit hinterlegt/)).toBeInTheDocument();
    expect(screen.queryByTestId('diagram')).not.toBeInTheDocument();
  });

  it('zeigt einen Ladefehler in der Seite', async () => {
    apiMock.getAllApplicationDependencies.mockRejectedValue(new Error('API Fehler (500): kaputt'));
    renderMap();
    expect(await screen.findByText('API Fehler (500): kaputt')).toBeInTheDocument();
  });
});
