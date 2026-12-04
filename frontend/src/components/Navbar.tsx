"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import {
  Activity,
  Briefcase,
  CalendarClock,
  Cpu,
  Inbox,
  LayoutDashboard,
  Sparkles,
} from "lucide-react";
import { checkHealth } from "@/lib/api";

const NAV_ITEMS = [
  { href: "/", label: "Command Center", icon: LayoutDashboard },
  { href: "/schedule", label: "Schedule", icon: CalendarClock },
  { href: "/inbox", label: "Inbox", icon: Inbox },
  { href: "/habits", label: "Habits", icon: Activity },
  { href: "/skills", label: "Skills", icon: Sparkles },
  { href: "/jobs", label: "Jobs & Profile", icon: Briefcase },
];

export function Navbar() {
  const pathname = usePathname();
  const [apiStatus, setApiStatus] = useState<"checking" | "online" | "offline">(
    "checking"
  );
  const [dhakaTime, setDhakaTime] = useState<string>("");

  useEffect(() => {
    let active = true;

    const refreshHealth = async () => {
      try {
        const res = await checkHealth();
        if (active) {
          setApiStatus(res.status === "ok" ? "online" : "offline");
        }
      } catch {
        if (active) {
          setApiStatus("offline");
        }
      }
    };

    const updateClock = () => {
      const formatted = new Intl.DateTimeFormat("en-US", {
        timeZone: "Asia/Dhaka",
        weekday: "short",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        hour12: true,
      }).format(new Date());
      setDhakaTime(formatted);
    };

    void refreshHealth();
    updateClock();

    const healthTimer = setInterval(refreshHealth, 30000);
    const clockTimer = setInterval(updateClock, 15000);

    return () => {
      active = false;
      clearInterval(healthTimer);
      clearInterval(clockTimer);
    };
  }, []);

  return (
    <header className="sticky top-0 z-30 border-b border-slate-800/80 bg-[#0A0A2A]/95 backdrop-blur-md">
      <div className="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
        <div className="flex items-center gap-3">
          <Link href="/" className="flex items-center gap-2.5 group">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-cyan-500/40 bg-cyan-500/10 text-cyan-400 shadow-[0_0_16px_rgba(6,182,212,0.18)] transition group-hover:border-cyan-400">
              <Cpu className="h-5 w-5" />
            </div>
            <div>
              <div className="text-sm font-semibold tracking-wide text-slate-100">
                MAHI ASSISTANT
              </div>
              <div className="text-[11px] font-mono text-teal-400/90">
                COMMAND CENTER
              </div>
            </div>
          </Link>
        </div>

        <nav className="flex flex-wrap items-center gap-1.5">
          {NAV_ITEMS.map(({ href, label, icon: Icon }) => {
            const isActive =
              href === "/" ? pathname === "/" : pathname.startsWith(href);
            return (
              <Link
                key={href}
                href={href}
                className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                  isActive
                    ? "border border-cyan-500/40 bg-cyan-500/15 text-cyan-300 shadow-[0_0_12px_rgba(6,182,212,0.15)]"
                    : "border border-transparent text-slate-300 hover:border-slate-700/80 hover:bg-slate-800/60 hover:text-white"
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                <span>{label}</span>
              </Link>
            );
          })}
        </nav>

        <div className="flex items-center gap-3 text-xs">
          {dhakaTime && (
            <span className="hidden rounded-md border border-slate-800 bg-[#0F1420] px-2.5 py-1 font-mono text-slate-300 xl:inline-block">
              {dhakaTime} (BDT)
            </span>
          )}
          <div
            className="flex items-center gap-1.5 rounded-full border border-slate-800 bg-[#0F1420] px-2.5 py-1 font-mono"
            title="Backend FastAPI Sidecar Status"
          >
            <span
              className={`h-2 w-2 rounded-full ${
                apiStatus === "online"
                  ? "bg-teal-400 shadow-[0_0_8px_#14b8a6]"
                  : apiStatus === "checking"
                  ? "bg-amber-400 animate-pulse motion-reduce:animate-none"
                  : "bg-rose-500"
              }`}
            />
            <span className="text-[11px] text-slate-300">
              {apiStatus === "online"
                ? "API Online"
                : apiStatus === "checking"
                ? "Connecting"
                : "API Offline"}
            </span>
          </div>
        </div>
      </div>
    </header>
  );
}
