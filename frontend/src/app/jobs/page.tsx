"use client";

import { useCallback, useEffect, useState } from "react";
import {
  Briefcase,
  ExternalLink,
  FileText,
  RefreshCw,
  Save,
  UserCheck,
} from "lucide-react";
import { JobPacketDrawer } from "@/components/JobPacketDrawer";
import {
  ApiError,
  approveJob,
  getJobPacket,
  getJobs,
  getProfile,
  updateJobStatus,
  upsertProfile,
} from "@/lib/api";
import {
  canApproveJob,
  isJobTransitionAllowed,
  jobHasPacketStatus,
} from "@/lib/domainHelpers";
import { formatDhakaDateTime, formatLabel } from "@/lib/format";
import {
  JOB_PIPELINE_STATUSES,
  type ApplicationPacketRead,
  type JobListingRead,
  type JobPipelineStatus,
} from "@/lib/types";

export default function JobsAndProfilePage() {
  const [jobs, setJobs] = useState<JobListingRead[]>([]);
  const [remoteOnly, setRemoteOnly] = useState(false);
  const [minScore, setMinScore] = useState<number>(0);
  const [statusFilter, setStatusFilter] = useState<JobPipelineStatus | "all">(
    "all"
  );
  const [loading, setLoading] = useState(true);
  const [banner, setBanner] = useState<{
    type: "info" | "error";
    text: string;
  } | null>(null);

  // Packet drawer state
  const [packetJob, setPacketJob] = useState<JobListingRead | null>(null);
  const [packetData, setPacketData] = useState<ApplicationPacketRead | null>(
    null
  );
  const [packetLoading, setPacketLoading] = useState(false);
  const [packetError, setPacketError] = useState<string | null>(null);
  const [approvingJobId, setApprovingJobId] = useState<number | null>(null);

  // UserProfile editor state
  const [fullName, setFullName] = useState("");
  const [headline, setHeadline] = useState("");
  const [skillsText, setSkillsText] = useState("");
  const [githubUrl, setGithubUrl] = useState("");
  const [linkedinUrl, setLinkedinUrl] = useState("");
  const [portfolioUrl, setPortfolioUrl] = useState("");
  const [educationJson, setEducationJson] = useState("[]");
  const [projectsJson, setProjectsJson] = useState("[]");
  const [voiceStyleGuide, setVoiceStyleGuide] = useState("");
  const [savingProfile, setSavingProfile] = useState(false);

  const loadAll = useCallback(async () => {
    try {
      const [jobList, profile] = await Promise.all([
        getJobs({
          remote_only: remoteOnly,
          min_score: minScore > 0 ? minScore : undefined,
          status: statusFilter === "all" ? undefined : statusFilter,
          limit: 100,
        }),
        getProfile(),
      ]);
      setJobs(jobList);
      if (profile) {
        setFullName(profile.full_name);
        setHeadline(profile.headline);
        setSkillsText(profile.skills_summary.join(", "));
        setGithubUrl(profile.links.github ?? "");
        setLinkedinUrl(profile.links.linkedin ?? "");
        setPortfolioUrl(profile.links.portfolio ?? "");
        setEducationJson(JSON.stringify(profile.education, null, 2));
        setProjectsJson(JSON.stringify(profile.projects, null, 2));
        setVoiceStyleGuide(profile.voice_style_guide);
      }
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof ApiError
            ? err.detail
            : "Failed to load jobs and profile.",
      });
    } finally {
      setLoading(false);
    }
  }, [remoteOnly, minScore, statusFilter]);

  useEffect(() => {
    let active = true;
    const run = async () => {
      try {
        const [jobList, profile] = await Promise.all([
          getJobs({
            remote_only: remoteOnly,
            min_score: minScore > 0 ? minScore : undefined,
            status: statusFilter === "all" ? undefined : statusFilter,
            limit: 100,
          }),
          getProfile(),
        ]);
        if (!active) return;
        setJobs(jobList);
        if (profile) {
          setFullName(profile.full_name);
          setHeadline(profile.headline);
          setSkillsText(profile.skills_summary.join(", "));
          setGithubUrl(profile.links.github ?? "");
          setLinkedinUrl(profile.links.linkedin ?? "");
          setPortfolioUrl(profile.links.portfolio ?? "");
          setEducationJson(JSON.stringify(profile.education, null, 2));
          setProjectsJson(JSON.stringify(profile.projects, null, 2));
          setVoiceStyleGuide(profile.voice_style_guide);
        }
      } catch (err) {
        if (active) {
          setBanner({
            type: "error",
            text:
              err instanceof ApiError
                ? err.detail
                : "Failed to load jobs and profile.",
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
  }, [remoteOnly, minScore, statusFilter]);

  const handleSaveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    setBanner(null);

    let parsedEducation: Array<Record<string, unknown>> = [];
    let parsedProjects: Array<Record<string, unknown>> = [];
    try {
      const edu = JSON.parse(educationJson || "[]");
      const proj = JSON.parse(projectsJson || "[]");
      if (!Array.isArray(edu) || !Array.isArray(proj)) {
        throw new Error("Education and Projects must be JSON arrays.");
      }
      parsedEducation = edu;
      parsedProjects = proj;
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof Error
            ? err.message
            : "Invalid JSON in Education or Projects.",
      });
      return;
    }

    const links: Record<string, string> = {};
    if (githubUrl.trim()) links.github = githubUrl.trim();
    if (linkedinUrl.trim()) links.linkedin = linkedinUrl.trim();
    if (portfolioUrl.trim()) links.portfolio = portfolioUrl.trim();

    const skillsSummary = skillsText
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);

    setSavingProfile(true);
    try {
      await upsertProfile({
        full_name: fullName.trim(),
        headline: headline.trim(),
        education: parsedEducation,
        projects: parsedProjects,
        skills_summary: skillsSummary,
        links,
        voice_style_guide: voiceStyleGuide.trim(),
      });
      setBanner({
        type: "info",
        text: "Verified UserProfile & Voice Style Guide saved.",
      });
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to save profile.",
      });
    } finally {
      setSavingProfile(false);
    }
  };

  const handleStatusChange = async (
    jobId: number,
    nextStatus: JobPipelineStatus
  ) => {
    try {
      const updated = await updateJobStatus(jobId, nextStatus);
      setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
      setPacketJob((prev) => (prev && prev.id === updated.id ? updated : prev));
    } catch (err) {
      setBanner({
        type: "error",
        text: err instanceof ApiError ? err.detail : "Failed to update status.",
      });
    }
  };

  const handleApprove = async (job: JobListingRead) => {
    setApprovingJobId(job.id);
    setBanner(null);
    try {
      const packet = await approveJob(job.id);
      const refreshed = await getJobs({
        remote_only: remoteOnly,
        min_score: minScore > 0 ? minScore : undefined,
        status: statusFilter === "all" ? undefined : statusFilter,
        limit: 100,
      });
      setJobs(refreshed);
      const authoritativeJob =
        refreshed.find((j) => j.id === job.id) ??
        (job.pipeline_status === "applied" || job.pipeline_status === "interview"
          ? job
          : { ...job, pipeline_status: "packet_ready" as const });
      setPacketJob(authoritativeJob);
      setPacketData(packet);
      setPacketError(null);
    } catch (err) {
      setBanner({
        type: "error",
        text:
          err instanceof ApiError
            ? err.detail
            : "Failed to approve job and generate packet.",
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
          : "No application packet found for this job."
      );
    } finally {
      setPacketLoading(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold text-white">
            <Briefcase className="h-5 w-5 text-blue-400" />
            Remote Job Radar & Verified Profile
          </h1>
          <p className="text-xs text-slate-400">
            Review matched roles, approve application packet generation, and
            maintain your verified facts & voice style guide.
          </p>
        </div>

        <button
          type="button"
          onClick={() => {
            setLoading(true);
            void loadAll();
          }}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-2 text-xs text-slate-200 hover:border-blue-500/40"
        >
          <RefreshCw
            className={`h-3.5 w-3.5 text-blue-400 ${
              loading ? "animate-spin motion-reduce:animate-none" : ""
            }`}
          />
          Refresh
        </button>
      </div>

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

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Job Pipeline List */}
        <section className="space-y-4 rounded-2xl border border-slate-800 bg-[#0A0A2A]/70 p-5 lg:col-span-7">
          <div className="flex flex-wrap items-center gap-3 border-b border-slate-800 pb-3 text-xs">
            <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-1.5 text-slate-200">
              <input
                type="checkbox"
                checked={remoteOnly}
                onChange={(e) => setRemoteOnly(e.target.checked)}
                className="accent-cyan-400"
              />
              Remote only
            </label>

            <select
              value={statusFilter}
              onChange={(e) =>
                setStatusFilter(e.target.value as JobPipelineStatus | "all")
              }
              className="rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-1.5 text-white focus:border-cyan-400 focus:outline-none"
            >
              <option value="all">All Statuses</option>
              {JOB_PIPELINE_STATUSES.map((st) => (
                <option key={st} value={st}>
                  {formatLabel(st)}
                </option>
              ))}
            </select>

            <div className="flex items-center gap-2">
              <span className="text-slate-400">Min Score ({minScore}%):</span>
              <input
                type="range"
                min={0}
                max={95}
                step={5}
                value={minScore}
                onChange={(e) => setMinScore(Number(e.target.value))}
                className="accent-teal-400"
              />
            </div>
          </div>

          <div className="space-y-3">
            {jobs.length === 0 ? (
              <p className="py-10 text-center text-xs text-slate-400">
                No jobs match the current filters.
              </p>
            ) : (
              jobs.map((job) => (
                <article
                  key={job.id}
                  className="rounded-xl border border-slate-700/80 bg-[#141B2D] p-4"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-2">
                        <h3 className="text-sm font-semibold text-white">
                          {job.title}
                        </h3>
                        <a
                          href={job.url}
                          target="_blank"
                          rel="noreferrer"
                          className="text-cyan-400 hover:text-cyan-300"
                          title="Open listing URL"
                        >
                          <ExternalLink className="h-3.5 w-3.5" />
                        </a>
                      </div>
                      <p className="text-xs text-slate-300">
                        {job.company} • {job.location_or_mode}{" "}
                        {job.is_remote ? "• Remote" : ""}
                      </p>
                      <p className="mt-0.5 font-mono text-[10px] text-slate-400">
                        {formatLabel(job.source_platform)} • Discovered{" "}
                        {formatDhakaDateTime(job.discovered_at)}
                      </p>
                    </div>

                    <span className="rounded-lg border border-blue-500/40 bg-blue-500/15 px-2.5 py-1 font-mono text-xs font-semibold text-blue-200">
                      {job.match_score}% match
                    </span>
                  </div>

                  {job.required_skills.length > 0 && (
                    <div className="mt-2.5 flex flex-wrap gap-1.5 text-[10px]">
                      {job.required_skills.map((skill) => {
                        const isMissing = job.missing_skills.includes(skill);
                        return (
                          <span
                            key={skill}
                            className={`rounded px-2 py-0.5 ${
                              isMissing
                                ? "border border-amber-500/35 bg-amber-500/10 text-amber-300"
                                : "border border-blue-500/30 bg-blue-500/10 text-blue-200"
                            }`}
                          >
                            {skill}
                            {isMissing ? " (gap)" : ""}
                          </span>
                        );
                      })}
                    </div>
                  )}

                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 pt-3">
                    <div className="flex items-center gap-2 text-xs">
                      <span className="text-slate-400">Status:</span>
                      <select
                        aria-label={`Pipeline status for ${job.title}`}
                        value={job.pipeline_status}
                        onChange={(e) =>
                          void handleStatusChange(
                            job.id,
                            e.target.value as JobPipelineStatus
                          )
                        }
                        className="rounded-md border border-slate-700 bg-[#0A0A2A] px-2 py-1 text-xs text-blue-200 focus:border-blue-400 focus:outline-none"
                      >
                        {JOB_PIPELINE_STATUSES.map((st) => {
                          const allowed = isJobTransitionAllowed(
                            job.pipeline_status,
                            st,
                            jobHasPacketStatus(job.pipeline_status)
                          );
                          return (
                            <option key={st} value={st} disabled={!allowed}>
                              {formatLabel(st)}
                            </option>
                          );
                        })}
                      </select>
                    </div>

                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => void handleViewPacket(job)}
                        className="inline-flex items-center gap-1 rounded-md border border-blue-500/40 bg-blue-500/10 px-2.5 py-1 text-[11px] text-blue-200 hover:bg-blue-500/20"
                      >
                        <FileText className="h-3 w-3 text-blue-400" />
                        View Packet
                      </button>

                      {canApproveJob(job.pipeline_status) && (
                        <button
                          type="button"
                          disabled={approvingJobId === job.id}
                          onClick={() => void handleApprove(job)}
                          className="inline-flex items-center gap-1 rounded-md bg-blue-500 px-3 py-1 text-[11px] font-semibold text-slate-950 transition hover:bg-blue-400 disabled:opacity-50"
                        >
                          {approvingJobId === job.id
                            ? "Generating..."
                            : "Approve & Packet"}
                        </button>
                      )}
                    </div>
                  </div>
                </article>
              ))
            )}
          </div>
        </section>

        {/* Verified Profile & Voice Style Guide Editor */}
        <section className="rounded-2xl border border-slate-800 bg-[#0A0A2A]/70 p-5 lg:col-span-5 h-fit">
          <div className="border-b border-slate-800 pb-3">
            <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
              <UserCheck className="h-4 w-4 text-cyan-400" />
              Verified Profile & Voice Style Guide
            </h2>
            <p className="mt-1 text-[11px] text-slate-400">
              Anti-hallucination source of truth used when generating tailored
              resumes and cover letters.
            </p>
          </div>

          <form onSubmit={handleSaveProfile} className="mt-4 space-y-3 text-xs">
            <div>
              <label className="block text-slate-300">Full Name *</label>
              <input
                required
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                placeholder="Your full verified name"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-2 text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-slate-300">Headline *</label>
              <input
                required
                value={headline}
                onChange={(e) => setHeadline(e.target.value)}
                placeholder="e.g., CSE Undergraduate & Backend/Security Engineer"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-2 text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-slate-300">
                Skills Summary (comma-separated)
              </label>
              <input
                value={skillsText}
                onChange={(e) => setSkillsText(e.target.value)}
                placeholder="Python, FastAPI, PostgreSQL, Next.js, Docker"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-2 text-sm text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
              <div>
                <label className="block text-slate-300">GitHub URL</label>
                <input
                  value={githubUrl}
                  onChange={(e) => setGithubUrl(e.target.value)}
                  placeholder="https://github.com/..."
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] px-2.5 py-1.5 text-white focus:border-cyan-400 focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-slate-300">LinkedIn URL</label>
                <input
                  value={linkedinUrl}
                  onChange={(e) => setLinkedinUrl(e.target.value)}
                  placeholder="https://linkedin.com/in/..."
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] px-2.5 py-1.5 text-white focus:border-cyan-400 focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-slate-300">Portfolio URL</label>
                <input
                  value={portfolioUrl}
                  onChange={(e) => setPortfolioUrl(e.target.value)}
                  placeholder="https://..."
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] px-2.5 py-1.5 text-white focus:border-cyan-400 focus:outline-none"
                />
              </div>
            </div>

            <div>
              <label className="block text-slate-300">
                Voice Style Guide
              </label>
              <textarea
                rows={3}
                value={voiceStyleGuide}
                onChange={(e) => setVoiceStyleGuide(e.target.value)}
                placeholder="Concise, technical, direct; highlight shipped systems and measurable outcomes."
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] p-2.5 text-white focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-slate-300">
                Education (JSON Array)
              </label>
              <textarea
                rows={3}
                value={educationJson}
                onChange={(e) => setEducationJson(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] p-2.5 font-mono text-[11px] text-cyan-100 focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <div>
              <label className="block text-slate-300">
                Verified Projects (JSON Array)
              </label>
              <textarea
                rows={4}
                value={projectsJson}
                onChange={(e) => setProjectsJson(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-[#141B2D] p-2.5 font-mono text-[11px] text-cyan-100 focus:border-cyan-400 focus:outline-none"
              />
            </div>

            <button
              type="submit"
              disabled={savingProfile}
              className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-gradient-to-r from-cyan-500 to-teal-500 px-4 py-2.5 text-xs font-semibold text-slate-950 transition hover:brightness-110 disabled:opacity-50"
            >
              <Save className="h-3.5 w-3.5" />
              {savingProfile ? "Saving Profile..." : "Save Verified Profile"}
            </button>
          </form>
        </section>
      </div>

      <JobPacketDrawer
        key={packetJob?.id ?? "none"}
        job={packetJob}
        packet={packetData}
        loading={packetLoading}
        error={packetError}
        onJobUpdated={(updatedJob) => {
          setPacketJob(updatedJob);
          setJobs((prev) =>
            prev.map((j) => (j.id === updatedJob.id ? updatedJob : j))
          );
        }}
        onClose={() => {
          setPacketJob(null);
          setPacketData(null);
          setPacketError(null);
        }}
      />
    </div>
  );
}
