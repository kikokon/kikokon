import { useRef } from 'react';
import { Button } from 'primereact/button';
import { useSettings } from '../context/SettingsContext';
import { useNotify } from '../context/ToastContext';
import { appendDictation, useSpeechInput } from '../hooks/useSpeechInput';

interface Props {
  /** Aktueller Text des Feldes. */
  value: string;
  /** Der diktierte Abschnitt wurde angehängt. */
  onChange: (next: string) => void;
  disabled?: boolean;
  className?: string;
}

/**
 * Mikrofon-Knopf für große Textfelder (TW-109). Erscheint nur, wenn die Spracheingabe in den
 * Einstellungen eingeschaltet ist und der Browser sie kann. Diktierter Text wird angehängt.
 */
export function MicButton({ value, onChange, disabled, className }: Props) {
  const { settings } = useSettings();
  const notify = useNotify();
  const latest = useRef({ value, onChange });
  latest.current = { value, onChange };

  const speech = useSpeechInput(
    settings.speech_input_language || 'de-DE',
    (text) => latest.current.onChange(appendDictation(latest.current.value, text)),
    (message) => notify.error(message),
  );

  if (!settings.speech_input_enabled || !speech.supported) return null;

  return (
    <Button
      type="button"
      size="small"
      text={!speech.listening}
      severity={speech.listening ? 'danger' : 'secondary'}
      icon={speech.listening ? 'pi pi-stop-circle' : 'pi pi-microphone'}
      label={speech.listening ? 'Aufnahme beenden' : undefined}
      aria-label={speech.listening ? 'Aufnahme beenden' : 'Text diktieren'}
      aria-pressed={speech.listening}
      tooltip={
        speech.listening
          ? 'Die Aufnahme läuft. Erkannter Text wird angehängt.'
          : 'Text diktieren. Die Sprache erkennt Ihr Browser; je nach Browser geht die Aufnahme dafür an dessen Hersteller.'
      }
      tooltipOptions={{ position: 'top' }}
      disabled={disabled}
      className={className}
      onClick={() => (speech.listening ? speech.stop() : speech.start())}
    />
  );
}
