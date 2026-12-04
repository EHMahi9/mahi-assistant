export type BlockStatus =
  | "pending"
  | "in_progress"
  | "completed"
  | "missed"
  | "rescheduled"
  | "skipped";

export interface RoutineTemplate {
  id: number;
  title: string;
  course_or_tag: string | null;
  day_of_week: number;
  start_time: string;
  end_time: string;
  location: string | null;
  category: string;
  flexible: boolean;
  priority: number;
  is_active: boolean;
}

export interface RoutineTemplateCreate {
  title: string;
  course_or_tag?: string | null;
  day_of_week: number;
  start_time: string;
  end_time: string;
  location?: string | null;
  category?: string;
  flexible?: boolean;
  priority?: number;
  is_active?: boolean;
}

export interface ScheduleBlock {
  id: number;
  routine_template_id: number | null;
  title: string;
  category: string;
  scheduled_start: string;
  scheduled_end: string;
  status: BlockStatus;
  priority: number;
  flexible: boolean;
  completion_note: string | null;
  verified_at: string | null;
}

export interface ScheduleAdjustment {
  id: number;
  schedule_block_id: number;
  old_start: string;
  old_end: string;
  new_start: string;
  new_end: string;
  reason: string | null;
  created_at: string;
}

export interface BlockShiftRequest {
  offset_minutes?: number;
  new_start?: string;
  reason?: string | null;
}

export interface BlockShiftResponse {
  shifted_block: ScheduleBlock;
  adjustments: ScheduleAdjustment[];
}

export interface ShiftUndoResponse {
  restored_blocks: ScheduleBlock[];
  undo_adjustments: ScheduleAdjustment[];
}

export interface DiuRoutineSyncSummary {
  added: number;
  updated: number;
  deactivated: number;
  unchanged: number;
  notified: boolean;
  skipped_empty_fetch: boolean;
}

export type TriggerType = "scheduled" | "post_task" | "overdue_task" | "meal_check";
export type CheckInChannel = "desktop_ui" | "telegram_bot";
export type MealType = "breakfast" | "lunch" | "dinner" | "snack" | "drink";
export type ActivityType =
  | "study"
  | "coding"
  | "gaming"
  | "class"
  | "rest"
  | "errand"
  | "other";

export interface CheckInCreate {
  trigger_type?: TriggerType;
  related_block_id?: number | null;
  prompt_text: string;
  channel?: CheckInChannel;
}

export interface CheckInRead {
  id: number;
  trigger_type: string;
  related_block_id: number | null;
  prompt_text: string;
  channel: string;
  asked_at: string;
  raw_response: string | null;
  responded_at: string | null;
  parsed_payload_json: string | null;
}

export interface FoodLogRead {
  id: number;
  checkin_id: number | null;
  meal_type: string;
  items_summary: string;
  eaten_at: string;
  notes: string | null;
}

export interface ActivityLogRead {
  id: number;
  checkin_id: number | null;
  schedule_block_id: number | null;
  activity_type: string;
  details: string;
  started_at: string;
  ended_at: string | null;
  duration_minutes: number | null;
  recommended_next_action: string | null;
}

export interface CheckInReplyResponse {
  checkin: CheckInRead;
  food_logs: FoodLogRead[];
  activity_logs: ActivityLogRead[];
  recommended_next_action: string;
}

export interface HabitsTodaySummary {
  food_logs: FoodLogRead[];
  activity_logs: ActivityLogRead[];
  pending_checkins: CheckInRead[];
}

export type EventCategory =
  | "academic"
  | "job_opportunity"
  | "urgent_personal"
  | "social"
  | "low_priority";

export const EVENT_CATEGORIES: EventCategory[] = [
  "academic",
  "job_opportunity",
  "urgent_personal",
  "social",
  "low_priority",
];

export interface UnifiedEventRead {
  id: number;
  account_id: number;
  external_id: string;
  source_type: string;
  sender_name: string;
  sender_handle: string | null;
  subject_or_chat: string | null;
  body_preview: string;
  received_at: string;
  urgency_score: number;
  category: EventCategory;
  notified_user: boolean;
  is_read: boolean;
  action_required: boolean;
}

export type Platform =
  | "gmail_diu"
  | "gmail_personal"
  | "telegram"
  | "whatsapp"
  | "linkedin"
  | "diu_notice";

export interface SyncSummary {
  gmail_ingested: number;
  telegram_ingested: number;
  diu_notices_ingested: number;
  total_ingested: number;
}

export type SkillDomain =
  | "backend"
  | "frontend"
  | "cybersecurity"
  | "systems"
  | "cs_core";

export const SKILL_DOMAINS: SkillDomain[] = [
  "backend",
  "frontend",
  "cybersecurity",
  "systems",
  "cs_core",
];

export type SkillStatus = "not_started" | "learning" | "practicing" | "completed";

export const SKILL_STATUSES: SkillStatus[] = [
  "not_started",
  "learning",
  "practicing",
  "completed",
];

export interface SkillNodeCreate {
  name: string;
  domain: SkillDomain;
  proficiency_level?: number;
  status?: SkillStatus;
  target_priority?: number;
}

export interface SkillNodeRead {
  id: number;
  name: string;
  domain: SkillDomain;
  proficiency_level: number;
  status: SkillStatus;
  target_priority: number;
  last_practiced_at: string | null;
}

export interface SkillProgressCreate {
  summary: string;
  progress_delta: number;
  activity_log_id?: number | null;
}

export interface SkillProgressRead {
  id: number;
  skill_node_id: number;
  activity_log_id: number | null;
  summary: string;
  progress_delta: number;
  logged_at: string;
}

export interface SkillProgressResponse {
  node: SkillNodeRead;
  log: SkillProgressRead;
}

export interface NextSkillRecommendation {
  skill_name: string;
  domain: SkillDomain | null;
  existing_node_id: number | null;
  proficiency_level: number;
  target_priority: number;
  remote_job_demand_count: number;
  score: number;
  suggested_topic: string;
  rationale: string;
}

export interface GitSyncRequest {
  repo_paths?: string[];
  max_commits?: number;
}

export interface GitUpdatedSkill {
  skill_id: number;
  skill_name: string;
  commits_matched: number;
  total_delta: number;
  new_proficiency: number;
}

export interface GitSyncSummary {
  scanned_repos: number;
  commits_inspected: number;
  matched_commits: number;
  logs_created: number;
  skipped_duplicates: number;
  updated_skills: GitUpdatedSkill[];
  errors: string[];
}

export interface SkillLeverageRecommendation {
  skill_id: number | null;
  skill_name: string;
  jobs_unlocked_count: number;
  current_progress: number;
  estimated_hours: number;
  suggested_window: string | null;
  leverage_score: number;
  suggested_start: string | null;
  suggested_end: string | null;
  rationale: string;
}

export interface ScheduleSkillBlockRequest {
  skill_name: string;
  duration_minutes?: number;
  start_at?: string | null;
}

export interface PostMortemScheduleStats {
  planned_blocks: number;
  completed_blocks: number;
  missed_blocks: number;
  rescheduled_blocks: number;
  pending_or_skipped_blocks: number;
  completion_rate_pct: number;
  total_adjustments: number;
  total_shift_minutes: number;
  most_shifted_hour_window: string | null;
}

export interface PostMortemHabitsStats {
  food_logs_count: number;
  meals_by_type: Record<string, number>;
  activity_logs_count: number;
  total_activity_minutes: number;
  activity_minutes_by_type: Record<string, number>;
  checkins_sent: number;
  checkins_responded: number;
  checkin_response_rate_pct: number;
  heaviest_activity_day: string | null;
}

export interface PostMortemSkillsStats {
  progress_logs_count: number;
  total_progress_delta: number;
  git_proof_commits: number;
  active_skills_count: number;
  top_progressed_skills: string[];
}

export interface WeeklyPostMortemRead {
  lookback_days: number;
  window_start_local: string;
  window_end_local: string;
  schedule: PostMortemScheduleStats;
  habits: PostMortemHabitsStats;
  skills: PostMortemSkillsStats;
  recommendations: string[];
}

export type WindowGuardMode = "flow" | "drifting" | "idle" | "normal";

export interface WindowSnapshotInput {
  app_name?: string;
  window_title?: string;
  idle_seconds?: number;
  observed_at?: string | null;
  sustained_minutes?: number | null;
}

export interface WindowGuardStatus {
  mode: WindowGuardMode;
  observer_available: boolean;
  suppress_low_urgency_alerts: boolean;
  effective_urgency_floor: number;
  drift_detected: boolean;
  off_task_minutes: number;
  proposed_shift_minutes: number | null;
  active_block_id: number | null;
  active_block_title: string | null;
  active_block_flexible: boolean | null;
  app_name: string;
  window_title: string;
  idle_seconds: number;
  message: string;
  suggested_action: string | null;
  checked_at: string;
}

export type JobSourcePlatform = "linkedin" | "job_board" | "email" | "referral";

export type JobPipelineStatus =
  | "new"
  | "notified"
  | "approved"
  | "packet_ready"
  | "applied"
  | "interview"
  | "rejected"
  | "ignored";

export const JOB_PIPELINE_STATUSES: JobPipelineStatus[] = [
  "new",
  "notified",
  "approved",
  "packet_ready",
  "applied",
  "interview",
  "rejected",
  "ignored",
];

export interface UserProfileUpsert {
  full_name: string;
  headline: string;
  education: Array<Record<string, unknown>>;
  projects: Array<Record<string, unknown>>;
  skills_summary: string[];
  links: Record<string, string>;
  voice_style_guide: string;
}

export interface UserProfileRead extends UserProfileUpsert {
  id: number;
  updated_at: string;
}

export interface JobListingRead {
  id: number;
  source_event_id: number | null;
  source_platform: JobSourcePlatform;
  title: string;
  company: string;
  location_or_mode: string;
  is_remote: boolean;
  url: string;
  description_text: string | null;
  required_skills: string[];
  match_score: number;
  missing_skills: string[];
  pipeline_status: JobPipelineStatus;
  discovered_at: string;
}

export interface ApplicationPacketRead {
  id: number;
  job_listing_id: number;
  tailored_resume_md: string;
  cover_letter_text: string;
  screening_answers: Record<string, string>;
  missing_info_flags: string[];
  created_at: string;
}

export interface PdfExportResponse {
  job_id: number;
  file_path: string;
  filename: string;
  size_bytes: number;
  exported_at: string;
}

export interface JobActionApprovalRead {
  approval_id: number;
  job_id: number;
  application_packet_id: number;
  action: string;
  approval_token: string;
  expires_at: string;
}

export interface JobApplyRequest {
  recipient_email?: string | null;
  subject?: string | null;
  approval_token?: string | null;
  explicit_approval?: boolean;
}

export type JobApplyMode = "web_form" | "email";
export type JobApplyStatus = "paused_for_review" | "draft_ready" | "applied";

export interface JobApplyResponse {
  job_id: number;
  mode: JobApplyMode;
  status: JobApplyStatus;
  paused_for_review: boolean;
  submitted: boolean;
  pdf_path: string;
  filled_fields: Record<string, string>;
  attached_resume: boolean;
  recipient_email: string | null;
  email_subject: string | null;
  email_body_preview: string | null;
  message: string;
  pipeline_status: JobPipelineStatus;
}
