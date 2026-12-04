"use client";

import {
  Activity,
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  Clock,
  Lock,
  MoveRight,
  Play,
  RefreshCw,
  Unlock,
} from "lucide-react";
import { selectNowAndNext } from "@/lib/domainHelpers";
import { formatDhakaTime, formatLabel } from "@/lib/format";
import type { ScheduleBlock } from "@/lib/types";

interface NowNextCardProps {
  blocks: ScheduleBlock[];
  nowMs: number | null;
  loading: boolean;
  error: string | null;
  isStale: boolean;
  pendingCheckinsCount: number;
  materializing: boolean;
  updatingBlockId: number | null;
  onMaterialize: () => Promise<void>;
  onCompleteBlock: (blockId: number) => Promise<void>;
  onOpenShift: (block: ScheduleBlock) => void;
  onOpenCheckIn: () => void;
  onRetrySchedule: () => void;
}

function formatCountdown(minutes: number): string {
  if (minutes < 60) {
    return `in ${minutes}m`;
  }
  const hrs = Math.floor(minutes / 60);
  const rem = minutes % 60;
  return rem > 0 ? `in ${hrs}h ${rem}m` : `in ${hrs}h`;
}

export function NowNextCard({
  blocks,
  nowMs,
  loading,
  error,
  isStale,
  pendingCheckinsCount,
  materializing,
  updatingBlockId,
  onMaterialize,
  onCompleteBlock,
  onOpenShift,
  onOpenCheckIn,
  onRetrySchedule,
}: NowNextCardProps) {
  const summary =
    nowMs !== null
      ? selectNowAndNext(blocks, nowMs)
      : {
          activeBlock: null,
          progressPct: 0,
          elapsedMinutes: 0,
          remainingMinutes: 0,
          nextBlock: null,
          nextStartsInMinutes: null,
          markerBeforeIndex: blocks.length,
          completedCount: blocks.filter((b) => b.status === "completed").length,
          totalCount: blocks.length,
        };
  const {
    activeBlock,
    progressPct,
    elapsedMinutes,
    remainingMinutes,
    nextBlock,
    nextStartsInMinutes,
    completedCount,
    totalCount,
  } = summary;

  const nowTimeLabel =
    nowMs !== null
      ? new Intl.DateTimeFormat("en-US", {
          timeZone: "Asia/Dhaka",
          hour: "2-digit",
          minute: "2-digit",
          hour12: true,
        }).format(new Date(nowMs))
      : "--:--";

  let primaryButton: React.ReactNode;
  if (totalCount === 0 && !loading) {
    primaryButton = (
      <button
        type="button"
        disabled={materializing}
        onClick={() => void onMaterialize()}
        className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-gradient-to-r from-cyan-500 to-teal-500 px-4 py-2.5 text-xs font-semibold text-slate-950 transition hover:brightness-110 disabled:opacity-50"
      >
        <CalendarClock className="h-4 w-4" />
        {materializing ? "Materializing..." : "Materialize Today"}
      </button>
    );
  } else if (activeBlock) {
    primaryButton = (
      <button
        type="button"
        disabled={updatingBlockId === activeBlock.id}
        onClick={() => void onCompleteBlock(activeBlock.id)}
        className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-gradient-to-r from-teal-400 to-cyan-400 px-4 py-2.5 text-xs font-semibold text-slate-950 transition hover:brightness-110 disabled:opacity-50"
      >
        <CheckCircle2 className="h-4 w-4" />
        {updatingBlockId === activeBlock.id
          ? "Completing..."
          : "Complete Current Block"}
      </button>
    );
  } else if (nextBlock && nextBlock.flexible) {
    primaryButton = (
      <button
        type="button"
        onClick={() => onOpenShift(nextBlock)}
        className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-cyan-500/50 bg-cyan-500/15 px-4 py-2.5 text-xs font-semibold text-cyan-200 transition hover:bg-cyan-500/25"
      >
        <MoveRight className="h-4 w-4" />
        Shift Next Block
      </button>
    );
  } else {
    primaryButton = (
      <button
        type="button"
        onClick={onOpenCheckIn}
        className="inline-flex items-center justify-center gap-1.5 rounded-xl bg-gradient-to-r from-cyan-500 to-teal-500 px-4 py-2.5 text-xs font-semibold text-slate-950 transition hover:brightness-110"
      >
        <Activity className="h-4 w-4" />
        {pendingCheckinsCount > 0
          ? `Reply to Check-In (${pendingCheckinsCount})`
          : "Log Quick Check-In"}
      </button>
    );
  }

  return (
    <section
      aria-label="Now and Next Focus"
      className="rounded-2xl border border-cyan-500/35 bg-gradient-to-r from-[#0A0A2A] via-[#111A30] to-[#0F1420] p-4 shadow-[0_0_28px_rgba(6,182,212,0.08)]"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-0.5 font-mono text-[11px] font-semibold text-cyan-200">
            <Play className="h-3 w-3 text-cyan-300" />
            NOW / NEXT FOCUS
          </span>
          <span className="inline-flex items-center gap-1 font-mono text-xs text-slate-300">
            <Clock className="h-3.5 w-3.5 text-cyan-400" />
            {nowTimeLabel} BDT
          </span>
          {totalCount > 0 && (
            <span className="inline-flex items-center gap-1 rounded-md border border-teal-500/30 bg-teal-500/10 px-2 py-0.5 font-mono text-[11px] text-teal-300">
              <CheckCircle2 className="h-3 w-3" />
              {completedCount}/{totalCount} Done
            </span>
          )}
          {isStale && (
            <button
              type="button"
              onClick={onRetrySchedule}
              className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-200 hover:bg-amber-500/25"
            >
              <AlertTriangle className="h-3 w-3" />
              Stale • Retry
            </button>
          )}
        </div>

        <div className="flex items-center gap-2">{primaryButton}</div>
      </div>

      {error && totalCount === 0 ? (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-500/35 bg-rose-500/10 p-3 text-xs text-rose-200">
          <span className="inline-flex items-center gap-1.5">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            {error}
          </span>
          <button
            type="button"
            onClick={onRetrySchedule}
            className="inline-flex items-center gap-1 rounded-md border border-rose-400/50 bg-rose-500/20 px-2.5 py-1 text-[11px] font-medium text-rose-100 hover:bg-rose-500/30"
          >
            <RefreshCw className="h-3 w-3" />
            Retry
          </button>
        </div>
      ) : (
        <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-12">
          {/* NOW block */}
          <div className="rounded-xl border border-slate-800 bg-[#141B2D]/90 p-3.5 md:col-span-7">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-teal-300">
                Active Block (Now)
              </span>
              {activeBlock && (
                <div className="flex items-center gap-1.5 text-[10px]">
                  <span className="rounded bg-[#0A0A2A] px-2 py-0.5 text-slate-300">
                    {formatLabel(activeBlock.category)}
                  </span>
                  <span
                    className={`inline-flex items-center gap-1 rounded px-2 py-0.5 ${
                      activeBlock.flexible
                        ? "bg-teal-500/15 text-teal-300"
                        : "bg-amber-500/15 text-amber-300"
                    }`}
                  >
                    {activeBlock.flexible ? (
                      <Unlock className="h-3 w-3" />
                    ) : (
                      <Lock className="h-3 w-3" />
                    )}
                    {activeBlock.flexible ? "Flexible" : "Fixed"}
                  </span>
                </div>
              )}
            </div>

            {loading && totalCount === 0 ? (
              <p className="mt-2 text-xs text-slate-400">
                Checking today&apos;s active schedule block...
              </p>
            ) : activeBlock ? (
              <div className="mt-1.5 space-y-2">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <h2 className="text-base font-semibold text-white">
                    {activeBlock.title}
                  </h2>
                  <span className="font-mono text-xs text-cyan-300">
                    {formatDhakaTime(activeBlock.scheduled_start)} –{" "}
                    {formatDhakaTime(activeBlock.scheduled_end)}
                  </span>
                </div>

                <div
                  className="h-2 w-full overflow-hidden rounded-full bg-[#0A0A2A]"
                  role="progressbar"
                  aria-valuenow={progressPct}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-label="Current block progress"
                >
                  <div
                    className="h-full rounded-full bg-gradient-to-r from-cyan-400 to-teal-400 transition-all motion-reduce:transition-none"
                    style={{ width: `${progressPct}%` }}
                  />
                </div>

                <div className="flex items-center justify-between font-mono text-[11px] text-slate-300">
                  <span>{elapsedMinutes}m elapsed</span>
                  <span className="text-teal-300">
                    {progressPct}% • {remainingMinutes}m left
                  </span>
                </div>
              </div>
            ) : (
              <p className="mt-2 text-xs text-slate-300">
                {totalCount === 0
                  ? "No blocks materialized for today yet. Materialize your DIU routine and study blocks to begin."
                  : "Open focus window — no block is active at this exact minute."}
              </p>
            )}
          </div>

          {/* NEXT block */}
          <div className="rounded-xl border border-slate-800 bg-[#141B2D]/90 p-3.5 md:col-span-5">
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-cyan-300">
                Up Next
              </span>
              {nextBlock && nextStartsInMinutes !== null && (
                <span className="rounded-full border border-cyan-500/35 bg-cyan-500/10 px-2 py-0.5 font-mono text-[10px] text-cyan-200">
                  {formatCountdown(nextStartsInMinutes)}
                </span>
              )}
            </div>

            {nextBlock ? (
              <div className="mt-1.5 space-y-1.5">
                <h3 className="truncate text-sm font-semibold text-white">
                  {nextBlock.title}
                </h3>
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span className="font-mono text-cyan-300">
                    {formatDhakaTime(nextBlock.scheduled_start)} –{" "}
                    {formatDhakaTime(nextBlock.scheduled_end)}
                  </span>
                  <span
                    className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] ${
                      nextBlock.flexible
                        ? "bg-teal-500/15 text-teal-300"
                        : "bg-amber-500/15 text-amber-300"
                    }`}
                  >
                    {nextBlock.flexible ? (
                      <Unlock className="h-2.5 w-2.5" />
                    ) : (
                      <Lock className="h-2.5 w-2.5" />
                    )}
                    {nextBlock.flexible ? "Flexible" : "Fixed"}
                  </span>
                </div>
                <p className="text-[11px] text-slate-400">
                  Category: {formatLabel(nextBlock.category)} • P
                  {nextBlock.priority}
                </p>
              </div>
            ) : (
              <p className="mt-2 text-xs text-slate-400">
                {totalCount === 0
                  ? "Upcoming classes and study blocks will appear here."
                  : "All scheduled blocks for today are complete or past."}
              </p>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
