import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import { CompliancePage } from './CompliancePage';
import { api } from '../api/client';
import type { DataProcessingRecord } from '../types';

vi.mock('../context/UserContext', () => ({ useUser: () => ({ currentUser: { role: 'ADMIN' } }) }));

const projectMock = vi.hoisted(() => ({ sbom_vuln_medium: 0 }));

vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({
    projects: [{ id: 'proj-1', name: 'KIKokon', description: '', threads: [], ...projectMock }],
    activeProjectId: null,
  }),
}));

vi.mock('../context/ToastContext', () => ({
  useNotify: () => ({
    success: vi.fn(),
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
  }),
}));

const MOCK_RECORDS: DataProcessingRecord[] = [
  {
    id: 'rec-1',
    project_id: 'proj-1',
    project_name: 'KIKokon',
    activity_name: 'Benutzer-Authentifizierung',
    description: 'OIDC Login',
    data_categories: ['Benutzerkennung'],
    affected_groups: 'Mitarbeitende',
    data_origin: 'Direkterhebung',
    recipients: ['Interne DB'],
    processing_systems: ['OIDC Proxy'],
    retention_period: '90 Tage',
    legal_basis: 'LEGAL_OBLIGATION',
    is_third_country_transfer: false,
    technical_measures: 'TLS 1.3',
    created_at: '2026-11-01T10:00:00Z',
    updated_at: '2026-11-01T10:00:00Z',
  },
  {
    id: 'rec-2',
    project_id: 'proj-1',
    project_name: 'KIKokon',
    activity_name: 'KI-Assistenz Protokollierung',
    description: 'Prompt-Logs',
    data_categories: ['Prompt-Metadaten'],
    affected_groups: 'Projektteam',
    data_origin: 'System',
    recipients: ['Interne DB'],
    processing_systems: ['AI-Gateway'],
    retention_period: '12 Monate',
    legal_basis: 'LEGITIMATE_INTEREST',
    is_third_country_transfer: false,
    technical_measures: 'RBAC',
    created_at: '2026-11-01T10:00:00Z',
    updated_at: '2026-11-01T10:00:00Z',
  },
];

async function selectDropdownOption(dropdown: HTMLElement, label: string) {
  fireEvent.click(dropdown);
  const item = await waitFor(() => {
    const items = Array.from(document.querySelectorAll('.p-dropdown-item'));
    const match = items.find((el) => el.textContent?.trim() === label);
    if (!match) {
      throw new Error(`Dropdown option "${label}" not found`);
    }
    return match as HTMLElement;
  });
  fireEvent.click(item);
}

describe('CompliancePage Verarbeitungsverzeichnis Filter (INC000343398)', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getGdprRecords').mockResolvedValue(MOCK_RECORDS);
    vi.spyOn(api, 'getSecurityAlerts').mockResolvedValue([]);
    vi.spyOn(api, 'getCheckCatalogs').mockResolvedValue([]);
  });

  it('shows all entries when "Alle Rechtsgrundlagen" is selected initially, after filtering, or via clear button', async () => {
    const { container } = render(
      <PrimeReactProvider>
        <MemoryRouter>
          <CompliancePage section="gdpr" />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    // Initially both entries are visible
    await waitFor(() => {
      expect(screen.getByText('Benutzer-Authentifizierung')).toBeTruthy();
      expect(screen.getByText('KI-Assistenz Protokollierung')).toBeTruthy();
    });

    const dropdown = container.querySelector('.p-dropdown') as HTMLElement;
    expect(dropdown).toBeTruthy();

    // Open dropdown and select "Alle Rechtsgrundlagen"
    await selectDropdownOption(dropdown, 'Alle Rechtsgrundlagen');

    // Both records must still be displayed!
    expect(screen.getByText('Benutzer-Authentifizierung')).toBeTruthy();
    expect(screen.getByText('KI-Assistenz Protokollierung')).toBeTruthy();

    // Select a specific legal basis
    await selectDropdownOption(dropdown, 'LEGAL_OBLIGATION');

    expect(screen.getByText('Benutzer-Authentifizierung')).toBeTruthy();
    expect(screen.queryByText('KI-Assistenz Protokollierung')).toBeNull();

    // Switch back to "Alle Rechtsgrundlagen"
    await selectDropdownOption(dropdown, 'Alle Rechtsgrundlagen');

    expect(screen.getByText('Benutzer-Authentifizierung')).toBeTruthy();
    expect(screen.getByText('KI-Assistenz Protokollierung')).toBeTruthy();

    // Select another specific legal basis and reset via clear icon
    await selectDropdownOption(dropdown, 'LEGITIMATE_INTEREST');
    expect(screen.queryByText('Benutzer-Authentifizierung')).toBeNull();
    expect(screen.getByText('KI-Assistenz Protokollierung')).toBeTruthy();

    const clearIcon = container.querySelector('.p-dropdown-clear-icon') as HTMLElement;
    expect(clearIcon).toBeTruthy();
    fireEvent.pointerUp(clearIcon);

    expect(screen.getByText('Benutzer-Authentifizierung')).toBeTruthy();
    expect(screen.getByText('KI-Assistenz Protokollierung')).toBeTruthy();
    expect(container.querySelector('.p-dropdown-clear-icon')).toBeNull();
  });

  it('combines search query with legal basis filter and restores search matches on "Alle Rechtsgrundlagen"', async () => {
    const { container } = render(
      <PrimeReactProvider>
        <MemoryRouter>
          <CompliancePage section="gdpr" />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    await waitFor(() => {
      expect(screen.getByText('Benutzer-Authentifizierung')).toBeTruthy();
      expect(screen.getByText('KI-Assistenz Protokollierung')).toBeTruthy();
    });

    const searchInput = screen.getByPlaceholderText(/Suche \(Tätigkeit/i);
    const dropdown = container.querySelector('.p-dropdown') as HTMLElement;

    // Filter to LEGITIMATE_INTEREST + search for "Authentifizierung" -> 0 matches
    await selectDropdownOption(dropdown, 'LEGITIMATE_INTEREST');
    fireEvent.change(searchInput, { target: { value: 'Authentifizierung' } });
    expect(screen.queryByText('Benutzer-Authentifizierung')).toBeNull();

    // Reset legal basis to "Alle Rechtsgrundlagen" -> search match appears again
    await selectDropdownOption(dropdown, 'Alle Rechtsgrundlagen');
    expect(screen.getByText('Benutzer-Authentifizierung')).toBeTruthy();
    expect(screen.queryByText('KI-Assistenz Protokollierung')).toBeNull();
  });

  it('imports a check catalog markdown file from the compliance page', async () => {
    const importSpy = vi.spyOn(api, 'importCheckCatalogFile').mockResolvedValue({
      created: true,
      updated: false,
      dry_run: false,
      catalog_id: 'cat-1',
      slug: 'pruefkatalog-example',
      name: 'Beispiel-Prüfkatalog',
      version: '1.0',
      section_count: 3,
      item_count: 11,
      mandatory_rule_count: 4,
    });

    render(
      <PrimeReactProvider>
        <MemoryRouter>
          <CompliancePage section="gdpr" />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Prüfkatalog importieren' })).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Prüfkatalog importieren' }));
    const fileInput = (await screen.findByLabelText(
      'Prüfkatalog-Datei (.md, .yaml, .json) *'
    )) as HTMLInputElement;
    const file = new File(['# Beispiel-Prüfkatalog\n- **AUTH-01** OIDC? `JA/NEIN`\n'], 'pruefkatalog.example.md', {
      type: 'text/markdown',
    });
    fireEvent.change(fileInput, { target: { files: [file] } });

    fireEvent.click(screen.getByRole('button', { name: 'Katalog importieren' }));
    await waitFor(() => {
      expect(importSpy).toHaveBeenCalledWith(file);
    });
  });
});

describe('CompliancePage CVE-Ansicht (TW-504)', () => {
  const baseAlert = {
    project_name: 'KIKokon',
    vulnerable_version: '13.0.0',
    status: 'OPEN' as const,
    source: 'CI_AUDIT' as const,
    created_task_id: null,
    created_at: '2026-12-23T10:00:00Z',
    updated_at: '2026-12-23T10:00:00Z',
  };

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getGdprRecords').mockResolvedValue([]);
    vi.spyOn(api, 'getCheckCatalogs').mockResolvedValue([]);
    vi.spyOn(api, 'getSecurityAlerts').mockResolvedValue([
      {
        ...baseAlert,
        id: 'a-1',
        project_id: 'proj-1',
        cve_id: 'CVE-2026-137940',
        package_name: 'pillow',
        patched_version: '',
        severity: 'MEDIUM',
        summary: 'pillow issue',
      },
      {
        ...baseAlert,
        id: 'a-2',
        project_id: 'proj-2',
        cve_id: 'CVE-2026-1',
        package_name: 'other-pkg',
        patched_version: '1.2.3',
        severity: 'LOW',
        summary: 'other issue',
      },
    ]);
  });

  it('zeigt MEDIUM-Fund ohne Fix als „noch kein Fix“ und filtert per Deep-Link nach Projekt', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/schwachstellen?project=proj-1&status=ACTIVE']}>
          <CompliancePage section="cve" />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    await waitFor(() => {
      expect(screen.getByText('pillow')).toBeTruthy();
    });
    expect(screen.getByText('noch kein Fix')).toBeTruthy();
    expect(screen.getByText('MEDIUM')).toBeTruthy();
    expect(screen.queryByText('other-pkg')).toBeNull();
  });

  it('zeigt die Fix-Version, wenn eine verfügbar ist', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/schwachstellen']}>
          <CompliancePage section="cve" />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    await waitFor(() => {
      expect(screen.getByText('other-pkg')).toBeTruthy();
    });
    expect(screen.getByText('1.2.3')).toBeTruthy();
    expect(screen.getAllByText('noch kein Fix')).toHaveLength(1);
  });
});

describe('CompliancePage: leere CVE-Liste erklären', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    projectMock.sbom_vuln_medium = 1;
    vi.spyOn(api, 'getGdprRecords').mockResolvedValue([]);
    vi.spyOn(api, 'getCheckCatalogs').mockResolvedValue([]);
  });
  afterEach(() => {
    projectMock.sbom_vuln_medium = 0;
  });

  const renderCve = () =>
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/schwachstellen?project=proj-1&status=ACTIVE']}>
          <CompliancePage section="cve" />
        </MemoryRouter>
      </PrimeReactProvider>
    );

  it('weist auf fehlende Einzelmeldungen hin, wenn das CI-Audit offene CVEs zählt', async () => {
    vi.spyOn(api, 'getSecurityAlerts').mockResolvedValue([]);
    renderCve();
    expect(await screen.findByText(/zählt offene CVEs \(KIKokon: 1\).*Einzelmeldungen/)).toBeInTheDocument();
  });

  it('zeigt den Hinweis nicht, wenn auch das CI-Audit nichts zählt', async () => {
    projectMock.sbom_vuln_medium = 0;
    vi.spyOn(api, 'getSecurityAlerts').mockResolvedValue([]);
    renderCve();
    await screen.findByText('Keine passenden Sicherheitswarnungen.');
    expect(screen.queryByText(/Einzelmeldungen/)).toBeNull();
  });

  it('zeigt Ladefehler sichtbar an', async () => {
    vi.spyOn(api, 'getSecurityAlerts').mockRejectedValue(new Error('API Fehler (500): Test'));
    renderCve();
    expect(await screen.findByText(/Laden fehlgeschlagen.*API Fehler \(500\): Test/)).toBeInTheDocument();
    expect(screen.queryByText(/Einzelmeldungen/)).toBeNull();
  });
});
