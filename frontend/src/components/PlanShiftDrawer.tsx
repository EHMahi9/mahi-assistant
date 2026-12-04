"use client";

import { useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  Eye,
  Lock,
  RotateCcw,
  Unlock,
  X,
} from "lucide-react";
import { ApiError, shiftBlock, undoShiftAdjustments } from "@/lib/api";
import { previewBlockShift } from "@/lib/domainHelpers";
import { formatDhakaTime } from "@/lib/format";
import type {
  BlockShiftResponse,
  ScheduleBlock,
  ShiftUndoResponse,
} from "@/lib/types";
import { useAccessibleDialog } from "@/lib/useAccessibleDialog";

interface PlanShiftDrawerProps {
  block: ScheduleBlock | null;
  allBlocks?: ScheduleBlock[];
  onClose: () => void;
  onShifted: (response: BlockShiftResponse) => void;
  onUndone?: (response: ShiftUndoResponse) => void;
}

function PlanShiftDrawerContent({
  block,
  allBlocks,
  onClose,
  onShifted,
  onUndone,
}: {
  block: ScheduleBlock;
  allBlocks: ScheduleBlock[];
  onClose: () => void;
  onShifted: (response: BlockShiftResponse) => void;
  onUndone?: (response: ShiftUndoResponse) => void;
}) {
  const [offsetMinutes, setOffsetMinutes] = useState<number>(30);
  const [reason, setReason] = useState<string>("");
  const [submitting, setSubmitting] = useState(false);
  const [undoing, setUndoing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<BlockShiftResponse | null>(null);
  const [undoneNotice, setUndoneNotice] = useState<string | null>(null);

  const offsetInputRef = useRef<HTMLInputElement | null>(null);
  const dialogRef = useAccessibleDialog({
    open: true,
    onClose,
    initialFocusRef: offsetInputRef,
  });

  const blockTitleMap = useMemo(() => {
    const map = new Map<number, string>();
    for (const b of allBlocks) {
      map.set(b.id, b.title);
    }
    map.set(block.id, block.title);
    return map;
  }, [allBlocks, block.id, block.title]);

  const preview = useMemo(
    () => previewBlockShift(block, allBlocks, offsetMinutes),
    [block, allBlocks, offsetMinutes]
  );

  const handleApplyShift = async () => {
    if (preview.blockedReason || offsetMinutes === 0) return;
    setSubmitting(true);
    setError(null);
    setUndoneNotice(null);
    try {
      const response = await shiftBlock(block.id, {
        offset_minutes: offsetMinutes,
        reason: reason.trim() || undefined,
      });
      setResult(response);
      onShifted(response);
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.detail);
      } else {
        setError("Failed to shift schedule block.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleUndo = async () => {
    if (!result || result.adjustments.length === 0) return;
    setUndoing(true);
    setError(null);
    try {
      const undoRes = await undoShiftAdjustments(
        result.adjustments.map((adj) => adj.id)
      );
      setResult(null);
      setUndoneNotice(
        `Restored ${undoRes.restored_blocks.length} block(s) to their original window.`
      );
      onUndone?.(undoRes);
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.detail);
      } else {
        setError("Failed to undo shift.");
      }
    } finally {
      setUndoing(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/65 backdrop-blur-xs"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="plan-shift-drawer-title"
        tabIndex={-1}
        className="flex h-full w-full max-w-md flex-col border-l border-slate-800 bg-[#0F1420] shadow-2xl focus:outline-none"
      >
        <div className="flex items-center justify-between border-b border-slate-800 bg-[#0A0A2A] px-5 py-4">
          <div className="min-w-0 pr-3">
            <p className="text-[11px] font-mono uppercase tracking-wider text-cyan-400">
              Dynamic Plan Shifter
            </p>
            <h2
              id="plan-shift-drawer-title"
              className="truncate text-base font-semibold text-white"
            >
              {block.title}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 transition hover:bg-slate-800 hover:text-white"
            aria-label="Close shift drawer"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="flex-1 space-y-5 overflow-y-auto p-5">
          <div className="rounded-xl border border-slate-800 bg-[#141B2D] p-4">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Current Window (BDT)</span>
              <span
                className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-medium ${
                  block.flexible
                    ? "border-teal-500/30 bg-teal-500/15 text-teal-300"
                    : "border-amber-500/30 bg-amber-500/15 text-amber-300"
                }`}
              >
                {block.flexible ? (
                  <Unlock className="h-3 w-3" />
                ) : (
                  <Lock className="h-3 w-3" />
                )}
                {block.flexible ? "Flexible" : "Fixed"}
              </span>
            </div>
            <div className="mt-2 flex items-center gap-2 font-mono text-sm text-slate-100">
              <Clock className="h-4 w-4 text-cyan-400" />
              <span>
                {formatDhakaTime(block.scheduled_start)} –{" "}
                {formatDhakaTime(block.scheduled_end)}
              </span>
            </div>
            {!block.flexible && (
              <p className="mt-2 flex items-start gap-1.5 text-xs text-amber-300/90">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>
                  This block is marked fixed. Fixed classes or exams cannot be
                  shifted.
                </span>
              </p>
            )}
          </div>

          <div>
            <span className="block text-xs font-medium text-slate-300">
              Quick Shift Presets (Preview)
            </span>
            <div className="mt-2 grid grid-cols-3 gap-2">
              {[-30, 30, 60].map((preset) => {
                const selected = offsetMinutes === preset;
                return (
                  <button
                    key={preset}
                    type="button"
                    disabled={submitting || !block.flexible}
                    onClick={() => {
                      setOffsetMinutes(preset);
                      setError(null);
                      setUndoneNotice(null);
                    }}
                    className={`rounded-lg border px-3 py-2 font-mono text-xs font-medium transition disabled:opacity-50 ${
                      selected
                        ? "border-cyan-400 bg-cyan-500/25 text-white"
                        : "border-cyan-500/35 bg-cyan-500/10 text-cyan-300 hover:bg-cyan-500/20"
                    }`}
                  >
                    {preset > 0 ? `+${preset}m` : `${preset}m`}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="space-y-3 rounded-xl border border-slate-800 bg-[#141B2D] p-4">
            <div>
              <label
                htmlFor="shift-offset"
                className="block text-xs font-medium text-slate-300"
              >
                Custom Offset (minutes, -720 to 720)
              </label>
              <input
                ref={offsetInputRef}
                id="shift-offset"
                type="number"
                min={-720}
                max={720}
                step={15}
                value={offsetMinutes}
                onChange={(e) => {
                  setOffsetMinutes(Number(e.target.value));
                  setError(null);
                  setUndoneNotice(null);
                }}
                className="mt-1.5 w-full rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-2 font-mono text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label
                htmlFor="shift-reason"
                className="block text-xs font-medium text-slate-300"
              >
                Reason (optional)
              </label>
              <input
                id="shift-reason"
                type="text"
                maxLength={300}
                placeholder="e.g., Traffic delay / extending deep work"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                className="mt-1.5 w-full rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-2 text-sm text-white placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
              />
            </div>

            {/* Live Shift Preview */}
            <div className="rounded-lg border border-cyan-500/25 bg-[#0A0A2A] p-3 text-xs">
              <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-wider text-cyan-300">
                <span className="inline-flex items-center gap-1">
                  <Eye className="h-3 w-3" />
                  Shift Preview
                </span>
                <span>
                  {preview.items.length} block
                  {preview.items.length === 1 ? "" : "s"} affected
                </span>
              </div>

              {preview.blockedReason ? (
                <p className="mt-2 text-amber-300">{preview.blockedReason}</p>
              ) : preview.items.length === 0 ? (
                <p className="mt-2 text-slate-400">
                  Choose a non-zero minute offset to preview the schedule impact.
                </p>
              ) : (
                <div className="mt-2 space-y-1.5">
                  {preview.items.map((item) => (
                    <div
                      key={item.blockId}
                      className="flex items-center justify-between gap-2 rounded bg-[#141B2D] px-2.5 py-1.5 text-[11px]"
                    >
                      <span className="truncate font-medium text-slate-200">
                        {item.title}
                        {!item.isTarget && (
                          <span className="ml-1.5 rounded bg-amber-500/15 px-1 py-0.5 text-[9px] font-mono text-amber-300">
                            Cascade
                          </span>
                        )}
                      </span>
                      <span className="flex shrink-0 items-center gap-1 font-mono text-slate-300">
                        {formatDhakaTime(item.oldStart)}
                        <ArrowRight className="h-3 w-3 text-cyan-400" />
                        <span className="text-cyan-200">
                          {formatDhakaTime(item.newStart)}
                        </span>
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <button
              type="button"
              disabled={
                submitting ||
                Boolean(preview.blockedReason) ||
                offsetMinutes === 0 ||
                !Number.isFinite(offsetMinutes)
              }
              onClick={() => void handleApplyShift()}
              className="w-full rounded-lg bg-gradient-to-r from-cyan-500 to-teal-500 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {submitting
                ? "Shifting & Cascading..."
                : `Apply Shift (${offsetMinutes > 0 ? `+${offsetMinutes}` : offsetMinutes}m)`}
            </button>
          </div>

          {error && (
            <div
              role="alert"
              className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200"
            >
              {error}
            </div>
          )}

          {undoneNotice && (
            <div className="flex items-center gap-2 rounded-xl border border-teal-500/35 bg-teal-500/10 p-3.5 text-xs text-teal-200">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-teal-400" />
              <span>{undoneNotice}</span>
            </div>
          )}

          {result && (
            <div className="space-y-2.5 rounded-xl border border-teal-500/35 bg-teal-500/10 p-4">
              <div className="flex items-center justify-between gap-2">
                <p className="inline-flex items-center gap-1.5 text-xs font-semibold text-teal-300">
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  Shift Applied ({result.adjustments.length} adjustment
                  {result.adjustments.length === 1 ? "" : "s"})
                </p>
                {result.adjustments.length > 0 && (
                  <button
                    type="button"
                    disabled={undoing}
                    onClick={() => void handleUndo()}
                    className="inline-flex items-center gap-1 rounded-md border border-amber-400/50 bg-amber-500/15 px-2.5 py-1 text-[11px] font-medium text-amber-200 transition hover:bg-amber-500/25 disabled:opacity-50"
                  >
                    <RotateCcw className="h-3 w-3" />
                    {undoing ? "Undoing..." : "Undo Shift"}
                  </button>
                )}
              </div>
              <div className="space-y-1.5">
                {result.adjustments.map((adj) => (
                  <div
                    key={adj.id}
                    className="flex items-center justify-between gap-2 rounded-md bg-[#0A0A2A]/70 px-2.5 py-1.5 font-mono text-[11px] text-slate-200"
                  >
                    <span className="truncate">
                      {blockTitleMap.get(adj.schedule_block_id) ??
                        `Block #${adj.schedule_block_id}`}
                    </span>
                    <span className="flex shrink-0 items-center gap-1.5">
                      {formatDhakaTime(adj.old_start)}
                      <ArrowRight className="h-3 w-3 text-cyan-400" />
                      {formatDhakaTime(adj.new_start)}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export function PlanShiftDrawer({
  block,
  allBlocks = [],
  onClose,
  onShifted,
  onUndone,
}: PlanShiftDrawerProps) {
  if (!block) {
    return null;
  }

  return (
    <PlanShiftDrawerContent
      key={block.id}
      block={block}
      allBlocks={allBlocks}
      onClose={onClose}
      onShifted={onShifted}
      onUndone={onUndone}
    />
  );
}
