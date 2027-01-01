import { useCallback, useEffect, useRef, useState } from 'react';

/** Minimaler Ausschnitt der Web Speech API (in TypeScript nicht überall typisiert). */
interface RecognitionResultEvent {
  resultIndex: number;
  results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }>;
}
interface Recognition {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((event: RecognitionResultEvent) => void) | null;
  onerror: ((event: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}
type RecognitionCtor = new () => Recognition;

export function getSpeechRecognition(): RecognitionCtor | null {
  if (typeof window === 'undefined') return null;
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

const ERROR_TEXT: Record<string, string> = {
  'not-allowed': 'Der Browser hat den Zugriff auf das Mikrofon abgelehnt. Bitte in den Seiteneinstellungen des Browsers erlauben.',
  'service-not-allowed': 'Die Spracherkennung ist in diesem Browser gesperrt.',
  'audio-capture': 'Es wurde kein Mikrofon gefunden.',
  network: 'Die Spracherkennung des Browsers ist nicht erreichbar (sie braucht eine Internetverbindung).',
  'language-not-supported': 'Der Browser unterstützt die eingestellte Sprache nicht.',
};

/** Hängt diktierten Text an: mit Leerzeichen, wenn davor schon Text steht. */
export function appendDictation(previous: string, spoken: string): string {
  const text = spoken.trim();
  if (!text) return previous;
  if (!previous) return text;
  return /\s$/.test(previous) ? `${previous}${text}` : `${previous} ${text}`;
}

/**
 * Spracheingabe über die Spracherkennung des Browsers (TW-109).
 * Liefert nur fertig erkannte Abschnitte. Die Aufnahme verarbeitet der Browser bzw. dessen Hersteller,
 * nicht KIKokon; deshalb ist die Funktion in den Einstellungen abschaltbar.
 */
export function useSpeechInput(lang: string, onText: (text: string) => void, onError: (message: string) => void) {
  const [listening, setListening] = useState(false);
  const recognition = useRef<Recognition | null>(null);
  const handlers = useRef({ onText, onError });
  handlers.current = { onText, onError };
  const supported = getSpeechRecognition() !== null;

  const stop = useCallback(() => {
    recognition.current?.stop();
  }, []);

  const start = useCallback(() => {
    const Ctor = getSpeechRecognition();
    if (!Ctor || recognition.current) return;
    const rec = new Ctor();
    rec.lang = lang || 'de-DE';
    rec.continuous = true;
    rec.interimResults = false;
    rec.onresult = (event) => {
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const result = event.results[i];
        if (result.isFinal && result[0]?.transcript) handlers.current.onText(result[0].transcript);
      }
    };
    rec.onerror = (event) => {
      const code = event.error || '';
      if (code === 'no-speech' || code === 'aborted') return; // Stille oder eigenes Beenden ist kein Fehler
      handlers.current.onError(ERROR_TEXT[code] || `Die Spracherkennung meldet einen Fehler (${code || 'unbekannt'}).`);
    };
    rec.onend = () => {
      recognition.current = null;
      setListening(false);
    };
    recognition.current = rec;
    try {
      rec.start();
      setListening(true);
    } catch {
      recognition.current = null;
      setListening(false);
      handlers.current.onError('Die Spracherkennung konnte nicht gestartet werden.');
    }
  }, [lang]);

  // Beim Verlassen der Seite oder Schließen des Dialogs die Aufnahme beenden
  useEffect(
    () => () => {
      recognition.current?.abort();
      recognition.current = null;
    },
    [],
  );

  return { supported, listening, start, stop };
}
