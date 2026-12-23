import { describe, expect, it } from 'vitest';
import type { Task } from '../types';
import { evaluateTql, isTqlQuery, matchesPlainSearch, parseTql } from './tql';

const makeTask = (overrides: Partial<Task> = {}): Task => ({
  id: 'task-1',
  task_number: 42,
  task_key: 'TW-42',
  title: 'Tabellenansicht für Fäden erweitern',
  description: 'Subheader Gruppierung und Relationen anzeigen',
  status: 'REVIEW',
  priority: 'HIGH',
  category: 'FRONTEND_UI',
  required_skill: 'none',
  device_target: 'Browser',
  tags: ['ui', 'kikokon'],
  is_for_developer: false,
  is_paused: false,
  story_points: 5,
  project_id: 'proj-1',
  project_name: 'KIKokon',
  thread_id: 'thread-1',
  thread_key: 'TH-12',
  thread_title: 'Board & Tabelle',
  thread_status: 'ACTIVE',
  links: [
    {
      id: 'link-1',
      direction: 'OUTGOING',
      link_type: 'BLOCKS',
      relation_label: 'blockiert',
      related_task_id: 'task-2',
      related_task_title: 'Release vorbereiten',
      related_task_status: 'TODO',
      created_at: '2026-11-29T08:00:00Z',
    },
  ],
  created_at: '2026-11-29T08:00:00Z',
  updated_at: '2026-11-29T08:00:00Z',
  ...overrides,
});

describe('TQL detection, parsing & evaluation', () => {
  it('distinguishes plain search terms from TQL queries', () => {
    expect(isTqlQuery('')).toBe(false);
    expect(isTqlQuery('TW-42')).toBe(false);
    expect(isTqlQuery('Tabellenansicht')).toBe(false);
    expect(isTqlQuery('status = REVIEW')).toBe(true);
    expect(isTqlQuery('is:held')).toBe(true);
    expect(isTqlQuery('priority >= HIGH AND thread = TH-12')).toBe(true);
    expect(isTqlQuery('thread IS EMPTY')).toBe(true);
  });

  it('evaluates comparisons, boolean operators and parentheses', () => {
    const task = makeTask();
    const res = parseTql('status = REVIEW AND (priority >= HIGH OR thread = TH-99)');
    expect(res.ok).toBe(true);
    if (res.ok) {
      expect(evaluateTql(res.ast, task)).toBe(true);
      expect(evaluateTql(res.ast, makeTask({ status: 'TODO' }))).toBe(false);
      expect(evaluateTql(res.ast, makeTask({ priority: 'LOW' }))).toBe(false);
    }
  });

  it('supports IN, NOT IN, IS EMPTY, substring ~ and tags', () => {
    const task = makeTask();
    const inRes = parseTql('status IN (IN_PROGRESS, REVIEW) AND tag = #ui AND text ~ "Fäden"');
    expect(inRes.ok).toBe(true);
    if (inRes.ok) {
      expect(evaluateTql(inRes.ast, task)).toBe(true);
    }

    const emptyRes = parseTql('thread IS EMPTY');
    expect(emptyRes.ok).toBe(true);
    if (emptyRes.ok) {
      expect(evaluateTql(emptyRes.ast, task)).toBe(false);
      expect(evaluateTql(emptyRes.ast, makeTask({ thread_id: null, thread_key: '', thread_title: null }))).toBe(true);
    }
  });

  it('supports numeric story points and is/has flags including is:held', () => {
    const heldTask = makeTask({ status: 'DONE' });
    const res = parseTql('points >= 5 AND has:links AND is:held');
    expect(res.ok).toBe(true);
    if (res.ok) {
      expect(evaluateTql(res.ast, heldTask, { isTaskHeld: (t) => t.status === 'DONE' })).toBe(true);
      expect(evaluateTql(res.ast, heldTask, { isTaskHeld: () => false })).toBe(false);
    }
  });

  it('returns clear errors on invalid TQL syntax', () => {
    const unknownField = parseTql('foobar = 123');
    expect(unknownField.ok).toBe(false);

    const missingParen = parseTql('(status = TODO');
    expect(missingParen.ok).toBe(false);

    const missingOp = parseTql('status TODO');
    expect(missingOp.ok).toBe(false);
  });

  it('matches plain search terms across key, title, thread and tags', () => {
    const task = makeTask();
    expect(matchesPlainSearch(task, 'TW-42')).toBe(true);
    expect(matchesPlainSearch(task, 'th-12')).toBe(true);
    expect(matchesPlainSearch(task, 'kikokon')).toBe(true);
    expect(matchesPlainSearch(task, 'unbekannt')).toBe(false);
  });
});

describe('TQL – Datum und KI (TW-102, TW-106)', () => {
  // Wandzeit in Wien/Berlin (Zeitzone der Instanz, TW-216) – unabhängig von der Zeitzone des Testprozesses.
  // Die verwendeten Daten liegen alle außerhalb der Umstellungstage: April–Oktober UTC+2, sonst UTC+1.
  const viennaWall = (y: number, m: number, d: number, h = 12) =>
    new Date(Date.UTC(y, m - 1, d, h) - (m >= 4 && m <= 10 ? 2 : 1) * 3_600_000);
  // Mittwoch, 9. Dezember 2026, 15:00 Ortszeit
  const now = viennaWall(2026, 12, 9, 15);
  const at = (y: number, m: number, d: number, h = 12) => viennaWall(y, m, d, h).toISOString();
  const run = (query: string, task: Task) => {
    const parsed = parseTql(query);
    if (!parsed.ok) throw new Error(parsed.error);
    return evaluateTql(parsed.ast, task, { now });
  };

  it('vergleicht mit einem festen Tag in beiden Schreibweisen', () => {
    const task = makeTask({ created_at: at(2026, 12, 1, 23) });
    expect(run('created = 2026-12-01', task)).toBe(true);
    expect(run('created = 01.12.2026', task)).toBe(true);
    expect(run('created = 2026-12-02', task)).toBe(false);
    expect(run('created != 2026-12-02', task)).toBe(true);
    expect(run('created >= 2026-12-01', task)).toBe(true);
    expect(run('created > 2026-12-01', task)).toBe(false); // „nach dem 1.“ heißt ab dem 2.
    expect(run('created <= 2026-12-01', task)).toBe(true);
    expect(run('created < 2026-12-01', task)).toBe(false);
    expect(run('angelegt >= 2026-11-30 AND angelegt < 2026-12-02', task)).toBe(true);
    expect(run('created IN (2026-11-30, 2026-12-01)', task)).toBe(true);
    expect(run('created NOT IN (2026-11-30, 2026-12-01)', task)).toBe(false);
  });

  it('kennt relative Angaben und Zeiträume wie in Jira', () => {
    const lastWeek = makeTask({ created_at: at(2026, 12, 3), updated_at: at(2026, 12, 9, 9) });
    const old = makeTask({ created_at: at(2026, 10, 1), updated_at: at(2026, 10, 5) });
    expect(run('created >= -7d', lastWeek)).toBe(true);
    expect(run('created >= -7d', old)).toBe(false);
    expect(run('updated < -30d', old)).toBe(true);
    expect(run('updated < -30d', lastWeek)).toBe(false);
    expect(run('updated = heute', lastWeek)).toBe(true);
    expect(run('updated = today', old)).toBe(false);
    expect(run('updated >= gestern', lastWeek)).toBe(true);
    expect(run('created = woche', makeTask({ created_at: at(2026, 12, 7, 1) }))).toBe(true); // Montag dieser Woche
    expect(run('created = woche', makeTask({ created_at: at(2026, 12, 6, 23) }))).toBe(false); // Sonntag davor
    expect(run('created = monat', lastWeek)).toBe(true);
    expect(run('created >= jahr', old)).toBe(true);
    expect(run('created >= -2w AND created <= -1w', makeTask({ created_at: at(2026, 11, 30) }))).toBe(true);
    expect(run('created >= -1m', makeTask({ created_at: at(2026, 11, 9, 1) }))).toBe(true);
    expect(run('created >= -1y', makeTask({ created_at: at(2025, 12, 8) }))).toBe(false);
  });

  it('behandelt das Abschlussdatum, auch wenn es fehlt', () => {
    const open = makeTask({ completed_at: null });
    const done = makeTask({ completed_at: at(2026, 12, 8) });
    expect(run('completed IS EMPTY', open)).toBe(true);
    expect(run('completed IS NOT EMPTY', done)).toBe(true);
    expect(run('completed >= -7d', done)).toBe(true);
    expect(run('resolved >= -7d', open)).toBe(false);
    expect(run('erledigt != heute', open)).toBe(true);
  });

  it('lehnt ungültige Datumsangaben mit einem Hinweis ab', () => {
    for (const query of ['created >= morgen', 'updated = 31.02.2026', 'created = 2026-13-01', 'created IN (heute, irgendwann)', 'created >= 7d']) {
      const parsed = parseTql(query);
      expect(parsed.ok, query).toBe(false);
      if (!parsed.ok) expect(parsed.error).toMatch(/Ungültiges Datum/);
    }
  });

  it('findet Tasks über die Nummer eines verknüpften Tasks (TW-154)', () => {
    const base = makeTask();
    const linked = makeTask({ links: [{ ...base.links![0], related_task_key: 'TW-139' }] });
    expect(run('link = TW-139', linked)).toBe(true);
    expect(run('link = tw-139 AND link = BLOCKS', linked)).toBe(true);
    expect(run('link = TW-140', linked)).toBe(false);
  });

  it('findet Tasks mit laufender KI-Umsetzung und mit KI-Ergebnis', () => {
    const running = makeTask({ has_active_ai_run: true });
    const finished = makeTask({ has_active_ai_run: false, has_ai_result: true });
    expect(run('is:ki', running)).toBe(true);
    expect(run('is:ai', finished)).toBe(false);
    expect(run('has:ki', finished)).toBe(true);
    expect(run('has:ai AND NOT is:ai', finished)).toBe(true);
    // TW-105: fertig und in Arbeit = wartet auf Freigabe
    expect(run('is:ki_fertig', makeTask({ status: 'IN_PROGRESS', has_ai_result: true }))).toBe(true);
    expect(run('is:ai_done', makeTask({ status: 'IN_PROGRESS', has_ai_result: true, has_active_ai_run: true }))).toBe(false);
    expect(run('is:ki_fertig', makeTask({ status: 'APPROVED', has_ai_result: true }))).toBe(false);
    expect(isTqlQuery('is:ki')).toBe(true);
    expect(isTqlQuery('created >= -7d')).toBe(true);
  });
});

describe('TQL – Tagesgrenzen in der Zeitzone der Instanz (TW-216)', () => {
  // Samstag, 12. Dezember 2026, 09:00 in Wien/Berlin (= 08:00 UTC) – unabhängig von der Zeitzone des Browsers
  const now = new Date('2026-12-12T08:00:00Z');
  const run = (query: string, task: Task) => {
    const parsed = parseTql(query);
    if (!parsed.ok) throw new Error(parsed.error);
    return evaluateTql(parsed.ast, task, { now });
  };

  it('findet heute angelegte Tasks mit created = today', () => {
    expect(run('created = today', makeTask({ created_at: '2026-12-12T07:15:00.123456Z' }))).toBe(true);
    expect(run('created = heute', makeTask({ created_at: '2026-12-12T07:15:00+00:00' }))).toBe(true);
  });

  it.each(['erstellt', 'erzeugt'])('findet heute angelegte Tasks mit %s = heute', (field) => {
    const query = `${field} = heute`;
    const createdToday = makeTask({ created_at: '2026-12-12T07:15:00Z' });
    const updatedToday = makeTask({ updated_at: '2026-12-12T07:15:00Z' });
    expect(run(query, createdToday)).toBe(true);
    expect(run(query, updatedToday)).toBe(false);
  });

  it('findet heute geänderte Tasks mit aktualisiert = heute', () => {
    const createdToday = makeTask({ created_at: '2026-12-12T07:15:00Z' });
    const updatedToday = makeTask({ updated_at: '2026-12-12T07:15:00Z' });
    expect(run('aktualisiert = heute', updatedToday)).toBe(true);
    expect(run('aktualisiert = heute', createdToday)).toBe(false);
  });

  it('zählt 23:30 UTC des Vortags (= 00:30 Ortszeit) zu heute', () => {
    const justAfterMidnight = makeTask({ created_at: '2026-12-11T23:30:00Z' });
    expect(run('created = today', justAfterMidnight)).toBe(true);
    expect(run('created = 2026-12-12', justAfterMidnight)).toBe(true);
    expect(run('created = yesterday', justAfterMidnight)).toBe(false);
    // 22:59 UTC ist noch 23:59 Ortszeit am Vortag
    const lateYesterday = makeTask({ created_at: '2026-12-11T22:59:00Z' });
    expect(run('created = today', lateYesterday)).toBe(false);
    expect(run('created = gestern', lateYesterday)).toBe(true);
    expect(run('created != today', lateYesterday)).toBe(true);
  });

  it('wertet updated und completed auf lokalen Tagesgrenzen aus', () => {
    const task = makeTask({ updated_at: '2026-12-11T23:05:00Z', completed_at: '2026-12-11T23:45:00Z' });
    expect(run('updated = today', task)).toBe(true);
    expect(run('completed = 12.12.2026', task)).toBe(true);
    expect(run('erledigt = gestern', task)).toBe(false);
  });

  it('vergleicht >= und < mit einem Datum ab lokaler Mitternacht', () => {
    const task = makeTask({ created_at: '2026-12-11T23:30:00Z' }); // 12.12. 00:30 Ortszeit
    expect(run('created >= 2026-12-12', task)).toBe(true);
    expect(run('created < 2026-12-12', task)).toBe(false);
    expect(run('created > 2026-12-11', task)).toBe(true);
    expect(run('created <= 2026-12-11', task)).toBe(false);
    const before = makeTask({ created_at: '2026-12-11T22:30:00Z' }); // 11.12. 23:30 Ortszeit
    expect(run('created < 2026-12-12', before)).toBe(true);
    expect(run('created >= 2026-12-12', before)).toBe(false);
  });

  it('beachtet die Sommerzeit (UTC+2) bei festen Daten', () => {
    const task = makeTask({ created_at: '2026-07-14T22:30:00Z' }); // 15.07. 00:30 Ortszeit
    expect(run('created = 2026-07-15', task)).toBe(true);
    expect(run('created < 2026-07-15', task)).toBe(false);
  });

  it('beginnt woche und monat an lokaler Mitternacht', () => {
    // Montag, 7.12. 00:30 Ortszeit = Sonntag 23:30 UTC
    expect(run('created = woche', makeTask({ created_at: '2026-12-06T23:30:00Z' }))).toBe(true);
    expect(run('created = monat', makeTask({ created_at: '2026-11-30T23:30:00Z' }))).toBe(true);
    expect(run('created = monat', makeTask({ created_at: '2026-11-30T22:30:00Z' }))).toBe(false);
  });
});
