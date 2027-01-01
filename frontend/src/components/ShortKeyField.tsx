import { InputText } from 'primereact/inputtext';
import { withBase } from '../utils/basePath';

interface Props {
  id: string;
  value: string;
  onChange: (value: string) => void;
}

/** Kürzel eines Projekts oder einer Anwendung für Kurzlinks. Die Regeln prüft der Server. */
export function ShortKeyField({ id, value, onChange }: Props) {
  return (
    <div>
      <label htmlFor={id} className="block text-xs font-bold mb-1">Kürzel</label>
      <InputText
        id={id}
        value={value}
        onChange={(e) => onChange(e.target.value.toUpperCase())}
        maxLength={10}
        placeholder="z. B. KASSE"
        aria-describedby={`${id}-help`}
        className="w-full p-inputtext-sm font-mono"
      />
      <small id={`${id}-help`} className="text-600">
        Optional, 2 bis 10 Zeichen (A–Z, 0–9). Öffnet sich dann direkt über {window.location.origin}{withBase('/')}{value || 'KASSE'}.
      </small>
    </div>
  );
}
