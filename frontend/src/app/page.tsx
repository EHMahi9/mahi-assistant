"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  Briefcase,
  CalendarClock,
  CheckCircle2,
  Clock,
  FileText,
  Inbox,
  MoveRight,
  Plus,
  RefreshCw,
  Sparkles,
  Utensils,
  XCircle,
} from "lucide-react";
import { CheckInModal } from "@/components/CheckInModal";
import { JobPacketDrawer } from "@/components/JobPacketDrawer";
import { PlanShiftDrawer } from "@/components/PlanShiftDrawer";
import { PriorityFeedCard } from "@/components/PriorityFeedCard";
import {
  ApiError,
  approveJob,
  completeBlock,
  getJobPacket,
  getJobs,
  getNextSkill,
  getPriorityFeed,
  getTodayHabits,
  getTodaySchedule,
  markEventRead,
  materializeToday,
  missBlock,
  triggerSync,
} from "@/lib/api";
import { formatDhakaTime, formatLabel } from "@/lib/format";
import {
  EVENT_CATEGORIES,
  type ApplicationPacketRead,
  type CheckInRead,
  type EventCategory,
  type HabitsTodaySummary,
  type JobListingRead,
  type NextSkillRecommendation,
  type ScheduleBlock,
  type UnifiedEventRead,
} from "@/lib/types";

const BLOCK_STATUS_STYLE: Record<string, string> = {
  pending: "border-cyan-500/35 bg-cyan-500/10 text-cyan-300",
  in_progress: "border-teal-400/50 bg-teal-500/20 text-teal-200",
  completed: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  missed: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  rescheduled: "border-amber-500/40 bg-amber-500/15 text-amber-200",
  skipped: "border-slate-700 bg-slate-800/70 text-slate-400",
};

export default function CommandCenterPage() {
  const [blocks, setBlocks] = useState<ScheduleBlock[]>([]);
  const [events, setEvents] = useState<UnifiedEventRead[]>([]);
  const [habits, setHabits] = useState<HabitsTodaySummary>({
    food_logs: [],
    activity_logs: [],
    pending_checkins: [],
  });
  const [nextSkill, setNextSkill] = useState<NextSkillRecommendation | null>(
    null
  );
  const [jobs, setJobs] = useState<JobListingRead[]>([]);

  const [loading, setLoading] = useState(true);
  const [banner, setBanner] = useState<{
    type: "info" | "error";
    text: string;
  } | null>(null);

  // Filters & interactive state
  const [categoryFilter, setCategoryFilter] = useState<EventCategory | "all">(
    "all"
  );
  const [unreadOnly, setUnreadOnly] = useState(false);

  const [materializing, setMaterializing] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [markingEventId, setMarkingEventId] = useState<number | null>(null);
  const [updatingBlockId, setUpdatingBlockId] = useState<number | null>(null);
  const [approvingJobId, setApprovingJobId] = useState<number | null>(null);

  // Drawers & Modals
  const [shiftTarget, setShiftTarget] = useState<ScheduleBlock | null>(null);
  const [checkInOpen, setCheckInOpen] = useState(false);
  const [activePendingCheckin, setActivePendingCheckin] =
    useState<CheckInRead | null>(null);

  const [packetJob, setPacketJob] = useState<JobListingRead | null>(null);
  const [packetData, setPacketData] = useState<ApplicationPacketRead | null>(
    null
  );
  const [packetLoading, setPacketLoading] = useState(false);
  const [packetError, setPacketError] = useState<string | null>(null);

  const loadInbox = useCallback(async () => {
    const feed = await getPriorityFeed({
      category: categoryFilter === "all" ? undefined : categoryFilter,
      unread_only: unreadOnly,
      limit: 30,
    });
    setEvents(feed);
  }, [categoryFilter, unreadOnly]);

  const loadAll = useCallback(async () => {
    try {
      const [todayBlocks, feed, todayHabits, skillRec, remoteJobs] =
        await Promise.all([
          getTodaySchedule(),
          getPriorityFeed({
            category: categoryFilter === "all" ? undefined : categoryFilter,
            unread_only: unreadOnly,
            limit: 30,
          }),
          getTodayHabits(),
          getNextSkill(),
          getJobs({ remote_only: true, limit: 6 }),
        ]);

      setBlocks(todayBlocks);
      setEvents(feed);
      setHabits(todayHabits);
      setNextSkill(skillRec);
      setJobs(remoteJobs);
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? err.detail
          : "Unable to connect to the FastAPI backend. Ensure uvicorn is running on port 8000.";
      setBanner({ type: "error", text: msg });
    } finally {
      setLoading(false);
    }
  }, [categoryFilter, unreadOnly]);

  useEffect(() => {
    let active = true;
    const run = async () => {
      try {
        const [todayBlocks, feed, todayHabits, skillRec, remoteJobs] =
          await Promise.all([
            getTodaySchedule(),
            getPriorityFeed({
              category: categoryFilter === "all" ? undefined : categoryFilter,
              unread_only: unreadOnly,
              limit: 30,
            }),
            getTodayHabits(),
            getNextSkill(),
            getJobs({ remote_only: true, limit: 6 }),
          ]);

        if (!active) return;
        setBlocks(todayBlocks);
        setEvents(feed);
        setHabits(todayHabits);
        setNextSkill(skillRec);
        setJobs(remoteJobs);
      } catch (err) {
        if (!active) return;
        const msg =
          err instanceof ApiError
            ? err.detail
            : "Unable to connect to the FastAPI backend. Ensure uvicorn is running on port 8000.";
        setBanner({ type: "error", text: msg });
      } finally {
        if (active) setLoading(false);
      }
    };
    void run();
    return () => {
      active = false;
    };
  }, [categoryFilter, unreadOnly]);

  const handleMaterialize = async () => {
    setMaterializing(true);
    setBanner(null);
    try {
      const materialized = await materializeToday();
      setBlocks(materialized);
      setBanner({
        type: "info",
        text: `Materialized ${materialized.length} schedule block(s) for today.`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to materialize day.",
      });
    } finally {
      setMaterializing(false);
    }
  };

  const handleBlockStatus = async (
    blockId: number,
    action: "complete" | "miss"
  ) => {
    setUpdatingBlockId(blockId);
    try {
      const updated =
        action === "complete"
          ? await completeBlock(blockId)
          : await missBlock(blockId);
      setBlocks((prev) =>
        prev.map((b) => (b.id === updated.id ? updated : b))
      );
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to update block.",
      });
    } finally {
      setUpdatingBlockId(null);
    }
  };

  const handleSync = async () => {
    setSyncing(true);
    setBanner(null);
    try {
      const summary = await triggerSync();
      await loadInbox();
      setBanner({
        type: "info",
        text: `Sync complete: ${summary.total_ingested} new event(s) (${summary.gmail_ingested} Gmail, ${summary.telegram_ingested} Telegram, ${summary.diu_notices_ingested} DIU Notices).`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Inbox sync failed.",
      });
    } finally {
      setSyncing(false);
    }
  };

  const handleMarkRead = async (eventId: number) => {
    setMarkingEventId(eventId);
    try {
      const updated = await markEventRead(eventId);
      setEvents((prev) => {
        if (unreadOnly) {
          return prev.filter((e) => e.id !== eventId);
        }
        return prev.map((e) => (e.id === updated.id ? updated : e));
      });
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to mark read.",
      });
    } finally {
      setMarkingEventId(null);
    }
  };

  const handleApproveJob = async (job: JobListingRead) => {
    setApprovingJobId(job.id);
    setBanner(null);
    try {
      const packet = await approveJob(job.id);
      const updatedJobs = await getJobs({ remote_only: true, limit: 6 });
      setJobs(updatedJobs);
      setPacketJob({ ...job, pipeline_status: "packet_ready" });
      setPacketData(packet);
      setPacketError(null);
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof ApiError
            ? err.detail
            : "Failed to generate application packet.",
      });
    } finally {
      setApprovingJobId(null);
    }
  };

  const handleViewPacket = async (job: JobListingRead) => {
    setPacketJob(job);
    setPacketData(null);
    setPacketError(null);
    setPacketLoading(true);
    try {
      const packet = await getJobPacket(job.id);
      setPacketData(packet);
    } catch (err) {
      setPacketError(
        err instanceof ApiError
          ? err.detail
          : "No packet found yet. Approve the job first."
      );
    } finally {
      setPacketLoading(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-white">
            Daily Command Center
          </h1>
          <p className="text-xs text-slate-400">
            Adaptive DIU routine, unified priority inbox, habit check-ins, next
            skill focus, and remote job radar.
          </p>
        </div>

        <button
          type="button"
          onClick={() => {
            setLoading(true);
            void loadAll();
          }}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-cyan-500/40 hover:text-white disabled:opacity-50"
        >
          <RefreshCw
            className={`h-3.5 w-3.5 text-cyan-400 ${loading ? "animate-spin" : ""}`}
          />
          Refresh All
        </button>
      </div>

      {banner && (
        <div
          className={`flex items-center justify-between rounded-xl border px-4 py-2.5 text-xs ${
            banner.type === "error"
              ? "border-rose-500/40 bg-rose-500/10 text-rose-200"
              : "border-teal-500/40 bg-teal-500/10 text-teal-200"
          }`}
        >
          <span>{banner.text}</span>
          <button
            type="button"
            onClick={() => setBanner(null)}
            className="ml-4 text-slate-300 hover:text-white"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* 3-Column Command Center */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        {/* LEFT COLUMN: Adaptive Today Timeline */}
        <section className="flex flex-col rounded-2xl border border-slate-800/90 bg-[#0A0A2A]/70 p-4 lg:col-span-4">
          <div className="flex items-center justify-between border-b border-slate-800/80 pb-3">
            <div className="flex items-center gap-2">
              <CalendarClock className="h-4 w-4 text-cyan-400" />
              <h2 className="text-sm font-semibold text-white">
                Today&apos;s Adaptive Timeline
              </h2>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void handleMaterialize()}
                disabled={materializing}
                className="rounded-md border border-cyan-500/35 bg-cyan-500/10 px-2.5 py-1 text-[11px] font-medium text-cyan-300 transition hover:bg-cyan-500/20 disabled:opacity-50"
              >
                {materializing ? "Building..." : "Materialize"}
              </button>
              <Link
                href="/schedule"
                className="text-[11px] text-slate-400 hover:text-cyan-300"
              >
                Templates →
              </Link>
            </div>
          </div>

          <div className="mt-3 flex-1 space-y-2.5 overflow-y-auto pr-0.5 max-h-[72vh]">
            {loading && blocks.length === 0 ? (
              <p className="py-8 text-center text-xs text-slate-400">
                Loading today&apos;s blocks...
              </p>
            ) : blocks.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-700 bg-[#141B2D]/60 p-6 text-center">
                <p className="text-xs text-slate-300">
                  No schedule blocks materialized for today yet.
                </p>
                <button
                  type="button"
                  onClick={() => void handleMaterialize()}
                  disabled={materializing}
                  className="mt-3 rounded-lg bg-gradient-to-r from-cyan-500 to-teal-500 px-4 py-2 text-xs font-semibold text-slate-950 transition hover:brightness-110"
                >
                  {materializing ? "Materializing..." : "Materialize Today"}
                </button>
              </div>
            ) : (
              blocks.map((block) => {
                const statusBadge =
                  BLOCK_STATUS_STYLE[block.status] ??
                  "border-slate-700 bg-slate-800 text-slate-300";
                const isDoneOrMissed =
                  block.status === "completed" || block.status === "missed";

                return (
                  <div
                    key={block.id}
                    className={`rounded-xl border p-3.5 transition ${
                      block.status === "completed"
                        ? "border-emerald-500/20 bg-[#111726]/70 opacity-80"
                        : block.status === "missed"
                        ? "border-rose-500/25 bg-[#111726]/70 opacity-80"
                        : "border-slate-700/80 bg-[#141B2D]"
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5 font-mono text-[11px] text-cyan-300">
                          <Clock className="h-3 w-3 shrink-0" />
                          <span>
                            {formatDhakaTime(block.scheduled_start)} –{" "}
                            {formatDhakaTime(block.scheduled_end)}
                          </span>
                        </div>
                        <h3 className="mt-1 text-sm font-semibold text-white">
                          {block.title}
                        </h3>
                      </div>

                      <span
                        className={`shrink-0 rounded-md border px-2 py-0.5 text-[10px] font-medium ${statusBadge}`}
                      >
                        {formatLabel(block.status)}
                      </span>
                    </div>

                    <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[10px]">
                      <span className="rounded bg-[#0A0A2A] px-2 py-0.5 text-slate-300">
                        {formatLabel(block.category)}
                      </span>
                      <span className="rounded bg-[#0A0A2A] px-2 py-0.5 font-mono text-slate-400">
                        P{block.priority}
                      </span>
                      <span
                        className={`rounded px-2 py-0.5 ${
                          block.flexible
                            ? "bg-teal-500/10 text-teal-300"
                            : "bg-amber-500/10 text-amber-300"
                        }`}
                      >
                        {block.flexible ? "Flexible" : "Fixed"}
                      </span>
                    </div>

                    <div className="mt-3 flex flex-wrap items-center gap-1.5 border-t border-slate-800/80 pt-2.5">
                      <button
                        type="button"
                        disabled={
                          updatingBlockId === block.id ||
                          block.status === "completed"
                        }
                        onClick={() =>
                          void handleBlockStatus(block.id, "complete")
                        }
                        className="inline-flex items-center gap-1 rounded-md border border-emerald-500/35 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-medium text-emerald-300 transition hover:bg-emerald-500/20 disabled:opacity-40"
                      >
                        <CheckCircle2 className="h-3 w-3" />
                        Done
                      </button>

                      <button
                        type="button"
                        disabled={
                          updatingBlockId === block.id || isDoneOrMissed
                        }
                        onClick={() => void handleBlockStatus(block.id, "miss")}
                        className="inline-flex items-center gap-1 rounded-md border border-rose-500/35 bg-rose-500/10 px-2.5 py-1 text-[11px] font-medium text-rose-300 transition hover:bg-rose-500/20 disabled:opacity-40"
                      >
                        <XCircle className="h-3 w-3" />
                        Missed
                      </button>

                      <button
                        type="button"
                        onClick={() => setShiftTarget(block)}
                        className="ml-auto inline-flex items-center gap-1 rounded-md border border-cyan-500/35 bg-cyan-500/10 px-2.5 py-1 text-[11px] font-medium text-cyan-300 transition hover:bg-cyan-500/20"
                      >
                        <MoveRight className="h-3 w-3" />
                        Shift
                      </button>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </section>

        {/* CENTER COLUMN: Priority Unified Inbox */}
        <section className="flex flex-col rounded-2xl border border-slate-800/90 bg-[#0A0A2A]/70 p-4 lg:col-span-4">
          <div className="flex items-center justify-between border-b border-slate-800/80 pb-3">
            <div className="flex items-center gap-2">
              <Inbox className="h-4 w-4 text-cyan-400" />
              <h2 className="text-sm font-semibold text-white">
                Priority Unified Inbox
              </h2>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void handleSync()}
                disabled={syncing}
                className="inline-flex items-center gap-1 rounded-md border border-teal-500/40 bg-teal-500/10 px-2.5 py-1 text-[11px] font-medium text-teal-300 transition hover:bg-teal-500/20 disabled:opacity-50"
              >
                <RefreshCw
                  className={`h-3 w-3 ${syncing ? "animate-spin" : ""}`}
                />
                {syncing ? "Syncing..." : "Sync Now"}
              </button>
              <Link
                href="/inbox"
                className="text-[11px] text-slate-400 hover:text-cyan-300"
              >
                Full Feed →
              </Link>
            </div>
          </div>

          <div className="mt-3 flex flex-wrap items-center gap-2">
            <select
              aria-label="Filter inbox by category"
              value={categoryFilter}
              onChange={(e) =>
                setCategoryFilter(e.target.value as EventCategory | "all")
              }
              className="rounded-lg border border-slate-700 bg-[#141B2D] px-2.5 py-1.5 text-xs text-slate-200 focus:border-cyan-400 focus:outline-none"
            >
              <option value="all">All Categories</option>
              {EVENT_CATEGORIES.map((cat) => (
                <option key={cat} value={cat}>
                  {formatLabel(cat)}
                </option>
              ))}
            </select>

            <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-700 bg-[#141B2D] px-2.5 py-1.5 text-xs text-slate-200">
              <input
                type="checkbox"
                checked={unreadOnly}
                onChange={(e) => setUnreadOnly(e.target.checked)}
                className="accent-cyan-400"
              />
              Unread only
            </label>
          </div>

          <div className="mt-3 flex-1 space-y-2.5 overflow-y-auto pr-0.5 max-h-[68vh]">
            {loading && events.length === 0 ? (
              <p className="py-8 text-center text-xs text-slate-400">
                Loading priority inbox...
              </p>
            ) : events.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-700 bg-[#141B2D]/60 p-6 text-center text-xs text-slate-400">
                No inbox events match the current filter. Click{" "}
                <span className="text-teal-300">Sync Now</span> to fetch new
                messages.
              </div>
            ) : (
              events.map((event) => (
                <PriorityFeedCard
                  key={event.id}
                  event={event}
                  onMarkRead={handleMarkRead}
                  markingId={markingEventId}
                />
              ))
            )}
          </div>
        </section>

        {/* RIGHT COLUMN: Habits, Next Skill & Remote Job Radar */}
        <div className="flex flex-col gap-5 lg:col-span-4">
          {/* Habits Summary + Quick Check-In */}
          <section className="rounded-2xl border border-slate-800/90 bg-[#0A0A2A]/70 p-4">
            <div className="flex items-center justify-between border-b border-slate-800/80 pb-3">
              <div className="flex items-center gap-2">
                <Activity className="h-4 w-4 text-teal-400" />
                <h2 className="text-sm font-semibold text-white">
                  Habits & Fuel Today
                </h2>
              </div>
              <button
                type="button"
                onClick={() => {
                  setActivePendingCheckin(habits.pending_checkins[0] ?? null);
                  setCheckInOpen(true);
                }}
                className="inline-flex items-center gap-1 rounded-md bg-gradient-to-r from-cyan-500 to-teal-500 px-2.5 py-1 text-[11px] font-semibold text-slate-950 transition hover:brightness-110"
              >
                <Plus className="h-3.5 w-3.5" />
                Log Check-In
              </button>
            </div>

            <div className="mt-3 grid grid-cols-3 gap-2 text-center">
              <div className="rounded-xl border border-slate-800 bg-[#141B2D] p-2.5">
                <div className="font-mono text-lg font-semibold text-cyan-300">
                  {habits.food_logs.length}
                </div>
                <div className="text-[11px] text-slate-400">Meals</div>
              </div>
              <div className="rounded-xl border border-slate-800 bg-[#141B2D] p-2.5">
                <div className="font-mono text-lg font-semibold text-teal-300">
                  {habits.activity_logs.length}
                </div>
                <div className="text-[11px] text-slate-400">Activities</div>
              </div>
              <div className="rounded-xl border border-slate-800 bg-[#141B2D] p-2.5">
                <div className="font-mono text-lg font-semibold text-amber-300">
                  {habits.pending_checkins.length}
                </div>
                <div className="text-[11px] text-slate-400">Pending</div>
              </div>
            </div>

            <div className="mt-3 space-y-1.5 text-xs">
              {habits.food_logs.slice(0, 2).map((food) => (
                <div
                  key={food.id}
                  className="flex items-center gap-2 rounded-lg bg-[#141B2D] px-2.5 py-1.5 text-slate-200"
                >
                  <Utensils className="h-3.5 w-3.5 shrink-0 text-cyan-400" />
                  <span className="truncate">
                    <strong className="text-cyan-200">
                      {formatLabel(food.meal_type)}:
                    </strong>{" "}
                    {food.items_summary}
                  </span>
                </div>
              ))}
              {habits.activity_logs.slice(0, 2).map((act) => (
                <div
                  key={act.id}
                  className="flex items-center gap-2 rounded-lg bg-[#141B2D] px-2.5 py-1.5 text-slate-200"
                >
                  <Activity className="h-3.5 w-3.5 shrink-0 text-teal-400" />
                  <span className="truncate">
                    <strong className="text-teal-200">
                      {formatLabel(act.activity_type)}:
                    </strong>{" "}
                    {act.details}
                  </span>
                </div>
              ))}
              {habits.food_logs.length === 0 &&
                habits.activity_logs.length === 0 && (
                  <p className="text-center text-[11px] text-slate-400 py-1">
                    No food or activity logged today yet.
                  </p>
                )}
            </div>
          </section>

          {/* What to Learn Next */}
          <section className="rounded-2xl border border-cyan-500/30 bg-gradient-to-br from-[#0A0A2A] via-[#11192E] to-[#0F1420] p-4 shadow-[0_0_24px_rgba(6,182,212,0.08)]">
            <div className="flex items-center justify-between border-b border-slate-800/80 pb-2.5">
              <div className="flex items-center gap-2">
                <Sparkles className="h-4 w-4 text-cyan-400" />
                <h2 className="text-sm font-semibold text-white">
                  What to Learn Next
                </h2>
              </div>
              <Link
                href="/skills"
                className="text-[11px] text-slate-400 hover:text-cyan-300"
              >
                Skill Tree →
              </Link>
            </div>

            {nextSkill ? (
              <div className="mt-3 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-base font-semibold text-cyan-200">
                    {nextSkill.skill_name}
                  </h3>
                  <span className="rounded-full border border-teal-500/40 bg-teal-500/15 px-2.5 py-0.5 font-mono text-[11px] text-teal-300">
                    Score {nextSkill.score.toFixed(1)}
                  </span>
                </div>

                <div className="flex flex-wrap gap-1.5 text-[10px]">
                  {nextSkill.domain && (
                    <span className="rounded bg-[#0F1420] px-2 py-0.5 text-slate-300">
                      {formatLabel(nextSkill.domain)}
                    </span>
                  )}
                  <span className="rounded bg-[#0F1420] px-2 py-0.5 font-mono text-cyan-300">
                    Proficiency {nextSkill.proficiency_level}%
                  </span>
                  <span className="rounded bg-[#0F1420] px-2 py-0.5 font-mono text-teal-300">
                    Demand: {nextSkill.remote_job_demand_count} remote job(s)
                  </span>
                </div>

                <div className="rounded-lg border border-cyan-500/25 bg-[#0A0A2A]/80 p-2.5 text-xs">
                  <div className="font-mono text-[10px] uppercase text-cyan-400">
                    45-Min Study Focus
                  </div>
                  <p className="mt-0.5 font-medium text-white">
                    {nextSkill.suggested_topic}
                  </p>
                  <p className="mt-1 text-[11px] text-slate-400">
                    {nextSkill.rationale}
                  </p>
                </div>
              </div>
            ) : (
              <p className="mt-3 text-xs text-slate-400">
                Add skill nodes or ingest remote jobs to get your next 45-minute
                study recommendation.
              </p>
            )}
          </section>

          {/* Top Remote Matched Jobs */}
          <section className="flex-1 rounded-2xl border border-slate-800/90 bg-[#0A0A2A]/70 p-4">
            <div className="flex items-center justify-between border-b border-slate-800/80 pb-3">
              <div className="flex items-center gap-2">
                <Briefcase className="h-4 w-4 text-teal-400" />
                <h2 className="text-sm font-semibold text-white">
                  Remote Job Radar
                </h2>
              </div>
              <Link
                href="/jobs"
                className="text-[11px] text-slate-400 hover:text-cyan-300"
              >
                Pipeline & Profile →
              </Link>
            </div>

            <div className="mt-3 space-y-2.5 max-h-[34vh] overflow-y-auto pr-0.5">
              {jobs.length === 0 ? (
                <p className="py-4 text-center text-xs text-slate-400">
                  No remote jobs ingested yet.
                </p>
              ) : (
                jobs.map((job) => {
                  const hasPacket =
                    job.pipeline_status === "packet_ready" ||
                    job.pipeline_status === "applied" ||
                    job.pipeline_status === "interview";

                  return (
                    <div
                      key={job.id}
                      className="rounded-xl border border-slate-700/80 bg-[#141B2D] p-3"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <h3 className="truncate text-xs font-semibold text-white">
                            {job.title}
                          </h3>
                          <p className="truncate text-[11px] text-slate-400">
                            {job.company} • {job.location_or_mode}
                          </p>
                        </div>
                        <span className="shrink-0 rounded-md border border-teal-500/40 bg-teal-500/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-teal-300">
                          {job.match_score}%
                        </span>
                      </div>

                      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
                        <span className="rounded bg-[#0A0A2A] px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                          {formatLabel(job.pipeline_status)}
                        </span>

                        <div className="flex items-center gap-1.5">
                          {hasPacket ? (
                            <button
                              type="button"
                              onClick={() => void handleViewPacket(job)}
                              className="inline-flex items-center gap-1 rounded-md border border-cyan-500/40 bg-cyan-500/10 px-2.5 py-1 text-[11px] font-medium text-cyan-300 hover:bg-cyan-500/20"
                            >
                              <FileText className="h-3 w-3" />
                              View Packet
                            </button>
                          ) : (
                            <button
                              type="button"
                              disabled={approvingJobId === job.id}
                              onClick={() => void handleApproveJob(job)}
                              className="inline-flex items-center gap-1 rounded-md bg-cyan-500/90 px-2.5 py-1 text-[11px] font-semibold text-slate-950 transition hover:bg-cyan-400 disabled:opacity-50"
                            >
                              {approvingJobId === job.id
                                ? "Generating..."
                                : "Approve & Generate Packet"}
                            </button>
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </section>
        </div>
      </div>

      {/* Interactive Drawers & Modals */}
      <PlanShiftDrawer
        block={shiftTarget}
        onClose={() => setShiftTarget(null)}
        onShifted={(res) => {
          setBlocks((prev) =>
            prev.map((b) =>
              b.id === res.shifted_block.id ? res.shifted_block : b
            )
          );
          void getTodaySchedule().then(setBlocks);
        }}
      />

      <CheckInModal
        open={checkInOpen}
        pendingCheckin={activePendingCheckin}
        onClose={() => {
          setCheckInOpen(false);
          setActivePendingCheckin(null);
        }}
        onLogged={() => {
          void getTodayHabits().then(setHabits);
        }}
      />

      <JobPacketDrawer
        job={packetJob}
        packet={packetData}
        loading={packetLoading}
        error={packetError}
        onClose={() => {
          setPacketJob(null);
          setPacketData(null);
          setPacketError(null);
        }}
      />
    </div>
  );
}
