import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import { CompliancePage } from './CompliancePage';
import { api } from '../api/client';
import type { DataProcessingRecord } from '../types';

vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({
    projects: [{ id: 'proj-1', name: 'KIKokon', description: '', threads: [] }],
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
