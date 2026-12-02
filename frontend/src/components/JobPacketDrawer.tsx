"use client";

import { useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  ExternalLink,
  FileDown,
  FileText,
  Rocket,
  X,
} from "lucide-react";
import {
  ApiError,
  applyToJob,
  exportJobPdf,
  issueJobApplyApproval,
  updateJobStatus,
} from "@/lib/api";
import { formatDhakaDateTime, formatLabel } from "@/lib/format";
import type {
  ApplicationPacketRead,
  JobApplyResponse,
  JobListingRead,
  PdfExportResponse,
} from "@/lib/types";

interface JobPacketDrawerProps {
  job: JobListingRead | null;
  packet: ApplicationPacketRead | null;
  loading?: boolean;
  error?: string | null;
  onClose: () => void;
  onJobUpdated?: (job: JobListingRead) => void;
}

export function JobPacketDrawer({
  job,
  packet,
  loading = false,
  error = null,
  onClose,
  onJobUpdated,
}: JobPacketDrawerProps) {
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [exportingPdf, setExportingPdf] = useState(false);
  const [pdfExport, setPdfExport] = useState<PdfExportResponse | null>(null);
  const [applying, setApplying] = useState(false);
  const [applyResult, setApplyResult] = useState<JobApplyResponse | null>(null);
  const [recipientEmail, setRecipientEmail] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [markingApplied, setMarkingApplied] = useState(false);

  if (!job) {
    return null;
  }

  const copyText = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      setTimeout(() => setCopiedKey(null), 1800);
    } catch {
      // clipboard blocked
    }
  };

  const canRunAssistedApply =
    job.pipeline_status === "packet_ready" ||
    job.pipeline_status === "approved";

  const handleExportPdf = async () => {
    setExportingPdf(true);
    setActionError(null);
    try {
      const result = await exportJobPdf(job.id);
      setPdfExport(result);
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.detail : "Failed to export resume PDF."
      );
    } finally {
      setExportingPdf(false);
    }
  };

  const handleAssistedApply = async () => {
    setApplying(true);
    setActionError(null);
    try {
      const trimmedEmail = recipientEmail.trim();
      const approval = await issueJobApplyApproval(job.id);
      const result = await applyToJob(job.id, {
        approval_token: approval.approval_token,
        ...(trimmedEmail ? { recipient_email: trimmedEmail } : {}),
      });
      setApplyResult(result);
      if (result.pipeline_status !== job.pipeline_status && onJobUpdated) {
        onJobUpdated({ ...job, pipeline_status: result.pipeline_status });
      }
    } catch (err) {
      setActionError(
        err instanceof ApiError
          ? err.detail
          : "Failed to run assisted application."
      );
    } finally {
      setApplying(false);
    }
  };

  const handleMarkApplied = async () => {
    setMarkingApplied(true);
    setActionError(null);
    try {
      const updated = await updateJobStatus(job.id, "applied");
      onJobUpdated?.(updated);
    } catch (err) {
      setActionError(
        err instanceof ApiError ? err.detail : "Failed to mark job as applied."
      );
    } finally {
      setMarkingApplied(false);
    }
  };

  const screeningEntries = packet
    ? Object.entries(packet.screening_answers ?? {})
    : [];

  const filledEntries = applyResult
    ? Object.entries(applyResult.filled_fields ?? {})
    : [];

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/70 backdrop-blur-xs">
      <div className="flex h-full w-full max-w-2xl flex-col border-l border-slate-800 bg-[#0F1420] shadow-2xl">
        <div className="flex items-start justify-between border-b border-slate-800 bg-[#0A0A2A] px-6 py-4">
          <div className="min-w-0 pr-4">
            <p className="text-[11px] font-mono uppercase tracking-wider text-cyan-400">
              Tailored Application Packet
            </p>
            <h2 className="truncate text-lg font-semibold text-white">
              {job.title}
            </h2>
            <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-300">
              <span>{job.company}</span>
              <span className="text-slate-600">•</span>
              <span>{job.location_or_mode}</span>
              <a
                href={job.url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-cyan-400 hover:underline"
              >
                Job Link <ExternalLink className="h-3 w-3" />
              </a>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 transition hover:bg-slate-800 hover:text-white"
            aria-label="Close packet drawer"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="flex-1 space-y-5 overflow-y-auto p-6">
          {loading && (
            <div className="rounded-xl border border-slate-800 bg-[#141B2D] p-6 text-center text-sm text-slate-300">
              Loading application packet...
            </div>
          )}

          {error && (
            <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-200">
              {error}
            </div>
          )}

          {!loading && packet && (
            <>
              <div className="flex items-center justify-between text-xs text-slate-400">
                <span>
                  Packet #{packet.id} • Generated{" "}
                  {formatDhakaDateTime(packet.created_at)}
                </span>
                <span className="rounded-full border border-teal-500/35 bg-teal-500/10 px-2.5 py-0.5 font-mono text-[11px] text-teal-300">
                  Match {job.match_score}% • {formatLabel(job.pipeline_status)}
                </span>
              </div>

              <section className="space-y-3 rounded-xl border border-cyan-500/30 bg-[#141B2D] p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="text-sm font-semibold text-white">
                      ATS PDF Export & Assisted Apply
                    </h3>
                    <p className="text-[11px] text-slate-400">
                      Export an ATS-friendly PDF resume or launch assisted form
                      fill (pauses before final submit).
                    </p>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={exportingPdf}
                      onClick={() => void handleExportPdf()}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-1.5 text-xs font-medium text-slate-100 transition hover:border-cyan-400 disabled:opacity-50"
                    >
                      <FileDown className="h-3.5 w-3.5 text-cyan-400" />
                      {exportingPdf ? "Exporting..." : "Export PDF"}
                    </button>

                    <button
                      type="button"
                      disabled={applying || !canRunAssistedApply}
                      onClick={() => void handleAssistedApply()}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-gradient-to-r from-cyan-500 to-teal-500 px-3 py-1.5 text-xs font-semibold text-slate-950 transition hover:brightness-110 disabled:opacity-50"
                    >
                      <Rocket className="h-3.5 w-3.5" />
                      {applying ? "Launching..." : "Assisted Apply / Launch Form"}
                    </button>
                  </div>
                </div>

                <div>
                  <label className="block text-[11px] text-slate-400">
                    Direct Email Override (optional — leave blank to use job URL)
                  </label>
                  <input
                    type="email"
                    value={recipientEmail}
                    onChange={(e) => setRecipientEmail(e.target.value)}
                    placeholder="recruiting@company.com"
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-[#0A0A2A] px-3 py-1.5 text-xs text-white placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
                  />
                </div>

                {!canRunAssistedApply && (
                  <p className="text-[11px] text-slate-400">
                    Assisted Apply is enabled when job status is{" "}
                    <span className="font-mono text-cyan-300">packet_ready</span>{" "}
                    or <span className="font-mono text-cyan-300">approved</span>.
                  </p>
                )}

                {actionError && (
                  <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-2.5 text-xs text-rose-200">
                    {actionError}
                  </div>
                )}

                {pdfExport && (
                  <div className="rounded-lg border border-teal-500/35 bg-teal-500/10 p-3 text-xs text-teal-100">
                    <p className="font-semibold text-teal-300">
                      PDF Exported: {pdfExport.filename} ({pdfExport.size_bytes}{" "}
                      bytes)
                    </p>
                    <p className="mt-0.5 break-all font-mono text-[11px] text-teal-200/80">
                      {pdfExport.file_path}
                    </p>
                  </div>
                )}

                {applyResult && (
                  <div className="space-y-2 rounded-lg border border-cyan-500/40 bg-[#0A0A2A] p-3 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-cyan-200">
                        Runner Status:{" "}
                        <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[11px] text-cyan-300">
                          {applyResult.status}
                        </span>
                      </span>
                      {applyResult.status === "paused_for_review" &&
                        job.pipeline_status !== "applied" && (
                          <button
                            type="button"
                            disabled={markingApplied}
                            onClick={() => void handleMarkApplied()}
                            className="inline-flex items-center gap-1 rounded-md border border-teal-500/40 bg-teal-500/15 px-2.5 py-1 text-[11px] font-medium text-teal-200 hover:bg-teal-500/25 disabled:opacity-50"
                          >
                            <CheckCircle2 className="h-3 w-3" />
                            {markingApplied ? "Updating..." : "Mark Applied"}
                          </button>
                        )}
                    </div>

                    <p className="text-slate-300">{applyResult.message}</p>
                    <p className="break-all font-mono text-[11px] text-slate-400">
                      PDF: {applyResult.pdf_path}
                    </p>

                    {filledEntries.length > 0 && (
                      <div className="space-y-1 pt-1">
                        <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">
                          Prepared / Filled Fields
                        </p>
                        <ul className="space-y-1 text-[11px] text-slate-300">
                          {filledEntries.map(([field, val]) => (
                            <li key={field} className="truncate">
                              <span className="font-mono text-cyan-300">
                                {field}:
                              </span>{" "}
                              {val}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {applyResult.email_body_preview && (
                      <div className="pt-1">
                        <p className="text-[11px] font-semibold uppercase tracking-wide text-amber-300">
                          Email Draft Preview ({applyResult.recipient_email})
                        </p>
                        <pre className="mt-1 max-h-32 overflow-y-auto whitespace-pre-wrap rounded border border-slate-800 bg-[#141B2D] p-2 text-[11px] text-slate-200">
                          {applyResult.email_body_preview}
                        </pre>
                      </div>
                    )}
                  </div>
                )}
              </section>

              {packet.missing_info_flags.length > 0 && (
                <div className="rounded-xl border border-amber-500/50 bg-amber-500/10 p-4">
                  <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-amber-300">
                    <AlertTriangle className="h-4 w-4" />
                    <span>
                      Missing Info Flags ({packet.missing_info_flags.length})
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-amber-200/80">
                    Anti-hallucination guardrails flagged these items — verify
                    or fill manually before submitting:
                  </p>
                  <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-amber-100">
                    {packet.missing_info_flags.map((flag, idx) => (
                      <li key={idx}>{flag}</li>
                    ))}
                  </ul>
                </div>
              )}

              <section className="rounded-xl border border-slate-800 bg-[#141B2D] p-4">
                <div className="mb-2.5 flex items-center justify-between">
                  <h3 className="flex items-center gap-1.5 text-sm font-semibold text-cyan-300">
                    <FileText className="h-4 w-4" />
                    Tailored Resume (Markdown)
                  </h3>
                  <button
                    type="button"
                    onClick={() =>
                      void copyText("resume", packet.tailored_resume_md)
                    }
                    className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#0A0A2A] px-2.5 py-1 text-[11px] text-slate-300 hover:border-cyan-500/40 hover:text-white"
                  >
                    {copiedKey === "resume" ? (
                      <>
                        <Check className="h-3 w-3 text-teal-400" />
                        Copied
                      </>
                    ) : (
                      <>
                        <Copy className="h-3 w-3" />
                        Copy
                      </>
                    )}
                  </button>
                </div>
                <pre className="max-h-72 overflow-y-auto whitespace-pre-wrap rounded-lg border border-slate-800/80 bg-[#0A0A2A] p-3.5 font-mono text-xs leading-relaxed text-slate-200">
                  {packet.tailored_resume_md}
                </pre>
              </section>

              <section className="rounded-xl border border-slate-800 bg-[#141B2D] p-4">
                <div className="mb-2.5 flex items-center justify-between">
                  <h3 className="text-sm font-semibold text-teal-300">
                    Cover Letter
                  </h3>
                  <button
                    type="button"
                    onClick={() =>
                      void copyText("cover", packet.cover_letter_text)
                    }
                    className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-[#0A0A2A] px-2.5 py-1 text-[11px] text-slate-300 hover:border-cyan-500/40 hover:text-white"
                  >
                    {copiedKey === "cover" ? (
                      <>
                        <Check className="h-3 w-3 text-teal-400" />
                        Copied
                      </>
                    ) : (
                      <>
                        <Copy className="h-3 w-3" />
                        Copy
                      </>
                    )}
                  </button>
                </div>
                <div className="whitespace-pre-wrap rounded-lg border border-slate-800/80 bg-[#0A0A2A] p-3.5 text-xs leading-relaxed text-slate-200">
                  {packet.cover_letter_text}
                </div>
              </section>

              <section className="rounded-xl border border-slate-800 bg-[#141B2D] p-4">
                <h3 className="mb-2.5 text-sm font-semibold text-slate-100">
                  Screening Answers
                </h3>
                {screeningEntries.length === 0 ? (
                  <p className="text-xs text-slate-400">
                    No screening questions generated for this listing.
                  </p>
                ) : (
                  <div className="space-y-3">
                    {screeningEntries.map(([question, answer]) => (
                      <div
                        key={question}
                        className="rounded-lg border border-slate-800/80 bg-[#0A0A2A] p-3"
                      >
                        <p className="text-xs font-semibold text-cyan-200">
                          {question}
                        </p>
                        <p className="mt-1 whitespace-pre-wrap text-xs text-slate-300">
                          {answer}
                        </p>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
