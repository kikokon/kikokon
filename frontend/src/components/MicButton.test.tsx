import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MicButton } from './MicButton';
import { appendDictation } from '../hooks/useSpeechInput';

const notify = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
const settings = vi.hoisted(() => ({ current: { speech_input_enabled: true, speech_input_language: 'de-AT' } as Record<string, unknown> }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notify }));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: settings.current }) }));

class FakeRecognition {
  static last: FakeRecognition | null = null;
  lang = '';
  continuous = false;
  interimResults = true;
  onresult: ((e: any) => void) | null = null;
  onerror: ((e: any) => void) | null = null;
  onend: (() => void) | null = null;
  started = false;
  aborted = false;
  constructor() {
    FakeRecognition.last = this;
  }
  start() {
    this.started = true;
  }
  stop() {
    this.onend?.();
  }
  abort() {
    this.aborted = true;
  }
}

describe('MicButton (TW-109)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    FakeRecognition.last = null;
    settings.current = { speech_input_enabled: true, speech_input_language: 'de-AT' };
    (window as any).webkitSpeechRecognition = FakeRecognition;
  });
  afterEach(() => {
    delete (window as any).webkitSpeechRecognition;
    delete (window as any).SpeechRecognition;
  });

  it('bleibt unsichtbar, wenn die Spracheingabe abgeschaltet ist oder der Browser sie nicht kann', () => {
    settings.current = { speech_input_enabled: false };
    const { container, rerender } = render(<MicButton value="" onChange={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
    settings.current = { speech_input_enabled: true };
    delete (window as any).webkitSpeechRecognition;
    rerender(<MicButton value="" onChange={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('hängt nur fertig erkannte Abschnitte an den aktuellen Text an', () => {
    const onChange = vi.fn();
    const { rerender } = render(<MicButton value="Bitte prüfe" onChange={onChange} />);
    fireEvent.click(screen.getByRole('button', { name: 'Text diktieren' }));
    const rec = FakeRecognition.last!;
    expect(rec.interimResults).toBe(false);
    expect([rec.started, rec.lang, rec.continuous]).toEqual([true, 'de-AT', true]);
    expect(screen.getByRole('button', { name: 'Aufnahme beenden' })).toHaveAttribute('aria-pressed', 'true');

    act(() => rec.onresult?.({ resultIndex: 0, results: [{ isFinal: false, 0: { transcript: 'den' } }] }));
    expect(onChange).not.toHaveBeenCalled();
    act(() => rec.onresult?.({ resultIndex: 0, results: [{ isFinal: true, 0: { transcript: ' den Filter im Board ' } }] }));
    expect(onChange).toHaveBeenLastCalledWith('Bitte prüfe den Filter im Board');

    // Der Nutzer hat inzwischen weitergetippt: angehängt wird an den neuen Stand
    rerender(<MicButton value="Bitte prüfe den Filter im Board. Danke" onChange={onChange} />);
    act(() => rec.onresult?.({ resultIndex: 1, results: [{ isFinal: true, 0: { transcript: 'alt' } }, { isFinal: true, 0: { transcript: 'und die Suche' } }] }));
    expect(onChange).toHaveBeenLastCalledWith('Bitte prüfe den Filter im Board. Danke und die Suche');

    fireEvent.click(screen.getByRole('button', { name: 'Aufnahme beenden' }));
    expect(screen.getByRole('button', { name: 'Text diktieren' })).toBeInTheDocument();
  });

  it('meldet einen abgelehnten Mikrofonzugriff verständlich und schweigt bei Stille', () => {
    render(<MicButton value="" onChange={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Text diktieren' }));
    const rec = FakeRecognition.last!;
    act(() => rec.onerror?.({ error: 'no-speech' }));
    expect(notify.error).not.toHaveBeenCalled();
    act(() => rec.onerror?.({ error: 'not-allowed' }));
    expect(notify.error).toHaveBeenCalledWith(expect.stringContaining('Zugriff auf das Mikrofon abgelehnt'));
  });

  it('beendet die Aufnahme, wenn das Feld verschwindet', () => {
    const { unmount } = render(<MicButton value="" onChange={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Text diktieren' }));
    const rec = FakeRecognition.last!;
    unmount();
    expect(rec.aborted).toBe(true);
  });

  it('setzt diktierten Text sauber an', () => {
    expect(appendDictation('', ' Hallo ')).toBe('Hallo');
    expect(appendDictation('Zeile eins\n', 'Zeile zwei')).toBe('Zeile eins\nZeile zwei');
    expect(appendDictation('Text', '   ')).toBe('Text');
  });
});
