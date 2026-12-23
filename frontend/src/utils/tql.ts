import type { Task, TaskPriority } from '../types';
import { BUILD_STAMP_TIME_ZONE } from './buildStamp';

export interface TqlEvalContext {
  isTaskHeld?: (task: Task) => boolean;
  /** „Jetzt“ für relative Datumsangaben (heute, -7d …); Standard ist die aktuelle Zeit. */
  now?: Date;
  /** Zeitzone für Tagesgrenzen; Standard ist die Zeitzone der Instanz (TW-216), nicht die des Browsers. */
  timeZone?: string;
}

export interface TqlParseSuccess {
  ok: true;
  ast: TqlNode;
}

export interface TqlParseError {
  ok: false;
  error: string;
}

export type TqlParseResult = TqlParseSuccess | TqlParseError;

type TqlOp = '=' | '!=' | '~' | '!~' | '>' | '>=' | '<' | '<=';

type TqlNode =
  | { kind: 'and'; left: TqlNode; right: TqlNode }
  | { kind: 'or'; left: TqlNode; right: TqlNode }
  | { kind: 'not'; inner: TqlNode }
  | { kind: 'flag'; prefix: 'is' | 'has'; name: string }
  | { kind: 'empty'; field: string; negate: boolean }
  | { kind: 'in'; field: string; values: string[]; negate: boolean }
  | { kind: 'cmp'; field: string; op: TqlOp; value: string };

interface Token {
  type:
    | 'LPAREN'
    | 'RPAREN'
    | 'COMMA'
    | 'OP'
    | 'WORD'
    | 'STRING'
    | 'AND'
    | 'OR'
    | 'NOT'
    | 'IN'
    | 'IS'
    | 'EMPTY';
  value: string;
  pos: number;
}

/** Suchfeld -> Zeitstempel am Task. */
const DATE_FIELDS: Record<string, 'created_at' | 'updated_at' | 'completed_at'> = {
  created: 'created_at',
  created_at: 'created_at',
  angelegt: 'created_at',
  erstellt: 'created_at',
  erzeugt: 'created_at',
  updated: 'updated_at',
  updated_at: 'updated_at',
  geaendert: 'updated_at',
  'geändert': 'updated_at',
  aktualisiert: 'updated_at',
  completed: 'completed_at',
  completed_at: 'completed_at',
  resolved: 'completed_at',
  erledigt: 'completed_at',
};

export const TQL_DATE_HELP =
  'Datum als 2026-12-01 oder 01.12.2026, relativ als -7d, -2w, -3m, -1y, oder heute, gestern, woche, monat, jahr.';

/** Zeitzone der Instanz (TIME_ZONE im Backend); bestimmt die Tagesgrenzen der Datumsfelder. */
export const TQL_TIME_ZONE = BUILD_STAMP_TIME_ZONE;

/** Kalendertag (Monat 0-basiert) ohne Zeitzone; Über-/Unterläufe werden wie bei Date normalisiert. */
interface CalendarDay {
  y: number;
  m: number;
  d: number;
}

const normalizeDay = (y: number, m: number, d: number): CalendarDay => {
  const t = new Date(Date.UTC(y, m, d));
  return { y: t.getUTCFullYear(), m: t.getUTCMonth(), d: t.getUTCDate() };
};
const addDays = (day: CalendarDay, days: number) => normalizeDay(day.y, day.m, day.d + days);

const zoneFormatters = new Map<string, Intl.DateTimeFormat>();
function wallClockParts(instant: Date, timeZone: string) {
  let fmt = zoneFormatters.get(timeZone);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat('en-US', {
      timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
    });
    zoneFormatters.set(timeZone, fmt);
  }
  const parts = fmt.formatToParts(instant);
  const get = (type: Intl.DateTimeFormatPartTypes) => Number(parts.find((p) => p.type === type)?.value ?? 0);
  return { y: get('year'), m: get('month') - 1, d: get('day'), h: get('hour'), min: get('minute'), s: get('second') };
}

/** Kalendertag, auf den ein Zeitpunkt in der Zeitzone fällt. */
function dayInZone(instant: Date, timeZone: string): CalendarDay {
  const { y, m, d } = wallClockParts(instant, timeZone);
  return { y, m, d };
}

/** Abstand Ortszeit − UTC in Millisekunden zum gegebenen Zeitpunkt. */
function zoneOffsetMs(instant: number, timeZone: string): number {
  const p = wallClockParts(new Date(instant), timeZone);
  return Date.UTC(p.y, p.m, p.d, p.h, p.min, p.s) - Math.floor(instant / 1000) * 1000;
}

/** Zeitpunkt von 00:00 Ortszeit des Kalendertags in der Zeitzone. */
function startOfDayInZone(day: CalendarDay, timeZone: string): Date {
  const wall = Date.UTC(day.y, day.m, day.d);
  let instant = wall - zoneOffsetMs(wall, timeZone);
  const corrected = wall - zoneOffsetMs(instant, timeZone); // Offset kann sich am Tag selbst ändern (Sommerzeit)
  if (corrected !== instant) instant = corrected;
  return new Date(instant);
}

/**
 * Datumswert der Suchsprache als Zeitraum [start, end) in der Zeitzone der Instanz; null bei ungültiger Angabe.
 * Ein Tag steht für den ganzen Tag (00:00–24:00 Ortszeit), „woche“, „monat“ und „jahr“ für den laufenden Zeitraum.
 */
export function parseTqlDate(
  raw: string,
  now: Date = new Date(),
  timeZone: string = TQL_TIME_ZONE
): { start: Date; end: Date } | null {
  const value = raw.trim().toLowerCase();
  const today = dayInZone(now, timeZone);
  const span = (from: CalendarDay, to: CalendarDay) => ({
    start: startOfDayInZone(from, timeZone),
    end: startOfDayInZone(to, timeZone),
  });
  const day = (d: CalendarDay) => span(d, addDays(d, 1));
  if (value === 'today' || value === 'heute') return day(today);
  if (value === 'yesterday' || value === 'gestern') return day(addDays(today, -1));
  if (value === 'week' || value === 'woche') {
    const weekday = new Date(Date.UTC(today.y, today.m, today.d)).getUTCDay();
    const monday = addDays(today, -((weekday + 6) % 7));
    return span(monday, addDays(monday, 7));
  }
  if (value === 'month' || value === 'monat') {
    return span(normalizeDay(today.y, today.m, 1), normalizeDay(today.y, today.m + 1, 1));
  }
  if (value === 'year' || value === 'jahr') {
    return span(normalizeDay(today.y, 0, 1), normalizeDay(today.y + 1, 0, 1));
  }
  const relative = value.match(/^-(\d{1,4})([dwmy])$/);
  if (relative) {
    const n = Number(relative[1]);
    const unit = relative[2];
    if (unit === 'd') return day(addDays(today, -n));
    if (unit === 'w') return day(addDays(today, -7 * n));
    if (unit === 'm') return day(normalizeDay(today.y, today.m - n, today.d));
    return day(normalizeDay(today.y - n, today.m, today.d));
  }
  const iso = value.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
  const german = value.match(/^(\d{1,2})\.(\d{1,2})\.(\d{4})$/);
  const parts = iso ? [iso[1], iso[2], iso[3]] : german ? [german[3], german[2], german[1]] : null;
  if (!parts) return null;
  const [y, m, d] = parts.map(Number);
  const date = normalizeDay(y, m - 1, d);
  if (date.y !== y || date.m !== m - 1 || date.d !== d) return null; // z. B. 31.02.
  return day(date);
}

function compareDate(
  actualIso: string | null | undefined,
  op: TqlOp,
  raw: string,
  now: Date,
  timeZone: string = TQL_TIME_ZONE
): boolean {
  const range = parseTqlDate(raw, now, timeZone);
  if (!range) return false;
  const time = actualIso ? new Date(actualIso).getTime() : NaN;
  if (Number.isNaN(time)) return op === '!=' || op === '!~'; // ohne Datum passt nur „ungleich“
  const start = range.start.getTime();
  const end = range.end.getTime();
  switch (op) {
    case '=':
    case '~':
      return time >= start && time < end;
    case '!=':
    case '!~':
      return time < start || time >= end;
    case '>':
      return time >= end;
    case '>=':
      return time >= start;
    case '<':
      return time < start;
    case '<=':
      return time < end;
  }
}

const PRIORITY_RANK: Record<TaskPriority, number> = {
  LOW: 1,
  MEDIUM: 2,
  HIGH: 3,
  CRITICAL: 4,
};

const SUPPORTED_FIELDS = new Set([
  'key',
  'tw',
  'title',
  'desc',
  'description',
  'text',
  'status',
  'priority',
  'prio',
  'category',
  'cat',
  'type',
  'project',
  'thread',
  'thread_status',
  'tag',
  'tags',
  'link',
  'links',
  'device',
  'skill',
  'points',
  'sp',
  'stage',
  'release',
  ...Object.keys(DATE_FIELDS),
]);

const SUPPORTED_IS_FLAGS = new Set([
  'held',
  'blocked',
  'paused',
  'developer',
  'spec',
  'story',
  'bug',
  'brainstorm',
  'done',
  'open',
  // KI-Umsetzung läuft gerade (TW-106)
  'ai',
  'ki',
  // KI-Umsetzung fertig, wartet auf Freigabe (TW-105)
  'ai_done',
  'ki_fertig',
]);

const SUPPORTED_HAS_FLAGS = new Set([
  'thread',
  'links',
  'tags',
  'snippets',
  'pr',
  'issue',
  // es gibt ein Ergebnis einer KI-Umsetzung
  'ai',
  'ki',
]);

export const TQL_EXAMPLES: Array<{ label: string; query: string }> = [
  {
    label: 'Offene High/Critical Tasks',
    query: 'status != DONE AND priority >= HIGH',
  },
  {
    label: 'Im Review oder blockiert',
    query: 'status IN (REVIEW, BLOCKED)',
  },
  {
    label: 'Gehaltene DONE-Tasks (warten auf Thread/Links)',
    query: 'is:held',
  },
  {
    label: 'Tasks mit Blocker-Beziehungen',
    query: 'has:links AND link = BLOCKS',
  },
  {
    label: 'Ohne Thread & mit Tag',
    query: 'thread IS EMPTY AND has:tags',
  },
  {
    label: 'In den letzten 7 Tagen angelegt',
    query: 'created >= -7d',
  },
  {
    label: 'Offen und seit 30 Tagen nicht geändert',
    query: 'is:open AND updated < -30d',
  },
  {
    label: 'KI-Umsetzung läuft gerade',
    query: 'is:ki',
  },
];

export const TQL_FIELD_HINTS: Array<{ name: string; example: string }> = [
  { name: 'status', example: 'status IN (TODO, IN_PROGRESS, REVIEW)' },
  { name: 'priority / prio', example: 'priority >= HIGH' },
  { name: 'thread', example: 'thread = TH-12 oder thread IS EMPTY' },
  { name: 'tag / tags', example: 'tag = ui' },
  { name: 'link / links', example: 'link = BLOCKS oder link = TW-139 (verknüpft mit diesem Task)' },
  { name: 'type', example: 'type = BUG (BUG | BRAINSTORM | STORY)' },
  { name: 'category / project', example: 'category = FRONTEND_UI' },
  { name: 'device / skill / points', example: 'points >= 3' },
  { name: 'text / title / key', example: 'text ~ "Tabelle"' },
  { name: 'created / angelegt / erstellt / erzeugt', example: 'erstellt = heute, created >= 2026-12-01' },
  { name: 'updated / geändert / aktualisiert', example: 'aktualisiert = heute, updated < -30d' },
  { name: 'completed / erledigt', example: 'completed = woche' },
  { name: 'is:* / has:*', example: 'is:held, is:blocked, is:ki (KI läuft), is:ki_fertig (wartet auf Freigabe), has:thread, has:links, has:ki (KI-Ergebnis)' },
];

export function isTqlQuery(raw: string): boolean {
  const q = raw.trim();
  if (!q) return false;
  if (/[()=!~<>]/.test(q)) return true;
  if (/\b(?:is|has):[a-zA-Z_][a-zA-Z0-9_-]*/i.test(q)) return true;
  if (/\b(?:AND|OR|NOT)\b/.test(q)) return true;
  if (/\b(?:IS\s+(?:NOT\s+)?EMPTY|NOT\s+IN)\b/i.test(q)) return true;
  return false;
}

function tokenizeTql(input: string): { ok: true; tokens: Token[] } | TqlParseError {
  const tokens: Token[] = [];
  let i = 0;

  while (i < input.length) {
    const ch = input[i];

    if (/\s/.test(ch)) {
      i += 1;
      continue;
    }

    if (ch === '(') {
      tokens.push({ type: 'LPAREN', value: '(', pos: i });
      i += 1;
      continue;
    }
    if (ch === ')') {
      tokens.push({ type: 'RPAREN', value: ')', pos: i });
      i += 1;
      continue;
    }
    if (ch === ',') {
      tokens.push({ type: 'COMMA', value: ',', pos: i });
      i += 1;
      continue;
    }

    const two = input.slice(i, i + 2);
    if (two === '!=' || two === '!~' || two === '>=' || two === '<=') {
      tokens.push({ type: 'OP', value: two, pos: i });
      i += 2;
      continue;
    }
    if (ch === '=' || ch === '~' || ch === '>' || ch === '<') {
      tokens.push({ type: 'OP', value: ch, pos: i });
      i += 1;
      continue;
    }

    if (ch === '"' || ch === "'") {
      const quote = ch;
      const start = i;
      i += 1;
      let val = '';
      let closed = false;
      while (i < input.length) {
        const cur = input[i];
        if (cur === '\\' && i + 1 < input.length) {
          val += input[i + 1];
          i += 2;
          continue;
        }
        if (cur === quote) {
          closed = true;
          i += 1;
          break;
        }
        val += cur;
        i += 1;
      }
      if (!closed) {
        return { ok: false, error: `Nicht geschlossene Anführungszeichen ab Position ${start + 1}.` };
      }
      tokens.push({ type: 'STRING', value: val, pos: start });
      continue;
    }

    const start = i;
    while (i < input.length && !/[\s(),=!~<>]/.test(input[i])) {
      i += 1;
    }
    const word = input.slice(start, i);
    const upper = word.toUpperCase();
    if (upper === 'AND') tokens.push({ type: 'AND', value: word, pos: start });
    else if (upper === 'OR') tokens.push({ type: 'OR', value: word, pos: start });
    else if (upper === 'NOT') tokens.push({ type: 'NOT', value: word, pos: start });
    else if (upper === 'IN') tokens.push({ type: 'IN', value: word, pos: start });
    else if (upper === 'IS') tokens.push({ type: 'IS', value: word, pos: start });
    else if (upper === 'EMPTY') tokens.push({ type: 'EMPTY', value: word, pos: start });
    else tokens.push({ type: 'WORD', value: word, pos: start });
  }

  return { ok: true, tokens };
}

export function parseTql(input: string): TqlParseResult {
  const tokenized = tokenizeTql(input.trim());
  if (!tokenized.ok) return tokenized;

  const { tokens } = tokenized;
  if (tokens.length === 0) {
    return { ok: false, error: 'Leere Abfrage.' };
  }

  let cursor = 0;
  const peek = (): Token | undefined => tokens[cursor];
  const consume = (): Token | undefined => {
    const tok = tokens[cursor];
    cursor += 1;
    return tok;
  };

  function parseOr(): TqlNode {
    let left = parseAnd();
    while (peek()?.type === 'OR') {
      consume();
      const right = parseAnd();
      left = { kind: 'or', left, right };
    }
    return left;
  }

  function parseAnd(): TqlNode {
    let left = parseNot();
    while (peek()?.type === 'AND') {
      consume();
      const right = parseNot();
      left = { kind: 'and', left, right };
    }
    return left;
  }

  function parseNot(): TqlNode {
    if (peek()?.type === 'NOT') {
      consume();
      return { kind: 'not', inner: parseNot() };
    }
    return parsePrimary();
  }

  function parsePrimary(): TqlNode {
    const tok = peek();
    if (!tok) {
      throw new Error('Unerwartetes Ende der Abfrage.');
    }

    if (tok.type === 'LPAREN') {
      consume();
      const inner = parseOr();
      const close = peek();
      if (!close || close.type !== 'RPAREN') {
        throw new Error('Schließende Klammer ")" fehlt.');
      }
      consume();
      return inner;
    }

    if (tok.type !== 'WORD') {
      throw new Error(`Unerwartetes Token "${tok.value}" an Position ${tok.pos + 1}.`);
    }

    consume();

    const flagMatch = tok.value.match(/^(is|has):([a-zA-Z_][a-zA-Z0-9_-]*)$/i);
    if (flagMatch) {
      const prefix = flagMatch[1].toLowerCase() as 'is' | 'has';
      const name = flagMatch[2].toLowerCase();
      if (prefix === 'is' && !SUPPORTED_IS_FLAGS.has(name)) {
        throw new Error(`Unbekanntes Flag "is:${name}".`);
      }
      if (prefix === 'has' && !SUPPORTED_HAS_FLAGS.has(name)) {
        throw new Error(`Unbekanntes Flag "has:${name}".`);
      }
      return { kind: 'flag', prefix, name };
    }

    const field = tok.value.toLowerCase();
    if (!SUPPORTED_FIELDS.has(field)) {
      throw new Error(`Unbekanntes Feld "${tok.value}".`);
    }

    const next = peek();
    if (!next) {
      throw new Error(`Operator nach Feld "${tok.value}" erwartet (z. B. =, !=, ~, IN).`);
    }

    if (next.type === 'IS') {
      consume();
      let negate = false;
      if (peek()?.type === 'NOT') {
        consume();
        negate = true;
      }
      if (peek()?.type !== 'EMPTY') {
        throw new Error(`"EMPTY" nach "${tok.value} IS${negate ? ' NOT' : ''}" erwartet.`);
      }
      consume();
      return { kind: 'empty', field, negate };
    }

    let negateIn = false;
    if (next.type === 'NOT') {
      consume();
      negateIn = true;
      if (peek()?.type !== 'IN') {
        throw new Error(`"IN" nach "${tok.value} NOT" erwartet.`);
      }
    }

    if (peek()?.type === 'IN') {
      consume();
      if (peek()?.type !== 'LPAREN') {
        throw new Error(`Öffnende Klammer "(" nach "IN" erwartet.`);
      }
      consume();
      const values: string[] = [];
      while (peek() && peek()?.type !== 'RPAREN') {
        const valTok = consume();
        if (!valTok || (valTok.type !== 'WORD' && valTok.type !== 'STRING')) {
          throw new Error(`Wert in IN-Liste erwartet, erhalten: "${valTok?.value ?? ''}".`);
        }
        values.push(valTok.value);
        if (peek()?.type === 'COMMA') {
          consume();
        } else if (peek()?.type !== 'RPAREN') {
          throw new Error(`Komma "," oder ")" in IN-Liste erwartet.`);
        }
      }
      if (peek()?.type !== 'RPAREN') {
        throw new Error(`Schließende Klammer ")" für IN-Liste fehlt.`);
      }
      consume();
      if (values.length === 0) {
        throw new Error('IN-Liste darf nicht leer sein.');
      }
      if (field in DATE_FIELDS) {
        const bad = values.find((v) => !parseTqlDate(v));
        if (bad !== undefined) throw new Error(`Ungültiges Datum "${bad}" für "${tok.value}". ${TQL_DATE_HELP}`);
      }
      return { kind: 'in', field, values, negate: negateIn };
    }

    if (next.type !== 'OP') {
      throw new Error(`Operator (=, !=, ~, !~, >, >=, <, <=, IN, IS EMPTY) nach "${tok.value}" erwartet.`);
    }
    consume();

    const valTok = peek();
    if (!valTok || (valTok.type !== 'WORD' && valTok.type !== 'STRING')) {
      throw new Error(`Wert nach "${tok.value} ${next.value}" erwartet.`);
    }
    consume();

    if (field in DATE_FIELDS && !parseTqlDate(valTok.value)) {
      throw new Error(`Ungültiges Datum "${valTok.value}" für "${tok.value}". ${TQL_DATE_HELP}`);
    }

    return {
      kind: 'cmp',
      field,
      op: next.value as TqlOp,
      value: valTok.value,
    };
  }

  try {
    const ast = parseOr();
    if (cursor < tokens.length) {
      const extra = tokens[cursor];
      return {
        ok: false,
        error: `Unerwartetes Token "${extra.value}" an Position ${extra.pos + 1} (evtl. AND/OR vergessen?).`,
      };
    }
    return { ok: true, ast };
  } catch (err) {
    return {
      ok: false,
      error: err instanceof Error ? err.message : 'Ungültige Abfrage.',
    };
  }
}

function getTaskTypeLabel(task: Task): 'BUG' | 'BRAINSTORM' | 'STORY' {
  const normalizedTags = (task.tags || []).map((tag) => tag.trim().toLowerCase());
  if (task.category === 'BUGFIX' || normalizedTags.includes('bug')) return 'BUG';
  if (normalizedTags.includes('brainstorming')) return 'BRAINSTORM';
  return 'STORY';
}

function getTaskKey(task: Task): string {
  return task.task_key || (task.task_number ? `TW-${task.task_number}` : '');
}

function compareStrings(actual: string, op: TqlOp, target: string): boolean {
  const a = actual.toLowerCase();
  const b = target.toLowerCase();
  switch (op) {
    case '=':
      return a === b;
    case '!=':
      return a !== b;
    case '~':
      return a.includes(b);
    case '!~':
      return !a.includes(b);
    case '>':
      return a > b;
    case '>=':
      return a >= b;
    case '<':
      return a < b;
    case '<=':
      return a <= b;
  }
}

function compareNumbers(actual: number, op: TqlOp, targetRaw: string): boolean {
  const target = Number(targetRaw);
  if (Number.isNaN(target)) return false;
  switch (op) {
    case '=':
      return actual === target;
    case '!=':
      return actual !== target;
    case '>':
      return actual > target;
    case '>=':
      return actual >= target;
    case '<':
      return actual < target;
    case '<=':
      return actual <= target;
    case '~':
      return String(actual).includes(targetRaw);
    case '!~':
      return !String(actual).includes(targetRaw);
  }
}

function getFieldValues(task: Task, field: string): string[] {
  switch (field) {
    case 'key':
    case 'tw':
      return [getTaskKey(task)].filter(Boolean);
    case 'title':
      return [task.title || ''];
    case 'desc':
    case 'description':
      return [task.description || ''];
    case 'text':
      return [
        [
          getTaskKey(task),
          task.title,
          task.description,
          task.device_target,
          task.thread_key,
          task.thread_title,
          ...(task.tags || []),
        ]
          .filter(Boolean)
          .join(' '),
      ];
    case 'status':
      return [task.status];
    case 'priority':
    case 'prio':
      return [task.priority];
    case 'category':
    case 'cat':
      return [task.category];
    case 'type':
      return [getTaskTypeLabel(task)];
    case 'project':
      return [task.project_name || '', task.project_id || ''].filter(Boolean);
    case 'thread':
      return [task.thread_key || '', task.thread_title || '', task.thread_id || ''].filter(Boolean);
    case 'thread_status':
      return [task.thread_status || ''].filter(Boolean);
    case 'tag':
    case 'tags':
      return (task.tags || []).map((t) => t.trim().replace(/^#/, '')).filter(Boolean);
    case 'link':
    case 'links':
      return (task.links || []).flatMap((l) => [
        l.link_type,
        l.direction,
        l.relation_label,
        l.related_task_key || '',
        l.related_task_title,
      ]);
    case 'device':
      return [task.device_target || ''].filter(Boolean);
    case 'skill':
      return [task.required_skill || ''].filter(Boolean);
    case 'points':
    case 'sp':
      return [String(task.story_points ?? 0)];
    case 'stage':
      return [task.target_stage_name || ''].filter(Boolean);
    case 'release':
      return [task.release_version || ''].filter(Boolean);
    default:
      if (field in DATE_FIELDS) return [task[DATE_FIELDS[field]] || ''].filter(Boolean);
      return [];
  }
}

function evaluateFlag(task: Task, prefix: 'is' | 'has', name: string, ctx: TqlEvalContext): boolean {
  if (prefix === 'is') {
    switch (name) {
      case 'held':
        return ctx.isTaskHeld ? ctx.isTaskHeld(task) : false;
      case 'blocked':
        return task.status === 'BLOCKED';
      case 'paused':
        return Boolean(task.is_paused);
      case 'developer':
      case 'spec':
        return Boolean(task.is_for_developer);
      case 'story':
        return !task.is_for_developer;
      case 'bug':
        return getTaskTypeLabel(task) === 'BUG';
      case 'brainstorm':
        return getTaskTypeLabel(task) === 'BRAINSTORM';
      case 'done':
        return task.status === 'DONE' || task.status === 'CLOSED' || task.status === 'WONT_DO';
      case 'open':
        return task.status !== 'DONE' && task.status !== 'CLOSED' && task.status !== 'WONT_DO';
      case 'ai':
      case 'ki':
        return Boolean(task.has_active_ai_run);
      case 'ai_done':
      case 'ki_fertig':
        return task.status === 'IN_PROGRESS' && Boolean(task.has_ai_result) && !task.has_active_ai_run;
      default:
        return false;
    }
  }

  switch (name) {
    case 'thread':
      return Boolean(task.thread_id);
    case 'links':
      return (task.links?.length ?? 0) > 0;
    case 'tags':
      return (task.tags?.length ?? 0) > 0;
    case 'snippets':
      return (task.snippet_count ?? 0) > 0;
    case 'pr':
      return Boolean(task.forgejo_pr_url);
    case 'issue':
      return Boolean(task.forgejo_issue_number);
    case 'ai':
    case 'ki':
      return Boolean(task.has_ai_result);
    default:
      return false;
  }
}

export function evaluateTql(ast: TqlNode, task: Task, ctx: TqlEvalContext = {}): boolean {
  switch (ast.kind) {
    case 'and':
      return evaluateTql(ast.left, task, ctx) && evaluateTql(ast.right, task, ctx);
    case 'or':
      return evaluateTql(ast.left, task, ctx) || evaluateTql(ast.right, task, ctx);
    case 'not':
      return !evaluateTql(ast.inner, task, ctx);
    case 'flag':
      return evaluateFlag(task, ast.prefix, ast.name, ctx);
    case 'empty': {
      const vals = getFieldValues(task, ast.field);
      const isEmpty = vals.length === 0 || vals.every((v) => v.trim() === '');
      return ast.negate ? !isEmpty : isEmpty;
    }
    case 'in': {
      if (ast.field in DATE_FIELDS) {
        const actual = task[DATE_FIELDS[ast.field]];
        const hit = ast.values.some((v) => compareDate(actual, '=', v, ctx.now ?? new Date(), ctx.timeZone));
        return ast.negate ? !hit : hit;
      }
      const vals = getFieldValues(task, ast.field);
      const normalizedTargets = ast.values.map((v) =>
        ast.field === 'tag' || ast.field === 'tags'
          ? v.trim().replace(/^#/, '').toLowerCase()
          : v.trim().toLowerCase()
      );
      const matched = vals.some((v) => normalizedTargets.includes(v.trim().toLowerCase()));
      return ast.negate ? !matched : matched;
    }
    case 'cmp': {
      const rawTarget =
        ast.field === 'tag' || ast.field === 'tags' ? ast.value.replace(/^#/, '') : ast.value;

      if (ast.field in DATE_FIELDS) {
        return compareDate(task[DATE_FIELDS[ast.field]], ast.op, rawTarget, ctx.now ?? new Date(), ctx.timeZone);
      }

      if (ast.field === 'points' || ast.field === 'sp') {
        return compareNumbers(task.story_points ?? 0, ast.op, rawTarget);
      }

      if (
        (ast.field === 'priority' || ast.field === 'prio') &&
        (ast.op === '>' || ast.op === '>=' || ast.op === '<' || ast.op === '<=')
      ) {
        const targetRank = PRIORITY_RANK[rawTarget.toUpperCase() as TaskPriority];
        const actualRank = PRIORITY_RANK[task.priority];
        if (!targetRank || !actualRank) return false;
        return compareNumbers(actualRank, ast.op, String(targetRank));
      }

      const vals = getFieldValues(task, ast.field);
      if (ast.op === '!=' || ast.op === '!~') {
        if (vals.length === 0) return true;
        return vals.every((v) => compareStrings(v, ast.op, rawTarget));
      }
      return vals.some((v) => compareStrings(v, ast.op, rawTarget));
    }
  }
}

export function matchesPlainSearch(task: Task, rawQuery: string): boolean {
  const q = rawQuery.trim().toLowerCase();
  if (!q) return true;
  const haystack = [
    getTaskKey(task),
    task.title,
    task.device_target,
    task.thread_key,
    task.thread_title,
    ...(task.tags || []),
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();
  return haystack.includes(q);
}
