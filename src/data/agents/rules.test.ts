import { describe, expect, it } from "vitest";
import {
  ACCESS_LABEL,
  agentCardVisible,
  downlineGrantRemaining,
  entryPersonName,
  isDownlineGrantActive,
  isRefusal,
  parseAgentAccess,
  relativeTime,
  shortDate,
  toolLabel,
  type AgentAccessInfo,
  type AuditEntry,
} from "./rules";

const info = (over: Partial<AgentAccessInfo> = {}): AgentAccessInfo => ({
  allowed: true,
  reason: null,
  switchOn: true,
  preview: false,
  ...over,
});

describe("who sees the AI agents card", () => {
  it("needs the hosted data source", () => {
    expect(agentCardVisible("local", info(), true)).toBe(false);
    expect(agentCardVisible("supabase", info(), true)).toBe(true);
  });

  it("needs the database to allow it (team switch on, or an app admin's preview)", () => {
    expect(agentCardVisible("supabase", info({ switchOn: true, allowed: true }), true)).toBe(true);
    expect(
      agentCardVisible("supabase", info({ switchOn: false, preview: true, allowed: true }), true),
    ).toBe(true);
    for (const reason of ["switched_off", "not_registered", "no_person"]) {
      expect(
        agentCardVisible("supabase", info({ allowed: false, reason, switchOn: false }), true),
      ).toBe(false);
    }
  });

  it("is hidden when the feature is off for the viewer, whatever the database says", () => {
    // a leader who is also an app admin: the server still previews it, the app follows the switch
    const preview = info({ switchOn: false, preview: true, allowed: true });
    expect(agentCardVisible("supabase", preview, false)).toBe(false);
    expect(agentCardVisible("supabase", info(), false)).toBe(false);
    expect(agentCardVisible("supabase", preview, true)).toBe(true);
  });

  it("shows nothing while the answer is unknown", () => {
    expect(agentCardVisible("supabase", null, true)).toBe(false);
  });

  it("reads my_agent_access() and treats anything unexpected as not allowed", () => {
    expect(
      parseAgentAccess({
        allowed: true,
        reason: null,
        message: null,
        switch_on: false,
        preview: true,
      }),
    ).toEqual({ allowed: true, reason: null, switchOn: false, preview: true });
    expect(
      parseAgentAccess({ allowed: false, reason: "not_registered", switch_on: true }).allowed,
    ).toBe(false);
    expect(parseAgentAccess(null).allowed).toBe(false);
    expect(parseAgentAccess({ allowed: "yes" }).allowed).toBe(false);
  });

  it("exposes three clear access labels", () => {
    expect(ACCESS_LABEL).toEqual({
      read: "Read only",
      write: "Read & change",
      delete: "Read, change & delete",
    });
  });
});

describe("activity entries", () => {
  it("names the known tools in plain words and shows unknown ones as they are", () => {
    expect(toolLabel("add_prospect")).toBe("Added a prospect");
    expect(toolLabel("update_prospect")).toBe("Changed a prospect");
    expect(toolLabel("list_prospects")).toBe("Listed prospects");
    expect(toolLabel("list_archived_contacts")).toBe("Listed archived contacts");
    expect(toolLabel("archive_contact")).toBe("Archived a contact");
    expect(toolLabel("delete_contact")).toBe("Removed a contact");
    expect(toolLabel("restore_contact")).toBe("Restored a contact");
    expect(toolLabel("whoami")).toBe("Checked who it is connected as");
    expect(toolLabel("list_upcoming_events")).toBe("Listed upcoming events");
    expect(toolLabel("export_events_ics")).toBe("Exported events");
    expect(toolLabel("set_event_answer")).toBe("Answered an event");
    expect(toolLabel("create_event")).toBe("Created an event");
    expect(toolLabel("update_event")).toBe("Changed an event");
    expect(toolLabel("delete_event")).toBe("Deleted an event");
    expect(toolLabel("list_team")).toBe("Listed the team");
    expect(toolLabel("list_customers")).toBe("Listed customers");
    expect(toolLabel("get_person")).toBe("Looked up a person");
    expect(toolLabel("update_my_profile")).toBe("Changed own profile");
    expect(toolLabel("log_learning")).toBe("Logged learning");
    expect(toolLabel("list_learning")).toBe("Listed learning");
    expect(toolLabel("delete_learning")).toBe("Deleted a learning entry");
    expect(toolLabel("list_cards")).toBe("Listed cards");
    expect(toolLabel("get_card")).toBe("Looked up a card");
    expect(toolLabel("list_card_tasks")).toBe("Listed card tasks");
    expect(toolLabel("add_card_task")).toBe("Added a card task");
    expect(toolLabel("update_card_task")).toBe("Changed a card task");
    expect(toolLabel("complete_card_task")).toBe("Ticked a card task");
    expect(toolLabel("delete_card_task")).toBe("Deleted a card task");
    expect(toolLabel("add_card_note")).toBe("Added a card note");
    expect(toolLabel("delete_card_note")).toBe("Deleted a card note");
    expect(toolLabel("list_pipeline_columns")).toBe("Listed pipeline columns");
    expect(toolLabel("move_pipeline_card")).toBe("Moved a pipeline card");
    expect(toolLabel("undo_pipeline_move")).toBe("Undid a pipeline move");
    expect(toolLabel("list_customer_columns")).toBe("Listed customer columns");
    expect(toolLabel("move_customer_card")).toBe("Moved a customer card");
    expect(toolLabel("undo_customer_move")).toBe("Undid a customer move");
    expect(toolLabel("add_customer")).toBe("Added a customer");
    expect(toolLabel("update_customer")).toBe("Changed a customer");
    expect(toolLabel("list_sales")).toBe("Listed sales");
    expect(toolLabel("log_sale")).toBe("Logged a sale");
    expect(toolLabel("update_sale")).toBe("Changed a sale");
    expect(toolLabel("delete_sale")).toBe("Deleted a sale");
    expect(toolLabel("log_check_in")).toBe("Logged a check-in");
    expect(toolLabel("list_check_ins")).toBe("Listed check-ins");
    expect(toolLabel("delete_check_in")).toBe("Deleted a check-in");
    expect(toolLabel("send_carrier_pigeon")).toBe("send_carrier_pigeon");
    // A name that is an Object.prototype key is not "known".
    expect(toolLabel("constructor")).toBe("constructor");
    expect(toolLabel("toString")).toBe("toString");
  });

  const entry = (over: Partial<AuditEntry>): AuditEntry => ({
    id: 1,
    tool: "add_prospect",
    result: "created x",
    at: "2026-11-14T12:00:00Z",
    argsName: null,
    newName: null,
    oldName: null,
    ...over,
  });

  it("shows a looked-up person's name from the audit row, and nothing for a refused lookup", () => {
    expect(entryPersonName(entry({ tool: "get_person", newName: "Bea Ibo" }))).toBe("Bea Ibo");
    expect(entryPersonName(entry({ tool: "add_customer", newName: "Cora Buyer" }))).toBe(
      "Cora Buyer",
    );
    expect(entryPersonName(entry({ tool: "log_check_in", newName: "Pat Prospect" }))).toBe(
      "Pat Prospect",
    );
    expect(entryPersonName(entry({ tool: "delete_check_in", oldName: "Pat Prospect" }))).toBe(
      "Pat Prospect",
    );
    expect(entryPersonName(entry({ tool: "log_sale", newName: "Cora Buyer" }))).toBe("Cora Buyer");
    expect(entryPersonName(entry({ tool: "delete_sale", oldName: "Cora Buyer" }))).toBe(
      "Cora Buyer",
    );
    expect(entryPersonName(entry({ tool: "get_person", newName: "  " }))).toBeNull();
    // a refused lookup carries no new values; the id it sent is not a name
    expect(entryPersonName(entry({ tool: "get_person", argsName: "agxx" }))).toBeNull();
    expect(entryPersonName(entry({ tool: "log_check_in", argsName: "agxx" }))).toBeNull();
    for (const tool of [
      "list_team",
      "list_customers",
      "list_archived_contacts",
      "create_event",
      "update_event",
      "delete_event",
      "update_my_profile",
      "log_learning",
      "delete_learning",
      "list_pipeline_columns",
      "list_customer_columns",
      "list_sales",
      "list_check_ins",
    ])
      expect(entryPersonName(entry({ tool, newName: "Not Shown" })), tool).toBeNull();
  });

  it("shows a prospect's or customer's name for prospect, archive, restore, and customer updates", () => {
    expect(entryPersonName(entry({ newName: "Zed Added", argsName: "zed" }))).toBe("Zed Added");
    expect(entryPersonName(entry({ argsName: "Sent Name" }))).toBe("Sent Name");
    expect(
      entryPersonName(entry({ tool: "update_prospect", oldName: "Old", newName: "New" })),
    ).toBe("New");
    expect(entryPersonName(entry({ tool: "update_prospect", oldName: "Old" }))).toBe("Old");
    expect(entryPersonName(entry({ tool: "archive_contact", oldName: "Pat" }))).toBe("Pat");
    expect(entryPersonName(entry({ tool: "delete_contact", newName: "Pat" }))).toBe("Pat");
    expect(entryPersonName(entry({ tool: "restore_contact", newName: "Pat" }))).toBe("Pat");
    expect(
      entryPersonName(entry({ tool: "update_customer", oldName: "Cora Old", newName: "Cora New" })),
    ).toBe("Cora New");
    expect(entryPersonName(entry({ tool: "update_customer", oldName: "Cora Old" }))).toBe(
      "Cora Old",
    );
    // A refused change to someone outside the person's view has no name to show.
    expect(entryPersonName(entry({ tool: "update_prospect", argsName: "ignored" }))).toBeNull();
    expect(entryPersonName(entry({ tool: "update_customer", argsName: "ignored" }))).toBeNull();
    expect(entryPersonName(entry({ tool: "list_prospects", newName: "No" }))).toBeNull();
    expect(entryPersonName(entry({ newName: "  ", argsName: null }))).toBeNull();
  });

  it("shows the card's person for the card tools, and nothing for the listing tools", () => {
    for (const tool of [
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
    ])
      expect(entryPersonName(entry({ tool, newName: "Pat Card" })), tool).toBe("Pat Card");
    expect(entryPersonName(entry({ tool: "update_card_task", oldName: "Old Card" }))).toBe(
      "Old Card",
    );
    expect(entryPersonName(entry({ tool: "delete_card_task", oldName: "Old Card" }))).toBe(
      "Old Card",
    );
    // a refused call carries no stored values; the argument it sent is an id, not a name
    expect(entryPersonName(entry({ tool: "add_card_task", argsName: "p1" }))).toBeNull();
    for (const tool of ["list_cards", "list_card_tasks"])
      expect(entryPersonName(entry({ tool, newName: "Not Shown" })), tool).toBeNull();
  });

  it("marks refused and failed calls", () => {
    expect(isRefusal("refused: no such prospect among the visible ones")).toBe(true);
    expect(isRefusal("failed: the request could not be completed")).toBe(true);
    expect(isRefusal("created 123")).toBe(false);
    expect(isRefusal("3 rows")).toBe(false);
    expect(isRefusal("")).toBe(false);
  });
});

describe("downline grant timing", () => {
  const now = Date.parse("2026-12-06T12:00:00Z");

  it("treats null, expired, and invalid timestamps as inactive", () => {
    expect(isDownlineGrantActive(null, now)).toBe(false);
    expect(isDownlineGrantActive(undefined, now)).toBe(false);
    expect(isDownlineGrantActive("bad-date", now)).toBe(false);
    expect(isDownlineGrantActive("2026-12-06T12:00:00Z", now)).toBe(false);
    expect(isDownlineGrantActive("2026-12-06T11:59:59Z", now)).toBe(false);
    expect(isDownlineGrantActive("2026-12-06T12:00:01Z", now)).toBe(true);
  });

  it("formats remaining time concisely", () => {
    expect(downlineGrantRemaining(null, now)).toBeNull();
    expect(downlineGrantRemaining("2026-12-06T12:00:00Z", now)).toBeNull();
    expect(downlineGrantRemaining("2026-12-06T12:00:30Z", now)).toBe("1 min remaining");
    expect(downlineGrantRemaining("2026-12-06T12:15:00Z", now)).toBe("15 min remaining");
    expect(downlineGrantRemaining("2026-12-06T13:00:00Z", now)).toBe("1h remaining");
    expect(downlineGrantRemaining("2026-12-06T15:30:00Z", now)).toBe("3h 30m remaining");
  });
});

describe("dates", () => {
  const now = Date.parse("2026-11-14T18:00:00Z");
  it("reads a time as 'just now', minutes, hours, days, then the date", () => {
    expect(relativeTime("2026-11-14T17:59:40Z", now)).toBe("just now");
    expect(relativeTime("2026-11-14T17:59:00Z", now)).toBe("1 minute ago");
    expect(relativeTime("2026-11-14T17:15:00Z", now)).toBe("45 minutes ago");
    expect(relativeTime("2026-11-14T16:00:00Z", now)).toBe("2 hours ago");
    expect(relativeTime("2026-11-12T17:00:00Z", now)).toBe("2 days ago");
    expect(relativeTime("2026-10-01T12:00:00Z", now)).toBe("Oct 1");
    expect(relativeTime("nonsense", now)).toBe("");
  });

  it("adds the year only when it is not this year", () => {
    expect(shortDate("2026-11-03T12:00:00Z", now)).toBe("Nov 3");
    expect(shortDate("2025-11-03T12:00:00Z", now)).toBe("Nov 3, 2025");
  });
});
