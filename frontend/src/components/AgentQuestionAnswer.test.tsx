import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';

const apiMock = vi.hoisted(() => ({ answerAgentQuestion: vi.fn() }));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));

import { AgentQuestionAnswer } from './AgentQuestionAnswer';

const renderAnswer = (props: Partial<Parameters<typeof AgentQuestionAnswer>[0]> = {}) =>
  render(
    <PrimeReactProvider>
      <AgentQuestionAnswer questionId="q-1" options={['Behalten', 'Später entfernen']} {...props} />
    </PrimeReactProvider>,
  );

describe('AgentQuestionAnswer', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.answerAgentQuestion.mockResolvedValue({ question: {}, followup_run_id: 'run-2', note: '' });
  });

  it('schickt die gewählte Option als Antwort', async () => {
    const onAnswered = vi.fn();
    renderAnswer({ onAnswered });
    fireEvent.click(screen.getByRole('button', { name: 'Behalten' }));
    await waitFor(() => expect(apiMock.answerAgentQuestion).toHaveBeenCalledWith('q-1', 'Behalten'));
    await waitFor(() => expect(onAnswered).toHaveBeenCalledTimes(1));
    expect(notifyMock.success).toHaveBeenCalled();
  });

  it('schickt eine eigene Antwort erst, wenn Text da ist', async () => {
    renderAnswer();
    const send = screen.getByRole('button', { name: 'Antworten' });
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Eigene Antwort auf die Rückfrage'), { target: { value: '  Erst im nächsten Release  ' } });
    fireEvent.click(send);
    await waitFor(() => expect(apiMock.answerAgentQuestion).toHaveBeenCalledWith('q-1', 'Erst im nächsten Release'));
  });

  it('zeigt den Hinweis des Servers, wenn kein Folgelauf startet', async () => {
    apiMock.answerAgentQuestion.mockResolvedValue({ question: {}, followup_run_id: null, note: 'Es wurde kein neuer Lauf gestartet.' });
    renderAnswer();
    fireEvent.click(screen.getByRole('button', { name: 'Später entfernen' }));
    await waitFor(() => expect(notifyMock.warn).toHaveBeenCalledWith('Es wurde kein neuer Lauf gestartet.'));
  });

  it('lädt nach einer abgelehnten (doppelten) Antwort neu und sperrt ohne Berechtigung', async () => {
    apiMock.answerAgentQuestion.mockRejectedValue(new Error('Diese Rückfrage ist bereits beantwortet oder überholt.'));
    const onAnswered = vi.fn();
    const { unmount } = renderAnswer({ onAnswered });
    fireEvent.click(screen.getByRole('button', { name: 'Behalten' }));
    await waitFor(() => expect(notifyMock.error).toHaveBeenCalledWith('Diese Rückfrage ist bereits beantwortet oder überholt.'));
    expect(onAnswered).toHaveBeenCalledTimes(1);
    unmount();

    renderAnswer({ disabled: true, disabledHint: 'Nur für PO.' });
    expect(screen.getByRole('button', { name: 'Behalten' })).toBeDisabled();
    expect(screen.getByText('Nur für PO.')).toBeInTheDocument();
  });
});
