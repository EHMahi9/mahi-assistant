"use client";

import { useCallback, useEffect, useState } from "react";
import {
  CalendarPlus,
  GitBranch,
  Plus,
  RefreshCw,
  Sparkles,
  Target,
  TrendingUp,
} from "lucide-react";
import {
  ApiError,
  createSkillNode,
  getNextSkill,
  getSkillLeverage,
  getSkills,
  logSkillProgress,
  scheduleSkillBlock,
  syncGitSkills,
} from "@/lib/api";
import { formatDhakaDateTime, formatLabel } from "@/lib/format";
import {
  SKILL_DOMAINS,
  SKILL_STATUSES,
  type GitSyncSummary,
  type NextSkillRecommendation,
  type SkillDomain,
  type SkillLeverageRecommendation,
  type SkillNodeRead,
  type SkillStatus,
} from "@/lib/types";

export default function SkillsPage() {
  const [nodes, setNodes] = useState<SkillNodeRead[]>([]);
  const [nextSkill, setNextSkill] = useState<NextSkillRecommendation | null>(
    null
  );
  const [leverage, setLeverage] = useState<SkillLeverageRecommendation[]>([]);
  const [gitSummary, setGitSummary] = useState<GitSyncSummary | null>(null);
  const [syncingGit, setSyncingGit] = useState(false);
  const [schedulingSkill, setSchedulingSkill] = useState<string | null>(null);
  const [domainFilter, setDomainFilter] = useState<SkillDomain | "all">("all");
  const [statusFilter, setStatusFilter] = useState<SkillStatus | "all">("all");
  const [loading, setLoading] = useState(true);
  const [banner, setBanner] = useState<{
    type: "info" | "error";
    text: string;
  } | null>(null);

  // Add node form
  const [name, setName] = useState("");
  const [domain, setDomain] = useState<SkillDomain>("backend");
  const [proficiency, setProficiency] = useState(10);
  const [priority, setPriority] = useState(4);
  const [creating, setCreating] = useState(false);

  // Progress logging state per node
  const [activeLogNodeId, setActiveLogNodeId] = useState<number | null>(null);
  const [progressSummary, setProgressSummary] = useState("");
  const [progressDelta, setProgressDelta] = useState(10);
  const [logging, setLogging] = useState(false);

  const loadSkills = useCallback(async () => {
    try {
      const [nodeList, rec, lev] = await Promise.all([
        getSkills({
          domain: domainFilter === "all" ? undefined : domainFilter,
          skill_status: statusFilter === "all" ? undefined : statusFilter,
        }),
        getNextSkill(),
        getSkillLeverage(6),
      ]);
      setNodes(nodeList);
      setNextSkill(rec);
      setLeverage(lev);
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to load skills.",
      });
    } finally {
      setLoading(false);
    }
  }, [domainFilter, statusFilter]);

  useEffect(() => {
    let active = true;
    const run = async () => {
      try {
        const [nodeList, rec, lev] = await Promise.all([
          getSkills({
            domain: domainFilter === "all" ? undefined : domainFilter,
            skill_status: statusFilter === "all" ? undefined : statusFilter,
          }),
          getNextSkill(),
          getSkillLeverage(6),
        ]);
        if (active) {
          setNodes(nodeList);
          setNextSkill(rec);
          setLeverage(lev);
        }
      } catch (err) {
        if (active) {
          setBanner({
            type: "error",
            text:
              err instanceof ApiError ? err.detail : "Failed to load skills.",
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
  }, [domainFilter, statusFilter]);

  const handleCreateNode = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setCreating(true);
    setBanner(null);
    try {
      const created = await createSkillNode({
        name: name.trim(),
        domain,
        proficiency_level: proficiency,
        status: proficiency > 0 ? "learning" : "not_started",
        target_priority: priority,
      });
      setName("");
      await loadSkills();
      setBanner({
        type: "info",
        text: `Added skill node "${created.name}".`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof ApiError ? err.detail : "Failed to add skill node.",
      });
    } finally {
      setCreating(false);
    }
  };

  const handleLogProgress = async (nodeId: number) => {
    if (!progressSummary.trim()) return;
    setLogging(true);
    setBanner(null);
    try {
      const res = await logSkillProgress(nodeId, {
        summary: progressSummary.trim(),
        progress_delta: progressDelta,
      });
      setNodes((prev) =>
        prev.map((n) => (n.id === res.node.id ? res.node : n))
      );
      setActiveLogNodeId(null);
      setProgressSummary("");
      setBanner({
        type: "info",
        text: `Logged +${res.log.progress_delta}% on "${res.node.name}".`,
      });
      const [rec, lev] = await Promise.all([
        getNextSkill(),
        getSkillLeverage(6),
      ]);
      setNextSkill(rec);
      setLeverage(lev);
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to log progress.",
      });
    } finally {
      setLogging(false);
    }
  };

  const handleSyncGit = async () => {
    setSyncingGit(true);
    setBanner(null);
    try {
      const summary = await syncGitSkills();
      setGitSummary(summary);
      await loadSkills();
      setBanner({
        type: summary.errors.length > 0 && summary.scanned_repos === 0 ? "error" : "info",
        text: `Git telemetry synced: ${summary.scanned_repos} repo(s), ${summary.commits_inspected} commit(s) inspected, ${summary.logs_created} log(s) recorded (${summary.skipped_duplicates} duplicate(s) skipped).`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof ApiError ? err.detail : "Failed to sync Git telemetry.",
      });
    } finally {
      setSyncingGit(false);
    }
  };

  const handleScheduleStudyBlock = async (item: SkillLeverageRecommendation) => {
    setSchedulingSkill(item.skill_name);
    setBanner(null);
    try {
      const created = await scheduleSkillBlock({
        skill_name: item.skill_name,
        duration_minutes: 45,
        start_at: item.suggested_start,
      });
      await loadSkills();
      setBanner({
        type: "info",
        text: `Scheduled "${created.title}" at ${formatDhakaDateTime(created.scheduled_start)}.`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof ApiError
            ? err.detail
            : "Failed to schedule study block.",
      });
    } finally {
      setSchedulingSkill(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold text-white">
            <Sparkles className="h-5 w-5 text-violet-400" />
            Skill Tree & Next-Skill Recommender
          </h1>
          <p className="text-xs text-slate-400">
            Track technical skills across domains and prioritize learning aligned
            with remote job demand.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void handleSyncGit()}
            disabled={syncingGit}
            className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/40 bg-violet-500/10 px-3.5 py-2 text-xs font-medium text-violet-200 transition hover:bg-violet-500/20 disabled:opacity-50"
          >
            <GitBranch
              className={`h-3.5 w-3.5 ${
                syncingGit ? "animate-pulse motion-reduce:animate-none" : ""
              }`}
            />
            {syncingGit ? "Scanning Git..." : "Sync Git Telemetry"}
          </button>

          <button
            type="button"
            onClick={() => {
              setLoading(true);
              void loadSkills();
            }}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-2 text-xs text-slate-200 hover:border-violet-500/40"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 text-violet-400 ${
                loading ? "animate-spin motion-reduce:animate-none" : ""
              }`}
            />
            Refresh
          </button>
        </div>
      </div>

      {gitSummary && (
        <div className="rounded-2xl border border-teal-500/30 bg-[#0A0A2A]/80 p-4 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 font-semibold text-teal-300">
              <GitBranch className="h-4 w-4" />
              Git Proof-of-Work Summary
            </div>
            <div className="flex flex-wrap gap-2 font-mono text-[11px] text-slate-300">
              <span>Repos: {gitSummary.scanned_repos}</span>
              <span>• Commits: {gitSummary.commits_inspected}</span>
              <span>• Matched: {gitSummary.matched_commits}</span>
              <span>• New Logs: {gitSummary.logs_created}</span>
              <span>• Skipped: {gitSummary.skipped_duplicates}</span>
            </div>
          </div>
          {gitSummary.updated_skills.length > 0 && (
            <div className="mt-2.5 flex flex-wrap gap-2">
              {gitSummary.updated_skills.map((u) => (
                <span
                  key={u.skill_id}
                  className="rounded-lg border border-teal-500/30 bg-teal-500/10 px-2.5 py-1 font-mono text-[11px] text-teal-200"
                >
                  {u.skill_name}: +{u.total_delta}% ({u.commits_matched} commit
                  {u.commits_matched === 1 ? "" : "s"}) → {u.new_proficiency}%
                </span>
              ))}
            </div>
          )}
          {gitSummary.errors.length > 0 && (
            <ul className="mt-2 list-disc pl-4 text-[11px] text-amber-300">
              {gitSummary.errors.map((err, idx) => (
                <li key={idx}>{err}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {banner && (
        <div
          className={`rounded-xl border px-4 py-2.5 text-xs ${
            banner.type === "error"
              ? "border-rose-500/40 bg-rose-500/10 text-rose-200"
              : "border-teal-500/40 bg-teal-500/10 text-teal-200"
          }`}
        >
          {banner.text}
        </div>
      )}

      {nextSkill && (
        <div className="rounded-2xl border border-violet-500/35 bg-gradient-to-r from-[#0A0A2A] via-[#171636] to-[#0F1420] p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <span className="font-mono text-[11px] uppercase tracking-wider text-violet-300">
                Top Recommendation • Score {nextSkill.score.toFixed(1)}
              </span>
              <h2 className="mt-1 text-lg font-semibold text-white">
                {nextSkill.skill_name} — {nextSkill.suggested_topic}
              </h2>
              <p className="mt-1 text-xs text-slate-300">
                {nextSkill.rationale}
              </p>
            </div>
            <div className="flex items-center gap-2 font-mono text-xs">
              <span className="rounded-lg border border-violet-500/40 bg-violet-500/15 px-3 py-1.5 text-violet-200">
                Remote Demand: {nextSkill.remote_job_demand_count}
              </span>
            </div>
          </div>
        </div>
      )}

      {leverage.length > 0 && (
        <section className="rounded-2xl border border-slate-800 bg-[#0A0A2A]/70 p-5">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
            <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
              <Target className="h-4 w-4 text-violet-400" />
              Skill-Leverage & Opportunity Cost
            </h2>
            <span className="text-[11px] text-slate-400">
              Ranked by open job unlocks per estimated study hour
            </span>
          </div>

          <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-3">
            {leverage.map((item) => (
              <div
                key={item.skill_name}
                className="flex flex-col justify-between rounded-xl border border-slate-700/80 bg-[#141B2D] p-4"
              >
                <div>
                  <div className="flex items-start justify-between gap-2">
                    <h3 className="text-sm font-semibold text-white">
                      {item.skill_name}
                    </h3>
                    <span className="rounded-md border border-violet-500/35 bg-violet-500/15 px-2 py-0.5 font-mono text-[10px] text-violet-200">
                      ROI {item.leverage_score.toFixed(1)}
                    </span>
                  </div>

                  <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[10px]">
                    <span className="rounded bg-[#0A0A2A] px-2 py-0.5 text-teal-300">
                      Unlocks {item.jobs_unlocked_count} job(s)
                    </span>
                    <span className="rounded bg-[#0A0A2A] px-2 py-0.5 text-slate-300">
                      {item.current_progress}% done
                    </span>
                    <span className="rounded bg-[#0A0A2A] px-2 py-0.5 text-amber-300">
                      ~{item.estimated_hours}h left
                    </span>
                  </div>

                  <p className="mt-2 text-[11px] text-slate-400">
                    {item.rationale}
                  </p>
                </div>

                <div className="mt-3 flex items-center justify-between gap-2 border-t border-slate-800 pt-2.5">
                  <span className="truncate font-mono text-[10px] text-cyan-300">
                    {item.suggested_window ?? "No open window found"}
                  </span>
                  <button
                    type="button"
                    disabled={schedulingSkill === item.skill_name}
                    onClick={() => void handleScheduleStudyBlock(item)}
                    className="inline-flex shrink-0 items-center gap-1 rounded-md border border-teal-500/40 bg-teal-500/15 px-2.5 py-1 text-[11px] font-medium text-teal-200 transition hover:bg-teal-500/25 disabled:opacity-50"
                  >
                    <CalendarPlus className="h-3 w-3" />
                    {schedulingSkill === item.skill_name
                      ? "Booking..."
                      : "Schedule 45m"}
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Add Skill Node */}
        <section className="rounded-2xl border border-slate-800 bg-[#0A0A2A]/70 p-5 lg:col-span-4 h-fit">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
            <Plus className="h-4 w-4 text-teal-400" />
            Add Skill Node
          </h2>
          <form onSubmit={handleCreateNode} className="mt-4 space-y-3">
            <div>
              <label className="block text-xs text-slate-300">
                Skill Name *
              </label>
              <input
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g., FastAPI, PostgreSQL, Docker"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-2 text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-xs text-slate-300">Domain</label>
              <select
                value={domain}
                onChange={(e) => setDomain(e.target.value as SkillDomain)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-2 text-sm text-white focus:border-cyan-400 focus:outline-none"
              >
                {SKILL_DOMAINS.map((d) => (
                  <option key={d} value={d}>
                    {formatLabel(d)}
                  </option>
                ))}
              </select>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs text-slate-300">
                  Initial Proficiency (%)
                </label>
                <input
                  type="number"
                  min={0}
                  max={100}
                  value={proficiency}
                  onChange={(e) => setProficiency(Number(e.target.value))}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-2 font-mono text-sm text-white focus:border-cyan-400 focus:outline-none"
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
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-2 font-mono text-sm text-white focus:border-cyan-400 focus:outline-none"
                />
              </div>
            </div>

            <button
              type="submit"
              disabled={creating}
              className="w-full rounded-lg bg-gradient-to-r from-cyan-500 to-teal-500 px-4 py-2 text-xs font-semibold text-slate-950 transition hover:brightness-110 disabled:opacity-50"
            >
              {creating ? "Creating..." : "Create Skill Node"}
            </button>
          </form>
        </section>

        {/* Skill Tree List */}
        <section className="space-y-4 rounded-2xl border border-slate-800 bg-[#0A0A2A]/70 p-5 lg:col-span-8">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
            <h2 className="text-sm font-semibold text-white">
              Tracked Skills ({nodes.length})
            </h2>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <select
                value={domainFilter}
                onChange={(e) =>
                  setDomainFilter(e.target.value as SkillDomain | "all")
                }
                className="rounded-lg border border-slate-700 bg-[#141B2D] px-2.5 py-1.5 text-white focus:border-cyan-400 focus:outline-none"
              >
                <option value="all">All Domains</option>
                {SKILL_DOMAINS.map((d) => (
                  <option key={d} value={d}>
                    {formatLabel(d)}
                  </option>
                ))}
              </select>

              <select
                value={statusFilter}
                onChange={(e) =>
                  setStatusFilter(e.target.value as SkillStatus | "all")
                }
                className="rounded-lg border border-slate-700 bg-[#141B2D] px-2.5 py-1.5 text-white focus:border-cyan-400 focus:outline-none"
              >
                <option value="all">All Statuses</option>
                {SKILL_STATUSES.map((s) => (
                  <option key={s} value={s}>
                    {formatLabel(s)}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {nodes.length === 0 ? (
            <p className="py-8 text-center text-xs text-slate-400">
              No skill nodes match these filters.
            </p>
          ) : (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {nodes.map((node) => (
                <div
                  key={node.id}
                  className="rounded-xl border border-slate-700/80 bg-[#141B2D] p-4"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <h3 className="text-sm font-semibold text-white">
                        {node.name}
                      </h3>
                      <div className="mt-1 flex flex-wrap gap-1.5 text-[10px]">
                        <span className="rounded bg-[#0A0A2A] px-2 py-0.5 text-cyan-300">
                          {formatLabel(node.domain)}
                        </span>
                        <span className="rounded bg-[#0A0A2A] px-2 py-0.5 text-teal-300">
                          {formatLabel(node.status)}
                        </span>
                        <span className="rounded bg-[#0A0A2A] px-2 py-0.5 font-mono text-slate-400">
                          P{node.target_priority}
                        </span>
                      </div>
                    </div>
                    <span className="font-mono text-sm font-semibold text-cyan-300">
                      {node.proficiency_level}%
                    </span>
                  </div>

                  <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-[#0A0A2A]">
                    <div
                      className="h-full rounded-full bg-gradient-to-r from-violet-500 to-cyan-400 transition-all motion-reduce:transition-none"
                      style={{ width: `${node.proficiency_level}%` }}
                    />
                  </div>

                  <div className="mt-3 flex items-center justify-between text-[11px] text-slate-400">
                    <span>
                      {node.last_practiced_at
                        ? `Last: ${formatDhakaDateTime(node.last_practiced_at)}`
                        : "Not practiced yet"}
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        setActiveLogNodeId(
                          activeLogNodeId === node.id ? null : node.id
                        );
                        setProgressSummary("");
                        setProgressDelta(10);
                      }}
                      className="inline-flex items-center gap-1 rounded-md border border-cyan-500/35 bg-cyan-500/10 px-2.5 py-1 font-medium text-cyan-300 hover:bg-cyan-500/20"
                    >
                      <TrendingUp className="h-3 w-3" />
                      Log Progress
                    </button>
                  </div>

                  {activeLogNodeId === node.id && (
                    <div className="mt-3 space-y-2 rounded-lg border border-slate-700 bg-[#0A0A2A] p-3 text-xs">
                      <input
                        type="text"
                        placeholder="What did you build or study?"
                        value={progressSummary}
                        onChange={(e) => setProgressSummary(e.target.value)}
                        className="w-full rounded border border-slate-700 bg-[#141B2D] px-2.5 py-1.5 text-white focus:border-cyan-400 focus:outline-none"
                      />
                      <div className="flex items-center gap-2">
                        <label className="text-slate-400">Delta %:</label>
                        <input
                          type="number"
                          min={-100}
                          max={100}
                          value={progressDelta}
                          onChange={(e) =>
                            setProgressDelta(Number(e.target.value))
                          }
                          className="w-20 rounded border border-slate-700 bg-[#141B2D] px-2 py-1 font-mono text-white"
                        />
                        <button
                          type="button"
                          disabled={logging || !progressSummary.trim()}
                          onClick={() => void handleLogProgress(node.id)}
                          className="ml-auto rounded bg-teal-500 px-3 py-1 font-semibold text-slate-950 hover:bg-teal-400 disabled:opacity-50"
                        >
                          {logging ? "Saving..." : "Save"}
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
