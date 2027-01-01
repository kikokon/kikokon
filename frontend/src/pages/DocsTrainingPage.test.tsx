import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { MemoryRouter } from 'react-router-dom';

const apiMock = vi.hoisted(() => ({
  getProjects: vi.fn(),
  getRoleDocs: vi.fn(),
  syncProjectWithForgejo: vi.fn(),
  createRoleDoc: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({ activeProjectId: null }),
}));
vi.mock('../context/SettingsContext', () => ({
  useSettings: () => ({ settings: { default_training_audience: 'Endanwender & Support' } }),
}));
vi.mock('../context/ToastContext', () => ({
  useNotify: () => ({ info: vi.fn(), error: vi.fn(), success: vi.fn(), warn: vi.fn() }),
}));
vi.mock('../components/TaskFlowView', () => ({ TaskFlowView: () => <div /> }));
vi.mock('../components/KIKokonOverview', () => ({ KIKokonOverview: () => <div /> }));
vi.mock('../components/MarkdownViewer', () => ({ MarkdownViewer: () => <div /> }));
vi.mock('../components/ThreadDocsModal', () => ({ ThreadDocsModal: () => null }));

import { DocsTrainingPage } from './DocsTrainingPage';

describe('DocsTrainingPage Links ohne verschachtelte Buttons (TW-586)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getProjects.mockResolvedValue([]);
    apiMock.getRoleDocs.mockResolvedValue([]);
  });

  it('rendert „Anpassen“ als gestylten Link ohne verschachteltes button-Element', async () => {
    const { container } = render(
      <PrimeReactProvider>
        <MemoryRouter>
          <DocsTrainingPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    const adjustLink = await screen.findByRole('link', { name: 'Anpassen' });
    expect(adjustLink).toHaveAttribute('href', '/settings');
    expect(adjustLink).toHaveClass('p-button', 'p-component', 'p-button-outlined', 'p-button-secondary', 'p-button-sm');
    expect(adjustLink.querySelector('button')).toBeNull();
    expect(container.querySelectorAll('a button, button a, a a, button button')).toHaveLength(0);
  });

  it('rendert alle drei Reiter in der TabView-Leiste für den mobilen Zeilenumbruch (TW-584)', async () => {
    const { container } = render(
      <PrimeReactProvider>
        <MemoryRouter>
          <DocsTrainingPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    await screen.findByRole('link', { name: 'Anpassen' });
    const tabList = container.querySelector('.p-tabview .p-tabview-nav');
    expect(tabList).not.toBeNull();
    const tabs = Array.from(tabList?.querySelectorAll('[role="tab"]') ?? []).map((el) => el.textContent?.trim());
    expect(tabs).toEqual([
      'Thread-Dokus & Schulungsunterlagen (0)',
      'Rollen-Dokumentations-Pool (0)',
      'So läuft ein Task',
    ]);
  });
});
