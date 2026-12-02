"use client";

import { useState } from "react";
import { ArrowRight, Clock, X } from "lucide-react";
import { ApiError, shiftBlock } from "@/lib/api";
import { formatDhakaTime } from "@/lib/format";
import type { BlockShiftResponse, ScheduleBlock } from "@/lib/types";

interface PlanShiftDrawerProps {
  block: ScheduleBlock | null;
  onClose: () => void;
  onShifted: (response: BlockShiftResponse) => void;
}

export function PlanShiftDrawer({
  block,
  onClose,
  onShifted,
}: PlanShiftDrawerProps) {
  const [offsetMinutes, setOffsetMinutes] = useState<number>(30);
  const [reason, setReason] = useState<string>("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<BlockShiftResponse | null>(null);

  if (!block) {
    return null;
  }

  const handleShift = async (minutes: number) => {
    setSubmitting(true);
    setError(null);
    try {
      const response = await shiftBlock(block.id, {
        offset_minutes: minutes,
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

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/65 backdrop-blur-xs">
      <div className="flex h-full w-full max-w-md flex-col border-l border-slate-800 bg-[#0F1420] shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-800 bg-[#0A0A2A] px-5 py-4">
          <div>
            <p className="text-[11px] font-mono uppercase tracking-wider text-cyan-400">
              Dynamic Plan Shifter
            </p>
            <h2 className="text-base font-semibold text-white">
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
                className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                  block.flexible
                    ? "bg-teal-500/15 text-teal-300 border border-teal-500/30"
                    : "bg-amber-500/15 text-amber-300 border border-amber-500/30"
                }`}
              >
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
              <p className="mt-2 text-xs text-amber-300/90">
                Note: This block is marked fixed. The backend may reject shifting
                fixed classes or exams.
              </p>
            )}
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-300">
              Quick Shift Presets
            </label>
            <div className="mt-2 grid grid-cols-3 gap-2">
              {[-30, 30, 60].map((preset) => (
                <button
                  key={preset}
                  type="button"
                  disabled={submitting}
                  onClick={() => {
                    setOffsetMinutes(preset);
                    void handleShift(preset);
                  }}
                  className="rounded-lg border border-cyan-500/35 bg-cyan-500/10 px-3 py-2 font-mono text-xs font-medium text-cyan-300 transition hover:bg-cyan-500/20 disabled:opacity-50"
                >
                  {preset > 0 ? `+${preset}m` : `${preset}m`}
                </button>
              ))}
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
                id="shift-offset"
                type="number"
                min={-720}
                max={720}
                step={15}
                value={offsetMinutes}
                onChange={(e) => setOffsetMinutes(Number(e.target.value))}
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

            <button
              type="button"
              disabled={submitting || offsetMinutes === 0}
              onClick={() => void handleShift(offsetMinutes)}
              className="w-full rounded-lg bg-gradient-to-r from-cyan-500 to-teal-500 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {submitting
                ? "Shifting & Cascading..."
                : `Apply Shift (${offsetMinutes > 0 ? `+${offsetMinutes}` : offsetMinutes}m)`}
            </button>
          </div>

          {error && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
              {error}
            </div>
          )}

          {result && (
            <div className="space-y-2 rounded-xl border border-teal-500/35 bg-teal-500/10 p-4">
              <p className="text-xs font-semibold text-teal-300">
                Shift Applied ({result.adjustments.length} adjustment
                {result.adjustments.length === 1 ? "" : "s"})
              </p>
              <div className="space-y-1.5">
                {result.adjustments.map((adj) => (
                  <div
                    key={adj.id}
                    className="flex items-center justify-between rounded-md bg-[#0A0A2A]/70 px-2.5 py-1.5 font-mono text-[11px] text-slate-200"
                  >
                    <span>Block #{adj.schedule_block_id}</span>
                    <span className="flex items-center gap-1.5">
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
