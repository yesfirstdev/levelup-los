/**
 * Pure rules for the AI agents card: who sees it, how an audit row reads, how a connection's
 * dates read. Nothing here touches the network or the stores (`./api.ts` and the card do).
 */
import type { DataSource } from "@/lib/config";
import type { AgentAccess } from "./text";

/** What `my_agent_access()` answers (migration 20261105000100_agent_connector). */
export interface AgentAccessInfo {
  allowed: boolean;
  /** `no_person`, `not_registered` or `switched_off` when `allowed` is false. */
  reason: string | null;
  /** True when the team's switch is on (no stored switch counts as on). */
  switchOn: boolean;
  /** True when only the app-admin preview allows it (a switch stored as off). */
  preview: boolean;
}

/**
 * Does the Settings page show the AI agents card? Only with the hosted data source (the browser
 * demo has no connector), only when the database says this person may use it (the team's
 * switch is on, or an app admin previews it, and the person is registered) and only when the
 * feature is on for this viewer in the app (`featureOnFor`: a leader or deputy who is also an
 * app admin follows the team's switch). While the answer is unknown (loading, or the call
 * failed) nothing shows, not even a placeholder.
 */
export function agentCardVisible(
  source: DataSource,
  access: AgentAccessInfo | null,
  featureOn: boolean,
): boolean {
  return source === "supabase" && featureOn && access?.allowed === true;
}

/** The `my_agent_access()` jsonb as the app reads it; anything unexpected means "not allowed". */
export function parseAgentAccess(raw: unknown): AgentAccessInfo {
  const o = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  return {
    allowed: o.allowed === true,
    reason: typeof o.reason === "string" ? o.reason : null,
    switchOn: o.switch_on === true,
    preview: o.preview === true,
  };
}

export const ACCESS_LABEL: Record<AgentAccess, string> = {
  read: "Read only",
  write: "Read & change",
  delete: "Read, change & delete",
};

/** The tool names an agent can call (supabase/functions/agent/tools.ts), in plain words. */
const TOOL_LABEL: Record<string, string> = {
  whoami: "Checked who it is connected as",
  list_prospects: "Listed prospects",
  list_archived_contacts: "Listed archived contacts",
  add_prospect: "Added a prospect",
  update_prospect: "Changed a prospect",
  archive_contact: "Archived a contact",
  delete_contact: "Removed a contact",
  restore_contact: "Restored a contact",
  list_upcoming_events: "Listed upcoming events",
  export_events_ics: "Exported events",
  set_event_answer: "Answered an event",
  create_event: "Created an event",
  update_event: "Changed an event",
  delete_event: "Deleted an event",
  list_team: "Listed the team",
  list_customers: "Listed customers",
  get_person: "Looked up a person",
  update_my_profile: "Changed own profile",
  log_learning: "Logged learning",
  list_learning: "Listed learning",
  delete_learning: "Deleted a learning entry",
  list_cards: "Listed cards",
  get_card: "Looked up a card",
  list_card_tasks: "Listed card tasks",
  add_card_task: "Added a card task",
  update_card_task: "Changed a card task",
  complete_card_task: "Ticked a card task",
  delete_card_task: "Deleted a card task",
  add_card_note: "Added a card note",
  delete_card_note: "Deleted a card note",
  list_pipeline_columns: "Listed pipeline columns",
  move_pipeline_card: "Moved a pipeline card",
  undo_pipeline_move: "Undid a pipeline move",
  list_customer_columns: "Listed customer columns",
  move_customer_card: "Moved a customer card",
  undo_customer_move: "Undid a customer move",
  add_customer: "Added a customer",
  update_customer: "Changed a customer",
  list_sales: "Listed sales",
  log_sale: "Logged a sale",
  update_sale: "Changed a sale",
  delete_sale: "Deleted a sale",
  log_check_in: "Logged a check-in",
  list_check_ins: "Listed check-ins",
  delete_check_in: "Deleted a check-in",
};

/** A short label for a tool; a name that is not known is shown as it is. */
export function toolLabel(tool: string): string {
  return Object.prototype.hasOwnProperty.call(TOOL_LABEL, tool) ? TOOL_LABEL[tool] : tool;
}

/** One `agent_audit` row, reduced to what the card shows (see `AUDIT_COLUMNS` in ./api.ts). */
export interface AuditEntry {
  id: number;
  tool: string;
  result: string;
  at: string;
  /** `arguments ->> name`, `new_values ->> name`, `old_values ->> name`: the name of the person the call was about. */
  argsName: string | null;
  newName: string | null;
  oldName: string | null;
}

/**
 * The person's name for the tools that are about one person, nothing for any other tool: an added
 * prospect by the name that was sent (or stored), a changed/archived/restored one by its stored
 * name (the new one, else the one it had), a looked-up person, check-in, customer or sale by the
 * name the tool recorded, a card tool by its card's person. A refused call about a person the
 * caller cannot see has no name to show.
 */
export function entryPersonName(e: AuditEntry): string | null {
  const clean = (s: string | null) => (s && s.trim() ? s : null);
  if (e.tool === "add_prospect") return clean(e.newName) ?? clean(e.argsName);
  if (
    e.tool === "update_prospect" ||
    e.tool === "update_customer" ||
    e.tool === "archive_contact" ||
    e.tool === "delete_contact" ||
    e.tool === "restore_contact"
  )
    return clean(e.newName) ?? clean(e.oldName);
  if (
    e.tool === "get_person" ||
    e.tool === "add_customer" ||
    e.tool === "log_check_in" ||
    e.tool === "delete_check_in" ||
    e.tool === "log_sale" ||
    e.tool === "update_sale" ||
    e.tool === "delete_sale"
  )
    return clean(e.newName) ?? clean(e.oldName);
  // The card tools record the card's person (new_values, and old_values for a changed/deleted task or move);
  // the listing tools are about many cards and record none.
  if (CARD_PERSON_TOOLS.includes(e.tool)) return clean(e.newName) ?? clean(e.oldName);
  return null;
}

/** The card tools that are about one card: the audit row carries its person's name. */
const CARD_PERSON_TOOLS = [
  "get_card",
  "add_card_task",
  "update_card_task",
  "complete_card_task",
  "delete_card_task",
  "add_card_note",
  "delete_card_note",
  "move_pipeline_card",
  "undo_pipeline_move",
  "move_customer_card",
  "undo_customer_move",
];

/** Quick-duration presets for the time-boxed downline write/delete grant (max 4 hours). */
export const DOWNLINE_GRANT_PRESETS = [
  { minutes: null, label: "Off" },
  { minutes: 15, label: "15 min" },
  { minutes: 60, label: "1 hour" },
  { minutes: 240, label: "4 hours" },
] as const;

/** Whether a connection's temporary downline write/delete grant is currently active. */
export function isDownlineGrantActive(
  until: string | null | undefined,
  now: number = Date.now(),
): boolean {
  if (!until) return false;
  const ms = Date.parse(until);
  return !Number.isNaN(ms) && ms > now;
}

/** Human-readable remaining time for an active downline grant, or null when inactive/expired. */
export function downlineGrantRemaining(
  until: string | null | undefined,
  now: number = Date.now(),
): string | null {
  if (!until) return null;
  const ms = Date.parse(until);
  if (Number.isNaN(ms) || ms <= now) return null;
  const mins = Math.ceil((ms - now) / 60_000);
  if (mins <= 1) return "1 min remaining";
  if (mins < 60) return `${mins} min remaining`;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return m > 0 ? `${h}h ${m}m remaining` : `${h}h remaining`;
}

/** A call the connector or a tool turned down, or one that failed (the connector writes these prefixes). */
export function isRefusal(result: string): boolean {
  return /^(refused|failed)\b/i.test(result.trim());
}

/** "just now", "5 minutes ago", "3 hours ago", "2 days ago", then the date. */
export function relativeTime(iso: string, now: number = Date.now()): string {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "";
  const mins = Math.floor((now - t) / 60_000);
  if (mins < 1) return "just now";
  const unit = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"} ago`;
  if (mins < 60) return unit(mins, "minute");
  const hours = Math.floor(mins / 60);
  if (hours < 24) return unit(hours, "hour");
  const days = Math.floor(hours / 24);
  if (days < 7) return unit(days, "day");
  return shortDate(iso, now);
}

/** "Nov 14", with the year when it is not this year's. */
export function shortDate(iso: string, now: number = Date.now()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const sameYear = d.getFullYear() === new Date(now).getFullYear();
  return d.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    ...(sameYear ? {} : { year: "numeric" }),
  });
}

/** "Nov 14, 3:42 PM" (an activity entry). */
export function dateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}
