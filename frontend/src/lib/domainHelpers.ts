import type { JobPipelineStatus, ScheduleBlock } from "./types";

// ---------- Independent Panel State ----------

export interface PanelState<T> {
  data: T;
  loading: boolean;
  error: string | null;
  isStale: boolean;
  lastUpdatedAt: number | null;
}

export function createInitialPanelState<T>(initialData: T): PanelState<T> {
  return {
    data: initialData,
    loading: true,
    error: null,
    isStale: false,
    lastUpdatedAt: null,
  };
}

export function panelStartLoading<T>(prev: PanelState<T>): PanelState<T> {
  return {
    ...prev,
    loading: true,
    error: null,
  };
}

export function panelSuccess<T>(
  data: T,
  nowMs: number = Date.now()
): PanelState<T> {
  return {
    data,
    loading: false,
    error: null,
    isStale: false,
    lastUpdatedAt: nowMs,
  };
}

export function panelFailure<T>(
  prev: PanelState<T>,
  errorMessage: string
): PanelState<T> {
  return {
    ...prev,
    loading: false,
    error: errorMessage,
    isStale: prev.lastUpdatedAt !== null,
  };
}

// ---------- Now / Next & Timeline Helpers ----------

export interface NowNextSummary {
  activeBlock: ScheduleBlock | null;
  progressPct: number;
  elapsedMinutes: number;
  remainingMinutes: number;
  nextBlock: ScheduleBlock | null;
  nextStartsInMinutes: number | null;
  markerBeforeIndex: number;
  completedCount: number;
  totalCount: number;
}

const TERMINAL_OR_INACTIVE_STATUSES = new Set([
  "completed",
  "missed",
  "skipped",
]);

export function selectNowAndNext(
  blocks: ScheduleBlock[],
  nowMs: number
): NowNextSummary {
  const sorted = [...blocks].sort(
    (a, b) =>
      new Date(a.scheduled_start).getTime() -
      new Date(b.scheduled_start).getTime()
  );

  const completedCount = sorted.filter((b) => b.status === "completed").length;

  let activeBlock =
    sorted.find((b) => b.status === "in_progress") ??
    sorted.find((b) => {
      if (TERMINAL_OR_INACTIVE_STATUSES.has(b.status)) return false;
      const start = new Date(b.scheduled_start).getTime();
      const end = new Date(b.scheduled_end).getTime();
      return start <= nowMs && nowMs < end;
    }) ??
    null;

  if (activeBlock && TERMINAL_OR_INACTIVE_STATUSES.has(activeBlock.status)) {
    activeBlock = null;
  }

  let progressPct = 0;
  let elapsedMinutes = 0;
  let remainingMinutes = 0;
  if (activeBlock) {
    const start = new Date(activeBlock.scheduled_start).getTime();
    const end = new Date(activeBlock.scheduled_end).getTime();
    const totalMs = Math.max(1, end - start);
    const clampedElapsed = Math.max(0, Math.min(totalMs, nowMs - start));
    progressPct = Math.round((clampedElapsed / totalMs) * 100);
    elapsedMinutes = Math.round(clampedElapsed / 60_000);
    remainingMinutes = Math.max(0, Math.ceil((end - nowMs) / 60_000));
  }

  const nextBlock =
    sorted.find((b) => {
      if (activeBlock && b.id === activeBlock.id) return false;
      if (TERMINAL_OR_INACTIVE_STATUSES.has(b.status)) return false;
      return new Date(b.scheduled_start).getTime() > nowMs;
    }) ?? null;

  const nextStartsInMinutes = nextBlock
    ? Math.max(
        0,
        Math.ceil((new Date(nextBlock.scheduled_start).getTime() - nowMs) / 60_000)
      )
    : null;

  let markerBeforeIndex = sorted.length;
  for (let i = 0; i < sorted.length; i += 1) {
    const start = new Date(sorted[i].scheduled_start).getTime();
    const end = new Date(sorted[i].scheduled_end).getTime();
    if (nowMs < end) {
      markerBeforeIndex = i;
      break;
    }
    if (start > nowMs) {
      markerBeforeIndex = i;
      break;
    }
  }

  return {
    activeBlock,
    progressPct,
    elapsedMinutes,
    remainingMinutes,
    nextBlock,
    nextStartsInMinutes,
    markerBeforeIndex,
    completedCount,
    totalCount: sorted.length,
  };
}

// ---------- Shift Preview Helper ----------

export interface ShiftPreviewItem {
  blockId: number;
  title: string;
  isTarget: boolean;
  oldStart: string;
  oldEnd: string;
  newStart: string;
  newEnd: string;
}

export interface ShiftPreviewResult {
  blockedReason: string | null;
  items: ShiftPreviewItem[];
}

interface Interval {
  start: number;
  end: number;
}

function mergeIntervals(intervals: Interval[]): Interval[] {
  if (intervals.length === 0) return [];
  const sorted = [...intervals].sort(
    (a, b) => a.start - b.start || a.end - b.end
  );
  const merged: Interval[] = [{ ...sorted[0] }];
  for (let i = 1; i < sorted.length; i += 1) {
    const prev = merged[merged.length - 1];
    const cur = sorted[i];
    if (cur.start <= prev.end) {
      prev.end = Math.max(prev.end, cur.end);
    } else {
      merged.push({ ...cur });
    }
  }
  return merged;
}

function resolveNonOverlappingSlot(
  startMs: number,
  durationMs: number,
  occupied: Interval[]
): Interval {
  let candidateStart = startMs;
  const merged = mergeIntervals(occupied);
  for (const occ of merged) {
    const candidateEnd = candidateStart + durationMs;
    if (candidateStart < occ.end && candidateEnd > occ.start) {
      candidateStart = occ.end;
    }
  }
  return { start: candidateStart, end: candidateStart + durationMs };
}

export function previewBlockShift(
  target: ScheduleBlock,
  allBlocks: ScheduleBlock[],
  offsetMinutes: number
): ShiftPreviewResult {
  if (!target.flexible) {
    return {
      blockedReason:
        "This block is fixed (non-flexible). Fixed classes or exams cannot be shifted.",
      items: [],
    };
  }
  if (target.status === "completed") {
    return {
      blockedReason: "Completed blocks cannot be shifted.",
      items: [],
    };
  }
  if (!Number.isFinite(offsetMinutes) || offsetMinutes === 0) {
    return { blockedReason: null, items: [] };
  }

  const targetStart = new Date(target.scheduled_start).getTime();
  const targetEnd = new Date(target.scheduled_end).getTime();
  const durationMs = Math.max(60_000, targetEnd - targetStart);
  const desiredStart = targetStart + offsetMinutes * 60_000;

  const nonBlocking = new Set(["skipped", "missed"]);
  const immovableFlexible = new Set(["completed", "in_progress"]);
  const cascadeable = new Set(["pending", "rescheduled"]);

  const occupied: Interval[] = [];
  for (const b of allBlocks) {
    if (b.id === target.id) continue;
    const s = new Date(b.scheduled_start).getTime();
    const e = new Date(b.scheduled_end).getTime();
    if (!b.flexible && !nonBlocking.has(b.status)) {
      occupied.push({ start: s, end: e });
    } else if (b.flexible && immovableFlexible.has(b.status)) {
      occupied.push({ start: s, end: e });
    }
  }

  const placedTarget = resolveNonOverlappingSlot(
    desiredStart,
    durationMs,
    occupied
  );
  const items: ShiftPreviewItem[] = [];

  if (placedTarget.start !== targetStart || placedTarget.end !== targetEnd) {
    items.push({
      blockId: target.id,
      title: target.title,
      isTarget: true,
      oldStart: target.scheduled_start,
      oldEnd: target.scheduled_end,
      newStart: new Date(placedTarget.start).toISOString(),
      newEnd: new Date(placedTarget.end).toISOString(),
    });
  }

  occupied.push(placedTarget);

  const candidates = [...allBlocks]
    .filter(
      (b) => b.flexible && b.id !== target.id && cascadeable.has(b.status)
    )
    .sort(
      (a, b) =>
        new Date(a.scheduled_start).getTime() -
        new Date(b.scheduled_start).getTime()
    );

  for (const block of candidates) {
    const bStart = new Date(block.scheduled_start).getTime();
    const bEnd = new Date(block.scheduled_end).getTime();
    const bDuration = Math.max(60_000, bEnd - bStart);
    const resolved = resolveNonOverlappingSlot(bStart, bDuration, occupied);
    occupied.push(resolved);
    if (resolved.start !== bStart || resolved.end !== bEnd) {
      items.push({
        blockId: block.id,
        title: block.title,
        isTarget: false,
        oldStart: block.scheduled_start,
        oldEnd: block.scheduled_end,
        newStart: new Date(resolved.start).toISOString(),
        newEnd: new Date(resolved.end).toISOString(),
      });
    }
  }

  return { blockedReason: null, items };
}

// ---------- Job Pipeline State Helpers ----------

export const ALLOWED_JOB_TRANSITIONS: Record<
  JobPipelineStatus,
  readonly JobPipelineStatus[]
> = {
  new: ["new", "notified", "approved", "packet_ready", "ignored", "rejected"],
  notified: ["notified", "approved", "packet_ready", "ignored", "rejected"],
  approved: ["approved", "packet_ready", "applied", "ignored", "rejected"],
  packet_ready: ["packet_ready", "applied", "ignored", "rejected"],
  applied: ["applied", "interview", "rejected"],
  interview: ["interview", "rejected"],
  ignored: ["ignored", "new", "notified", "approved", "packet_ready", "rejected"],
  rejected: ["rejected", "new", "packet_ready"],
};

export function isJobTransitionAllowed(
  current: JobPipelineStatus,
  target: JobPipelineStatus,
  hasPacket: boolean
): boolean {
  const allowed = ALLOWED_JOB_TRANSITIONS[current] ?? [];
  if (!allowed.includes(target)) return false;
  if (target === "packet_ready" && current !== "packet_ready" && !hasPacket) {
    return false;
  }
  return true;
}

export function canApproveJob(status: JobPipelineStatus): boolean {
  return status === "new" || status === "notified" || status === "approved";
}

export function canMarkJobApplied(status: JobPipelineStatus): boolean {
  return status === "packet_ready" || status === "approved";
}

export function jobHasPacketStatus(status: JobPipelineStatus): boolean {
  return (
    status === "packet_ready" || status === "applied" || status === "interview"
  );
}
