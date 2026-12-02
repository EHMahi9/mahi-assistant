"use client";

import { useCallback, useEffect, useState } from "react";
import {
  CalendarClock,
  CheckCircle2,
  Clock,
  MoveRight,
  Plus,
  RefreshCw,
  XCircle,
} from "lucide-react";
import { PlanShiftDrawer } from "@/components/PlanShiftDrawer";
import {
  ApiError,
  completeBlock,
  createTemplate,
  getTemplates,
  getTodaySchedule,
  materializeToday,
  missBlock,
  syncDiuRoutine,
} from "@/lib/api";
import { DAY_NAMES, formatDhakaTime, formatLabel } from "@/lib/format";
import type { RoutineTemplate, ScheduleBlock } from "@/lib/types";

export default function SchedulePage() {
  const [blocks, setBlocks] = useState<ScheduleBlock[]>([]);
  const [templates, setTemplates] = useState<RoutineTemplate[]>([]);
  const [loading, setLoading] = useState(true);
  const [shiftTarget, setShiftTarget] = useState<ScheduleBlock | null>(null);
  const [message, setMessage] = useState<{
    type: "info" | "error";
    text: string;
  } | null>(null);

  // New RoutineTemplate form state
  const [title, setTitle] = useState("");
  const [courseOrTag, setCourseOrTag] = useState("");
  const [dayOfWeek, setDayOfWeek] = useState<number>(0);
  const [startTime, setStartTime] = useState("09:00");
  const [endTime, setEndTime] = useState("10:30");
  const [location, setLocation] = useState("");
  const [category, setCategory] = useState("academic");
  const [flexible, setFlexible] = useState(false);
  const [priority, setPriority] = useState(3);
  const [submitting, setSubmitting] = useState(false);
  const [syncingDiu, setSyncingDiu] = useState(false);

  const loadData = useCallback(async () => {
    try {
      const [todayBlocks, allTemplates] = await Promise.all([
        getTodaySchedule(),
        getTemplates(),
      ]);
      setBlocks(todayBlocks);
      setTemplates(allTemplates);
    } catch (err) {
      setMessage({
        type: "error",
        text:
          err instanceof ApiError ? err.detail : "Failed to load schedule data.",
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    const run = async () => {
      try {
        const [todayBlocks, allTemplates] = await Promise.all([
          getTodaySchedule(),
          getTemplates(),
        ]);
        if (active) {
          setBlocks(todayBlocks);
          setTemplates(allTemplates);
        }
      } catch (err) {
        if (active) {
          setMessage({
            type: "error",
            text:
              err instanceof ApiError
                ? err.detail
                : "Failed to load schedule data.",
          });
        }
      } finally {
        if (active) setLoading(false);
      }
    };
    void run();
    return () => {
      active = false;
    };
  }, []);

  const handleMaterialize = async () => {
    try {
      const res = await materializeToday();
      setBlocks(res);
      setMessage({
        type: "info",
        text: `Materialized ${res.length} block(s) for today.`,
      });
    } catch (err) {
      setMessage({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Materialize failed.",
      });
    }
  };

  const handleSyncDiuRoutine = async () => {
    setSyncingDiu(true);
    setMessage(null);
    try {
      const summary = await syncDiuRoutine();
      await loadData();
      if (summary.skipped_empty_fetch) {
        setMessage({
          type: "error",
          text: "DIU routine fetch returned 0 slots; existing templates were preserved.",
        });
      } else {
        setMessage({
          type: "info",
          text: `DIU routine synced: +${summary.added} added, ~${summary.updated} updated, -${summary.deactivated} deactivated (${summary.unchanged} unchanged).`,
        });
      }
    } catch (err) {
      setMessage({
        type: "error",
        text:
          err instanceof ApiError
            ? err.detail
            : "Failed to sync DIU routine.",
      });
    } finally {
      setSyncingDiu(false);
    }
  };

  const handleCreateTemplate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return;
    setSubmitting(true);
    setMessage(null);
    try {
      const created = await createTemplate({
        title: title.trim(),
        course_or_tag: courseOrTag.trim() || null,
        day_of_week: dayOfWeek,
        start_time: startTime,
        end_time: endTime,
        location: location.trim() || null,
        category,
        flexible,
        priority,
        is_active: true,
      });
      setTemplates((prev) => [...prev, created]);
      setTitle("");
      setCourseOrTag("");
      setLocation("");
      setMessage({
        type: "info",
        text: `Added routine template "${created.title}".`,
      });
    } catch (err) {
      setMessage({
        type: "error",
        text:
          err instanceof ApiError
            ? err.detail
            : "Failed to create routine template.",
      });
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-white">
            Schedule & Routine Templates
          </h1>
          <p className="text-xs text-slate-400">
            Manage DIU classes, study blocks, and adaptive daily materialization
            (Asia/Dhaka).
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void handleSyncDiuRoutine()}
            disabled={syncingDiu}
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-3.5 py-2 text-xs font-medium text-cyan-300 transition hover:bg-cyan-500/20 disabled:opacity-50"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${syncingDiu ? "animate-spin" : ""}`}
            />
            {syncingDiu ? "Syncing DIU..." : "Sync DIU Routine"}
          </button>
          <button
            type="button"
            onClick={() => void handleMaterialize()}
            className="rounded-lg bg-gradient-to-r from-cyan-500 to-teal-500 px-3.5 py-2 text-xs font-semibold text-slate-950 transition hover:brightness-110"
          >
            Materialize Today
          </button>
          <button
            type="button"
            onClick={() => {
              setLoading(true);
              void loadData();
            }}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-2 text-xs text-slate-200 hover:border-cyan-500/40"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 text-cyan-400 ${loading ? "animate-spin" : ""}`}
            />
            Refresh
          </button>
        </div>
      </div>

      {message && (
        <div
          className={`rounded-xl border px-4 py-2.5 text-xs ${
            message.type === "error"
              ? "border-rose-500/40 bg-rose-500/10 text-rose-200"
              : "border-teal-500/40 bg-teal-500/10 text-teal-200"
          }`}
        >
          {message.text}
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Today's Blocks */}
        <section className="space-y-3 rounded-2xl border border-slate-800 bg-[#0A0A2A]/70 p-5 lg:col-span-6">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
            <CalendarClock className="h-4 w-4 text-cyan-400" />
            Today&apos;s Blocks ({blocks.length})
          </h2>

          {blocks.length === 0 ? (
            <p className="py-8 text-center text-xs text-slate-400">
              No blocks materialized for today yet.
            </p>
          ) : (
            <div className="space-y-2.5">
              {blocks.map((block) => (
                <div
                  key={block.id}
                  className="rounded-xl border border-slate-700/80 bg-[#141B2D] p-3.5"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-1.5 font-mono text-xs text-cyan-300">
                        <Clock className="h-3.5 w-3.5" />
                        {formatDhakaTime(block.scheduled_start)} –{" "}
                        {formatDhakaTime(block.scheduled_end)}
                      </div>
                      <h3 className="mt-1 text-sm font-semibold text-white">
                        {block.title}
                      </h3>
                    </div>
                    <span className="rounded-md border border-slate-700 bg-[#0A0A2A] px-2 py-0.5 text-[11px] text-cyan-200">
                      {formatLabel(block.status)}
                    </span>
                  </div>

                  <div className="mt-3 flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={block.status === "completed"}
                      onClick={async () => {
                        const updated = await completeBlock(block.id);
                        setBlocks((prev) =>
                          prev.map((b) => (b.id === updated.id ? updated : b))
                        );
                      }}
                      className="inline-flex items-center gap-1 rounded-md border border-emerald-500/35 bg-emerald-500/10 px-2.5 py-1 text-[11px] text-emerald-300 hover:bg-emerald-500/20 disabled:opacity-40"
                    >
                      <CheckCircle2 className="h-3 w-3" />
                      Done
                    </button>
                    <button
                      type="button"
                      disabled={
                        block.status === "completed" ||
                        block.status === "missed"
                      }
                      onClick={async () => {
                        const updated = await missBlock(block.id);
                        setBlocks((prev) =>
                          prev.map((b) => (b.id === updated.id ? updated : b))
                        );
                      }}
                      className="inline-flex items-center gap-1 rounded-md border border-rose-500/35 bg-rose-500/10 px-2.5 py-1 text-[11px] text-rose-300 hover:bg-rose-500/20 disabled:opacity-40"
                    >
                      <XCircle className="h-3 w-3" />
                      Missed
                    </button>
                    <button
                      type="button"
                      onClick={() => setShiftTarget(block)}
                      className="ml-auto inline-flex items-center gap-1 rounded-md border border-cyan-500/35 bg-cyan-500/10 px-2.5 py-1 text-[11px] text-cyan-300 hover:bg-cyan-500/20"
                    >
                      <MoveRight className="h-3 w-3" />
                      Shift
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* Routine Templates + Create Form */}
        <section className="space-y-5 rounded-2xl border border-slate-800 bg-[#0A0A2A]/70 p-5 lg:col-span-6">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
            <Plus className="h-4 w-4 text-teal-400" />
            Add Routine Template
          </h2>

          <form
            onSubmit={handleCreateTemplate}
            className="grid grid-cols-1 gap-3 rounded-xl border border-slate-800 bg-[#141B2D] p-4 sm:grid-cols-2"
          >
            <div className="sm:col-span-2">
              <label className="block text-xs text-slate-300">Title *</label>
              <input
                required
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="e.g., Operating Systems Lecture"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-1.5 text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-xs text-slate-300">
                Course / Tag
              </label>
              <input
                value={courseOrTag}
                onChange={(e) => setCourseOrTag(e.target.value)}
                placeholder="e.g., CSE321"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-1.5 text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-xs text-slate-300">
                Day of Week
              </label>
              <select
                value={dayOfWeek}
                onChange={(e) => setDayOfWeek(Number(e.target.value))}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-1.5 text-sm text-white focus:border-cyan-400 focus:outline-none"
              >
                {DAY_NAMES.map((day, idx) => (
                  <option key={day} value={idx}>
                    {day}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="block text-xs text-slate-300">
                Start Time (HH:MM)
              </label>
              <input
                type="time"
                required
                value={startTime}
                onChange={(e) => setStartTime(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-1.5 font-mono text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-xs text-slate-300">
                End Time (HH:MM)
              </label>
              <input
                type="time"
                required
                value={endTime}
                onChange={(e) => setEndTime(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-1.5 font-mono text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-xs text-slate-300">Category</label>
              <input
                value={category}
                onChange={(e) => setCategory(e.target.value)}
                placeholder="academic, study, meal, fitness"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-1.5 text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-xs text-slate-300">Location</label>
              <input
                value={location}
                onChange={(e) => setLocation(e.target.value)}
                placeholder="e.g., DIU AB4-502"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-1.5 text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-xs text-slate-300">
                Priority (1-5)
              </label>
              <input
                type="number"
                min={1}
                max={5}
                value={priority}
                onChange={(e) => setPriority(Number(e.target.value))}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-1.5 font-mono text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div className="flex items-end pb-1">
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-200">
                <input
                  type="checkbox"
                  checked={flexible}
                  onChange={(e) => setFlexible(e.target.checked)}
                  className="accent-cyan-400"
                />
                Flexible block (can auto-shift)
              </label>
            </div>

            <div className="sm:col-span-2">
              <button
                type="submit"
                disabled={submitting}
                className="w-full rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 transition hover:bg-cyan-400 disabled:opacity-50"
              >
                {submitting ? "Creating..." : "Create Template"}
              </button>
            </div>
          </form>

          <div>
            <h3 className="mb-2.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
              Saved Templates ({templates.length})
            </h3>
            <div className="max-h-72 space-y-2 overflow-y-auto pr-1">
              {templates.map((tpl) => (
                <div
                  key={tpl.id}
                  className="flex items-center justify-between rounded-xl border border-slate-800 bg-[#141B2D] px-3.5 py-2.5 text-xs"
                >
                  <div>
                    <div className="font-semibold text-white">{tpl.title}</div>
                    <div className="text-[11px] text-slate-400">
                      {DAY_NAMES[tpl.day_of_week] ?? `Day ${tpl.day_of_week}`} •{" "}
                      <span className="font-mono text-cyan-300">
                        {tpl.start_time}–{tpl.end_time}
                      </span>
                      {tpl.location ? ` • ${tpl.location}` : ""}
                    </div>
                  </div>
                  <span
                    className={`rounded px-2 py-0.5 text-[10px] ${
                      tpl.flexible
                        ? "bg-teal-500/15 text-teal-300"
                        : "bg-amber-500/15 text-amber-300"
                    }`}
                  >
                    {tpl.flexible ? "Flexible" : "Fixed"}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </section>
      </div>

      <PlanShiftDrawer
        block={shiftTarget}
        onClose={() => setShiftTarget(null)}
        onShifted={() => void getTodaySchedule().then(setBlocks)}
      />
    </div>
  );
}
