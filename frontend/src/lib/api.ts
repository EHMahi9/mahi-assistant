import type {
  ApplicationPacketRead,
  BlockShiftRequest,
  BlockShiftResponse,
  CheckInCreate,
  CheckInRead,
  CheckInReplyResponse,
  DiuRoutineSyncSummary,
  EventCategory,
  GitSyncRequest,
  GitSyncSummary,
  HabitsTodaySummary,
  JobActionApprovalRead,
  JobApplyRequest,
  JobApplyResponse,
  JobListingRead,
  JobPipelineStatus,
  NextSkillRecommendation,
  PdfExportResponse,
  RoutineTemplate,
  RoutineTemplateCreate,
  ScheduleBlock,
  ScheduleSkillBlockRequest,
  ShiftUndoResponse,
  SkillDomain,
  SkillLeverageRecommendation,
  SkillNodeCreate,
  SkillNodeRead,
  SkillProgressCreate,
  SkillProgressResponse,
  SkillStatus,
  SyncSummary,
  UnifiedEventRead,
  UserProfileRead,
  UserProfileUpsert,
  WeeklyPostMortemRead,
  WindowGuardStatus,
  WindowSnapshotInput,
} from "./types";

const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"
).replace(/\/+$/, "");

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    cache: "no-store",
  });

  if (!response.ok) {
    let detail = `Request failed with status ${response.status}`;
    try {
      const data = (await response.json()) as { detail?: unknown };
      if (typeof data.detail === "string") {
        detail = data.detail;
      } else if (data.detail != null) {
        detail = JSON.stringify(data.detail);
      }
    } catch {
      // ignore non-JSON error body
    }
    throw new ApiError(response.status, detail);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export function getApiBaseUrl(): string {
  return API_BASE_URL;
}

export async function checkHealth(): Promise<{ status: string }> {
  return apiFetch<{ status: string }>("/health");
}

// ---------- Schedule ----------

export async function getTodaySchedule(): Promise<ScheduleBlock[]> {
  return apiFetch<ScheduleBlock[]>("/api/schedule/today");
}

export async function materializeToday(
  targetDate?: string
): Promise<ScheduleBlock[]> {
  return apiFetch<ScheduleBlock[]>("/api/schedule/materialize", {
    method: "POST",
    body: JSON.stringify(targetDate ? { target_date: targetDate } : {}),
  });
}

export async function completeBlock(
  blockId: number,
  completionNote?: string
): Promise<ScheduleBlock> {
  return apiFetch<ScheduleBlock>(`/api/schedule/blocks/${blockId}/complete`, {
    method: "POST",
    body: JSON.stringify(
      completionNote ? { completion_note: completionNote } : {}
    ),
  });
}

export async function missBlock(
  blockId: number,
  completionNote?: string
): Promise<ScheduleBlock> {
  return apiFetch<ScheduleBlock>(`/api/schedule/blocks/${blockId}/miss`, {
    method: "POST",
    body: JSON.stringify(
      completionNote ? { completion_note: completionNote } : {}
    ),
  });
}

export async function shiftBlock(
  blockId: number,
  payload: BlockShiftRequest
): Promise<BlockShiftResponse> {
  return apiFetch<BlockShiftResponse>(`/api/schedule/blocks/${blockId}/shift`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function undoShiftAdjustments(
  adjustmentIds: number[]
): Promise<ShiftUndoResponse> {
  return apiFetch<ShiftUndoResponse>("/api/schedule/adjustments/undo", {
    method: "POST",
    body: JSON.stringify({ adjustment_ids: adjustmentIds }),
  });
}

export async function getTemplates(): Promise<RoutineTemplate[]> {
  return apiFetch<RoutineTemplate[]>("/api/schedule/templates");
}

export async function createTemplate(
  payload: RoutineTemplateCreate
): Promise<RoutineTemplate> {
  return apiFetch<RoutineTemplate>("/api/schedule/templates", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function syncDiuRoutine(): Promise<DiuRoutineSyncSummary> {
  return apiFetch<DiuRoutineSyncSummary>("/api/schedule/sync-diu", {
    method: "POST",
  });
}

export async function getWeeklyPostMortem(
  days?: number
): Promise<WeeklyPostMortemRead> {
  const suffix = days !== undefined ? `?days=${encodeURIComponent(days)}` : "";
  return apiFetch<WeeklyPostMortemRead>(`/api/schedule/postmortem${suffix}`);
}

export async function checkWindowGuard(
  snapshot?: WindowSnapshotInput
): Promise<WindowGuardStatus> {
  return apiFetch<WindowGuardStatus>("/api/schedule/window-check", {
    method: "POST",
    body: snapshot ? JSON.stringify(snapshot) : undefined,
  });
}

// ---------- Habits ----------

export async function getTodayHabits(): Promise<HabitsTodaySummary> {
  return apiFetch<HabitsTodaySummary>("/api/habits/today");
}

export async function createCheckIn(
  payload: CheckInCreate
): Promise<CheckInRead> {
  return apiFetch<CheckInRead>("/api/habits/checkins", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function replyCheckIn(
  checkinId: number,
  rawResponse: string
): Promise<CheckInReplyResponse> {
  return apiFetch<CheckInReplyResponse>(
    `/api/habits/checkins/${checkinId}/reply`,
    {
      method: "POST",
      body: JSON.stringify({ raw_response: rawResponse }),
    }
  );
}

// ---------- Inbox ----------

export interface PriorityFeedParams {
  min_urgency?: number;
  category?: EventCategory;
  unread_only?: boolean;
  limit?: number;
}

export async function getPriorityFeed(
  params?: PriorityFeedParams
): Promise<UnifiedEventRead[]> {
  const qs = new URLSearchParams();
  if (params?.min_urgency !== undefined) {
    qs.set("min_urgency", String(params.min_urgency));
  }
  if (params?.category) {
    qs.set("category", params.category);
  }
  if (params?.unread_only) {
    qs.set("unread_only", "true");
  }
  if (params?.limit !== undefined) {
    qs.set("limit", String(params.limit));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch<UnifiedEventRead[]>(`/api/inbox/feed${suffix}`);
}

export async function markEventRead(
  eventId: number
): Promise<UnifiedEventRead> {
  return apiFetch<UnifiedEventRead>(`/api/inbox/events/${eventId}/read`, {
    method: "POST",
  });
}

export async function triggerSync(): Promise<SyncSummary> {
  return apiFetch<SyncSummary>("/api/inbox/sync", {
    method: "POST",
  });
}

// ---------- Skills ----------

export interface SkillFilterParams {
  domain?: SkillDomain;
  skill_status?: SkillStatus;
}

export async function getSkills(
  params?: SkillFilterParams
): Promise<SkillNodeRead[]> {
  const qs = new URLSearchParams();
  if (params?.domain) {
    qs.set("domain", params.domain);
  }
  if (params?.skill_status) {
    qs.set("skill_status", params.skill_status);
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch<SkillNodeRead[]>(`/api/skills/nodes${suffix}`);
}

export async function createSkillNode(
  payload: SkillNodeCreate
): Promise<SkillNodeRead> {
  return apiFetch<SkillNodeRead>("/api/skills/nodes", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getNextSkill(): Promise<NextSkillRecommendation | null> {
  return apiFetch<NextSkillRecommendation | null>("/api/skills/next");
}

export async function logSkillProgress(
  nodeId: number,
  payload: SkillProgressCreate
): Promise<SkillProgressResponse> {
  return apiFetch<SkillProgressResponse>(
    `/api/skills/nodes/${nodeId}/progress`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
}

export async function syncGitSkills(
  payload?: GitSyncRequest
): Promise<GitSyncSummary> {
  return apiFetch<GitSyncSummary>("/api/skills/sync-git", {
    method: "POST",
    body: JSON.stringify(payload ?? {}),
  });
}

export async function getSkillLeverage(
  limit?: number
): Promise<SkillLeverageRecommendation[]> {
  const suffix =
    limit !== undefined ? `?limit=${encodeURIComponent(limit)}` : "";
  return apiFetch<SkillLeverageRecommendation[]>(
    `/api/skills/leverage${suffix}`
  );
}

export async function scheduleSkillBlock(
  payload: ScheduleSkillBlockRequest
): Promise<ScheduleBlock> {
  return apiFetch<ScheduleBlock>("/api/skills/leverage/schedule", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// ---------- Jobs ----------

export interface JobsFilterParams {
  remote_only?: boolean;
  min_score?: number;
  status?: JobPipelineStatus;
  limit?: number;
}

export async function getJobs(
  params?: JobsFilterParams
): Promise<JobListingRead[]> {
  const qs = new URLSearchParams();
  if (params?.remote_only) {
    qs.set("remote_only", "true");
  }
  if (params?.min_score !== undefined) {
    qs.set("min_score", String(params.min_score));
  }
  if (params?.status) {
    qs.set("status", params.status);
  }
  if (params?.limit !== undefined) {
    qs.set("limit", String(params.limit));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch<JobListingRead[]>(`/api/jobs/${suffix}`);
}

export async function approveJob(
  jobId: number
): Promise<ApplicationPacketRead> {
  return apiFetch<ApplicationPacketRead>(`/api/jobs/${jobId}/approve`, {
    method: "POST",
  });
}

export async function getJobPacket(
  jobId: number
): Promise<ApplicationPacketRead> {
  return apiFetch<ApplicationPacketRead>(`/api/jobs/${jobId}/packet`);
}

export async function updateJobStatus(
  jobId: number,
  status: JobPipelineStatus
): Promise<JobListingRead> {
  return apiFetch<JobListingRead>(`/api/jobs/${jobId}/status`, {
    method: "POST",
    body: JSON.stringify({ status }),
  });
}

export async function exportJobPdf(jobId: number): Promise<PdfExportResponse> {
  return apiFetch<PdfExportResponse>(`/api/jobs/${jobId}/export-pdf`, {
    method: "POST",
  });
}

export async function downloadJobPdf(jobId: number): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/jobs/${jobId}/export-pdf`, {
    method: "GET",
    cache: "no-store",
  });
  if (!response.ok) {
    let detail = `Download failed with status ${response.status}`;
    try {
      const data = (await response.json()) as { detail?: unknown };
      if (typeof data.detail === "string") {
        detail = data.detail;
      }
    } catch {
      // ignore non-JSON error body
    }
    throw new ApiError(response.status, detail);
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `job_${jobId}_resume.pdf`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

export async function issueJobApplyApproval(
  jobId: number
): Promise<JobActionApprovalRead> {
  return apiFetch<JobActionApprovalRead>(`/api/jobs/${jobId}/apply-approval`, {
    method: "POST",
    body: JSON.stringify({ action: "apply" }),
  });
}

export async function applyToJob(
  jobId: number,
  payload?: JobApplyRequest
): Promise<JobApplyResponse> {
  return apiFetch<JobApplyResponse>(`/api/jobs/${jobId}/apply`, {
    method: "POST",
    body: JSON.stringify(payload ?? {}),
  });
}

export async function getProfile(): Promise<UserProfileRead | null> {
  try {
    return await apiFetch<UserProfileRead>("/api/jobs/profile");
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      return null;
    }
    throw error;
  }
}

export async function upsertProfile(
  payload: UserProfileUpsert
): Promise<UserProfileRead> {
  return apiFetch<UserProfileRead>("/api/jobs/profile", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}
