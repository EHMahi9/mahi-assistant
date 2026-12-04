"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  CalendarClock,
  CheckCircle2,
  Clock,
  GitBranch,
  Lock,
  MoveRight,
  Plus,
  RefreshCw,
  ShieldCheck,
  Unlock,
  XCircle,
} from "lucide-react";
import { PlanShiftDrawer } from "@/components/PlanShiftDrawer";
import {
  ApiError,
  checkWindowGuard,
  completeBlock,
  createTemplate,
  getTemplates,
  getTodaySchedule,
  getWeeklyPostMortem,
  materializeToday,
  missBlock,
  shiftBlock,
  syncDiuRoutine,
} from "@/lib/api";
import { selectNowAndNext } from "@/lib/domainHelpers";
import { DAY_NAMES, formatDhakaTime, formatLabel } from "@/lib/format";
import type {
  RoutineTemplate,
  ScheduleBlock,
  WeeklyPostMortemRead,
  WindowGuardStatus,
} from "@/lib/types";

export default function SchedulePage() {
  const [blocks, setBlocks] = useState<ScheduleBlock[]>([]);
  const [templates, setTemplates] = useState<RoutineTemplate[]>([]);
  const [postMortem, setPostMortem] = useState<WeeklyPostMortemRead | null>(
    null
  );
  const [windowGuard, setWindowGuard] = useState<WindowGuardStatus | null>(
    null
  );
  const [checkingWindow, setCheckingWindow] = useState(false);
  const [shiftingDrift, setShiftingDrift] = useState(false);
  const [lookbackDays, setLookbackDays] = useState<number>(7);
  const [loading, setLoading] = useState(true);
  const [shiftTarget, setShiftTarget] = useState<ScheduleBlock | null>(null);
  const [nowMs, setNowMs] = useState<number | null>(null);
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

  useEffect(() => {
    const initTimer = window.setTimeout(() => {
      setNowMs(Date.now());
    }, 0);
    const timer = window.setInterval(() => {
      setNowMs(Date.now());
    }, 15_000);
    return () => {
      window.clearTimeout(initTimer);
      window.clearInterval(timer);
    };
  }, []);

  const nowNext = useMemo(
    () =>
      nowMs !== null
        ? selectNowAndNext(blocks, nowMs)
        : {
            activeBlock: null,
            progressPct: 0,
            elapsedMinutes: 0,
            remainingMinutes: 0,
            nextBlock: null,
            nextStartsInMinutes: null,
            markerBeforeIndex: -1,
            completedCount: 0,
            totalCount: blocks.length,
          },
    [blocks, nowMs]
  );

  const nowTimeShort = useMemo(
    () =>
      nowMs !== null
        ? new Intl.DateTimeFormat("en-US", {
            timeZone: "Asia/Dhaka",
            hour: "2-digit",
            minute: "2-digit",
            hour12: true,
          }).format(new Date(nowMs))
        : "--:--",
    [nowMs]
  );

  const loadData = useCallback(async () => {
    try {
      const [todayBlocks, allTemplates, pm, wg] = await Promise.all([
        getTodaySchedule(),
        getTemplates(),
        getWeeklyPostMortem(lookbackDays),
        checkWindowGuard(),
      ]);
      setBlocks(todayBlocks);
      setTemplates(allTemplates);
      setPostMortem(pm);
      setWindowGuard(wg);
    } catch (err) {
      setMessage({
        type: "error",
        text:
          err instanceof ApiError ? err.detail : "Failed to load schedule data.",
      });
    } finally {
      setLoading(false);
    }
  }, [lookbackDays]);

  useEffect(() => {
    let active = true;
    const run = async () => {
      try {
        const [todayBlocks, allTemplates, pm, wg] = await Promise.all([
          getTodaySchedule(),
          getTemplates(),
          getWeeklyPostMortem(lookbackDays),
          checkWindowGuard(),
        ]);
        if (active) {
          setBlocks(todayBlocks);
          setTemplates(allTemplates);
          setPostMortem(pm);
          setWindowGuard(wg);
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
  }, [lookbackDays]);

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

  const handleCheckWindow = async () => {
    setCheckingWindow(true);
    try {
      const wg = await checkWindowGuard();
      setWindowGuard(wg);
    } catch (err) {
      setMessage({
        type: "error",
        text:
          err instanceof ApiError
            ? err.detail
            : "Failed to check window guardian.",
      });
    } finally {
      setCheckingWindow(false);
    }
  };

  const handleDriftShift30 = async () => {
    if (!windowGuard?.active_block_id) return;
    setShiftingDrift(true);
    setMessage(null);
    try {
      const res = await shiftBlock(windowGuard.active_block_id, {
        offset_minutes: windowGuard.proposed_shift_minutes ?? 30,
        reason: "Flow Guardian drift recovery",
      });
      await loadData();
      setMessage({
        type: "info",
        text: `Shifted "${res.shifted_block.title}" +${windowGuard.proposed_shift_minutes ?? 30}m (${res.adjustments.length} adjustment(s)).`,
      });
    } catch (err) {
      setMessage({
        type: "error",
        text:
          err instanceof ApiError
            ? err.detail
            : "Failed to shift active block.",
      });
    } finally {
      setShiftingDrift(false);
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
              className={`h-3.5 w-3.5 ${
                syncingDiu ? "animate-spin motion-reduce:animate-none" : ""
              }`}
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
              className={`h-3.5 w-3.5 text-cyan-400 ${
                loading ? "animate-spin motion-reduce:animate-none" : ""
              }`}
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

      {windowGuard && (
        <div
          className={`flex flex-wrap items-center justify-between gap-3 rounded-2xl border px-4 py-3 text-xs ${
            windowGuard.mode === "flow"
              ? "border-teal-500/40 bg-teal-500/10 text-teal-200"
              : windowGuard.mode === "drifting"
              ? "border-amber-500/45 bg-amber-500/10 text-amber-200"
              : "border-slate-800 bg-[#0A0A2A]/75 text-slate-300"
          }`}
        >
          <div className="flex flex-wrap items-center gap-2.5">
            {windowGuard.mode === "drifting" ? (
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
            ) : (
              <ShieldCheck className="h-4 w-4 shrink-0 text-cyan-400" />
            )}
            <span className="rounded-md border border-current/30 bg-[#0A0A2A]/70 px-2 py-0.5 font-mono text-[11px] uppercase">
              {windowGuard.mode === "flow"
                ? `Flow Mode (Alerts ≥ ${windowGuard.effective_urgency_floor})`
                : windowGuard.mode === "drifting"
                ? `Drifting (${windowGuard.off_task_minutes}m)`
                : formatLabel(windowGuard.mode)}
            </span>
            <span>{windowGuard.message}</span>
          </div>

          <div className="flex items-center gap-2">
            {windowGuard.drift_detected &&
              windowGuard.active_block_id !== null &&
              windowGuard.active_block_flexible && (
                <button
                  type="button"
                  disabled={shiftingDrift}
                  onClick={() => void handleDriftShift30()}
                  className="inline-flex items-center gap-1 rounded-md border border-amber-400/50 bg-amber-500/20 px-2.5 py-1 text-[11px] font-semibold text-amber-100 transition hover:bg-amber-500/30 disabled:opacity-50"
                >
                  <MoveRight className="h-3 w-3" />
                  {shiftingDrift
                    ? "Shifting..."
                    : `Shift +${windowGuard.proposed_shift_minutes ?? 30}m`}
                </button>
              )}
            <button
              type="button"
              disabled={checkingWindow}
              onClick={() => void handleCheckWindow()}
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#141B2D] px-2.5 py-1 text-[11px] text-slate-200 hover:border-cyan-500/40 disabled:opacity-50"
            >
              <RefreshCw
                className={`h-3 w-3 text-cyan-400 ${
                  checkingWindow ? "animate-spin motion-reduce:animate-none" : ""
                }`}
              />
              Check Window
            </button>
          </div>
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
              {blocks.map((block, index) => {
                const isActiveBlock = nowNext.activeBlock?.id === block.id;
                const showMarkerBefore = nowNext.markerBeforeIndex === index;
                return (
                  <div key={block.id} className="space-y-2">
                    {showMarkerBefore && (
                      <div className="flex items-center gap-2 py-0.5">
                        <span className="h-2 w-2 rounded-full bg-cyan-400 shadow-[0_0_8px_#06b6d4]" />
                        <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-cyan-300">
                          Now • {nowTimeShort} BDT
                        </span>
                        <div className="h-px flex-1 bg-gradient-to-r from-cyan-400/70 to-transparent" />
                      </div>
                    )}
                    <div
                      className={`rounded-xl border p-3.5 ${
                        isActiveBlock
                          ? "border-cyan-400/70 bg-[#16223B]"
                          : "border-slate-700/80 bg-[#141B2D]"
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="flex flex-wrap items-center gap-1.5 font-mono text-xs text-cyan-300">
                            <Clock className="h-3.5 w-3.5" />
                            {formatDhakaTime(block.scheduled_start)} –{" "}
                            {formatDhakaTime(block.scheduled_end)}
                            {isActiveBlock && (
                              <span className="rounded bg-cyan-400/20 px-1.5 py-0.5 text-[9px] font-semibold uppercase text-cyan-200">
                                Live Now
                              </span>
                            )}
                          </div>
                          <h3 className="mt-1 text-sm font-semibold text-white">
                            {block.title}
                          </h3>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <span
                            className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] ${
                              block.flexible
                                ? "bg-teal-500/15 text-teal-300"
                                : "bg-amber-500/15 text-amber-300"
                            }`}
                          >
                            {block.flexible ? (
                              <Unlock className="h-2.5 w-2.5" />
                            ) : (
                              <Lock className="h-2.5 w-2.5" />
                            )}
                            {block.flexible ? "Flexible" : "Fixed"}
                          </span>
                          <span className="rounded-md border border-slate-700 bg-[#0A0A2A] px-2 py-0.5 text-[11px] text-cyan-200">
                            {formatLabel(block.status)}
                          </span>
                        </div>
                      </div>

                      <div className="mt-3 flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          disabled={block.status === "completed"}
                          onClick={async () => {
                            const updated = await completeBlock(block.id);
                            setBlocks((prev) =>
                              prev.map((b) =>
                                b.id === updated.id ? updated : b
                              )
                            );
                          }}
                          className="inline-flex items-center gap-1 rounded-md border border-teal-500/35 bg-teal-500/10 px-2.5 py-1 text-[11px] text-teal-300 hover:bg-teal-500/20 disabled:opacity-40"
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
                              prev.map((b) =>
                                b.id === updated.id ? updated : b
                              )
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
                  </div>
                );
              })}
              {nowMs !== null && nowNext.markerBeforeIndex >= blocks.length && (
                <div className="flex items-center gap-2 py-0.5">
                  <span className="h-2 w-2 rounded-full bg-cyan-400 shadow-[0_0_8px_#06b6d4]" />
                  <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-cyan-300">
                    Now • {nowTimeShort} BDT
                  </span>
                  <div className="h-px flex-1 bg-gradient-to-r from-cyan-400/70 to-transparent" />
                </div>
              )}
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
        key={shiftTarget?.id ?? "none"}
        block={shiftTarget}
        allBlocks={blocks}
        onClose={() => setShiftTarget(null)}
        onShifted={() => void loadData()}
        onUndone={() => void loadData()}
      />

      {postMortem && (
        <section className="space-y-4 rounded-2xl border border-slate-800 bg-[#0A0A2A]/75 p-5">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-3">
            <div>
              <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
                <BarChart3 className="h-4 w-4 text-cyan-400" />
                Weekly Engineering Post-Mortem
              </h2>
              <p className="text-[11px] text-slate-400">
                {postMortem.window_start_local} → {postMortem.window_end_local}{" "}
                (Asia/Dhaka • {postMortem.lookback_days}d window)
              </p>
            </div>
            <div className="flex items-center gap-1.5 font-mono text-xs">
              {[7, 14, 30].map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => setLookbackDays(d)}
                  className={`rounded-md px-2.5 py-1 transition ${
                    lookbackDays === d
                      ? "border border-cyan-500/50 bg-cyan-500/20 text-cyan-200"
                      : "border border-slate-700 bg-[#141B2D] text-slate-400 hover:text-white"
                  }`}
                >
                  {d}d
                </button>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
            {/* Schedule Adherence */}
            <div className="rounded-xl border border-slate-800 bg-[#141B2D] p-4">
              <div className="flex items-center justify-between text-xs font-semibold text-cyan-300">
                <span className="flex items-center gap-1.5">
                  <CalendarClock className="h-3.5 w-3.5" />
                  Schedule Adherence
                </span>
                <span className="font-mono">
                  {postMortem.schedule.completion_rate_pct}%
                </span>
              </div>
              <div className="mt-3 grid grid-cols-2 gap-2 font-mono text-[11px]">
                <div className="rounded-lg bg-[#0A0A2A] p-2">
                  <div className="text-slate-400">Planned</div>
                  <div className="text-sm font-semibold text-white">
                    {postMortem.schedule.planned_blocks}
                  </div>
                </div>
                <div className="rounded-lg bg-[#0A0A2A] p-2">
                  <div className="text-slate-400">Completed</div>
                  <div className="text-sm font-semibold text-emerald-300">
                    {postMortem.schedule.completed_blocks}
                  </div>
                </div>
                <div className="rounded-lg bg-[#0A0A2A] p-2">
                  <div className="text-slate-400">Missed</div>
                  <div className="text-sm font-semibold text-rose-300">
                    {postMortem.schedule.missed_blocks}
                  </div>
                </div>
                <div className="rounded-lg bg-[#0A0A2A] p-2">
                  <div className="text-slate-400">Shifted</div>
                  <div className="text-sm font-semibold text-amber-300">
                    {postMortem.schedule.total_adjustments} (
                    {postMortem.schedule.total_shift_minutes}m)
                  </div>
                </div>
              </div>
              {postMortem.schedule.most_shifted_hour_window && (
                <div className="mt-2.5 text-[11px] text-slate-400">
                  Peak drift window:{" "}
                  <span className="font-mono text-amber-300">
                    {postMortem.schedule.most_shifted_hour_window}
                  </span>
                </div>
              )}
            </div>

            {/* Habits & Fuel */}
            <div className="rounded-xl border border-slate-800 bg-[#141B2D] p-4">
              <div className="flex items-center justify-between text-xs font-semibold text-teal-300">
                <span className="flex items-center gap-1.5">
                  <Activity className="h-3.5 w-3.5" />
                  Habits & Fuel
                </span>
                <span className="font-mono">
                  {postMortem.habits.total_activity_minutes}m logged
                </span>
              </div>
              <div className="mt-3 grid grid-cols-2 gap-2 font-mono text-[11px]">
                <div className="rounded-lg bg-[#0A0A2A] p-2">
                  <div className="text-slate-400">Meals</div>
                  <div className="text-sm font-semibold text-cyan-300">
                    {postMortem.habits.food_logs_count}
                  </div>
                </div>
                <div className="rounded-lg bg-[#0A0A2A] p-2">
                  <div className="text-slate-400">Activities</div>
                  <div className="text-sm font-semibold text-teal-300">
                    {postMortem.habits.activity_logs_count}
                  </div>
                </div>
                <div className="col-span-2 rounded-lg bg-[#0A0A2A] p-2">
                  <div className="text-slate-400">Check-In Reply Rate</div>
                  <div className="text-sm font-semibold text-white">
                    {postMortem.habits.checkins_responded}/
                    {postMortem.habits.checkins_sent} (
                    {postMortem.habits.checkin_response_rate_pct}%)
                  </div>
                </div>
              </div>
              {postMortem.habits.heaviest_activity_day && (
                <div className="mt-2.5 text-[11px] text-slate-400">
                  Heaviest day:{" "}
                  <span className="font-mono text-teal-300">
                    {postMortem.habits.heaviest_activity_day}
                  </span>
                </div>
              )}
            </div>

            {/* Skill Velocity & Git Proof */}
            <div className="rounded-xl border border-slate-800 bg-[#141B2D] p-4">
              <div className="flex items-center justify-between text-xs font-semibold text-cyan-300">
                <span className="flex items-center gap-1.5">
                  <GitBranch className="h-3.5 w-3.5" />
                  Skill Velocity & Proof
                </span>
                <span className="font-mono text-teal-300">
                  +{postMortem.skills.total_progress_delta}%
                </span>
              </div>
              <div className="mt-3 grid grid-cols-2 gap-2 font-mono text-[11px]">
                <div className="rounded-lg bg-[#0A0A2A] p-2">
                  <div className="text-slate-400">Progress Logs</div>
                  <div className="text-sm font-semibold text-white">
                    {postMortem.skills.progress_logs_count}
                  </div>
                </div>
                <div className="rounded-lg bg-[#0A0A2A] p-2">
                  <div className="text-slate-400">Git Commits</div>
                  <div className="text-sm font-semibold text-teal-300">
                    {postMortem.skills.git_proof_commits}
                  </div>
                </div>
              </div>
              {postMortem.skills.top_progressed_skills.length > 0 && (
                <div className="mt-2.5 flex flex-wrap gap-1">
                  {postMortem.skills.top_progressed_skills.map((skill) => (
                    <span
                      key={skill}
                      className="rounded bg-[#0A0A2A] px-2 py-0.5 font-mono text-[10px] text-cyan-200"
                    >
                      {skill}
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>

          {postMortem.recommendations.length > 0 && (
            <div className="rounded-xl border border-cyan-500/25 bg-[#141B2D]/80 p-3.5">
              <div className="font-mono text-[10px] uppercase tracking-wider text-cyan-400">
                Actionable Insights
              </div>
              <ul className="mt-2 space-y-1.5 text-xs text-slate-200">
                {postMortem.recommendations.map((rec, idx) => (
                  <li key={idx} className="flex items-start gap-2">
                    <span className="mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-teal-400" />
                    <span>{rec}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
