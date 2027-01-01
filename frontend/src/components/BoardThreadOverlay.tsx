import React, { useCallback, useEffect, useLayoutEffect, useState } from 'react';
import { Task } from '../types';

interface BoardThreadOverlayProps {
  containerRef: React.RefObject<HTMLDivElement | null>;
  tasks: Task[];
  enabled: boolean;
  hoveredTaskId: string | null;
  focusedThreadId: string | null;
  triggerKey: string;
}

export interface CardRect {
  left: number;
  right: number;
  top: number;
  bottom: number;
  cx: number;
  cy: number;
}

export type ThreadOrderMode = 'release' | 'plan' | 'position' | 'board';
export type EdgeDirection = 'forward' | 'backward' | 'same-column';

interface LineEdge {
  id: string;
  path: string;
  color: string;
  dashed?: string;
  markerId?: string;
  highlighted: boolean;
  kind: 'thread' | 'relation';
  direction?: EdgeDirection;
  fromTaskId: string;
  toTaskId: string;
  threadId?: string;
  tooltip?: string;
}

const THREAD_COLORS = [
  '#0d9488',
  '#6366f1',
  '#0284c7',
  '#d97706',
  '#9333ea',
  '#059669',
];

const STAGE_ORDER: Record<string, number> = {
  TODO: 0,
  REFINEMENT: 1,
  IN_PROGRESS: 2,
  APPROVED: 3,
  REVIEW: 4,
  DONE: 5,
  CLOSED: 6,
};

function hashThreadColorIndex(threadId: string): number {
  let hash = 0;
  for (let i = 0; i < threadId.length; i++) {
    hash = (hash * 31 + threadId.charCodeAt(i)) >>> 0;
  }
  return hash % THREAD_COLORS.length;
}

function compareNullableNumber(a: number | null | undefined, b: number | null | undefined): number {
  const aNum = typeof a === 'number';
  const bNum = typeof b === 'number';
  if (aNum && bNum) return a - b;
  if (aNum) return -1;
  if (bNum) return 1;
  return 0;
}

function comparePlanOrder(a: Task, b: Task): number {
  const stepDiff = compareNullableNumber(a.plan_step, b.plan_step);
  if (stepDiff !== 0) return stepDiff;
  const ak = a.plan_key?.trim() || '';
  const bk = b.plan_key?.trim() || '';
  if (ak && bk) return ak.localeCompare(bk, undefined, { numeric: true, sensitivity: 'base' });
  if (ak) return -1;
  if (bk) return 1;
  return 0;
}

function hasPlanOrder(task: Task): boolean {
  return typeof task.plan_step === 'number' || Boolean(task.plan_key && task.plan_key.trim().length > 0);
}

/**
 * Sorts tasks within a single Feature-Thread in planned execution order:
 * 1. release_position when all/most tasks (> 50%, at least 2) carry one (tasks without follow after)
 * 2. concept plan order (plan_step / plan_key) when all/most tasks carry one
 * 3. thread position when all/most tasks carry one
 * 4. fallback: board column (STAGE_ORDER) + vertical card position (cy)
 * Stable with respect to original task array order.
 */
export function sortThreadTasks(
  threadTasks: Task[],
  cardRects: Map<string, Pick<CardRect, 'cy'>>,
): { ordered: Task[]; mode: ThreadOrderMode } {
  const n = threadTasks.length;
  const indexMap = new Map<string, number>();
  threadTasks.forEach((task, index) => indexMap.set(task.id, index));

  const releaseCount = threadTasks.filter((t) => typeof t.release_position === 'number').length;
  const planCount = threadTasks.filter(hasPlanOrder).length;
  const positionCount = threadTasks.filter((t) => typeof t.position === 'number').length;

  const hasMajority = (count: number) => count >= 2 && count * 2 > n;

  const mode: ThreadOrderMode = hasMajority(releaseCount)
    ? 'release'
    : hasMajority(planCount)
    ? 'plan'
    : hasMajority(positionCount)
    ? 'position'
    : 'board';

  const compareBoardOrder = (a: Task, b: Task): number => {
    const stageDiff = (STAGE_ORDER[a.status] ?? 9) - (STAGE_ORDER[b.status] ?? 9);
    if (stageDiff !== 0) return stageDiff;
    const ra = cardRects.get(a.id);
    const rb = cardRects.get(b.id);
    if (ra && rb && ra.cy !== rb.cy) return ra.cy - rb.cy;
    return (indexMap.get(a.id) ?? 0) - (indexMap.get(b.id) ?? 0);
  };

  const ordered = [...threadTasks].sort((a, b) => {
    if (mode === 'release') {
      return (
        compareNullableNumber(a.release_position, b.release_position) ||
        comparePlanOrder(a, b) ||
        compareNullableNumber(a.position, b.position) ||
        compareBoardOrder(a, b)
      );
    }
    if (mode === 'plan') {
      return (
        comparePlanOrder(a, b) ||
        compareNullableNumber(a.position, b.position) ||
        compareBoardOrder(a, b)
      );
    }
    if (mode === 'position') {
      return compareNullableNumber(a.position, b.position) || compareBoardOrder(a, b);
    }
    return compareBoardOrder(a, b);
  });

  return { ordered, mode };
}

function formatPlanLabel(task: Pick<Task, 'plan_step' | 'plan_key'>): string | null {
  const parts = [
    typeof task.plan_step === 'number' ? `#${task.plan_step}` : '',
    task.plan_key?.trim() || '',
  ].filter(Boolean);
  return parts.length > 0 ? parts.join(' · ') : null;
}

function formatThreadStepLabel(task: Task, mode: ThreadOrderMode): string {
  const releaseLabel = typeof task.release_position === 'number' ? `R#${task.release_position}` : null;
  const planLabel = formatPlanLabel(task);
  const posLabel = typeof task.position === 'number' ? `#${task.position}` : null;
  const fallbackLabel = task.task_key || task.title;

  if (mode === 'release') return releaseLabel || planLabel || posLabel || fallbackLabel;
  if (mode === 'plan') return planLabel || releaseLabel || posLabel || fallbackLabel;
  if (mode === 'position') return posLabel || releaseLabel || planLabel || fallbackLabel;
  return releaseLabel || planLabel || posLabel || fallbackLabel;
}

export function formatThreadSegmentTooltip(from: Task, to: Task, mode: ThreadOrderMode): string {
  return `${formatThreadStepLabel(from, mode)} → ${formatThreadStepLabel(to, mode)}`;
}

function isSameRect(a: CardRect, b: CardRect): boolean {
  return (
    Math.abs(a.left - b.left) < 1 &&
    Math.abs(a.top - b.top) < 1 &&
    Math.abs(a.right - b.right) < 1 &&
    Math.abs(a.bottom - b.bottom) < 1
  );
}

/**
 * Builds an SVG path for a single thread segment.
 * Backward segments (right-to-left into an earlier column) arc above or below cards
 * instead of cutting across intermediate cards.
 */
export function buildThreadEdgePath(
  r1: CardRect,
  r2: CardRect,
  allRects: CardRect[],
  backwardIndex = 0,
): { path: string; direction: EdgeDirection } {
  if (Math.abs(r1.cx - r2.cx) < 30) {
    const x1 = r1.right;
    const y1 = r1.cy;
    const x2 = r2.right;
    const y2 = r2.cy;
    return {
      path: `M ${x1} ${y1} C ${x1 + 32} ${y1}, ${x2 + 32} ${y2}, ${x2} ${y2}`,
      direction: 'same-column',
    };
  }

  if (r2.cx > r1.cx) {
    const x1 = r1.right;
    const y1 = r1.cy;
    const x2 = r2.left;
    const y2 = r2.cy;
    const curve = Math.max(36, Math.abs(x2 - x1) * 0.45);
    return {
      path: `M ${x1} ${y1} C ${x1 + curve} ${y1}, ${x2 - curve} ${y2}, ${x2} ${y2}`,
      direction: 'forward',
    };
  }

  // Backward (right-to-left into an earlier column): route as a clear arc outside cards
  const otherCards = allRects.filter((c) => !isSameRect(c, r1) && !isSameRect(c, r2));
  const hasCardAbove = (ref: CardRect) =>
    otherCards.some((c) => c.left < ref.cx && c.right > ref.cx && c.bottom <= ref.top + 4);
  const hasCardBelow = (ref: CardRect) =>
    otherCards.some((c) => c.left < ref.cx && c.right > ref.cx && c.top >= ref.bottom - 4);

  const blockedAbove = hasCardAbove(r1) || hasCardAbove(r2);
  const blockedBelow = hasCardBelow(r1) || hasCardBelow(r2);

  const w1 = Math.max(0, r1.right - r1.left);
  const w2 = Math.max(0, r2.right - r2.left);
  const x1Anchor = Math.round((r1.cx - Math.min(10, w1 * 0.12)) * 10) / 10;
  const x2Anchor = Math.round((r2.cx + Math.min(10, w2 * 0.12)) * 10) / 10;
  const spanCards = otherCards.filter((c) => c.right > x2Anchor && c.left < x1Anchor);
  const dx = Math.abs(x1Anchor - x2Anchor);
  const laneBoost = (backwardIndex % 3) * 14;
  const baseLift = Math.min(84, Math.max(40, dx * 0.14)) + laneBoost;

  if (!blockedAbove) {
    const y1 = r1.top;
    const y2 = r2.top;
    const minSpanTop = spanCards.reduce((min, c) => Math.min(min, c.top), Math.min(y1, y2));
    const clearanceTop = Math.min(y1, y2, minSpanTop);
    const maxEndY = Math.max(y1, y2);
    const requiredCtrlY = (clearanceTop - 16 - 0.37 * maxEndY) / 0.63;
    const ctrlY = Math.round(Math.min(clearanceTop - baseLift, requiredCtrlY));
    return {
      path: `M ${x1Anchor} ${y1} C ${x1Anchor} ${ctrlY}, ${x2Anchor} ${ctrlY}, ${x2Anchor} ${y2}`,
      direction: 'backward',
    };
  }

  if (!blockedBelow) {
    const y1 = r1.bottom;
    const y2 = r2.bottom;
    const maxSpanBottom = spanCards.reduce((max, c) => Math.max(max, c.bottom), Math.max(y1, y2));
    const clearanceBottom = Math.max(y1, y2, maxSpanBottom);
    const minEndY = Math.min(y1, y2);
    const requiredCtrlY = (clearanceBottom + 16 - 0.37 * minEndY) / 0.63;
    const ctrlY = Math.round(Math.max(clearanceBottom + baseLift, requiredCtrlY));
    return {
      path: `M ${x1Anchor} ${y1} C ${x1Anchor} ${ctrlY}, ${x2Anchor} ${ctrlY}, ${x2Anchor} ${y2}`,
      direction: 'backward',
    };
  }

  const midCards = otherCards.filter((c) => c.right > r2.right + 4 && c.left < r1.left - 4);
  if (midCards.length === 0) {
    const x1 = r1.left;
    const y1 = r1.cy;
    const x2 = r2.right;
    const y2 = r2.cy;
    const gapCurve = Math.max(24, Math.abs(x1 - x2) * 0.45);
    const bow = 20 + laneBoost * 0.5;
    return {
      path: `M ${x1} ${y1} C ${x1 - gapCurve} ${y1 - bow}, ${x2 + gapCurve} ${y2 - bow}, ${x2} ${y2}`,
      direction: 'backward',
    };
  }

  const x1 = r1.left;
  const y1 = r1.top + 10;
  const x2 = r2.right;
  const y2 = r2.top + 10;
  const gutterTop = midCards.reduce((min, c) => Math.min(min, c.top), Math.min(y1, y2));
  const ctrlY = Math.round(Math.min(gutterTop, y1, y2) - baseLift);
  return {
    path: `M ${x1} ${y1} C ${x1 - 18} ${ctrlY}, ${x2 + 18} ${ctrlY}, ${x2} ${y2}`,
    direction: 'backward',
  };
}

function buildRelationEdgePath(r1: CardRect, r2: CardRect): string {
  const x1 = r1.cx;
  const y1 = r1.cy;
  const x2 = r2.cx;
  const y2 = r2.cy;
  const dx = Math.abs(x2 - x1);
  const curve = Math.max(36, dx * 0.45);
  return dx < 20
    ? `M ${x1} ${y1} C ${x1 + 36} ${y1}, ${x2 + 36} ${y2}, ${x2} ${y2}`
    : `M ${x1} ${y1} C ${x1 + curve} ${y1}, ${x2 - curve} ${y2}, ${x2} ${y2}`;
}

/**
 * Renders subtle SVG Bezier curves connecting tasks across board columns
 * by both Feature-Thread membership and explicit TaskLink dependencies.
 */
export const BoardThreadOverlay: React.FC<BoardThreadOverlayProps> = ({
  containerRef,
  tasks,
  enabled,
  hoveredTaskId,
  focusedThreadId,
  triggerKey,
}) => {
  const [edges, setEdges] = useState<LineEdge[]>([]);
  const [svgSize, setSvgSize] = useState<{ width: number; height: number }>({ width: 0, height: 0 });
  const [hoveredEdgeThreadId, setHoveredEdgeThreadId] = useState<string | null>(null);

  const recompute = useCallback(() => {
    const container = containerRef.current;
    if (!container || !enabled) {
      setEdges([]);
      setHoveredEdgeThreadId(null);
      return;
    }

    const containerRect = container.getBoundingClientRect();
    const scrollLeft = container.scrollLeft || 0;
    const scrollTop = container.scrollTop || 0;

    setSvgSize({
      width: Math.max(container.scrollWidth, containerRect.width),
      height: Math.max(container.scrollHeight, containerRect.height),
    });

    const cardRects = new Map<string, CardRect>();
    const cardEls = container.querySelectorAll<HTMLElement>('[data-task-id]');
    cardEls.forEach((el) => {
      const id = el.getAttribute('data-task-id');
      if (!id) return;
      const r = el.getBoundingClientRect();
      const left = r.left - containerRect.left + scrollLeft;
      const top = r.top - containerRect.top + scrollTop;
      cardRects.set(id, {
        left,
        right: left + r.width,
        top,
        bottom: top + r.height,
        cx: left + r.width / 2,
        cy: top + r.height / 2,
      });
    });

    const allRects = Array.from(cardRects.values());
    const hoveredTask = hoveredTaskId ? tasks.find((t) => t.id === hoveredTaskId) : null;
    const activeThreadId = focusedThreadId || hoveredTask?.thread_id || null;
    const nextEdges: LineEdge[] = [];

    // 1. Feature-Thread connections in planned order (release_position -> plan_step -> position -> board column)
    const byThread = new Map<string, Task[]>();
    for (const t of tasks) {
      if (!t.thread_id || !cardRects.has(t.id)) continue;
      const list = byThread.get(t.thread_id) || [];
      list.push(t);
      byThread.set(t.thread_id, list);
    }

    let backwardCount = 0;
    byThread.forEach((threadTasks, threadId) => {
      if (threadTasks.length < 2) return;
      const { ordered, mode } = sortThreadTasks(threadTasks, cardRects);

      const colorIndex = hashThreadColorIndex(threadId);
      const color = THREAD_COLORS[colorIndex];
      const markerId = `tw-arrow-thread-${colorIndex}`;
      const isThreadHighlighted = activeThreadId === threadId;

      for (let i = 0; i < ordered.length - 1; i++) {
        const from = ordered[i];
        const to = ordered[i + 1];
        const r1 = cardRects.get(from.id);
        const r2 = cardRects.get(to.id);
        if (!r1 || !r2) continue;

        const { path, direction } = buildThreadEdgePath(r1, r2, allRects, backwardCount);
        if (direction === 'backward') backwardCount += 1;

        nextEdges.push({
          id: `th-${threadId}-${from.id}-${to.id}`,
          path,
          color,
          markerId,
          highlighted: isThreadHighlighted,
          kind: 'thread',
          direction,
          fromTaskId: from.id,
          toTaskId: to.id,
          threadId,
          tooltip: formatThreadSegmentTooltip(from, to, mode),
        });
      }
    });

    // 2. Explicit TaskLink dependency lines
    const seenLinks = new Set<string>();
    for (const t of tasks) {
      for (const lnk of t.links || []) {
        if (lnk.direction !== 'OUTGOING') continue;
        const key = `${t.id}->${lnk.related_task_id}:${lnk.link_type}`;
        if (seenLinks.has(key)) continue;
        seenLinks.add(key);

        const r1 = cardRects.get(t.id);
        const r2 = cardRects.get(lnk.related_task_id);
        if (!r1 || !r2) continue;

        const isHighlighted =
          hoveredTaskId === t.id || hoveredTaskId === lnk.related_task_id;

        const color =
          lnk.link_type === 'BLOCKS'
            ? '#ea580c'
            : lnk.link_type === 'RELATES_TO'
            ? '#0284c7'
            : '#64748b';

        nextEdges.push({
          id: `rel-${lnk.id}`,
          path: buildRelationEdgePath(r1, r2),
          color,
          dashed: lnk.link_type === 'RELATES_TO' ? '5 4' : lnk.link_type === 'DUPLICATES' ? '2 4' : undefined,
          markerId: lnk.link_type === 'BLOCKS' ? 'tw-arrow-blocks' : undefined,
          highlighted: isHighlighted,
          kind: 'relation',
          fromTaskId: t.id,
          toTaskId: lnk.related_task_id,
        });
      }
    }

    setEdges(nextEdges);
  }, [containerRef, tasks, enabled, hoveredTaskId, focusedThreadId]);

  useLayoutEffect(() => {
    const raf = requestAnimationFrame(recompute);
    return () => cancelAnimationFrame(raf);
  }, [recompute, triggerKey]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container || !enabled) return;

    const ro = new ResizeObserver(() => recompute());
    ro.observe(container);
    window.addEventListener('resize', recompute);
    container.addEventListener('scroll', recompute, { passive: true });
    return () => {
      ro.disconnect();
      window.removeEventListener('resize', recompute);
      container.removeEventListener('scroll', recompute);
    };
  }, [containerRef, enabled, recompute]);

  if (!enabled || edges.length === 0) return null;

  return (
    <svg
      className="pointer-events-none"
      width={svgSize.width}
      height={svgSize.height}
      style={{
        position: 'absolute',
        top: 0,
        left: 0,
        zIndex: 2,
        overflow: 'visible',
      }}
    >
      <defs>
        <marker
          id="tw-arrow-blocks"
          viewBox="0 0 10 10"
          refX="8"
          refY="5"
          markerWidth="6"
          markerHeight="6"
          orient="auto-start-reverse"
        >
          <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#ea580c" />
        </marker>
        {THREAD_COLORS.map((color, idx) => (
          <marker
            key={color}
            id={`tw-arrow-thread-${idx}`}
            viewBox="0 0 10 10"
            refX="8.5"
            refY="5"
            markerWidth="7"
            markerHeight="7"
            markerUnits="userSpaceOnUse"
            orient="auto"
          >
            <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill={color} />
          </marker>
        ))}
      </defs>
      {edges.map((edge) => {
        const isHighlighted =
          edge.highlighted || (edge.threadId !== undefined && edge.threadId === hoveredEdgeThreadId);

        const opacity = isHighlighted
          ? 0.95
          : hoveredTaskId || focusedThreadId || hoveredEdgeThreadId
          ? 0.12
          : edge.kind === 'relation'
          ? 0.45
          : 0.28;

        return (
          <path
            key={edge.id}
            d={edge.path}
            fill="none"
            stroke={edge.color}
            strokeWidth={isHighlighted ? 2.5 : 1.5}
            strokeDasharray={edge.dashed}
            markerEnd={edge.markerId ? `url(#${edge.markerId})` : undefined}
            data-edge-kind={edge.kind}
            data-edge-direction={edge.direction}
            data-from-task-id={edge.fromTaskId}
            data-to-task-id={edge.toTaskId}
            style={{
              opacity,
              pointerEvents: edge.tooltip ? 'stroke' : 'none',
              transition: 'opacity 150ms ease, stroke-width 150ms ease',
            }}
            onMouseEnter={edge.threadId ? () => setHoveredEdgeThreadId(edge.threadId ?? null) : undefined}
            onMouseLeave={
              edge.threadId
                ? () => setHoveredEdgeThreadId((cur) => (cur === edge.threadId ? null : cur))
                : undefined
            }
          >
            {edge.tooltip && <title>{edge.tooltip}</title>}
          </path>
        );
      })}
      <g data-hit-targets="true">
        {edges
          .filter((edge) => edge.kind === 'thread' && edge.tooltip)
          .map((edge) => (
            <path
              key={`${edge.id}-hit`}
              d={edge.path}
              fill="none"
              stroke="transparent"
              strokeWidth={10}
              style={{ pointerEvents: 'stroke' }}
              onMouseEnter={() => setHoveredEdgeThreadId(edge.threadId ?? null)}
              onMouseLeave={() =>
                setHoveredEdgeThreadId((cur) => (cur === edge.threadId ? null : cur))
              }
            >
              <title>{edge.tooltip}</title>
            </path>
          ))}
      </g>
    </svg>
  );
};
