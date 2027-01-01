import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { SbomComponentList } from '../types';

const apiMock = vi.hoisted(() => ({
  getSbomComponents: vi.fn(),
  downloadSbom: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));

import SbomComponentsDialog from './SbomComponentsDialog';

const LIST: SbomComponentList = {
  owner_kind: 'application',
  owner_id: 'app-1',
  owner_name: 'Login-Modul',
  commit_sha: 'abc1234def',
  scanner: 'trivy',
  sbom_format: 'CycloneDX 1.5',
  updated_at: '2026-12-20T10:00:00Z',
  has_document: true,
  components: [
    { name: 'react', version: '19.0.0', type: 'library', license: 'MIT', purl: 'pkg:npm/react@19.0.0', vulnerabilities: [] },
    { name: 'django', version: '5.2.0', type: 'library', license: 'BSD-3-Clause', purl: 'pkg:pypi/django@5.2.0',
      vulnerabilities: [{ id: 'CVE-2026-0001', severity: 'HIGH' }] },
    { name: 'gpl-thing', version: '1.0.0', type: 'library', license: 'GPL-3.0-only', purl: 'pkg:npm/gpl-thing@1.0.0',
      license_issue: true, vulnerabilities: [{ id: 'CVE-2026-0002', severity: 'LOW' }] },
  ],
};

function renderDialog() {
  return render(
    <PrimeReactProvider>
      <SbomComponentsDialog visible onHide={vi.fn()} kind="application" ownerId="app-1" ownerName="Login-Modul" />
    </PrimeReactProvider>,
  );
}

async function chooseOption(label: string, option: string) {
  const dropdown = screen.getByLabelText(label).closest('.p-dropdown') as HTMLElement;
  fireEvent.click(dropdown);
  const panelItems = () => Array.from(document.querySelectorAll('.p-dropdown-panel .p-dropdown-item')) as HTMLElement[];
  let target: HTMLElement | undefined;
  await waitFor(() => {
    target = panelItems().find((item) => item.textContent?.trim() === option);
    expect(target).toBeTruthy();
  });
  fireEvent.click(target as HTMLElement);
  // Overlay schließt sich erst nach der Animation; erst danach den nächsten Filter öffnen
  await waitFor(() => expect(panelItems()).toHaveLength(0));
}

describe('SbomComponentsDialog (TW-470)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getSbomComponents.mockResolvedValue(LIST);
  });

  it('zeigt Name, Version, Lizenz und CVEs der Komponenten', async () => {
    renderDialog();
    expect(await screen.findByText('django')).toBeTruthy();
    expect(apiMock.getSbomComponents).toHaveBeenCalledWith('application', 'app-1');
    expect(screen.getByText('5.2.0')).toBeTruthy();
    expect(screen.getByText('BSD-3-Clause')).toBeTruthy();
    expect(screen.getByText('CVE-2026-0001 · Hoch')).toBeTruthy();
    expect(screen.getByTestId('sbom-components-count').textContent).toBe('3 von 3 Komponenten');
  });

  it('zeigt auf Wunsch nur Lizenz-Hinweise mit Grund; der Filter ist abschaltbar', async () => {
    render(
      <PrimeReactProvider>
        <SbomComponentsDialog visible onHide={vi.fn()} kind="application" ownerId="app-1" ownerName="Login-Modul" licenseIssuesOnly />
      </PrimeReactProvider>,
    );
    expect(await screen.findByText('gpl-thing')).toBeTruthy();
    expect(screen.queryByText('django')).toBeNull();
    expect(screen.getByText('Hinweis: nicht auf der Positivliste')).toBeVisible();
    const filter = screen.getByRole('checkbox', { name: 'Nur Lizenz-Hinweise' });
    expect(filter).toBeChecked();
    fireEvent.click(filter);
    expect(screen.getByText('django')).toBeTruthy();
  });

  it('sucht und filtert nach Lizenz und Schweregrad', async () => {
    renderDialog();
    await screen.findByText('django');
    const count = () => screen.getByTestId('sbom-components-count').textContent;

    fireEvent.change(screen.getByLabelText('SBOM-Komponenten durchsuchen'), { target: { value: 'reac' } });
    expect(count()).toBe('1 von 3 Komponenten');
    expect(screen.queryByText('django')).toBeNull();
    fireEvent.change(screen.getByLabelText('SBOM-Komponenten durchsuchen'), { target: { value: '' } });

    await chooseOption('Nach Lizenz filtern', 'GPL-3.0-only');
    await waitFor(() => expect(count()).toBe('1 von 3 Komponenten'));
    expect(screen.getByText('gpl-thing')).toBeTruthy();

    await chooseOption('Nach Lizenz filtern', 'Alle Lizenzen');
    await chooseOption('Nach Schweregrad filtern', 'Hoch');
    await waitFor(() => expect(count()).toBe('1 von 3 Komponenten'));
    expect(screen.getByText('django')).toBeTruthy();

    await chooseOption('Nach Schweregrad filtern', 'Ohne CVE');
    await waitFor(() => expect(count()).toBe('1 von 3 Komponenten'));
    expect(screen.getByText('react')).toBeTruthy();
  });

  it('lädt die SBOM-Datei herunter', async () => {
    apiMock.downloadSbom.mockResolvedValue('{"bomFormat":"CycloneDX"}');
    const createUrl = vi.fn(() => 'blob:sbom');
    const revokeUrl = vi.fn();
    Object.assign(URL, { createObjectURL: createUrl, revokeObjectURL: revokeUrl });
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    renderDialog();
    await screen.findByText('django');
    fireEvent.click(screen.getByRole('button', { name: 'SBOM herunterladen' }));

    await waitFor(() => expect(apiMock.downloadSbom).toHaveBeenCalledWith('application', 'app-1'));
    await waitFor(() => expect(clickSpy).toHaveBeenCalled());
    const anchor = clickSpy.mock.contexts[0] as HTMLAnchorElement;
    expect(anchor.download).toBe('sbom-Login-Modul-abc1234def.cdx.json');
    expect(createUrl).toHaveBeenCalled();
    expect(revokeUrl).toHaveBeenCalledWith('blob:sbom');
    clickSpy.mockRestore();
  });

  it('zeigt Ladefehler als Hinweis statt Browser-Dialog', async () => {
    apiMock.getSbomComponents.mockRejectedValue(new Error('API Fehler (404): keine Liste'));
    renderDialog();
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText('API Fehler (404): keine Liste')).toBeTruthy();
  });
});
