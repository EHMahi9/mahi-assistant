import os
import re
import shutil
import subprocess
from datetime import datetime
from typing import Protocol

from sqlmodel import Session, col, select

from backend.app.core.config import get_settings
from backend.app.domains.schedule.models import BlockStatus, ScheduleBlock, utcnow
from backend.app.domains.schedule.schemas import (
    WindowGuardMode,
    WindowGuardStatus,
    WindowSnapshot,
)
from backend.app.domains.schedule.service import _as_utc, get_day_blocks

IDLE_THRESHOLD_SECONDS = 300
DRIFT_TARGET_CATEGORIES = frozenset({"study", "coding", "work"})
FOCUS_BLOCK_CATEGORIES = frozenset({"study", "coding", "work", "academic"})

_FOCUS_APP_KEYWORDS: tuple[str, ...] = (
    "code",
    "vscode",
    "visual studio code",
    "codium",
    "cursor",
    "pycharm",
    "intellij",
    "webstorm",
    "clion",
    "goland",
    "jetbrains",
    "neovim",
    "nvim",
    "vim",
    "emacs",
    "gnome-terminal",
    "kitty",
    "alacritty",
    "wezterm",
    "tilix",
    "tmux",
    "terminal",
    "obsidian",
    "anki",
    "zed",
)

_FOCUS_TITLE_KEYWORDS: tuple[str, ...] = (
    "visual studio code",
    "nvim",
    "neovim",
    "pycharm",
    "localhost:3000",
    "fastapi",
    "pytest",
    "docs.python.org",
    "github.com",
    "stackoverflow",
    "study",
)

_DISTRACTION_KEYWORDS: tuple[str, ...] = (
    "youtube",
    "netflix",
    "twitch",
    "tiktok",
    "instagram",
    "facebook",
    "reddit",
    "twitter",
    "x.com",
    "discord",
    "steam",
    "lutris",
    "valorant",
    "counter-strike",
    "dota",
    "crunchyroll",
    "9gag",
)

# In-memory off-task streak start timestamp keyed by active ScheduleBlock id.
_DRIFT_START_BY_BLOCK: dict[int, datetime] = {}


def reset_drift_tracker() -> None:
    """Clear in-memory drift tracking state (useful for deterministic testing)."""
    _DRIFT_START_BY_BLOCK.clear()


class WindowObserver(Protocol):
    """Protocol for privacy-first active window & idle observers."""

    def observe(self) -> WindowSnapshot | None:
        """Return active window metadata without screenshots/keystrokes, or None if unavailable."""
        ...


class ZorinWindowObserver:
    """Best-effort Zorin OS (GNOME / X11 / Wayland) active window & idle observer."""

    def __init__(self, timeout_seconds: int = 3) -> None:
        self.timeout_seconds = timeout_seconds

    def _run_cmd(self, args: list[str]) -> str | None:
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()

    def _read_idle_seconds(self) -> int:
        if shutil.which("xprintidle"):
            raw = self._run_cmd(["xprintidle"])
            if raw and raw.isdigit():
                return max(0, int(raw) // 1000)

        if shutil.which("gdbus"):
            raw = self._run_cmd(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "org.gnome.Mutter.IdleMonitor",
                    "--object-path",
                    "/org/gnome/Mutter/IdleMonitor/Core",
                    "--method",
                    "org.gnome.Mutter.IdleMonitor.GetIdletime",
                ]
            )
            if raw:
                match = re.search(r"(\d+)", raw)
                if match:
                    return max(0, int(match.group(1)) // 1000)
        return 0

    def observe(self) -> WindowSnapshot | None:
        """Observe active app/title and idle duration on Zorin OS, failing safely to None."""
        settings = get_settings()
        if not settings.WINDOW_GUARD_ENABLED:
            return None

        has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        if not has_display:
            return None

        app_name = ""
        window_title = ""

        if shutil.which("xdotool"):
            win_id = self._run_cmd(["xdotool", "getactivewindow"])
            if win_id:
                app_name = self._run_cmd(["xdotool", "getwindowclassname", win_id]) or ""
                window_title = self._run_cmd(["xdotool", "getwindowname", win_id]) or ""

        if not app_name and not window_title and shutil.which("xprop"):
            root_raw = self._run_cmd(["xprop", "-root", "_NET_ACTIVE_WINDOW"])
            if root_raw:
                win_match = re.search(r"0x[0-9a-fA-F]+", root_raw)
                if win_match and win_match.group(0) != "0x0":
                    win_hex = win_match.group(0)
                    title_raw = self._run_cmd(["xprop", "-id", win_hex, "_NET_WM_NAME"])
                    class_raw = self._run_cmd(["xprop", "-id", win_hex, "WM_CLASS"])
                    if title_raw and "=" in title_raw:
                        window_title = title_raw.split("=", 1)[1].strip().strip('"')
                    if class_raw and "=" in class_raw:
                        app_name = class_raw.split("=", 1)[1].split(",")[-1].strip().strip('"')

        if not app_name and not window_title:
            return None

        idle_seconds = self._read_idle_seconds()
        return WindowSnapshot(
            app_name=app_name[:200],
            window_title=window_title[:500],
            idle_seconds=idle_seconds,
            observed_at=utcnow(),
        )


def _contains_any_keyword(text: str, keywords: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(kw in lowered for kw in keywords)


def _is_distraction_window(app_name: str, window_title: str) -> bool:
    combined = f"{app_name} {window_title}"
    return _contains_any_keyword(combined, _DISTRACTION_KEYWORDS)


def _is_focus_window(app_name: str, window_title: str) -> bool:
    if _contains_any_keyword(app_name, _FOCUS_APP_KEYWORDS):
        return True
    return _contains_any_keyword(window_title, _FOCUS_TITLE_KEYWORDS)


def _find_active_block(session: Session, now_utc: datetime) -> ScheduleBlock | None:
    """Resolve the currently active ScheduleBlock in Asia/Dhaka without mutating DB state."""
    settings = get_settings()
    local_date = now_utc.astimezone(settings.tz).date()
    active_statuses = {
        BlockStatus.PENDING.value,
        BlockStatus.IN_PROGRESS.value,
        BlockStatus.RESCHEDULED.value,
    }

    day_blocks = get_day_blocks(session, local_date)
    overlapping = [
        block
        for block in day_blocks
        if block.status in active_statuses
        and _as_utc(block.scheduled_start) <= now_utc < _as_utc(block.scheduled_end)
    ]

    if not overlapping:
        # Fallback for midnight-spanning blocks started on the previous local date.
        overlapping = list(
            session.exec(
                select(ScheduleBlock).where(
                    ScheduleBlock.scheduled_start <= now_utc,
                    ScheduleBlock.scheduled_end > now_utc,
                    col(ScheduleBlock.status).in_(active_statuses),
                )
            ).all()
        )

    if not overlapping:
        return None

    overlapping.sort(
        key=lambda b: (
            b.status == BlockStatus.IN_PROGRESS.value,
            b.priority,
            -_as_utc(b.scheduled_start).timestamp(),
        ),
        reverse=True,
    )
    return overlapping[0]


def is_alert_suppressed_in_flow(urgency_score: int, status: WindowGuardStatus) -> bool:
    """Return True if an alert should be suppressed under active Flow Mode."""
    return status.suppress_low_urgency_alerts and urgency_score < status.effective_urgency_floor


def evaluate_window_state(
    session: Session,
    snapshot: WindowSnapshot | None,
    now: datetime | None = None,
) -> WindowGuardStatus:
    """Classify Flow Mode, off-task Drift, Idle, or Normal without mutating ScheduleBlocks."""
    settings = get_settings()
    now_utc = _as_utc(now) if now is not None else utcnow()
    active_block = _find_active_block(session, now_utc)
    active_block_id = active_block.id if active_block is not None else None
    active_block_title = active_block.title if active_block is not None else None
    active_block_flexible = active_block.flexible if active_block is not None else None

    if snapshot is None or (not snapshot.app_name.strip() and not snapshot.window_title.strip()):
        return WindowGuardStatus(
            mode=WindowGuardMode.NORMAL,
            observer_available=False,
            suppress_low_urgency_alerts=False,
            effective_urgency_floor=settings.URGENCY_NOTIFY_THRESHOLD,
            drift_detected=False,
            off_task_minutes=0,
            proposed_shift_minutes=None,
            active_block_id=active_block_id,
            active_block_title=active_block_title,
            active_block_flexible=active_block_flexible,
            message=(
                "Window observer unavailable or disabled; running in normal alert mode."
            ),
            checked_at=now_utc,
        )

    app_name = snapshot.app_name.strip()
    window_title = snapshot.window_title.strip()
    effective_now = _as_utc(snapshot.observed_at) if snapshot.observed_at else now_utc

    if snapshot.idle_seconds >= IDLE_THRESHOLD_SECONDS:
        if active_block_id is not None:
            _DRIFT_START_BY_BLOCK.pop(active_block_id, None)
        return WindowGuardStatus(
            mode=WindowGuardMode.IDLE,
            observer_available=True,
            suppress_low_urgency_alerts=False,
            effective_urgency_floor=settings.URGENCY_NOTIFY_THRESHOLD,
            drift_detected=False,
            off_task_minutes=0,
            proposed_shift_minutes=None,
            active_block_id=active_block_id,
            active_block_title=active_block_title,
            active_block_flexible=active_block_flexible,
            app_name=app_name,
            window_title=window_title,
            idle_seconds=snapshot.idle_seconds,
            message=f"User idle for {snapshot.idle_seconds}s; guardian paused.",
            checked_at=effective_now,
        )

    is_distraction = _is_distraction_window(app_name, window_title)
    is_focus = not is_distraction and _is_focus_window(app_name, window_title)

    if is_focus:
        if active_block_id is not None:
            _DRIFT_START_BY_BLOCK.pop(active_block_id, None)
        in_focus_block = (
            active_block is not None
            and active_block.category.strip().lower() in FOCUS_BLOCK_CATEGORIES
        )
        block_context = (
            f" during '{active_block.title}'" if in_focus_block and active_block else ""
        )
        return WindowGuardStatus(
            mode=WindowGuardMode.FLOW,
            observer_available=True,
            suppress_low_urgency_alerts=True,
            effective_urgency_floor=settings.WINDOW_GUARD_FOCUS_URGENCY_FLOOR,
            drift_detected=False,
            off_task_minutes=0,
            proposed_shift_minutes=None,
            active_block_id=active_block_id,
            active_block_title=active_block_title,
            active_block_flexible=active_block_flexible,
            app_name=app_name,
            window_title=window_title,
            idle_seconds=snapshot.idle_seconds,
            message=(
                f"Flow Mode active in {app_name or window_title}{block_context}; "
                f"suppressing alerts below urgency {settings.WINDOW_GUARD_FOCUS_URGENCY_FLOOR}."
            ),
            checked_at=effective_now,
        )

    if (
        is_distraction
        and active_block is not None
        and active_block_id is not None
        and active_block.category.strip().lower() in DRIFT_TARGET_CATEGORIES
    ):
        if snapshot.sustained_minutes is not None:
            drift_minutes = snapshot.sustained_minutes
        else:
            first_seen = _DRIFT_START_BY_BLOCK.get(active_block_id)
            if first_seen is None:
                _DRIFT_START_BY_BLOCK[active_block_id] = effective_now
                drift_minutes = 0
            else:
                drift_minutes = max(
                    0,
                    int((effective_now - first_seen).total_seconds() // 60),
                )

        if drift_minutes >= settings.WINDOW_GUARD_DRIFT_MINUTES:
            shift_hint = (
                f"Shift '{active_block.title}' +30m"
                if active_block.flexible
                else f"Refocus on '{active_block.title}' or defer flexible follow-ups +30m"
            )
            return WindowGuardStatus(
                mode=WindowGuardMode.DRIFTING,
                observer_available=True,
                suppress_low_urgency_alerts=False,
                effective_urgency_floor=settings.URGENCY_NOTIFY_THRESHOLD,
                drift_detected=True,
                off_task_minutes=drift_minutes,
                proposed_shift_minutes=30,
                active_block_id=active_block_id,
                active_block_title=active_block_title,
                active_block_flexible=active_block_flexible,
                app_name=app_name,
                window_title=window_title,
                idle_seconds=snapshot.idle_seconds,
                message=(
                    f"Drift detected: {drift_minutes}m off-task during "
                    f"'{active_block.title}'."
                ),
                suggested_action=f"{shift_hint} (no automatic change applied).",
                checked_at=effective_now,
            )

        return WindowGuardStatus(
            mode=WindowGuardMode.NORMAL,
            observer_available=True,
            suppress_low_urgency_alerts=False,
            effective_urgency_floor=settings.URGENCY_NOTIFY_THRESHOLD,
            drift_detected=False,
            off_task_minutes=drift_minutes,
            proposed_shift_minutes=None,
            active_block_id=active_block_id,
            active_block_title=active_block_title,
            active_block_flexible=active_block_flexible,
            app_name=app_name,
            window_title=window_title,
            idle_seconds=snapshot.idle_seconds,
            message=(
                f"Off-task window noted ({drift_minutes}m / "
                f"{settings.WINDOW_GUARD_DRIFT_MINUTES}m drift threshold)."
            ),
            checked_at=effective_now,
        )

    if active_block_id is not None:
        _DRIFT_START_BY_BLOCK.pop(active_block_id, None)

    return WindowGuardStatus(
        mode=WindowGuardMode.NORMAL,
        observer_available=True,
        suppress_low_urgency_alerts=False,
        effective_urgency_floor=settings.URGENCY_NOTIFY_THRESHOLD,
        drift_detected=False,
        off_task_minutes=0,
        proposed_shift_minutes=None,
        active_block_id=active_block_id,
        active_block_title=active_block_title,
        active_block_flexible=active_block_flexible,
        app_name=app_name,
        window_title=window_title,
        idle_seconds=snapshot.idle_seconds,
        message="Normal desktop activity.",
        checked_at=effective_now,
    )
