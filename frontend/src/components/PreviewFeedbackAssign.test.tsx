import '@testing-library/jest-dom/vitest';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PreviewFeedbackAssign } from './PreviewFeedbackAssign';

const apiMock = vi.hoisted(() => ({
  assignPreviewFeedback: vi.fn(),
  createTaskFromPreviewFeedback: vi.fn(),
  retryPreviewFeedbackSuggestion: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warn: vi.fn(), info: vi.fn() }));

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    status: number;
    detail: string;
    constructor(status: number, detail: string) {
      super(detail);
      this.status = status;
      this.detail = detail;
    }
  },
  api: apiMock,
}));

vi.mock('../context/ToastContext', () => ({
  useNotify: () => notifyMock,
}));

describe('PreviewFeedbackAssign', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('ordnet per Auswahl-Liste einer Story zu wenn keine Kandidaten markiert sind', async () => {
    const onAssigned = vi.fn();
    apiMock.assignPreviewFeedback.mockResolvedValue({
      feedback_id: 12,
      task_id: 't-1',
      task_key: 'TW-101',
      comment_id: 'c-1',
      attachment_id: null,
    });

    render(
      <PreviewFeedbackAssign
        feedbackId={12}
        stories={[
          { task_id: 't-1', task_key: 'TW-101', title: 'Login-Maske', is_candidate: false },
          { task_id: 't-2', task_key: 'TW-102', title: 'Dashboard', is_candidate: false },
        ]}
        onAssigned={onAssigned}
      />
    );

    const submit = screen.getByRole('button', { name: /Als Hinweis übernehmen/i });
    expect(submit).toBeDisabled();

    const trigger = screen.getByLabelText('Story für Vorschau-Feedback auswählen').closest('.p-dropdown')!;
    fireEvent.click(trigger);
    fireEvent.click(await screen.findByText('TW-101 · Login-Maske'));

    expect(submit).toBeEnabled();
    fireEvent.click(submit);

    await waitFor(() => expect(apiMock.assignPreviewFeedback).toHaveBeenCalledWith(12, 't-1'));
    await waitFor(() => expect(onAssigned).toHaveBeenCalledTimes(1));
    expect(notifyMock.success).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(submit).toBeDisabled());
  });

  it('sperrt die Zuordnung mit Berechtigungshinweis für Nicht-POs', () => {
    render(
      <PreviewFeedbackAssign
        feedbackId={15}
        stories={[{ task_id: 't-1', task_key: 'TW-101', title: 'Login-Maske', is_candidate: true }]}
        disabled
        disabledHint="Vorschau-Feedback bearbeiten erfordert Rolle Product Owner oder Admin (aktuell: DEVELOPER)."
      />
    );

    expect(screen.getByRole('button', { name: /TW-101/i })).toBeDisabled();
    expect(screen.getByRole('button', { name: /Als Hinweis übernehmen/i })).toBeDisabled();
    expect(screen.getByRole('button', { name: /Neuen Task anlegen/i })).toBeDisabled();
    expect(screen.getByText(/erfordert Rolle Product Owner oder Admin/i)).toBeInTheDocument();
  });

  it('zeigt KI-Vorschlag mit Begründung, legt bei Bedarf neuen Task an und hängt an alle Kandidaten', async () => {
    const onAssigned = vi.fn();
    apiMock.assignPreviewFeedback.mockResolvedValue({
      feedback_id: 22,
      task_id: 't-1',
      task_key: 'TW-101',
      comment_id: 'c-1',
      attachment_id: null,
      assigned_task_ids: ['t-1'],
      assigned_task_keys: ['TW-101'],
    });
    apiMock.createTaskFromPreviewFeedback.mockResolvedValue({
      feedback_id: 22,
      task_id: 't-new',
      task_key: 'TW-200',
      task_title: 'Neuer Task',
      attachment_id: null,
    });

    const { rerender } = render(
      <PreviewFeedbackAssign
        feedbackId={22}
        stories={[
          { task_id: 't-1', task_key: 'TW-101', title: 'Login-Maske', is_candidate: true },
          { task_id: 't-2', task_key: 'TW-102', title: 'Dashboard', is_candidate: true },
        ]}
        aiStatus="done"
        aiTaskId="t-1"
        aiTaskKey="TW-101"
        aiTaskTitle="Login-Maske"
        aiReason="touch_surface nennt LoginForm.tsx auf /login."
        onAssigned={onAssigned}
      />
    );

    expect(screen.getByText(/touch_surface nennt LoginForm\.tsx/i)).toBeInTheDocument();
    const aiBtn = screen.getByRole('button', { name: /KI-Vorschlag übernehmen \(TW-101\)/i });
    const allBtn = screen.getByRole('button', { name: /An alle markierten Stories/i });
    const createBtn = screen.getByRole('button', { name: /Neuen Task anlegen/i });

    fireEvent.click(aiBtn);
    await waitFor(() => expect(apiMock.assignPreviewFeedback).toHaveBeenCalledWith(22, 't-1'));
    await waitFor(() => expect(onAssigned).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(allBtn).toBeEnabled());

    fireEvent.click(allBtn);
    await waitFor(() => expect(apiMock.assignPreviewFeedback).toHaveBeenCalledWith(22, undefined, ['t-1', 't-2']));
    await waitFor(() => expect(onAssigned).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(createBtn).toBeEnabled());

    fireEvent.click(createBtn);
    await waitFor(() => expect(apiMock.createTaskFromPreviewFeedback).toHaveBeenCalledWith(22));
    await waitFor(() => expect(onAssigned).toHaveBeenCalledTimes(3));
    expect(notifyMock.success).toHaveBeenCalledTimes(3);
    await waitFor(() => expect(createBtn).toBeEnabled());

    rerender(
      <PreviewFeedbackAssign
        feedbackId={23}
        stories={[{ task_id: 't-1', task_key: 'TW-101', title: 'Login-Maske', is_candidate: false }]}
        aiStatus="running"
      />
    );
    expect(screen.getByText(/KI-Vorschlag wird im Worker ermittelt/i)).toBeInTheDocument();
  });
});
