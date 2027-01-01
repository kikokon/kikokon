import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { describe, expect, it, vi } from 'vitest';
import type { ProjectThread } from '../types';
import { ThreadDocsModal } from './ThreadDocsModal';

const mocks = vi.hoisted(() => ({ role: '', updateThreadHandbook: vi.fn() }));
vi.mock('../api/client', () => ({ api: mocks }));
vi.mock('../context/UserContext', () => ({ useUser: () => ({ currentUser: { role: mocks.role } }) }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => ({ success: vi.fn() }) }));
vi.mock('./AttachmentPanel', () => ({ AttachmentPanel: () => null }));
vi.mock('./MarkdownViewer', () => ({ MarkdownViewer: () => null }));

const thread: ProjectThread = {
  id: 'thread', project_id: 'project', title: 'Thema', description: '', objective: '',
  status: 'ACTIVE', phase: 'SPECIFICATION', priority: 'MEDIUM', tags: [],
  task_count: 0, completed_task_count: 0,
};

function openDocs(role: string, public_handbook = false) {
  mocks.role = role;
  const onDocsUpdated = vi.fn();
  render(
    <PrimeReactProvider>
      <ThreadDocsModal visible projectId="project" thread={{ ...thread, public_handbook }}
        onHide={vi.fn()} onDocsUpdated={onDocsUpdated} />
    </PrimeReactProvider>
  );
  return onDocsUpdated;
}

describe('Freigaben', () => {
  it.each([[true, 'Review: anna (dieselbe Person) ✓'], [false, 'Review: anna ✓']])('kennzeichnet dieselbe Person: %s', (same, label) => {
    render(
      <PrimeReactProvider>
        <ThreadDocsModal visible projectId="project" onHide={vi.fn()} onDocsUpdated={vi.fn()}
          thread={{ ...thread, arch_approved_by: 'anna', peer_reviewed_by: 'anna', peer_review_same_person: same }} />
      </PrimeReactProvider>
    );
    expect(screen.getByText(label)).toBeInTheDocument();
  });
});

describe('Im öffentlichen Handbuch', () => {
  it.each(['PRODUCT_OWNER', 'ADMIN'])('speichert den Schalter für %s', async (role) => {
    const enabled = role === 'ADMIN';
    mocks.updateThreadHandbook.mockResolvedValue({ public_handbook: !enabled });
    const refresh = openDocs(role, enabled);
    const toggle = screen.getByRole('switch', { name: 'Im öffentlichen Handbuch' });
    expect(toggle).toHaveProperty('checked', enabled);
    expect(screen.getByText(/COMPLETED/)).toBeInTheDocument();
    fireEvent.click(toggle);
    expect(mocks.updateThreadHandbook).toHaveBeenLastCalledWith('project', 'thread', !enabled);
    await waitFor(() => expect(toggle).toHaveProperty('checked', !enabled));
    expect(refresh).toHaveBeenCalledOnce();
  });

  it.each(['DEVELOPER', 'ARCHITECT', 'SECURITY', 'OPERATOR'])('bleibt für %s verborgen', (role) => {
    openDocs(role, true);
    expect(screen.queryByText('Im öffentlichen Handbuch')).toBeNull();
  });

  it('behält bei einem Fehler den gespeicherten Wert', async () => {
    mocks.updateThreadHandbook.mockRejectedValueOnce(new Error('Speichern fehlgeschlagen'));
    const refresh = openDocs('PRODUCT_OWNER');
    const toggle = screen.getByRole('switch', { name: 'Im öffentlichen Handbuch' });
    fireEvent.click(toggle);
    expect(await screen.findByText('Speichern fehlgeschlagen')).toBeInTheDocument();
    expect(toggle).not.toBeChecked();
    expect(refresh).not.toHaveBeenCalled();
  });
});
