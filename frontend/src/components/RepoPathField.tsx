import type { ReactNode } from 'react';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';

/** Meldung des Backends, wenn der Repo-Pfad nicht zum Worker passt (TW-889); sonst leer. */
export function repoPathError(err: unknown): string {
  const { code, detail } = (err ?? {}) as { code?: string; detail?: string };
  return code === 'repo_path_invalid' ? detail || 'Der Repo-Pfad passt nicht zum Worker.' : '';
}

interface Props {
  id: string;
  value: string;
  error: string;
  placeholder: string;
  onChange: (value: string) => void;
  children?: ReactNode;
}

export default function RepoPathField({ id, value, error, placeholder, onChange, children }: Props) {
  return (
    <>
      <InputText
        id={id}
        className="w-full p-inputtext-sm font-mono"
        placeholder={placeholder}
        value={value}
        invalid={!!error}
        aria-invalid={!!error}
        aria-describedby={`${id}-hinweis`}
        onChange={(e) => onChange(e.target.value)}
      />
      {error && <Message severity="error" text={error} className="w-full justify-content-start text-xs mt-1" />}
      <small id={`${id}-hinweis`} className="text-500 block mt-1">
        Leer lassen, dann trägt KIKokon den Pfad unter der Repo-Wurzel des Workers ein. {children}
      </small>
    </>
  );
}
