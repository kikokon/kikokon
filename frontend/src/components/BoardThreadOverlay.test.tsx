import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';
import { render } from '@testing-library/react';
import { createRef } from 'react';
import type { Task } from '../types';
import {
  BoardThreadOverlay,
  buildThreadEdgePath,
  sortThreadTasks,
  type CardRect,
} from './BoardThreadOverlay';

const makeTask = (id: string, status: Task['status'], overrides: Partial<Task> = {}): Task => ({
  id,
  task_key: `TW-${id}`,
  title: `Task ${id}`,
  description: '',
  status,
  ui_phase: '',
  priority: 'MEDIUM',
  category: 'FRONTEND_UI',
  required_skill: 'none',
  device_target: '',
  tags: [],
  story_points: 1,
  thread_id: 'thread-1',
  project_id: 'proj-1',
  project_name: 'KIKokon',
  created_at: '2026-12-20T00:00:00Z',
  updated_at: '2026-12-20T00:00:00Z',
  ...overrides,
});

function makeDomRect(left: number, top: number, width: number, height: number): DOMRect {
  return {
    left,
    top,
    width,
    height,
    right: left + width,
    bottom: top + height,
    x: left,
    y: top,
    toJSON: () => ({}),
  };
}

function buildContainer(
  cards: Array<{ id: string; left: number; top: number; width?: number; height?: number }>,
) {
  const container = document.createElement('div');
  container.getBoundingClientRect = () => makeDomRect(0, 0, 1200, 600);
  for (const card of cards) {
    const el = document.createElement('div');
    el.setAttribute('data-task-id', card.id);
    el.getBoundingClientRect = () =>
      makeDomRect(card.left, card.top, card.width ?? 200, card.height ?? 100);
    container.append(el);
  }
  const containerRef = createRef<HTMLDivElement>() as { current: HTMLDivElement | null };
  containerRef.current = container;
  return containerRef;
}

describe('BoardThreadOverlay (TW-410)', () => {
  const originalResizeObserver = globalThis.ResizeObserver;

  beforeAll(() => {
    globalThis.ResizeObserver = class {
      observe() {}
      disconnect() {}
      unobserve() {}
    } as unknown as typeof ResizeObserver;
  });

  afterAll(() => {
    globalThis.ResizeObserver = originalResizeObserver;
  });

  it('folgt release_position unabhängig vom Status, zeigt Pfeile, Rückwärts-Bögen und Tooltips (Anlass 20.12.)', () => {
    const rafSpy = vi
      .spyOn(window, 'requestAnimationFrame')
      .mockImplementation((cb: FrameRequestCallback) => {
        cb(0);
        return 1;
      });

    try {
      const tasks = [
        makeTask('396', 'TODO', { release_position: 8 }),
        makeTask('397', 'TODO', { release_position: 9 }),
        makeTask('395', 'IN_PROGRESS', { release_position: 7 }),
        makeTask('394', 'REVIEW', { release_position: 6 }),
      ];

      const containerRef = buildContainer([
        { id: '396', left: 20, top: 60 },
        { id: '397', left: 20, top: 190 },
        { id: '395', left: 500, top: 60 },
        { id: '394', left: 960, top: 60 },
      ]);

      const { container: svgHost } = render(
        <BoardThreadOverlay
          containerRef={containerRef}
          tasks={tasks}
          enabled
          hoveredTaskId={null}
          focusedThreadId={null}
          triggerKey="1"
        />,
      );

      const paths = Array.from(svgHost.querySelectorAll('svg > path'));
      expect(paths).toHaveLength(3);

      // Reihenfolge: 394 (R#6) -> 395 (R#7) -> 396 (R#8) -> 397 (R#9)
      expect(
        paths.map((p) => `${p.getAttribute('data-from-task-id')}->${p.getAttribute('data-to-task-id')}`),
      ).toEqual(['394->395', '395->396', '396->397']);

      // Tooltips je Segment
      expect(paths.map((p) => p.querySelector('title')?.textContent)).toEqual([
        'R#6 → R#7',
        'R#7 → R#8',
        'R#8 → R#9',
      ]);

      // Pfeil-Marker am Ende jedes Faden-Segments vorhanden und in <defs> definiert
      for (const path of paths) {
        const markerEnd = path.getAttribute('marker-end');
        expect(markerEnd).toMatch(/^url\(#tw-arrow-thread-\d+\)$/);
        const markerId = markerEnd!.slice(5, -1);
        expect(svgHost.querySelector(`defs marker#${markerId}`)).not.toBeNull();
      }

      // Rückwärts-Segmente (nach links in frühere Spalte) laufen als Bogen über die Karten (ctrlY < card.top)
      expect(paths[0].getAttribute('data-edge-direction')).toBe('backward');
      expect(paths[1].getAttribute('data-edge-direction')).toBe('backward');
      expect(paths[2].getAttribute('data-edge-direction')).toBe('same-column');

      const backwardMatch = paths[0]
        .getAttribute('d')!
        .match(/^M ([\d.-]+) ([\d.-]+) C ([\d.-]+) ([\d.-]+), ([\d.-]+) ([\d.-]+), ([\d.-]+) ([\d.-]+)$/);
      expect(backwardMatch).not.toBeNull();
      const [, x1, y1, , ctrlY1, , ctrlY2, x2, y2] = backwardMatch!.map(Number);
      expect(x1).toBeGreaterThan(x2); // von rechts (394) nach links (395)
      expect(y1).toBe(60); // startet an der Oberkante von 394
      expect(y2).toBe(60); // landet an der Oberkante von 395
      expect(ctrlY1).toBeLessThan(60); // Bogen liegt oberhalb der Karten
      expect(ctrlY2).toBeLessThan(60);
    } finally {
      rafSpy.mockRestore();
    }
  });

  it('fällt ohne Position wie bisher auf Spalte + vertikale Position zurück und zeigt trotzdem Pfeile', () => {
    const rafSpy = vi
      .spyOn(window, 'requestAnimationFrame')
      .mockImplementation((cb: FrameRequestCallback) => {
        cb(0);
        return 1;
      });

    try {
      const tasks = [
        makeTask('r1', 'REVIEW'),
        makeTask('t2', 'TODO'),
        makeTask('t1', 'TODO'),
      ];

      const containerRef = buildContainer([
        { id: 't1', left: 20, top: 40 },
        { id: 't2', left: 20, top: 180 },
        { id: 'r1', left: 520, top: 40 },
      ]);

      const { container: svgHost } = render(
        <BoardThreadOverlay
          containerRef={containerRef}
          tasks={tasks}
          enabled
          hoveredTaskId={null}
          focusedThreadId={null}
          triggerKey="1"
        />,
      );

      const paths = Array.from(svgHost.querySelectorAll('svg > path'));
      expect(paths).toHaveLength(2);
      expect(
        paths.map((p) => `${p.getAttribute('data-from-task-id')}->${p.getAttribute('data-to-task-id')}`),
      ).toEqual(['t1->t2', 't2->r1']);
      expect(paths.map((p) => p.querySelector('title')?.textContent)).toEqual([
        'TW-t1 → TW-t2',
        'TW-t2 → TW-r1',
      ]);
      expect(paths.every((p) => /^url\(#tw-arrow-thread-\d+\)$/.test(p.getAttribute('marker-end') || ''))).toBe(
        true,
      );
    } finally {
      rafSpy.mockRestore();
    }
  });

  it('nutzt Plan-Reihenfolge (plan_step / plan_key), wenn keine Mehrheit release_position hat', () => {
    const rafSpy = vi
      .spyOn(window, 'requestAnimationFrame')
      .mockImplementation((cb: FrameRequestCallback) => {
        cb(0);
        return 1;
      });

    try {
      const tasks = [
        makeTask('h4', 'TODO', { plan_step: 9, plan_key: 'H4' }),
        makeTask('h3', 'IN_PROGRESS', { plan_step: 8, plan_key: 'H3', release_position: 1 }),
        makeTask('h2', 'REVIEW', { plan_step: 7, plan_key: 'H2' }),
      ];

      const containerRef = buildContainer([
        { id: 'h4', left: 20, top: 60 },
        { id: 'h3', left: 320, top: 60 },
        { id: 'h2', left: 620, top: 60 },
      ]);

      const { container: svgHost } = render(
        <BoardThreadOverlay
          containerRef={containerRef}
          tasks={tasks}
          enabled
          hoveredTaskId={null}
          focusedThreadId={null}
          triggerKey="1"
        />,
      );

      const paths = Array.from(svgHost.querySelectorAll('svg > path'));
      expect(
        paths.map((p) => `${p.getAttribute('data-from-task-id')}->${p.getAttribute('data-to-task-id')}`),
      ).toEqual(['h2->h3', 'h3->h4']);
      expect(paths.map((p) => p.querySelector('title')?.textContent)).toEqual([
        '#7 · H2 → #8 · H3',
        '#8 · H3 → #9 · H4',
      ]);
    } finally {
      rafSpy.mockRestore();
    }
  });

  it('behandelt gemischte Fälle (Mehrheit mit release_position, Rest ohne) und sortiert stabil', () => {
    const tasks = [
      makeTask('no-pos', 'TODO'),
      makeTask('pos-7b', 'TODO', { release_position: 7 }),
      makeTask('pos-6', 'REVIEW', { release_position: 6 }),
      makeTask('pos-7a', 'TODO', { release_position: 7 }),
    ];
    const rects = new Map<string, Pick<CardRect, 'cy'>>([
      ['no-pos', { cy: 100 }],
      ['pos-7b', { cy: 100 }],
      ['pos-6', { cy: 100 }],
      ['pos-7a', { cy: 100 }],
    ]);

    const { ordered, mode } = sortThreadTasks(tasks, rects);
    expect(mode).toBe('release');
    // pos-6 zuerst, dann beide mit R#7 in stabiler Eingangsreihenfolge (pos-7b vor pos-7a), zuletzt no-pos
    expect(ordered.map((t) => t.id)).toEqual(['pos-6', 'pos-7b', 'pos-7a', 'no-pos']);
  });

  it('nutzt Thread-Position als Fallback nach Plan-Reihenfolge vor Spaltenordnung', () => {
    const tasks = [
      makeTask('p2', 'TODO', { position: 2 }),
      makeTask('p1', 'REVIEW', { position: 1 }),
    ];
    const rects = new Map<string, Pick<CardRect, 'cy'>>([
      ['p2', { cy: 100 }],
      ['p1', { cy: 100 }],
    ]);

    const { ordered, mode } = sortThreadTasks(tasks, rects);
    expect(mode).toBe('position');
    expect(ordered.map((t) => t.id)).toEqual(['p1', 'p2']);
  });

  it('zeichnet Rückwärts-Bögen unten entlang, wenn über den Karten andere Karten liegen', () => {
    const rRight: CardRect = { left: 600, right: 800, top: 220, bottom: 320, cx: 700, cy: 270 };
    const rLeft: CardRect = { left: 40, right: 240, top: 220, bottom: 320, cx: 140, cy: 270 };
    const cardAboveRight: CardRect = { left: 600, right: 800, top: 60, bottom: 180, cx: 700, cy: 120 };
    const cardMid: CardRect = { left: 320, right: 520, top: 220, bottom: 340, cx: 420, cy: 280 };

    const { path, direction } = buildThreadEdgePath(rRight, rLeft, [
      rRight,
      rLeft,
      cardAboveRight,
      cardMid,
    ]);

    expect(direction).toBe('backward');
    const match = path.match(/^M ([\d.-]+) ([\d.-]+) C ([\d.-]+) ([\d.-]+), ([\d.-]+) ([\d.-]+), ([\d.-]+) ([\d.-]+)$/);
    expect(match).not.toBeNull();
    const [, , y1, , ctrlY1, , ctrlY2, , y2] = match!.map(Number);
    expect(y1).toBe(320); // startet an der Unterkante
    expect(y2).toBe(320); // landet an der Unterkante
    expect(ctrlY1).toBeGreaterThan(340); // weicht auch der tieferen Mittelkarte nach unten aus
    expect(ctrlY2).toBeGreaterThan(340);
  });
});
