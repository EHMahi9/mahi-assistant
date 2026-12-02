"use client";

import { Check, Mail, MessageSquare, Radio, AlertTriangle } from "lucide-react";
import { formatDhakaDateTime, formatLabel } from "@/lib/format";
import type { EventCategory, UnifiedEventRead } from "@/lib/types";

interface PriorityFeedCardProps {
  event: UnifiedEventRead;
  onMarkRead: (eventId: number) => Promise<void>;
  markingId: number | null;
}

const CATEGORY_STYLES: Record<EventCategory, string> = {
  urgent_personal: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  academic: "border-cyan-500/40 bg-cyan-500/15 text-cyan-300",
  job_opportunity: "border-teal-500/40 bg-teal-500/15 text-teal-300",
  social: "border-indigo-500/40 bg-indigo-500/15 text-indigo-300",
  low_priority: "border-slate-700 bg-slate-800/70 text-slate-400",
};

function getUrgencyBadgeClass(score: number): string {
  if (score >= 80) {
    return "border-rose-500/50 bg-rose-500/20 text-rose-200";
  }
  if (score >= 55) {
    return "border-amber-500/40 bg-amber-500/15 text-amber-200";
  }
  return "border-cyan-500/35 bg-cyan-500/10 text-cyan-300";
}

function SourceIcon({ sourceType }: { sourceType: string }) {
  if (sourceType === "email") {
    return <Mail className="h-3.5 w-3.5 text-cyan-400" />;
  }
  if (sourceType === "channel_post" || sourceType === "social_notif") {
    return <Radio className="h-3.5 w-3.5 text-teal-400" />;
  }
  return <MessageSquare className="h-3.5 w-3.5 text-indigo-400" />;
}

export function PriorityFeedCard({
  event,
  onMarkRead,
  markingId,
}: PriorityFeedCardProps) {
  const categoryStyle =
    CATEGORY_STYLES[event.category] ??
    "border-slate-700 bg-slate-800/60 text-slate-300";

  return (
    <article
      className={`rounded-xl border p-3.5 transition ${
        event.is_read
          ? "border-slate-800/70 bg-[#111726]/70 opacity-75"
          : "border-slate-700/80 bg-[#141B2D] shadow-[0_0_20px_rgba(6,182,212,0.06)] hover:border-cyan-500/40"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <span
            className={`inline-flex items-center rounded-md border px-2 py-0.5 font-mono text-[11px] font-semibold ${getUrgencyBadgeClass(
              event.urgency_score
            )}`}
          >
            U:{event.urgency_score}
          </span>
          <span
            className={`inline-flex items-center rounded-md border px-2 py-0.5 text-[11px] font-medium ${categoryStyle}`}
          >
            {formatLabel(event.category)}
          </span>
          {event.action_required && (
            <span className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[10px] font-medium text-amber-300">
              <AlertTriangle className="h-3 w-3" />
              Action
            </span>
          )}
        </div>

        <span className="font-mono text-[11px] text-slate-400">
          {formatDhakaDateTime(event.received_at)}
        </span>
      </div>

      <div className="mt-2 flex items-center gap-2 text-xs text-slate-300">
        <SourceIcon sourceType={event.source_type} />
        <span className="font-semibold text-white">{event.sender_name}</span>
        {event.sender_handle && (
          <span className="truncate font-mono text-[11px] text-slate-400">
            ({event.sender_handle})
          </span>
        )}
      </div>

      {event.subject_or_chat && (
        <h3 className="mt-1.5 text-sm font-medium text-cyan-100">
          {event.subject_or_chat}
        </h3>
      )}

      {event.body_preview && (
        <p className="mt-1 line-clamp-3 text-xs leading-relaxed text-slate-300/90">
          {event.body_preview}
        </p>
      )}

      <div className="mt-3 flex items-center justify-between border-t border-slate-800/80 pt-2.5">
        <span className="font-mono text-[10px] uppercase tracking-wider text-slate-500">
          {formatLabel(event.source_type)}
        </span>

        {event.is_read ? (
          <span className="inline-flex items-center gap-1 text-[11px] font-medium text-teal-400/80">
            <Check className="h-3.5 w-3.5" />
            Read
          </span>
        ) : (
          <button
            type="button"
            disabled={markingId === event.id}
            onClick={() => void onMarkRead(event.id)}
            className="inline-flex items-center gap-1 rounded-md border border-cyan-500/35 bg-cyan-500/10 px-2.5 py-1 text-[11px] font-medium text-cyan-300 transition hover:bg-cyan-500/20 disabled:opacity-50"
          >
            <Check className="h-3 w-3" />
            {markingId === event.id ? "Marking..." : "Mark Read"}
          </button>
        )}
      </div>
    </article>
  );
}
