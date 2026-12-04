"use client";

import { useCallback, useEffect, useState } from "react";
import { Inbox, RefreshCw } from "lucide-react";
import { PriorityFeedCard } from "@/components/PriorityFeedCard";
import {
  ApiError,
  getPriorityFeed,
  markEventRead,
  triggerSync,
} from "@/lib/api";
import { formatLabel } from "@/lib/format";
import {
  EVENT_CATEGORIES,
  type EventCategory,
  type UnifiedEventRead,
} from "@/lib/types";

export default function InboxPage() {
  const [events, setEvents] = useState<UnifiedEventRead[]>([]);
  const [category, setCategory] = useState<EventCategory | "all">("all");
  const [minUrgency, setMinUrgency] = useState<number>(1);
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [markingId, setMarkingId] = useState<number | null>(null);
  const [banner, setBanner] = useState<string | null>(null);

  const loadFeed = useCallback(async () => {
    try {
      const feed = await getPriorityFeed({
        category: category === "all" ? undefined : category,
        min_urgency: minUrgency > 1 ? minUrgency : undefined,
        unread_only: unreadOnly,
        limit: 100,
      });
      setEvents(feed);
    } catch (err) {
      setBanner(
        err instanceof ApiError ? err.detail : "Failed to load inbox feed."
      );
    } finally {
      setLoading(false);
    }
  }, [category, minUrgency, unreadOnly]);

  useEffect(() => {
    let active = true;
    const run = async () => {
      try {
        const feed = await getPriorityFeed({
          category: category === "all" ? undefined : category,
          min_urgency: minUrgency > 1 ? minUrgency : undefined,
          unread_only: unreadOnly,
          limit: 100,
        });
        if (active) setEvents(feed);
      } catch (err) {
        if (active) {
          setBanner(
            err instanceof ApiError ? err.detail : "Failed to load inbox feed."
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
  }, [category, minUrgency, unreadOnly]);

  const handleSync = async () => {
    setSyncing(true);
    setBanner(null);
    try {
      const summary = await triggerSync();
      await loadFeed();
      setBanner(
        `Synced ${summary.total_ingested} new event(s) (${summary.gmail_ingested} Gmail, ${summary.telegram_ingested} Telegram, ${summary.diu_notices_ingested} DIU Notices).`
      );
    } catch (err) {
      setBanner(err instanceof ApiError ? err.detail : "Sync failed.");
    } finally {
      setSyncing(false);
    }
  };

  const handleMarkRead = async (eventId: number) => {
    setMarkingId(eventId);
    try {
      const updated = await markEventRead(eventId);
      setEvents((prev) =>
        unreadOnly
          ? prev.filter((e) => e.id !== eventId)
          : prev.map((e) => (e.id === updated.id ? updated : e))
      );
    } finally {
      setMarkingId(null);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold text-white">
            <Inbox className="h-5 w-5 text-cyan-400" />
            Unified Priority Inbox
          </h1>
          <p className="text-xs text-slate-400">
            Triaged events from DIU Gmail, Personal Gmail, and Telegram sorted
            by urgency score.
          </p>
        </div>

        <button
          type="button"
          onClick={() => void handleSync()}
          disabled={syncing}
          className="inline-flex items-center gap-1.5 rounded-lg bg-gradient-to-r from-cyan-500 to-teal-500 px-3.5 py-2 text-xs font-semibold text-slate-950 transition hover:brightness-110 disabled:opacity-50"
        >
          <RefreshCw
            className={`h-3.5 w-3.5 ${
              syncing ? "animate-spin motion-reduce:animate-none" : ""
            }`}
          />
          {syncing ? "Syncing..." : "Sync Connectors"}
        </button>
      </div>

      {banner && (
        <div className="rounded-xl border border-cyan-500/35 bg-cyan-500/10 px-4 py-2.5 text-xs text-cyan-100">
          {banner}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3 rounded-2xl border border-slate-800 bg-[#0A0A2A]/70 p-4 text-xs">
        <div className="flex items-center gap-2">
          <span className="text-slate-400">Category:</span>
          <select
            value={category}
            onChange={(e) =>
              setCategory(e.target.value as EventCategory | "all")
            }
            className="rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-1.5 text-white focus:border-cyan-400 focus:outline-none"
          >
            <option value="all">All Categories</option>
            {EVENT_CATEGORIES.map((cat) => (
              <option key={cat} value={cat}>
                {formatLabel(cat)}
              </option>
            ))}
          </select>
        </div>

        <div className="flex items-center gap-2">
          <span className="text-slate-400">Min Urgency ({minUrgency}):</span>
          <input
            type="range"
            min={1}
            max={95}
            value={minUrgency}
            onChange={(e) => setMinUrgency(Number(e.target.value))}
            className="accent-cyan-400"
          />
        </div>

        <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-slate-700 bg-[#141B2D] px-3 py-1.5 text-slate-200">
          <input
            type="checkbox"
            checked={unreadOnly}
            onChange={(e) => setUnreadOnly(e.target.checked)}
            className="accent-cyan-400"
          />
          Unread only
        </label>

        <span className="ml-auto font-mono text-slate-400">
          {events.length} item(s)
        </span>
      </div>

      {loading ? (
        <p className="py-10 text-center text-xs text-slate-400">
          Loading inbox events...
        </p>
      ) : events.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-slate-800 bg-[#0A0A2A]/50 p-10 text-center text-xs text-slate-400">
          No inbox events found for these filters.
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {events.map((ev) => (
            <PriorityFeedCard
              key={ev.id}
              event={ev}
              onMarkRead={handleMarkRead}
              markingId={markingId}
            />
          ))}
        </div>
      )}
    </div>
  );
}
