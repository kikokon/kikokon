import type { CommentKind } from '../types';

/** Zweck eines Kommentars für die KI-Umsetzung. */
export const COMMENT_KIND_LABELS: Record<CommentKind, string> = {
  HINWEIS: 'Hinweis',
  ANWEISUNG: 'Anweisung',
  VORPRUEFUNG: 'Vorprüfung',
};

export const COMMENT_KIND_HELP: Record<CommentKind, string> = {
  HINWEIS: 'Geht als unverbindlicher Kontext in die KI-Umsetzung.',
  ANWEISUNG: 'Verbindlicher Auftrag für die KI-Umsetzung. Nur nach persönlicher Anmeldung als Administrator, Architekt oder Product Owner.',
  VORPRUEFUNG: 'Frage an eine lesende KI-Prüfung oder deren Ergebnis. Geht nur als Kontext in die Umsetzung, nicht als Auftrag.',
};

/** Auswahl beim Schreiben: leer = KIKokon entscheidet (Frage an einen KI-Agenten = Vorprüfung). */
export const COMMENT_KIND_OPTIONS: { label: string; value: CommentKind | '' }[] = [
  { label: 'Art: automatisch', value: '' },
  { label: 'Hinweis', value: 'HINWEIS' },
  { label: 'Anweisung', value: 'ANWEISUNG' },
  { label: 'Vorprüfung', value: 'VORPRUEFUNG' },
];

/** Auswahl beim Bearbeiten: Die Art steht fest, „automatisch“ gibt es nicht mehr. */
export const COMMENT_KIND_EDIT_OPTIONS = COMMENT_KIND_OPTIONS.filter((o) => o.value !== '');

export const commentKind = (comment: { kind?: string | null }): CommentKind =>
  comment.kind === 'ANWEISUNG' || comment.kind === 'VORPRUEFUNG' ? comment.kind : 'HINWEIS';

/** Kennzeichnung im Stream; ein gewöhnlicher Hinweis bekommt keine. */
export const commentKindTag = (
  comment: { kind?: string | null },
): { label: string; severity: 'info' | 'secondary'; help: string } | null => {
  const kind = commentKind(comment);
  if (kind === 'ANWEISUNG') return { label: 'Anweisung', severity: 'info', help: COMMENT_KIND_HELP.ANWEISUNG };
  if (kind === 'VORPRUEFUNG') return { label: 'Vorprüfung · kein Auftrag', severity: 'secondary', help: COMMENT_KIND_HELP.VORPRUEFUNG };
  return null;
};
