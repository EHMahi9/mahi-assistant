import assert from "node:assert/strict";
import test from "node:test";
import {
  canApproveJob,
  canMarkJobApplied,
  createInitialPanelState,
  isJobTransitionAllowed,
  panelFailure,
  panelSuccess,
  previewBlockShift,
  selectNowAndNext,
} from "../src/lib/domainHelpers";
import type { ScheduleBlock } from "../src/lib/types";

function makeBlock(
  overrides: Partial<ScheduleBlock> & Pick<ScheduleBlock, "id" | "title">
): ScheduleBlock {
  return {
    routine_template_id: null,
    category: "study",
    scheduled_start: "2026-12-03T04:00:00Z", // 10:00 BDT
    scheduled_end: "2026-12-03T05:00:00Z", // 11:00 BDT
    status: "pending",
    priority: 3,
    flexible: true,
    completion_note: null,
    verified_at: null,
    ...overrides,
  };
}

test("panel state preserves cached data as stale on subsequent failure", () => {
  const initial = createInitialPanelState<string[]>([]);
  assert.equal(initial.loading, true);
  assert.equal(initial.isStale, false);

  const failedInitial = panelFailure(initial, "Network error");
  assert.equal(failedInitial.isStale, false);
  assert.equal(failedInitial.error, "Network error");
  assert.deepEqual(failedInitial.data, []);

  const loaded = panelSuccess(["item-1"], 1_700_000_000_000);
  assert.equal(loaded.loading, false);
  assert.equal(loaded.isStale, false);
  assert.deepEqual(loaded.data, ["item-1"]);

  const failedRefresh = panelFailure(loaded, "Timeout");
  assert.equal(failedRefresh.isStale, true);
  assert.equal(failedRefresh.error, "Timeout");
  assert.deepEqual(failedRefresh.data, ["item-1"]);
});

test("selectNowAndNext computes active block progress, next block, and marker", () => {
  const blocks: ScheduleBlock[] = [
    makeBlock({
      id: 1,
      title: "Algorithms Class",
      flexible: false,
      status: "completed",
      scheduled_start: "2026-12-03T03:00:00Z",
      scheduled_end: "2026-12-03T04:00:00Z",
    }),
    makeBlock({
      id: 2,
      title: "FastAPI Study",
      flexible: true,
      status: "pending",
      scheduled_start: "2026-12-03T04:00:00Z",
      scheduled_end: "2026-12-03T05:00:00Z",
    }),
    makeBlock({
      id: 3,
      title: "OS Lab",
      flexible: false,
      status: "pending",
      scheduled_start: "2026-12-03T05:30:00Z",
      scheduled_end: "2026-12-03T06:30:00Z",
    }),
  ];

  // 04:15Z -> 15m into FastAPI Study (25%), 75m until OS Lab
  const nowMs = new Date("2026-12-03T04:15:00Z").getTime();
  const summary = selectNowAndNext(blocks, nowMs);

  assert.equal(summary.activeBlock?.id, 2);
  assert.equal(summary.progressPct, 25);
  assert.equal(summary.elapsedMinutes, 15);
  assert.equal(summary.remainingMinutes, 45);
  assert.equal(summary.nextBlock?.id, 3);
  assert.equal(summary.nextStartsInMinutes, 75);
  assert.equal(summary.markerBeforeIndex, 1);
  assert.equal(summary.completedCount, 1);
});

test("previewBlockShift detects fixed-block guard and cascades flexible overlaps", () => {
  const fixedBlock = makeBlock({
    id: 10,
    title: "DIU Exam",
    flexible: false,
    scheduled_start: "2026-12-03T05:00:00Z",
    scheduled_end: "2026-12-03T06:00:00Z",
  });
  const flexA = makeBlock({
    id: 11,
    title: "Study A",
    flexible: true,
    scheduled_start: "2026-12-03T04:00:00Z",
    scheduled_end: "2026-12-03T05:00:00Z",
  });
  const flexB = makeBlock({
    id: 12,
    title: "Study B",
    flexible: true,
    scheduled_start: "2026-12-03T06:00:00Z",
    scheduled_end: "2026-12-03T07:00:00Z",
  });

  const fixedPreview = previewBlockShift(fixedBlock, [fixedBlock, flexA], 30);
  assert.ok(fixedPreview.blockedReason);
  assert.equal(fixedPreview.items.length, 0);

  // Shifting Study A +30m collides with DIU Exam (05:00-06:00), pushing Study A to 06:00-07:00
  // and cascading Study B to 07:00-08:00.
  const cascadePreview = previewBlockShift(
    flexA,
    [flexA, fixedBlock, flexB],
    30
  );
  assert.equal(cascadePreview.blockedReason, null);
  assert.equal(cascadePreview.items.length, 2);
  assert.equal(cascadePreview.items[0].blockId, 11);
  assert.equal(cascadePreview.items[0].newStart, "2026-12-03T06:00:00.000Z");
  assert.equal(cascadePreview.items[1].blockId, 12);
  assert.equal(cascadePreview.items[1].newStart, "2026-12-03T07:00:00.000Z");
});

test("job transition guards prevent applied or interview regression", () => {
  assert.equal(canApproveJob("new"), true);
  assert.equal(canApproveJob("applied"), false);
  assert.equal(canApproveJob("interview"), false);
  assert.equal(canMarkJobApplied("packet_ready"), true);
  assert.equal(canMarkJobApplied("applied"), false);
  assert.equal(canMarkJobApplied("interview"), false);

  assert.equal(isJobTransitionAllowed("applied", "packet_ready", true), false);
  assert.equal(isJobTransitionAllowed("applied", "interview", true), true);
  assert.equal(isJobTransitionAllowed("interview", "applied", true), false);
  assert.equal(isJobTransitionAllowed("new", "packet_ready", false), false);
});
