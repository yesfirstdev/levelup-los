import { describe, expect, it } from "vitest";
import {
  ENCODE_STEPS,
  buildFeedbackContext,
  feedbackMessageError,
  feedbackOutcomeNotificationTitle,
  feedbackReasonError,
  feedbackReplyError,
  feedbackStatusLabel,
  filterFeedbackReports,
  fitImage,
  inboxOrder,
  newestFirst,
  nextStatus,
  pageLabel,
  parseFeedbackStatus,
  reportFromRow,
  safeSearch,
} from "./rules";
import { FEEDBACK_MAX_LENGTH, FEEDBACK_REASON_MAX_LENGTH, type FeedbackReport } from "./types";

describe("feedbackMessageError", () => {
  it("needs some text", () => {
    expect(feedbackMessageError("")).toMatch(/Write what/);
    expect(feedbackMessageError("  \n ")).toMatch(/Write what/);
  });
  it("accepts up to the limit and refuses more", () => {
    expect(feedbackMessageError("x")).toBeNull();
    expect(feedbackMessageError("x".repeat(FEEDBACK_MAX_LENGTH))).toBeNull();
    expect(feedbackMessageError("x".repeat(FEEDBACK_MAX_LENGTH + 1))).toMatch(/2000/);
  });
  it("ignores surrounding whitespace, like the database check", () => {
    expect(feedbackMessageError(`  ${"x".repeat(FEEDBACK_MAX_LENGTH)}  `)).toBeNull();
  });
});

describe("feedbackReplyError & feedbackReasonError", () => {
  it("validates reply bodies up to 2000 chars", () => {
    expect(feedbackReplyError("")).toMatch(/Write a reply/);
    expect(feedbackReplyError("   ")).toMatch(/Write a reply/);
    expect(feedbackReplyError("Thanks!")).toBeNull();
    expect(feedbackReplyError("x".repeat(FEEDBACK_MAX_LENGTH))).toBeNull();
    expect(feedbackReplyError("x".repeat(FEEDBACK_MAX_LENGTH + 1))).toMatch(/2000/);
  });
  it("allows optional reasons up to 1000 chars", () => {
    expect(feedbackReasonError("")).toBeNull();
    expect(feedbackReasonError("x".repeat(FEEDBACK_REASON_MAX_LENGTH))).toBeNull();
    expect(feedbackReasonError("x".repeat(FEEDBACK_REASON_MAX_LENGTH + 1))).toMatch(/1000/);
  });
});

describe("buildFeedbackContext", () => {
  const env = {
    path: "/pipeline",
    search: "?tab=board",
    title: "Pipeline",
    width: 1439.6,
    height: 900,
    dark: true,
    userAgent: "UA",
    brandSlug: "slug",
    appVersion: "abc1234",
    now: new Date("2026-11-11T10:00:00Z"),
    senderName: "Jamal Brown",
  };
  it("keeps what an admin needs to reproduce the view", () => {
    expect(buildFeedbackContext(env)).toEqual({
      path: "/pipeline",
      search: "?tab=board",
      title: "Pipeline",
      viewport: { width: 1440, height: 900 },
      theme: "dark",
      userAgent: "UA",
      brand: "slug",
      appVersion: "abc1234",
      clientTime: "2026-11-11T10:00:00.000Z",
      senderName: "Jamal Brown",
    });
  });
  it("reports light when the page isn't dark", () => {
    expect(buildFeedbackContext({ ...env, dark: false }).theme).toBe("light");
  });
});

describe("reportFromRow", () => {
  const row = {
    id: "r1",
    message: "Wider columns",
    person_id: "4",
    context: { senderName: "Jamal Brown", path: "/pipeline" },
    screenshot_path: "w1/r1.jpg",
    status: "planned",
    outcome_reason: "Slated for next release",
    outcome_by: "800",
    outcome_at: "2026-11-12T10:00:00Z",
    needs_admin_reply: true,
    last_reply_at: "2026-11-12T11:00:00Z",
    created_at: "2026-11-11T10:00:00Z",
    feedback_replies: [
      {
        id: "m2",
        feedback_id: "r1",
        author_id: "4",
        author_name: "Jamal Brown",
        is_admin: false,
        body: "Sounds great!",
        created_at: "2026-11-12T11:00:00Z",
      },
      {
        id: "m1",
        feedback_id: "r1",
        author_id: "800",
        author_name: "Admin Tester",
        is_admin: true,
        body: "We'll widen them.",
        created_at: "2026-11-12T10:05:00Z",
      },
    ],
  };
  it("maps the row, outcome metadata, and chronologically sorted replies", () => {
    const out = reportFromRow(row);
    expect(out).toMatchObject({
      id: "r1",
      senderId: "4",
      senderName: "Jamal Brown",
      screenshotPath: "w1/r1.jpg",
      status: "planned",
      outcomeReason: "Slated for next release",
      outcomeBy: "800",
      needsAdminReply: true,
      createdAt: "2026-11-11T10:00:00Z",
    });
    expect(out.replies.map((m) => m.id)).toEqual(["m1", "m2"]);
    expect(out.replies[0].isAdmin).toBe(true);
    expect(out.replies[1].isAdmin).toBe(false);
  });
  it("copes with a missing or odd context and status", () => {
    const r = reportFromRow({
      ...row,
      context: null,
      status: "weird",
      person_id: null,
      outcome_reason: "   ",
      feedback_replies: null,
    });
    expect(r.senderName).toBe("Unknown");
    expect(r.context).toEqual({});
    expect(r.status).toBe("new");
    expect(r.outcomeReason).toBeNull();
    expect(r.replies).toEqual([]);
    expect(r.senderId).toBeNull();
    expect(reportFromRow({ ...row, context: [1] }).context).toEqual({});
  });
});

describe("status, outcomes, filters and order", () => {
  it("toggles between new and done", () => {
    expect(nextStatus("new")).toBe("done");
    expect(nextStatus("done")).toBe("new");
  });
  it("parses all five statuses and produces clear labels and notification headlines", () => {
    expect(parseFeedbackStatus("planned")).toBe("planned");
    expect(parseFeedbackStatus("implemented")).toBe("implemented");
    expect(parseFeedbackStatus("not_doing")).toBe("not_doing");
    expect(parseFeedbackStatus("done")).toBe("done");
    expect(parseFeedbackStatus("unknown")).toBe("new");
    expect(feedbackStatusLabel("not_doing")).toBe("Not doing");
    expect(feedbackOutcomeNotificationTitle("planned")).toMatch(/decided to implement/);
    expect(feedbackOutcomeNotificationTitle("not_doing")).toMatch(/decided not to do it/);
  });
  it("filters by status and needs_reply", () => {
    const items = [
      { id: "a", status: "new", needsAdminReply: false } as FeedbackReport,
      { id: "b", status: "planned", needsAdminReply: true } as FeedbackReport,
      { id: "c", status: "not_doing", needsAdminReply: false } as FeedbackReport,
    ];
    expect(filterFeedbackReports(items, "all").map((r) => r.id)).toEqual(["a", "b", "c"]);
    expect(filterFeedbackReports(items, "needs_reply").map((r) => r.id)).toEqual(["b"]);
    expect(filterFeedbackReports(items, "planned").map((r) => r.id)).toEqual(["b"]);
    expect(filterFeedbackReports(items, "not_doing").map((r) => r.id)).toEqual(["c"]);
  });
  it("lists newestFirst by createdAt and inboxOrder with needsAdminReply first", () => {
    const mk = (
      id: string,
      createdAt: string,
      over: Partial<FeedbackReport> = {},
    ): FeedbackReport =>
      ({
        id,
        createdAt,
        lastReplyAt: null,
        needsAdminReply: false,
        ...over,
      }) as FeedbackReport;
    const sorted = newestFirst([mk("a", "2026-01-01T00:00:00Z"), mk("b", "2026-03-01T00:00:00Z")]);
    expect(sorted.map((r) => r.id)).toEqual(["b", "a"]);

    const inbox = inboxOrder([
      mk("newest", "2026-03-01T00:00:00Z"),
      mk("needs", "2026-01-01T00:00:00Z", { needsAdminReply: true }),
      mk("active", "2026-02-01T00:00:00Z", { lastReplyAt: "2026-04-01T00:00:00Z" }),
    ]);
    expect(inbox.map((r) => r.id)).toEqual(["needs", "active", "newest"]);
  });
});

describe("fitImage", () => {
  const blob = (size: number) => new Blob([new Uint8Array(size)]);
  it("takes the first encoding that fits", async () => {
    const tried: [number, number][] = [];
    const out = await fitImage(async (scale, quality) => {
      tried.push([scale, quality]);
      return blob(quality > 0.7 ? 500 : 100);
    }, 200);
    expect(out?.size).toBe(100);
    expect(tried).toEqual([
      [1, ENCODE_STEPS[0].quality],
      [1, ENCODE_STEPS[1].quality],
    ]);
  });
  it("shrinks the scale when quality alone isn't enough", async () => {
    const out = await fitImage(async (scale) => blob(scale < 0.6 ? 100 : 500), 200);
    expect(out?.size).toBe(100);
  });
  it("gives up (null) when nothing fits or the browser can't encode", async () => {
    expect(await fitImage(async () => blob(500), 200)).toBeNull();
    expect(await fitImage(async () => null, 200)).toBeNull();
  });
});

describe("pageLabel", () => {
  it("names the section and never a person, chat or event", () => {
    expect(pageLabel("/")).toBe("Home");
    expect(pageLabel("/pipeline")).toBe("Pipeline");
    expect(pageLabel("/people")).toBe("People");
    expect(pageLabel("/people/12")).toBe("People / detail");
    expect(pageLabel("/chats/c-9?m=abc")).toBe("Chats / detail");
    expect(pageLabel("/events/e1")).toBe("Events / detail");
  });
  it("keeps the static subpages", () => {
    expect(pageLabel("/settings/feedback")).toBe("Settings / Feedback");
    expect(pageLabel("/settings/team")).toBe("Settings / Team");
    expect(pageLabel("/library/talks")).toBe("Library / Talks");
    expect(pageLabel("/library/item/abc")).toBe("Library / Item");
    expect(pageLabel("/library/some-channel")).toBe("Library / detail");
  });
});

describe("safeSearch", () => {
  it("keeps filters and drops what was typed", () => {
    expect(safeSearch("")).toBe("");
    expect(safeSearch("?tab=board")).toBe("?tab=board");
    expect(safeSearch("?q=Anita%20Patel&sort=name")).toBe("?q=hidden&sort=name");
    expect(safeSearch("?name=Ty")).toBe("?name=hidden");
  });
});
