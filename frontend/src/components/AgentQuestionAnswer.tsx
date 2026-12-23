import { useState } from 'react';
import { Button } from 'primereact/button';
import { InputTextarea } from 'primereact/inputtextarea';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';

interface Props {
  questionId: string;
  options: string[];
  disabled?: boolean;
  /** Hinweis, warum die Antwort gesperrt ist (z. B. fehlende Rolle). */
  disabledHint?: string;
  onAnswered?: () => void;
}

/**
 * Antwort auf eine Rückfrage der KI: eine der Optionen oder ein eigener Text.
 * Die Knöpfe liegen untereinander, sobald es eng wird – auch am Handy gut zu treffen.
 */
export function AgentQuestionAnswer({ questionId, options, disabled = false, disabledHint, onAnswered }: Props) {
  const notify = useNotify();
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const locked = disabled || busy;

  const send = async (answer: string) => {
    const value = answer.trim();
    if (!value) return;
    setBusy(true);
    try {
      const res = await api.answerAgentQuestion(questionId, value);
      if (res.note) notify.warn(res.note);
      else notify.success('Antwort gespeichert. Die KI arbeitet auf demselben Stand weiter.');
      setText('');
      onAnswered?.();
    } catch (err: any) {
      notify.error(err.message || 'Die Antwort konnte nicht gespeichert werden.');
      onAnswered?.(); // z. B. schon beantwortet: Anzeige neu laden
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-column gap-2" data-testid={`question-answer-${questionId}`}>
      {options.length > 0 && (
        <div className="flex flex-column md:flex-row md:flex-wrap gap-2">
          {options.map((option) => (
            <Button
              key={option}
              type="button"
              size="small"
              outlined
              label={option}
              className="w-full md:w-auto text-left"
              style={{ minHeight: '2.5rem' }}
              disabled={locked}
              onClick={() => void send(option)}
            />
          ))}
        </div>
      )}
      <div className="flex flex-column md:flex-row gap-2">
        <InputTextarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={1}
          autoResize
          maxLength={4000}
          placeholder="Eigene Antwort"
          aria-label="Eigene Antwort auf die Rückfrage"
          className="flex-1 text-sm"
          disabled={locked}
        />
        <Button
          type="button"
          size="small"
          icon="pi pi-send"
          label="Antworten"
          className="w-full md:w-auto"
          disabled={locked || !text.trim()}
          loading={busy}
          onClick={() => void send(text)}
        />
      </div>
      {disabled && disabledHint && <small className="text-600">{disabledHint}</small>}
    </div>
  );
}
