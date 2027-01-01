import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';

const apiMock = vi.hoisted(() => ({
  getDesignGuides: vi.fn(),
  createDesignGuide: vi.fn(),
  updateDesignGuide: vi.fn(),
  uploadDesignGuideTokens: vi.fn(),
  deleteDesignGuide: vi.fn(),
  importDesignGuides: vi.fn(),
  importDesignGuidesFile: vi.fn(),
  getImplementationTemplates: vi.fn(),
  createImplementationTemplate: vi.fn(),
  updateImplementationTemplate: vi.fn(),
  approveImplementationTemplate: vi.fn(),
  draftImplementationTemplate: vi.fn(),
  deleteImplementationTemplate: vi.fn(),
  getSuperpowersSkills: vi.fn(),
}));

const notifyMock = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
  warn: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));

import { DesignGuidesPanel } from './DesignGuidesPanel';

describe('DesignGuidesPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getDesignGuides.mockResolvedValue([
      {
        id: 'dg-1',
        name: 'Landesdesign Musterland',
        description: 'Design System',
        penpot_ref: 'http://192.0.2.183:9001',
        tokens_version: '1.0.0',
        tokens_json: { primary: '#1b6b3a' },
        tokens_filename: 'tokens.json',
        tokens_updated_at: '2026-12-16T12:00:00Z',
        created_at: '2026-12-16T12:00:00Z',
        updated_at: '2026-12-16T12:00:00Z',
      },
    ]);
    apiMock.getImplementationTemplates.mockResolvedValue([
      {
        id: 'tpl-1',
        name: 'Landesdesign mit Angular Material/CDK',
        description: 'Erste Vorlage',
        design_guide_id: 'dg-1',
        design_guide_name: 'Landesdesign Musterland',
        dummy_profile: 'WEB_MOCK',
        technology: 'jakarta-angular',
        git_url: 'http://192.0.2.221:3030/team/demo-verzeichnis-jakarta.git',
        repo_path: '/home/runner/repos/demo-verzeichnis-jakarta',
        template_path: 'docs/landesdesign',
        skill_id: 'jakarta-angular',
        component_library: 'Angular Material / CDK',
        pinned_commit: 'ede0f177a3b2d481a0f4f1e063194f07af6e94ec',
        status: 'DRAFT',
        created_at: '2026-12-16T12:00:00Z',
        updated_at: '2026-12-16T12:00:00Z',
      },
    ]);
    apiMock.getSuperpowersSkills.mockResolvedValue([
      { id: 'jakarta-angular', name: 'Jakarta EE 11, WildFly 42, Gradle und Angular', phase: 'IMPLEMENTATION' },
    ]);
    apiMock.approveImplementationTemplate.mockResolvedValue({
      id: 'tpl-1',
      status: 'APPROVED',
      name: 'Landesdesign mit Angular Material/CDK',
    });
    apiMock.uploadDesignGuideTokens.mockResolvedValue({
      id: 'dg-1',
      name: 'Landesdesign Musterland',
      tokens_version: '2.0.0',
      tokens_filename: 'new-tokens.json',
      tokens_json: { primary: '#005533' },
    });
    apiMock.importDesignGuidesFile.mockResolvedValue({
      guides_created: 1,
      guides_updated: 0,
      templates_created: 1,
      templates_updated: 0,
      guide_names: ['Beispiel-Designsystem'],
      template_names: ['Beispiel-Vorlage (Web-UI)'],
      dry_run: false,
      source_type: 'FILE',
      source_ref: '',
    });
  });

  it('shows design guides, templates and allows approving a draft template', async () => {
    render(
      <PrimeReactProvider>
        <DesignGuidesPanel />
      </PrimeReactProvider>,
    );

    await waitFor(() => {
      expect(screen.getAllByText('Landesdesign Musterland').length).toBeGreaterThan(0);
    });
    expect(screen.getByText('Landesdesign mit Angular Material/CDK')).toBeTruthy();
    expect(screen.getByText('Angular Material / CDK')).toBeTruthy();
    expect(screen.getByText('docs/landesdesign')).toBeTruthy();
    expect(screen.getByText('ede0f177')).toBeTruthy();
    expect(screen.getByText('Entwurf')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Freigeben' }));
    await waitFor(() => {
      expect(apiMock.approveImplementationTemplate).toHaveBeenCalledWith('tpl-1');
    });
  });

  it('uploads token JSON with version for a design guide', async () => {
    render(
      <PrimeReactProvider>
        <DesignGuidesPanel />
      </PrimeReactProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Tokens hochladen' })).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Tokens hochladen' }));
    const versionInput = await screen.findByLabelText('Token-Version *');
    fireEvent.change(versionInput, { target: { value: '2.0.0' } });

    const fileInput = screen.getByLabelText('Token-JSON-Datei *') as HTMLInputElement;
    const file = new File([JSON.stringify({ primary: '#005533' })], 'new-tokens.json', { type: 'application/json' });
    fireEvent.change(fileInput, { target: { files: [file] } });

    fireEvent.click(screen.getByRole('button', { name: 'Token-Export speichern' }));
    await waitFor(() => {
      expect(apiMock.uploadDesignGuideTokens).toHaveBeenCalledWith('dg-1', file, '2.0.0');
    });
  });

  it('imports a design guides YAML bundle file via the import dialog', async () => {
    render(
      <PrimeReactProvider>
        <DesignGuidesPanel />
      </PrimeReactProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Importieren' })).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Importieren' }));
    const fileInput = (await screen.findByLabelText('Import-Datei (YAML oder JSON) *')) as HTMLInputElement;
    const bundle = new File(['design_guides:\n  - name: Beispiel-Designsystem\n'], 'design-guides.example.yaml', {
      type: 'application/x-yaml',
    });
    fireEvent.change(fileInput, { target: { files: [bundle] } });

    fireEvent.click(screen.getByRole('button', { name: 'Import starten' }));
    await waitFor(() => {
      expect(apiMock.importDesignGuidesFile).toHaveBeenCalledWith(bundle);
    });
  });

  it('nutzt responsiveLayout="stack" für Design Guides und Umsetzungsvorlagen (TW-587)', async () => {
    render(
      <PrimeReactProvider>
        <DesignGuidesPanel />
      </PrimeReactProvider>,
    );
    await waitFor(() => {
      expect(screen.getAllByText('Landesdesign Musterland').length).toBeGreaterThan(0);
    });
    const tables = Array.from(document.querySelectorAll('.p-datatable'));
    expect(tables).toHaveLength(2);
    for (const table of tables) {
      expect(table).toHaveClass('p-datatable-responsive-stack');
    }
  });
});
