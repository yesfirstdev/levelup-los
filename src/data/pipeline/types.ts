/**
 * Recruiting pipeline: the tables the browser store keeps (one array per
 * future database table) and the shapes the hooks return.
 *
 * Model (docs/plans/messaging-and-backend-plan-2026-10-12.md, "Pipeline and
 * conversions"):
 *  - Four fixed milestones (MILESTONES). Nobody renames, removes or reorders
 *    them; they are not rows anywhere, just codes.
 *  - Steps between milestones are rows owned by a leader (`PipelineStep`).
 *    A step belongs to the band of the milestone before it. Everyone sees the
 *    steps of their whole sponsor chain (inheritance), can hide inherited ones
 *    for their own team (`StepHide`) and add their own.
 *  - A card per prospect on the board (`PipelineCard`); the column is a
 *    milestone code or a step id.
 *  - Every move is recorded (`PipelineMove`) and is the source of truth for
 *    activity ("happened this month") and conversions.
 */
import type { ContactRating } from "../rating";
import type { CheckInMonths } from "./checkIns";

export type MilestoneCode = "contact" | "first_meeting" | "first_plan" | "registered";

/** The four milestones, in order. */
export const MILESTONES: readonly MilestoneCode[] = [
  "contact",
  "first_meeting",
  "first_plan",
  "registered",
];

/**
 * Bands that can hold leader steps before the last milestone (the funnel, the "inside your steps"
 * breakdown and the steps editor's first three sections are about these).
 */
export type StepBand = Exclude<MilestoneCode, "registered">;
export const STEP_BANDS: readonly StepBand[] = ["contact", "first_meeting", "first_plan"];

/**
 * Every band a step can be in on the recruiting board: the three above, and "registered": the steps
 * AFTER the Registered milestone (a leader's own post-registration milestones: "Activated", ...).
 * Only registered people have cards in them. The customer board has no such band.
 */
export type RecruitingStepBand = MilestoneCode;
export const RECRUITING_STEP_BANDS: readonly RecruitingStepBand[] = [...STEP_BANDS, "registered"];
/** The band of the steps after Registered. */
export const POST_REGISTRATION_BAND = "registered" satisfies RecruitingStepBand;

export const MILESTONE_LABEL: Record<MilestoneCode, string> = {
  contact: "Contact made",
  first_meeting: "First meeting",
  first_plan: "First plan",
  registered: "Registered",
};

/** The fixed start and outcome columns (the customer board's, with the same ids). */
export const NOT_CONTACTED = "not_contacted";
export const REVISIT = "revisit";
export const NOT_NOW = "not_now";
export const NOT_INTERESTED = "not_interested";
export const DO_NOT_CONTACT = "do_not_contact";
export const MAX_REVISIT_NOTE = 500;
export type RevisitOutcomeColumn = typeof NOT_NOW | typeof REFERRAL_SOURCE | typeof NOT_INTERESTED;
export interface MoveRevisitOptions {
  revisitAt?: string | null;
  revisitNote?: string | null;
}
/**
 * Not a fit or not interested, but passes on names of people who are (see
 * src/data/referrals). An outcome like the other two: it reaches no milestone.
 */
export const REFERRAL_SOURCE = "referral_source";
/** Fixed columns' labels shared by both boards. */
export const REFERRAL_SOURCE_LABEL = "Referral source";
export const REFERRAL_SOURCE_HINT = "Passes on names";

/**
 * Person types: what a person whose stored class is "prospect" is to the team
 * right now. Derived from their card (never stored); `personKind` in ./rules.
 * A Contact becomes a Prospect at First meeting; a Filtered one is out.
 */
export type PersonType = "contact" | "prospect" | "filtered";
/** In the order a person moves through them, then out. */
export const PERSON_TYPES: readonly PersonType[] = ["contact", "prospect", "filtered"];
export const PERSON_TYPE_LABEL: Record<PersonType, string> = {
  contact: "Contact",
  prospect: "Prospect",
  filtered: "Filtered",
};
/**
 * The tag a person of any class can carry (typed by hand, or derived from a
 * card sitting in a Referral source column). Matched trimmed and ignoring case.
 */
export const REFERRAL_SOURCE_TAG = "Referral source";

/** Board bands: the start column, the four milestones, the outcomes. */
export type RecruitingBand = "start" | MilestoneCode | "out";

export const FIXED_RECRUITING_COLUMNS = [
  { id: NOT_CONTACTED, band: "start", label: "Not contacted yet", hint: "Haven't reached out" },
  { id: REVISIT, band: "start", label: "Ready to revisit", hint: "Due to follow up" },
  { id: NOT_NOW, band: "out", label: "Not now", hint: "Revisit on a date" },
  { id: REFERRAL_SOURCE, band: "out", label: REFERRAL_SOURCE_LABEL, hint: REFERRAL_SOURCE_HINT },
  { id: NOT_INTERESTED, band: "out", label: "Not interested", hint: "Revisit in a year" },
  { id: DO_NOT_CONTACT, band: "out", label: "Do not contact", hint: "Hidden from reminders" },
] as const satisfies readonly { id: string; band: RecruitingBand; label: string; hint: string }[];

export const RECRUITING_BAND_LABEL: Record<RecruitingBand, string> = {
  start: "Start",
  contact: "Contact made",
  first_meeting: "First meeting",
  first_plan: "First plan",
  registered: "Registered",
  out: "Not now",
};

/** Column header label (with the team's own name for it). */
export const MILESTONE_COLUMN_LABEL: Record<MilestoneCode, string> = {
  contact: "Contact made",
  first_meeting: "First meeting (MG1)",
  first_plan: "First plan (Info 1)",
  registered: "Registered",
};

/**
 * `pipeline_steps` (and `customer_steps` on the customer board): a
 * leader-defined step between two milestones.
 */
export interface PipelineStep<B extends string = RecruitingStepBand> {
  id: string;
  /** The leader who defined it; their whole downline inherits it. */
  ownerId: string;
  band: B;
  label: string;
  /** Order among the owner's own steps in this band (ascending). */
  position: number;
  createdAt: string;
}

/** `pipeline_step_hides`: `personId` hides an inherited step for their team. */
export interface StepHide {
  personId: string;
  stepId: string;
  createdAt: string;
}

/** `pipeline_cards`: one per contact on the recruiting board, or registered person after Registered. */
export interface PipelineCard {
  personId: string;
  /** A milestone code or a step id (a registered person's: "registered" or a step after it). */
  column: string;
  /** When the card entered its current column (ISO timestamp). */
  enteredAt: string;
  /** Hot / Warm / Cold, or not rated (src/data/rating.ts). */
  rating: ContactRating | null;
  /** Where you met ("Gym", "Referral"). */
  source: string | null;
  /** Taken off the board (not now / said no). The person stays what they are. */
  droppedAt: string | null;
  /** Optional revisit date ("YYYY-MM-DD") when parked in `not_now`, `referral_source`, or `not_interested`. */
  revisitAt?: string | null;
  /** Optional revisit context note (<= 500 chars) when parked in `not_now`, `referral_source`, or `not_interested`. */
  revisitNote?: string | null;
  updatedAt: string;
}

/**
 * `pipeline_moves`: every move. `personId` is kept after the person is
 * deleted (the activity still happened), so it is a plain id, not a link.
 */
export interface PipelineMove {
  id: string;
  personId: string;
  /** Whose contact it was when it moved (their owner/sponsor). */
  ownerId: string;
  /** Column before the move; null when the card was created. */
  from: string | null;
  to: string;
  /**
   * The band of `to` (also the fallback when `to` is deleted): a milestone,
   * or "start" / "out" for the fixed columns, which reach nothing.
   */
  milestone: RecruitingBand;
  movedAt: string;
  movedBy: string;
}

/** Milestone-to-milestone conversion targets, whole percents. */
export interface ConversionTargets {
  contactToMeeting: number;
  meetingToPlan: number;
  planToRegistered: number;
}

/** Customer pipeline milestone-to-milestone conversion targets, whole percents. */
export interface CustomerConversionTargets {
  contactToMeeting: number;
  meetingToSale: number;
  saleToDitto: number;
}

/** Per-step conversion target overrides (keyed by column/step id, whole percents 1..100). */
export type StepTargets = Record<string, number>;

/**
 * `pipeline_team_settings`: a person's goals and prospect check-in intervals
 * for their team (null = inherit from the nearest upline who set them).
 */
export interface TeamSetting {
  personId: string;
  mg1Goal: number | null;
  customerMeetingGoal?: number | null;
  /** Own-only personal monthly recruiting meetings goal (never inherited). */
  personalMg1Goal?: number | null;
  /** Own-only personal monthly customer meetings goal (never inherited). */
  personalCustomerMeetingGoal?: number | null;
  targets: ConversionTargets | null;
  /** Customer pipeline milestone conversion targets (null = inherit from upline). */
  customerTargets?: CustomerConversionTargets | null;
  /** Optional per-step conversion target overrides (merged down sponsor chain). */
  stepTargets?: StepTargets | null;
  /** The four check-in intervals, all set or all null (never mixed). Rows saved before they existed have none. */
  checkIns?: CheckInMonths | null;
  updatedAt: string;
}

/** `stat_shares`: `ownerId` lets `viewerId` see their per-person numbers. */
export interface StatShare {
  id: string;
  ownerId: string;
  viewerId: string;
  createdAt: string;
}

export type StatRequestStatus = "pending" | "approved" | "declined";

/** `stat_requests`: `requesterId` asks to see `ownerId`'s numbers. */
export interface StatRequest {
  id: string;
  requesterId: string;
  ownerId: string;
  status: StatRequestStatus;
  createdAt: string;
  decidedAt: string | null;
}

/** Every pipeline table, as the browser store keeps it. */
export interface PipelineData {
  steps: PipelineStep[];
  hides: StepHide[];
  cards: PipelineCard[];
  moves: PipelineMove[];
  settings: TeamSetting[];
  shares: StatShare[];
  requests: StatRequest[];
}

export const DEFAULT_MG1_GOAL = 80;
export const DEFAULT_PERSONAL_MG1_GOAL = 12;
export const DEFAULT_CUSTOMER_MEETING_GOAL = 12;
export const DEFAULT_PERSONAL_CUSTOMER_MEETING_GOAL = 6;
export const DEFAULT_TARGETS: ConversionTargets = {
  contactToMeeting: 30,
  meetingToPlan: 45,
  planToRegistered: 30,
};
export const DEFAULT_CUSTOMER_TARGETS: CustomerConversionTargets = {
  contactToMeeting: 40,
  meetingToSale: 50,
  saleToDitto: 40,
};
/** Days without movement or contact before a card is flagged. */
export const STALE_DAYS = 14;
/** Fewer people than this at a step shows "–" instead of a rate. */
export const MIN_SAMPLE = 10;

/** One column of the board as a given person sees it. */
export interface PipelineColumn<B extends string = RecruitingBand> {
  id: string;
  band: B;
  /** "fixed": a start or outcome column ("Not contacted yet", "Do not contact"). */
  kind: "milestone" | "step" | "fixed";
  label: string;
  /** Fixed columns: a short line under the name ("From your list"). */
  hint?: string;
  /** Steps: the leader who defined it. */
  ownerId?: string;
  /** Steps: their first name ("Maria"), "You" for your own (filled by the hooks). */
  ownerName?: string;
}

export type TransitionKey = keyof ConversionTargets;

export const TRANSITIONS: { key: TransitionKey; from: MilestoneCode; to: MilestoneCode }[] = [
  { key: "contactToMeeting", from: "contact", to: "first_meeting" },
  { key: "meetingToPlan", from: "first_meeting", to: "first_plan" },
  { key: "planToRegistered", from: "first_plan", to: "registered" },
];

export type RateTone = "good" | "warn" | "bad";

/** Whose board: everyone you see, your own contacts, a downline person's team/own, or a leader's team. */
export type PipelineScope =
  "team" | "mine" | `person:${string}` | `person:${string}:mine` | `leader:${string}`;

// ---------------------------------------------------------------------------
// Board layouts (the recruiting board, and the customer board in
// src/data/customerPipeline): the same board UI and rules, different bands.
// ---------------------------------------------------------------------------

export type BoardKind = "recruiting" | "customer";

/** One band of a board, in board order. */
export interface BoardBandDef<B extends string = string> {
  id: B;
  /**
   * "milestone": a fixed milestone column plus the leader steps after it.
   * "start" / "outcome": fixed columns before the first milestone or after
   * the last ("Not contacted yet", "Do not contact").
   */
  kind: "start" | "milestone" | "outcome";
  label: string;
}

/** A fixed start or outcome column. */
export interface FixedColumnDef<B extends string = string> {
  id: string;
  band: B;
  label: string;
  hint: string;
}

export interface BoardDef<B extends string = MilestoneCode> {
  kind: BoardKind;
  /** Every band, in board order. */
  bands: readonly BoardBandDef<B>[];
  /** The milestones, in order (what counts as "reached"). */
  milestones: readonly B[];
  /** Bands that can hold leader steps. */
  stepBands: readonly B[];
  /** Column header of each milestone. */
  milestoneColumnLabel: Partial<Record<B, string>>;
  /** Start and outcome columns. */
  fixed: readonly FixedColumnDef<B>[];
  /** Names a step can't take (milestones and fixed columns). */
  reserved: readonly string[];
}

/**
 * The recruiting board: "Not contacted yet", four milestones with steps after
 * the first three, then "Referral source", "Not interested" and "Do not
 * contact" (as on the customer board).
 */
export const RECRUITING_BOARD: BoardDef<RecruitingBand> = {
  kind: "recruiting",
  bands: [
    { id: "start", kind: "start", label: RECRUITING_BAND_LABEL.start },
    ...MILESTONES.map((m) => ({ id: m, kind: "milestone" as const, label: MILESTONE_LABEL[m] })),
    { id: "out", kind: "outcome", label: RECRUITING_BAND_LABEL.out },
  ],
  milestones: MILESTONES,
  stepBands: RECRUITING_STEP_BANDS,
  milestoneColumnLabel: MILESTONE_COLUMN_LABEL,
  fixed: FIXED_RECRUITING_COLUMNS,
  reserved: [...Object.values(MILESTONE_LABEL), ...FIXED_RECRUITING_COLUMNS.map((c) => c.label)],
};
