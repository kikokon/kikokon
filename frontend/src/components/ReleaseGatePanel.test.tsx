import type { ComponentProps } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { disabledChanges } from '../test-utils/disabledChanges';
import type { ReleaseGate, ReleaseMergeResult } from '../types';

const apiMock = vi.hoisted(() => ({
  getReleaseGate: vi.fn(),
  approveLinkedTaskPr: vi.fn(),
  mergeRelease: vi.fn(),
  deployReleaseToStage: vi.fn(),
  refreshReleaseBackmerge: vi.fn(),
  getReleaseSemverPreview: vi.fn(),
  assignReleaseVersion: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));

import { ReleaseGatePanel } from './ReleaseGatePanel';
import { outcomeIcon } from '../utils/deployFeedback';

const GATE: ReleaseGate = {
  release_id: 'rel-1',
  is_active: true,
  inactive_reason: '',
  target_branch: 'main',
  merge_allowed: true,
  merge_block_reason: '',
  mergeable_count: 1,
  tasks: [
    { task_id: 't1', task_key: 'TW-1', title: 'Endpunkt', status: 'APPROVED', pr_number: 11, pr_url: 'http://forgejo.test/pulls/11', pr_state: 'approved', pr_state_label: 'approbiert', message: '', open: true },
    { task_id: 't2', task_key: 'TW-2', title: 'Maske', status: 'APPROVED', pr_number: 12, pr_url: 'http://forgejo.test/pulls/12', pr_state: 'conflict', pr_state_label: 'Konflikt', message: 'Bitte „Mit main abgleichen“ und danach erneut „Freigeben“.', open: true },
    { task_id: 't3', task_key: 'TW-3', title: 'Doku', status: 'REVIEW', pr_number: 13, pr_url: 'http://forgejo.test/pulls/13', pr_state: 'merged', pr_state_label: 'gemergt', message: '', open: false },
  ],
  stages: [
    { stage_id: 's-test', name: 'worker-teststage', role: 'TEST', stage_type: 'staging', current_release_version: '', allowed: true, reason: '', note: '' },
    { stage_id: 's-prod', name: 'raspberry-pi', role: 'PROD', stage_type: 'production', current_release_version: '0.9', allowed: false, reason: 'Das Release ist noch nicht bestätigt auf einer Test-Stage gelaufen.', note: '' },
  ],
};

const RELEASE = { id: 'rel-1', version: '1.0.0', updated_at: '2026-12-08T07:00:00Z', tasks_merged: 1, tasks_total: 3 };

const PREVIEW = { current_highest: 'v1.1.0', next_patch: 'v1.1.1', next_minor: 'v1.2.0', next_major: 'v2.0.0', code_version: '' };
const PROD_GATE: ReleaseGate = { ...GATE, stages: [{ ...GATE.stages[1], allowed: true, reason: '' }] };

function renderPanel(gate: ReleaseGate = GATE, release: ComponentProps<typeof ReleaseGatePanel>['release'] = RELEASE) {
  apiMock.getReleaseGate.mockResolvedValue(gate);
  const onFeedback = vi.fn();
  const onChanged = vi.fn();
  const panel = (shown: typeof release) => (
    <PrimeReactProvider>
      <ReleaseGatePanel projectId="p1" release={shown} onFeedback={onFeedback} onChanged={onChanged} />
    </PrimeReactProvider>
  );
  const { rerender } = render(panel(release));
  return { onFeedback, onChanged, show: (shown: typeof release) => rerender(panel(shown)) };
}

describe('ReleaseGatePanel (TW-120)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getReleaseSemverPreview.mockResolvedValue(PREVIEW);
    apiMock.deployReleaseToStage.mockReset();
  });

  describe('Versionsnummer beim Promote (TW-895)', () => {
    const DRAFT = { ...RELEASE, version: 'DRAFT-44' };
    const done = { success: true, message: 'ok', release_version: 'v1.2.0', release_status: 'DEPLOYED_PROD', stage_name: 'raspberry-pi' };

    it('fragt bei einem Entwurf nach der Nummer und promotet danach damit', async () => {
      const { onChanged, show } = renderPanel(PROD_GATE, DRAFT);
      onChanged.mockImplementation(() => show({ ...DRAFT, version: 'v1.2.0' }));
      apiMock.assignReleaseVersion.mockResolvedValue({ ...DRAFT, version: 'v1.2.0' });
      apiMock.deployReleaseToStage.mockResolvedValue(done);
      fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
      expect(await screen.findByRole('button', { name: 'Jetzt promoten' })).toBeDisabled();
      fireEvent.click(await screen.findByRole('button', { name: 'Minor → v1.2.0' }));
      await waitFor(() => expect(screen.getByRole('button', { name: 'Jetzt promoten' })).toBeEnabled());
      expect(apiMock.assignReleaseVersion).toHaveBeenCalledWith({ kind: 'project', id: 'p1' }, 'rel-1', { custom_version: 'v1.2.0' });
      fireEvent.click(screen.getByRole('button', { name: 'Jetzt promoten' }));
      await waitFor(() => expect(apiMock.deployReleaseToStage).toHaveBeenCalledWith('p1', 'rel-1', 's-prod', true, { closeTasks: true }));
    });

    it('gibt den Promote nach der Vergabe erst frei, wenn der Vergleich mit dem Code fertig ist', async () => {
      const { onChanged, show } = renderPanel(PROD_GATE, DRAFT);
      onChanged.mockImplementation(() => show({ ...DRAFT, version: 'v1.2.0' }));
      apiMock.assignReleaseVersion.mockResolvedValue({ ...DRAFT, version: 'v1.2.0' });
      fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
      const button = await screen.findByRole('button', { name: 'Jetzt promoten' });
      const minor = await screen.findByRole('button', { name: 'Minor → v1.2.0' });
      let answer: (preview: object) => void = () => undefined;
      apiMock.getReleaseSemverPreview.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
      const changes = disabledChanges(button);
      fireEvent.click(minor);
      await waitFor(() => expect(screen.queryByTestId('release-number-form')).not.toBeInTheDocument());
      expect(button).toBeDisabled();
      expect(changes()).toBe(0);
      answer(PREVIEW);
      await waitFor(() => expect(button).toBeEnabled());
    });

    it('nimmt eine eigene Nummer und zeigt, warum der Server sie ablehnt', async () => {
      apiMock.assignReleaseVersion.mockRejectedValue(new Error("Version 'v1.0.0' ist kleiner als die höchste ausgerollte Version v1.1.0."));
      renderPanel(PROD_GATE, DRAFT);
      fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
      fireEvent.change(await screen.findByLabelText('Eigene Nummer'), { target: { value: ' v1.0.0 ' } });
      fireEvent.click(screen.getByRole('button', { name: 'Vergeben' }));
      expect(await screen.findByText(/kleiner als die höchste ausgerollte Version/)).toBeInTheDocument();
      expect(apiMock.assignReleaseVersion).toHaveBeenCalledWith({ kind: 'project', id: 'p1' }, 'rel-1', { custom_version: 'v1.0.0' });
      expect(screen.getByRole('button', { name: 'Jetzt promoten' })).toBeDisabled();
    });

    it('promotet ohne Nummer nur nach Bestätigung, und die gilt nur für dieses eine Mal', async () => {
      apiMock.deployReleaseToStage.mockResolvedValue(done);
      renderPanel(PROD_GATE, DRAFT);
      const open = async () => fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
      await open();
      fireEvent.click(await screen.findByLabelText(/Ohne Versionsnummer promoten/));
      fireEvent.click(screen.getByRole('button', { name: 'Abbrechen' }));
      await open();
      expect(await screen.findByRole('button', { name: 'Jetzt promoten' })).toBeDisabled();
      fireEvent.click(screen.getByLabelText(/Ohne Versionsnummer promoten/));
      fireEvent.click(screen.getByRole('button', { name: 'Jetzt promoten' }));
      await waitFor(() => expect(apiMock.deployReleaseToStage).toHaveBeenCalledWith(
        'p1', 'rel-1', 's-prod', true, { closeTasks: true, withoutVersion: true }));
    });

    it('fragt bei einem schon ausgerollten alten Entwurf nicht', async () => {
      renderPanel(PROD_GATE, { ...DRAFT, deployed_prod_at: '2026-12-01T10:00:00Z' });
      fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
      expect(await screen.findByRole('button', { name: 'Jetzt promoten' })).toBeEnabled();
      expect(screen.queryByTestId('release-number-form')).not.toBeInTheDocument();
    });

    it.each([['1.2.1', true], ['1.2.0', false], ['', false]])('warnt bei Version „%s“ im Code: %s', async (code, warns) => {
      apiMock.getReleaseSemverPreview.mockResolvedValue({ ...PREVIEW, code_version: code });
      renderPanel(PROD_GATE, { ...RELEASE, version: 'v1.2.0' });
      fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
      const button = await screen.findByRole('button', { name: 'Jetzt promoten' });
      await waitFor(() => expect(screen.queryAllByText(/Im Code des Zielstands steht Version/)).toHaveLength(warns ? 1 : 0));
      await waitFor(() => expect(button).toBeEnabled());
      expect(screen.queryAllByText(/Im Code des Zielstands steht Version/)).toHaveLength(warns ? 1 : 0);
    });
  });

  it('zeigt die PR-Lage je Task: approbiert, Konflikt, gemergt', async () => {
    renderPanel();
    const list = await screen.findByRole('list', { name: 'Pull-Requests des Release' });
    expect(within(list).getByText('approbiert')).toBeInTheDocument();
    expect(within(list).getByText('Konflikt')).toBeInTheDocument();
    expect(within(list).getByText('gemergt')).toBeInTheDocument();
    expect(within(list).getByText(/Mit main abgleichen/)).toBeInTheDocument();
    expect(within(list).getByRole('link', { name: 'PR #11' })).toHaveAttribute('href', 'http://forgejo.test/pulls/11');
    expect(apiMock.getReleaseGate).toHaveBeenCalledWith('p1', 'rel-1');
  });

  it('gibt den Merge erst nach Bestätigung frei und nennt Hindernisse mit Taskkürzel und Grund (TW-737)', async () => {
    apiMock.mergeRelease.mockResolvedValue({
      release_id: 'rel-1',
      merged: [{ task_id: 't1', pr_number: 11 }],
      skipped: [{ task_id: 't2', pr_number: 12, reason: 'conflict', message: 'Bitte abgleichen.' }],
    });
    const { onFeedback, onChanged } = renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Merge freigeben (1)' }));
    expect(apiMock.mergeRelease).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: 'Jetzt mergen' }));

    await waitFor(() => expect(apiMock.mergeRelease).toHaveBeenCalledWith('p1', 'rel-1'));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(onFeedback).toHaveBeenCalledWith('1 Pull-Request gemergt (TW-1). Nicht gemergt: TW-2: Konflikt. Bitte abgleichen.');
  });

  const mergeAndRead = async (result: Pick<ReleaseMergeResult, 'merged' | 'skipped'>, tasks = GATE.tasks) => {
    apiMock.mergeRelease.mockResolvedValue({ release_id: 'rel-1', ...result });
    const { onFeedback } = renderPanel({ ...GATE, tasks });
    fireEvent.click(await screen.findByRole('button', { name: 'Merge freigeben (1)' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Jetzt mergen' }));
    await waitFor(() => expect(onFeedback).toHaveBeenCalled());
    return onFeedback.mock.calls[0][0] as string;
  };
  const withoutPr = (task_id: string) =>
    ({ task_id, pr_number: null, reason: 'no_pr', message: 'Für diesen Task ist kein Pull-Request verknüpft.' });

  it('zählt Tasks ohne Pull-Request nur, statt sie einzeln aufzuführen (TW-737)', async () => {
    expect(await mergeAndRead({
      merged: [{ task_id: 't1', pr_number: 11 }],
      skipped: Array.from({ length: 21 }, (_, i) => withoutPr(`ohne-${i}`)),
    })).toBe('1 Pull-Request gemergt (TW-1). 21 Tasks haben noch keinen Pull-Request.');
  });

  it('meldet verständlich, wenn nichts gemergt wurde (TW-737)', async () => {
    expect(await mergeAndRead({ merged: [], skipped: [withoutPr('t3')] }))
      .toBe('Kein Pull-Request gemergt. 1 Task hat noch keinen Pull-Request.');
  });

  it('fasst gleiche Gründe zusammen und bildet die Mehrzahl (TW-737)', async () => {
    const approval = { reason: 'approval_required', message: 'Bitte den aktuellen Pull-Request-Stand in KIKokon freigeben.' };
    expect(await mergeAndRead({
      merged: [{ task_id: 't1', pr_number: 11 }, { task_id: 't2', pr_number: 12 }],
      skipped: [
        { task_id: 't3', pr_number: 13, ...approval },
        { task_id: 'unbekannt', pr_number: 14, ...approval },
        { task_id: 't4', pr_number: 15, reason: 'ci_failure', message: 'CI-Status: failure. Backend-Tests' },
        { task_id: 't5', pr_number: 16, reason: 'forgejo_error', message: 'Forgejo hat den Merge abgelehnt.' },
      ],
    }, [...GATE.tasks, { ...GATE.tasks[0], task_id: 't4', task_key: 'TW-4' }, { ...GATE.tasks[0], task_id: 't5', task_key: 'TW-5' }]))
      .toBe('2 Pull-Requests gemergt (TW-1, TW-2). Nicht gemergt: TW-3, PR #14: Nicht freigegeben. Bitte den aktuellen '
        + 'Pull-Request-Stand in KIKokon freigeben. · TW-4: CI rot. Backend-Tests · TW-5: Forgejo hat den Merge abgelehnt.');
  });

  it('gibt den geladenen PR-Stand frei und bietet danach den Merge an', async () => {
    const sha = 'a'.repeat(40);
    apiMock.approveLinkedTaskPr.mockResolvedValue({ message: 'Stand von PR #11 freigegeben.' });
    const { onFeedback } = renderPanel({
      ...GATE,
      merge_allowed: false,
      mergeable_count: 0,
      tasks: [{ ...GATE.tasks[0], pr_state: 'needs_approval', pr_state_label: 'nicht freigegeben', approval_head_sha: sha }],
    });
    const approveButton = await screen.findByRole('button', { name: 'Diesen PR-Stand freigeben' });
    expect(await screen.findByRole('button', { name: 'Merge freigeben' })).toBeDisabled();
    apiMock.getReleaseGate.mockResolvedValue(GATE);
    fireEvent.click(approveButton);

    await waitFor(() => expect(apiMock.approveLinkedTaskPr).toHaveBeenCalledWith(
      't1', { release_id: 'rel-1', pr_number: 11, head_sha: sha, base: 'main' },
      expect.objectContaining({ role: 'PRODUCT_OWNER' }),
    ));
    expect(await screen.findByRole('button', { name: 'Merge freigeben (1)' })).toBeEnabled();
    expect(onFeedback).toHaveBeenCalledWith('Stand von PR #11 freigegeben.');
    expect(apiMock.mergeRelease).not.toHaveBeenCalled();
  });

  it('zeigt „Merge freigeben“ nur beim aktiven Release', async () => {
    renderPanel({ ...GATE, is_active: false, merge_allowed: false, inactive_reason: 'Nur das aktive Release 0.9 kann zum Merge freigegeben werden.' });
    expect(await screen.findByTestId('merge-inactive')).toHaveTextContent('Nur das aktive Release 0.9');
    expect(screen.queryByRole('button', { name: /Merge freigeben/ })).not.toBeInTheDocument();
  });

  it('sperrt „Merge freigeben“ mit Grund, wenn nichts approbiert ist', async () => {
    renderPanel({ ...GATE, merge_allowed: false, mergeable_count: 0, merge_block_reason: 'Kein approbierter, offener Pull-Request in diesem Release.' });
    expect(await screen.findByRole('button', { name: 'Merge freigeben' })).toBeDisabled();
    expect(screen.getByTestId('merge-block-reason')).toHaveTextContent('Kein approbierter');
  });

  it('bietet Promote nur auf erlaubte Stages an und nennt beim gesperrten Prod den Grund', async () => {
    apiMock.deployReleaseToStage.mockResolvedValue({ success: true, message: 'Release 1.0.0 ausgerollt.', release_version: '1.0.0', release_status: 'DEPLOYED_TEST', stage_name: 'worker-teststage' });
    const { onFeedback } = renderPanel();

    const prod = await screen.findByTestId('gate-stage-s-prod');
    expect(within(prod).getByText('Das Release ist noch nicht bestätigt auf einer Test-Stage gelaufen.')).toBeInTheDocument();
    expect(within(prod).queryByRole('button')).not.toBeInTheDocument();

    fireEvent.click(within(screen.getByTestId('gate-stage-s-test')).getByRole('button', { name: 'Auf worker-teststage ausrollen' }));
    await waitFor(() => expect(apiMock.deployReleaseToStage).toHaveBeenCalledWith('p1', 'rel-1', 's-test', false));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith('✅ Release 1.0.0 ausgerollt.'));
  });

  it('zeigt die Rückführung eines Hotfix nach main und prüft ihren Stand, ohne zu mergen (TW-127)', async () => {
    apiMock.refreshReleaseBackmerge.mockResolvedValue({});
    renderPanel({
      ...GATE,
      backmerge: { state: 'OPEN', number: 40, url: 'http://forgejo.test/pulls/40', conflict: true, message: 'Rückführungs-PR #40 hat einen Konflikt: Bitte hotfix/1.4.1 mit main abgleichen.' },
    });

    const section = await screen.findByTestId('release-backmerge');
    expect(within(section).getByText('Konflikt')).toBeInTheDocument();
    expect(within(section).getByText(/mit main abgleichen/)).toBeInTheDocument();
    expect(within(section).getByRole('link', { name: 'PR #40' })).toHaveAttribute('href', 'http://forgejo.test/pulls/40');
    expect(within(section).getByText(/für Prod gesperrt/)).toBeInTheDocument();
    fireEvent.click(within(section).getByRole('button', { name: 'Stand prüfen' }));
    await waitFor(() => expect(apiMock.refreshReleaseBackmerge).toHaveBeenCalledWith('p1', 'rel-1'));
    expect(apiMock.mergeRelease).not.toHaveBeenCalled();
  });

  it('zeigt ohne Rückführung keinen Abschnitt dazu', async () => {
    renderPanel();
    await screen.findByRole('list', { name: 'Pull-Requests des Release' });
    expect(screen.queryByTestId('release-backmerge')).not.toBeInTheDocument();
  });

  it('promotet nach Prod erst nach Bestätigung', async () => {
    apiMock.deployReleaseToStage.mockResolvedValue({ success: true, message: 'ok', release_version: '1.0.0', release_status: 'DEPLOYED_PROD', stage_name: 'raspberry-pi' });
    renderPanel({ ...GATE, stages: [{ ...GATE.stages[1], allowed: true, reason: '', note: 'Beim Promote wird der Image-Stand gegen den bestätigten Test geprüft.' }] });

    fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
    expect(apiMock.deployReleaseToStage).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Jetzt promoten' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Jetzt promoten' }));
    await waitFor(() => expect(apiMock.deployReleaseToStage).toHaveBeenCalledWith('p1', 'rel-1', 's-prod', true, { closeTasks: true }));
  });
  it('zeigt einen Rollout ohne Digest-Nachweis als ⚠, nicht als Fehler (TW-174)', async () => {
    apiMock.deployReleaseToStage.mockResolvedValue({
      success: false, outcome: 'UNVERIFIED', message: 'Staging aktualisiert. Ausgerollt ohne Digest-Nachweis.',
      release_version: '1.0.0', release_status: 'PLANNED', stage_name: 'worker-teststage',
    });
    const { onFeedback } = renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: 'Auf worker-teststage ausrollen' }));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith('⚠️ Staging aktualisiert. Ausgerollt ohne Digest-Nachweis.'));
    expect(outcomeIcon({ success: false, outcome: 'FAILED' })).toBe('❌');
    expect(outcomeIcon({ success: true, outcome: 'CONFIRMED' })).toBe('✅');
    expect(outcomeIcon({ success: true })).toBe('✅');
  });

  it('zeigt einen ausstehenden Staging-Build mit einer Sanduhr', async () => {
    apiMock.deployReleaseToStage.mockResolvedValue({
      success: false, outcome: 'WAITING_FOR_BUILD', message: 'Build für Commit bbbbbbbbbbbb noch nicht fertig.',
      release_version: '1.0.0', release_status: 'PLANNED', stage_name: 'worker-teststage',
    });
    const { onFeedback } = renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: 'Auf worker-teststage ausrollen' }));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith('⏳ Build für Commit bbbbbbbbbbbb noch nicht fertig.'));
  });

  it('wartet nach dem Prod-Promote den Neustart ab und meldet dann den Stand (TW-174)', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const prodGate = { ...GATE, stages: [{ ...GATE.stages[1], allowed: true, reason: '' }] };
      apiMock.deployReleaseToStage.mockRejectedValue(new TypeError('Failed to fetch'));
      const { onFeedback } = renderPanel(prodGate);
      fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
      await waitFor(() => expect(screen.getByRole('button', { name: 'Jetzt promoten' })).toBeEnabled());
      fireEvent.click(screen.getByRole('button', { name: 'Jetzt promoten' }));
      await waitFor(() => expect(onFeedback).toHaveBeenCalledWith(expect.stringContaining('startet mit dem neuen Stand neu')));
      // erst nicht erreichbar, dann wieder da und mit dem Release vermerkt
      apiMock.getReleaseGate.mockRejectedValueOnce(new TypeError('Failed to fetch'));
      apiMock.getReleaseGate.mockResolvedValue({ ...prodGate, stages: [{ ...prodGate.stages[0], current_release_version: '1.0.0' }] });
      await vi.advanceTimersByTimeAsync(11000);
      await waitFor(() => expect(onFeedback).toHaveBeenCalledWith(expect.stringContaining('✅ Release 1.0.0 läuft auf raspberry-pi')));
      expect(onFeedback).not.toHaveBeenCalledWith(expect.stringContaining('Deploy-Fehler'));
    } finally {
      vi.useRealTimers();
    }
  });

  it('meldet echte Fehler beim Promote weiterhin als Fehler', async () => {
    apiMock.deployReleaseToStage.mockRejectedValue(Object.assign(new Error('API Fehler (409): gesperrt'), { status: 409 }));
    const { onFeedback } = renderPanel({ ...GATE, stages: [{ ...GATE.stages[1], allowed: true, reason: '' }] });
    fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Jetzt promoten' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Jetzt promoten' }));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith('Deploy-Fehler: API Fehler (409): gesperrt'));
  });
  it('nennt im Bestätigungsdialog den Übergangsweg und den Commit, der nach Prod geht (TW-175)', async () => {
    const note = 'Übergangsweg ohne Digest-Nachweis: :staging (Commit 88a0fca, läuft auf der Test-Stage) wird auf :latest und :prod gehängt; das Release wird mit diesem Commit als ausgerollt vermerkt.';
    renderPanel({ ...GATE, stages: [{ ...GATE.stages[1], allowed: true, reason: '', note }] });
    fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/Commit 88a0fca, läuft auf der Test-Stage/)).toBeInTheDocument();
    expect(within(dialog).queryByText(/gegen den bestätigten Test geprüft/)).not.toBeInTheDocument();
  });

  it('graut die DONE-Checkbox mit Grund aus, wenn can_mark_tasks_done false ist (TW-407)', async () => {
    apiMock.deployReleaseToStage.mockResolvedValue({
      success: false, outcome: 'UNVERIFIED', message: 'Ausgerollt ohne Digest-Nachweis.',
      release_version: '1.0.0', release_status: 'PLANNED', stage_name: 'portainer-test',
    });
    renderPanel({
      ...GATE,
      stages: [
        {
          ...GATE.stages[0],
          name: 'portainer-test',
          can_mark_tasks_done: false,
          mark_tasks_done_reason: 'Auf dieser Stage ohne Nachweis nicht möglich.',
        },
        GATE.stages[1],
      ],
    });

    const checkbox = await screen.findByRole('checkbox', { name: /Beim Testdeploy freigegebene Tasks auf DONE setzen/ });
    expect(checkbox).toBeDisabled();
    expect(screen.getByTestId('mark-done-disabled-reason')).toHaveTextContent('Auf dieser Stage ohne Nachweis nicht möglich.');

    fireEvent.click(screen.getByRole('button', { name: 'Auf portainer-test ausrollen' }));
    await waitFor(() => expect(apiMock.deployReleaseToStage).toHaveBeenCalledWith('p1', 'rel-1', 's-test', false));
  });

  it('erlaubt die DONE-Checkbox, wenn can_mark_tasks_done true ist, und sendet true mit (TW-407)', async () => {
    apiMock.deployReleaseToStage.mockResolvedValue({
      success: false, outcome: 'UNVERIFIED', message: 'Staging aktualisiert. 1 Task auf DONE gesetzt.',
      release_version: '1.0.0', release_status: 'PLANNED', stage_name: 'worker-teststage',
    });
    renderPanel({
      ...GATE,
      stages: [
        { ...GATE.stages[0], can_mark_tasks_done: true, mark_tasks_done_reason: '' },
        GATE.stages[1],
      ],
    });

    const checkbox = await screen.findByRole('checkbox', { name: /Beim Testdeploy freigegebene Tasks auf DONE setzen/ });
    expect(checkbox).toBeEnabled();
    expect(screen.queryByTestId('mark-done-disabled-reason')).not.toBeInTheDocument();

    fireEvent.click(checkbox);
    fireEvent.click(screen.getByRole('button', { name: 'Auf worker-teststage ausrollen' }));
    await waitFor(() => expect(apiMock.deployReleaseToStage).toHaveBeenCalledWith('p1', 'rel-1', 's-test', true));
  });

  it('sendet bei gemischten Test-Stages mark_tasks_done nur an Stages mit Nachweis (TW-407)', async () => {
    apiMock.deployReleaseToStage.mockResolvedValue({
      success: false, outcome: 'UNVERIFIED', message: 'Ausgerollt ohne Digest-Nachweis.',
      release_version: '1.0.0', release_status: 'PLANNED', stage_name: 'portainer-test',
    });
    renderPanel({
      ...GATE,
      stages: [
        { ...GATE.stages[0], can_mark_tasks_done: true, mark_tasks_done_reason: '' },
        {
          stage_id: 's-portainer', name: 'portainer-test', role: 'TEST', stage_type: 'staging',
          current_release_version: '', allowed: true, reason: '', note: '',
          can_mark_tasks_done: false, mark_tasks_done_reason: 'Auf dieser Stage ohne Nachweis nicht möglich.',
        },
        GATE.stages[1],
      ],
    });

    const checkbox = await screen.findByRole('checkbox', { name: /Beim Testdeploy freigegebene Tasks auf DONE setzen/ });
    expect(checkbox).toBeEnabled();
    expect(within(screen.getByTestId('gate-stage-s-portainer')).getByText(/Auf dieser Stage ohne Nachweis nicht möglich/)).toBeInTheDocument();

    fireEvent.click(checkbox);
    fireEvent.click(screen.getByRole('button', { name: 'Auf portainer-test ausrollen' }));
    await waitFor(() => expect(apiMock.deployReleaseToStage).toHaveBeenCalledWith('p1', 'rel-1', 's-portainer', false));
  });

  it('zeigt im Prod-Bestätigungsdialog die Checkbox „Tasks im Release auf Geschlossen setzen“ standardmäßig aktiviert und sendet den Wert mit (TW-408)', async () => {
    apiMock.deployReleaseToStage.mockResolvedValue({
      success: true, outcome: 'CONFIRMED', message: 'Release 1.0.0 ausgerollt. 2 Tasks auf Geschlossen gesetzt.',
      release_version: '1.0.0', release_status: 'DEPLOYED_PROD', stage_name: 'raspberry-pi',
    });
    renderPanel({ ...GATE, stages: [{ ...GATE.stages[1], allowed: true, reason: '' }] });

    fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Nach raspberry-pi promoten')).toBeInTheDocument();
    const closeCheckbox = within(dialog).getByRole('checkbox', { name: 'Tasks im Release auf Geschlossen setzen' });
    expect(closeCheckbox).toBeChecked();

    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Jetzt promoten' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Jetzt promoten' }));
    await waitFor(() =>
      expect(apiMock.deployReleaseToStage).toHaveBeenCalledWith('p1', 'rel-1', 's-prod', true, { closeTasks: true }),
    );
  });

  it('sendet closeTasks=false, wenn der Haken im Prod-Dialog entfernt wird (TW-408)', async () => {
    apiMock.deployReleaseToStage.mockResolvedValue({
      success: true, outcome: 'CONFIRMED', message: 'Release 1.0.0 ausgerollt.',
      release_version: '1.0.0', release_status: 'DEPLOYED_PROD', stage_name: 'raspberry-pi',
    });
    renderPanel({ ...GATE, stages: [{ ...GATE.stages[1], allowed: true, reason: '' }] });

    fireEvent.click(await screen.findByRole('button', { name: 'Nach raspberry-pi promoten' }));
    const dialog = await screen.findByRole('dialog');
    const closeCheckbox = within(dialog).getByRole('checkbox', { name: 'Tasks im Release auf Geschlossen setzen' });
    fireEvent.click(closeCheckbox);
    expect(closeCheckbox).not.toBeChecked();

    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Jetzt promoten' })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole('button', { name: 'Jetzt promoten' }));
    await waitFor(() =>
      expect(apiMock.deployReleaseToStage).toHaveBeenCalledWith('p1', 'rel-1', 's-prod', true, { closeTasks: false }),
    );
  });
});
