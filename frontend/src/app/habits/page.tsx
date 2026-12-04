"use client";

import { useCallback, useEffect, useState } from "react";
import { Activity, MessageCircle, Plus, RefreshCw, Utensils } from "lucide-react";
import { CheckInModal } from "@/components/CheckInModal";
import { ApiError, getTodayHabits } from "@/lib/api";
import { formatDhakaTime, formatLabel } from "@/lib/format";
import type { CheckInRead, HabitsTodaySummary } from "@/lib/types";

export default function HabitsPage() {
  const [summary, setSummary] = useState<HabitsTodaySummary>({
    food_logs: [],
    activity_logs: [],
    pending_checkins: [],
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [selectedPending, setSelectedPending] = useState<CheckInRead | null>(
    null
  );

  const [refreshTick, setRefreshTick] = useState(0);

  const loadHabits = useCallback(async () => {
    try {
      const data = await getTodayHabits();
      setSummary(data);
      setError(null);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.detail : "Failed to load today's habits."
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    const run = async () => {
      try {
        const data = await getTodayHabits();
        if (active) {
          setSummary(data);
          setError(null);
        }
      } catch (err) {
        if (active) {
          setError(
            err instanceof ApiError
              ? err.detail
              : "Failed to load today's habits."
          );
        }
      } finally {
        if (active) setLoading(false);
      }
    };
    void run();
    return () => {
      active = false;
    };
  }, [refreshTick]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold text-white">
            <Activity className="h-5 w-5 text-teal-400" />
            Habits, Meals & Activity Logs
          </h1>
          <p className="text-xs text-slate-400">
            Proactive check-ins, natural-language meal parsing, and daily
            activity tracking.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              setSelectedPending(null);
              setModalOpen(true);
            }}
            className="inline-flex items-center gap-1.5 rounded-lg bg-gradient-to-r from-cyan-500 to-teal-500 px-3.5 py-2 text-xs font-semibold text-slate-950 transition hover:brightness-110"
          >
            <Plus className="h-3.5 w-3.5" />
            New Check-In
          </button>
          <button
            type="button"
            onClick={() => {
              setLoading(true);
              setRefreshTick((t) => t + 1);
            }}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-2 text-xs text-slate-200 hover:border-cyan-500/40"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 text-cyan-400 ${
                loading ? "animate-spin motion-reduce:animate-none" : ""
              }`}
            />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200">
          {error}
        </div>
      )}

      {summary.pending_checkins.length > 0 && (
        <section className="rounded-2xl border border-amber-500/35 bg-amber-500/10 p-4">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-amber-200">
            <MessageCircle className="h-4 w-4" />
            Pending Check-Ins ({summary.pending_checkins.length})
          </h2>
          <div className="mt-3 grid grid-cols-1 gap-2.5 md:grid-cols-2">
            {summary.pending_checkins.map((c) => (
              <div
                key={c.id}
                className="flex items-center justify-between gap-3 rounded-xl border border-amber-500/25 bg-[#0F1420] p-3 text-xs"
              >
                <div>
                  <div className="font-mono text-[10px] uppercase text-amber-300">
                    {formatLabel(c.trigger_type)} •{" "}
                    {formatDhakaTime(c.asked_at)}
                  </div>
                  <p className="mt-1 text-slate-200">{c.prompt_text}</p>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setSelectedPending(c);
                    setModalOpen(true);
                  }}
                  className="shrink-0 rounded-lg bg-amber-400 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-amber-300"
                >
                  Reply
                </button>
              </div>
            ))}
          </div>
        </section>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <section className="rounded-2xl border border-slate-800 bg-[#0A0A2A]/70 p-5">
          <h2 className="flex items-center gap-2 border-b border-slate-800 pb-3 text-sm font-semibold text-white">
            <Utensils className="h-4 w-4 text-cyan-400" />
            Today&apos;s Food Logs ({summary.food_logs.length})
          </h2>
          <div className="mt-3 space-y-2.5">
            {summary.food_logs.length === 0 ? (
              <p className="py-6 text-center text-xs text-slate-400">
                No meals logged today.
              </p>
            ) : (
              summary.food_logs.map((f) => (
                <div
                  key={f.id}
                  className="rounded-xl border border-slate-800 bg-[#141B2D] p-3.5 text-xs"
                >
                  <div className="flex items-center justify-between">
                    <span className="rounded bg-cyan-500/15 px-2 py-0.5 font-mono text-[11px] font-medium text-cyan-300">
                      {formatLabel(f.meal_type)}
                    </span>
                    <span className="font-mono text-[11px] text-slate-400">
                      {formatDhakaTime(f.eaten_at)}
                    </span>
                  </div>
                  <p className="mt-2 text-sm text-white">{f.items_summary}</p>
                  {f.notes && (
                    <p className="mt-1 text-slate-400">{f.notes}</p>
                  )}
                </div>
              ))
            )}
          </div>
        </section>

        <section className="rounded-2xl border border-slate-800 bg-[#0A0A2A]/70 p-5">
          <h2 className="flex items-center gap-2 border-b border-slate-800 pb-3 text-sm font-semibold text-white">
            <Activity className="h-4 w-4 text-teal-400" />
            Today&apos;s Activity Logs ({summary.activity_logs.length})
          </h2>
          <div className="mt-3 space-y-2.5">
            {summary.activity_logs.length === 0 ? (
              <p className="py-6 text-center text-xs text-slate-400">
                No activities logged today.
              </p>
            ) : (
              summary.activity_logs.map((a) => (
                <div
                  key={a.id}
                  className="rounded-xl border border-slate-800 bg-[#141B2D] p-3.5 text-xs"
                >
                  <div className="flex items-center justify-between">
                    <span className="rounded bg-teal-500/15 px-2 py-0.5 font-mono text-[11px] font-medium text-teal-300">
                      {formatLabel(a.activity_type)}
                      {a.duration_minutes != null
                        ? ` • ${a.duration_minutes}m`
                        : ""}
                    </span>
                    <span className="font-mono text-[11px] text-slate-400">
                      {formatDhakaTime(a.started_at)}
                    </span>
                  </div>
                  <p className="mt-2 text-sm text-white">{a.details}</p>
                  {a.recommended_next_action && (
                    <p className="mt-1.5 rounded bg-[#0A0A2A] px-2.5 py-1 text-[11px] text-cyan-200">
                      Next: {a.recommended_next_action}
                    </p>
                  )}
                </div>
              ))
            )}
          </div>
        </section>
      </div>

      <CheckInModal
        open={modalOpen}
        pendingCheckin={selectedPending}
        onClose={() => {
          setModalOpen(false);
          setSelectedPending(null);
        }}
        onLogged={() => void loadHabits()}
      />
    </div>
  );
}
