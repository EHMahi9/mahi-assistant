"use client";

import { useRef, useState } from "react";
import { Activity, Sparkles, Utensils, X } from "lucide-react";
import { ApiError, createCheckIn, replyCheckIn } from "@/lib/api";
import type { CheckInRead, CheckInReplyResponse } from "@/lib/types";
import { useAccessibleDialog } from "@/lib/useAccessibleDialog";

interface CheckInModalProps {
  open: boolean;
  pendingCheckin?: CheckInRead | null;
  onClose: () => void;
  onLogged: (response: CheckInReplyResponse) => void;
}

function CheckInModalContent({
  pendingCheckin,
  onClose,
  onLogged,
}: Omit<CheckInModalProps, "open">) {
  const [rawResponse, setRawResponse] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [parsedResult, setParsedResult] = useState<CheckInReplyResponse | null>(
    null
  );

  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const dialogRef = useAccessibleDialog({
    open: true,
    onClose,
    initialFocusRef: textareaRef,
  });

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const text = rawResponse.trim();
    if (!text) return;

    setSubmitting(true);
    setError(null);
    try {
      let checkinId = pendingCheckin?.id;
      if (!checkinId) {
        const prompt = await createCheckIn({
          trigger_type: "scheduled",
          channel: "desktop_ui",
          prompt_text: "Quick habit & meal check-in from Command Center",
        });
        checkinId = prompt.id;
      }

      const reply = await replyCheckIn(checkinId, text);
      setParsedResult(reply);
      setRawResponse("");
      onLogged(reply);
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.detail);
      } else {
        setError("Could not log check-in.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-xs"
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
        aria-labelledby="checkin-modal-title"
        tabIndex={-1}
        className="w-full max-w-lg rounded-2xl border border-slate-700/80 bg-[#0F1420] shadow-2xl focus:outline-none"
      >
        <div className="flex items-center justify-between rounded-t-2xl border-b border-slate-800 bg-[#0A0A2A] px-5 py-4">
          <div>
            <p className="text-[11px] font-mono uppercase tracking-wider text-teal-400">
              Natural-Language Habit Tracker
            </p>
            <h2
              id="checkin-modal-title"
              className="text-base font-semibold text-white"
            >
              {pendingCheckin ? "Reply to Check-In" : "Log Quick Check-In"}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 transition hover:bg-slate-800 hover:text-white"
            aria-label="Close check-in modal"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4 p-5">
          {pendingCheckin && (
            <div className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 p-3 text-xs text-cyan-100">
              <span className="font-mono text-[10px] uppercase text-cyan-400">
                Prompt:
              </span>
              <p className="mt-1">{pendingCheckin.prompt_text}</p>
            </div>
          )}

          <div>
            <label
              htmlFor="checkin-text"
              className="block text-xs font-medium text-slate-300"
            >
              What did you eat or work on?
            </label>
            <textarea
              ref={textareaRef}
              id="checkin-text"
              rows={4}
              value={rawResponse}
              onChange={(e) => setRawResponse(e.target.value)}
              placeholder='e.g., "Had rice and chicken curry for lunch at 2pm, then coded FastAPI endpoints for 45 mins"'
              className="mt-1.5 w-full rounded-xl border border-slate-700 bg-[#0A0A2A] p-3 text-sm text-white placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
            />
          </div>

          {error && (
            <div
              role="alert"
              className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200"
            >
              {error}
            </div>
          )}

          {parsedResult && (
            <div className="space-y-2.5 rounded-xl border border-teal-500/35 bg-[#141B2D] p-3.5 text-xs">
              <div className="flex items-center gap-1.5 font-semibold text-teal-300">
                <Sparkles className="h-4 w-4" />
                <span>Parsed & Saved</span>
              </div>
              {parsedResult.food_logs.length > 0 && (
                <div className="space-y-1">
                  <div className="flex items-center gap-1 text-[11px] font-medium text-cyan-300">
                    <Utensils className="h-3.5 w-3.5" />
                    <span>Meals ({parsedResult.food_logs.length})</span>
                  </div>
                  {parsedResult.food_logs.map((f) => (
                    <div
                      key={f.id}
                      className="rounded bg-[#0A0A2A]/70 px-2.5 py-1 text-slate-200"
                    >
                      <span className="font-mono uppercase text-cyan-400">
                        {f.meal_type}:
                      </span>{" "}
                      {f.items_summary}
                    </div>
                  ))}
                </div>
              )}
              {parsedResult.activity_logs.length > 0 && (
                <div className="space-y-1">
                  <div className="flex items-center gap-1 text-[11px] font-medium text-teal-300">
                    <Activity className="h-3.5 w-3.5" />
                    <span>
                      Activities ({parsedResult.activity_logs.length})
                    </span>
                  </div>
                  {parsedResult.activity_logs.map((a) => (
                    <div
                      key={a.id}
                      className="rounded bg-[#0A0A2A]/70 px-2.5 py-1 text-slate-200"
                    >
                      <span className="font-mono uppercase text-teal-400">
                        {a.activity_type}:
                      </span>{" "}
                      {a.details}
                      {a.duration_minutes != null
                        ? ` (${a.duration_minutes}m)`
                        : ""}
                    </div>
                  ))}
                </div>
              )}
              <p className="rounded border border-cyan-500/20 bg-cyan-500/10 px-2.5 py-1.5 text-cyan-100">
                <span className="font-semibold text-cyan-300">Next: </span>
                {parsedResult.recommended_next_action}
              </p>
            </div>
          )}

          <div className="flex items-center justify-end gap-2.5 pt-1">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-700 px-4 py-2 text-xs font-medium text-slate-300 transition hover:bg-slate-800"
            >
              Close
            </button>
            <button
              type="submit"
              disabled={submitting || !rawResponse.trim()}
              className="rounded-lg bg-gradient-to-r from-cyan-500 to-teal-500 px-4 py-2 text-xs font-semibold text-slate-950 transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {submitting ? "Parsing & Saving..." : "Submit Check-In"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

export function CheckInModal({
  open,
  pendingCheckin,
  onClose,
  onLogged,
}: CheckInModalProps) {
  if (!open) {
    return null;
  }

  return (
    <CheckInModalContent
      key={pendingCheckin?.id ?? "quick"}
      pendingCheckin={pendingCheckin}
      onClose={onClose}
      onLogged={onLogged}
    />
  );
}
