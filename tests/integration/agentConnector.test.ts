/**
 * The agent connector against the local database, through the real function logic: a person pairs an
 * agent in the app (an RPC as that person), the agent redeems the code at /pair and calls tools at
 * /tools/<name>, over a REAL connection logged in as the `agent_connector` role (the pgTAP tests
 * cannot log in as it). Needs the local stack running and seeded; the Edge Function's Deno entry is
 * the only piece not exercised (supabase/functions/agent/index.ts: it just wires these modules).
 *
 * The role is NOLOGIN in the migration (a deployment sets its password outside the repository): the
 * test gives it a throwaway password and takes the login away again afterwards.
 */
import { randomBytes } from "node:crypto";
import { createClient, type SupabaseClient } from "@supabase/supabase-js";
import postgres from "postgres";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { createHandler } from "../../supabase/functions/agent/app.ts";
import { createPostgresDb, type SqlClient } from "../../supabase/functions/agent/pg.ts";

const URL_ = import.meta.env.VITE_SUPABASE_URL as string;
const KEY = import.meta.env.VITE_SUPABASE_ANON_KEY as string;
const ADMIN_DB =
  process.env.SUPABASE_DB_URL ?? "postgresql://postgres:postgres@127.0.0.1:54322/postgres";
const BASE = `${URL_}/functions/v1/agent`;
const PASSWORD = "demo-local";

let admin: postgres.Sql;
let connector: postgres.Sql;
let handle: (r: Request) => Promise<Response>;
let jamal: SupabaseClient;
const addedPeople: string[] = [];

async function login(email: string): Promise<SupabaseClient> {
  const c = createClient(URL_, KEY, {
    auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false },
  });
  const { error } = await c.auth.signInWithPassword({ email, password: PASSWORD });
  if (error) throw error;
  return c;
}

const post = (path: string, body: unknown, key?: string, ip = "198.51.100.20") =>
  handle(
    new Request(`${BASE}${path}`, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-forwarded-for": ip,
        ...(key ? { authorization: `Bearer ${key}` } : {}),
      },
      body: JSON.stringify(body),
    }),
  );
const get = (path: string, key: string) =>
  handle(new Request(`${BASE}${path}`, { headers: { authorization: `Bearer ${key}` } }));

/** Pairing as Jamal in the app, then the agent's /pair: returns its key and connection id. */
async function connect(access: "read" | "write" | "delete", label: string) {
  const { data, error } = await jamal.rpc("create_agent_pairing", { p_access: access });
  expect(error).toBeNull();
  const res = await post("/pair", { code: data.code, label });
  expect(res.status).toBe(201);
  const j = await res.json();
  return { key: j.connection_key as string, id: j.connection.id as string, reply: j };
}

async function count(query: string, ...params: string[]): Promise<number> {
  const rows = await admin.unsafe(query, params);
  return Number(rows[0].n);
}

beforeAll(async () => {
  admin = postgres(ADMIN_DB, { max: 2, prepare: false, onnotice: () => {} });
  const pw = randomBytes(16).toString("hex");
  await admin.unsafe(`alter role agent_connector with login password '${pw}'`);
  const u = new URL(ADMIN_DB);
  u.username = "agent_connector";
  u.password = pw;
  connector = postgres(u.toString(), { max: 3, prepare: false, onnotice: () => {} });
  handle = createHandler({
    db: createPostgresDb(connector as unknown as SqlClient),
    baseUrl: BASE,
    appUrl: "https://crm.example.test",
  });
  await admin.unsafe(
    "insert into public.feature_switches (workspace_id, feature, enabled) values ('w1', 'agents', true) on conflict (workspace_id, feature) do update set enabled = true",
  );
  jamal = await login("jamal@demo.test");
});

afterAll(async () => {
  try {
    for (const id of addedPeople)
      await admin.unsafe("delete from public.people where id = $1", [id]);
    await admin.unsafe("delete from public.agent_audit");
    await admin.unsafe("delete from public.agent_oauth_codes");
    await admin.unsafe("delete from public.agent_connections");
    await admin.unsafe("delete from public.agent_oauth_clients");
    await admin.unsafe("delete from public.agent_pairings");
    await admin.unsafe("delete from public.agent_pair_attempts");
    await admin.unsafe("delete from public.feature_switches where feature = 'agents'");
    await admin.unsafe("alter role agent_connector with nologin password null");
  } finally {
    await connector?.end({ timeout: 5 });
    await admin?.end({ timeout: 5 });
  }
});

describe("the connector role, logged in for real", () => {
  it("is refused every table and every tool function when it does not `set role`", async () => {
    await expect(connector.unsafe("select count(*) from public.people")).rejects.toMatchObject({
      code: "42501",
    });
    await expect(
      connector.unsafe("select count(*) from public.agent_connections"),
    ).rejects.toMatchObject({ code: "42501" });
    await expect(
      connector.unsafe("select count(*) from public.agent_pairings"),
    ).rejects.toMatchObject({ code: "42501" });
    await expect(connector.unsafe("select public.agent_whoami()")).rejects.toMatchObject({
      code: "42501",
    });
    await expect(
      connector.unsafe("select agent_private.access_for(gen_random_uuid())"),
    ).rejects.toMatchObject({ code: "42501" });
    await expect(connector.unsafe("select agent_private.ctx(false)")).rejects.toMatchObject({
      code: "42501",
    });
  });

  it("is a session_user the guard recognises, and the people it acts as are not", async () => {
    const [who] = await connector.unsafe("select session_user as s, current_user as c");
    expect(who).toEqual({ s: "agent_connector", c: "agent_connector" });
    const rows = await connector.begin(async (tx) => {
      await tx.unsafe(
        "select set_config('request.jwt.claims', '{\"role\":\"authenticated\"}', true)",
      );
      await tx.unsafe("set local role authenticated");
      return await tx.unsafe("select session_user as s, current_user as c");
    });
    expect(rows[0]).toEqual({ s: "agent_connector", c: "authenticated" });
  });
});

describe("an ordinary signed-in session", () => {
  it("is refused every agent_ function through the Data API", async () => {
    for (const [fn, args] of [
      ["agent_whoami", {}],
      ["agent_list_prospects", {}],
      ["agent_list_team", {}],
      ["agent_list_customers", {}],
      ["agent_get_person", { p_id: "4" }],
      ["agent_update_my_profile", { p_patch: { phone: "1" } }],
      ["agent_log_learning", { p_kind: "workshop" }],
      ["agent_list_learning", {}],
      ["agent_add_prospect", { p_name: "Sneaky" }],
      ["agent_update_prospect", { p_id: "x", p_patch: { notes: "n" } }],
      ["agent_list_upcoming_events", {}],
      ["agent_export_events_ics", {}],
      ["agent_set_event_answer", { p_event_id: "x", p_answer: "yes" }],
      ["agent_list_cards", {}],
      ["agent_get_card", { p_person_id: "x" }],
      ["agent_list_card_tasks", {}],
      ["agent_add_card_task", { p_person_id: "x", p_title: "Sneaky" }],
      ["agent_update_card_task", { p_task_id: "x", p_patch: { title: "n" } }],
      ["agent_complete_card_task", { p_task_id: "x" }],
      ["agent_add_card_note", { p_person_id: "x", p_body: "Sneaky" }],
      ["agent_list_pipeline_columns", {}],
      ["agent_move_pipeline_card", { p_person_id: "x", p_to_column: "first_meeting" }],
      ["agent_add_customer", { p_full_name: "Sneaky" }],
      ["agent_update_customer", { p_id: "x", p_patch: { notes: "n" } }],
      ["agent_log_check_in", { p_person_id: "x", p_note: "n" }],
      ["agent_list_check_ins", {}],
      ["agent_list_archived_contacts", {}],
      ["agent_archive_contact", { p_id: "x" }],
      ["agent_delete_contact", { p_id: "x" }],
      ["agent_restore_contact", { p_id: "x" }],
      ["agent_create_event", { p_name: "Sneaky", p_date: "2026-12-20" }],
      ["agent_update_event", { p_event_id: "x", p_patch: { notes: "n" } }],
      ["agent_delete_event", { p_event_id: "x" }],
      ["agent_delete_learning", { p_entry_id: "x" }],
      ["agent_delete_card_task", { p_task_id: "x" }],
      ["agent_delete_card_note", { p_note_id: "x" }],
      ["agent_undo_pipeline_move", { p_move_id: "x" }],
      ["agent_list_customer_columns", {}],
      ["agent_move_customer_card", { p_person_id: "x", p_to_column: "contact" }],
      ["agent_undo_customer_move", { p_move_id: "x" }],
      ["agent_list_sales", {}],
      ["agent_log_sale", { p_customer_id: "x", p_product: "Item", p_amount: 10, p_pv: 5 }],
      ["agent_update_sale", { p_sale_id: "x", p_patch: { pv: 1 } }],
      ["agent_delete_sale", { p_sale_id: "x" }],
      ["agent_delete_check_in", { p_check_in_id: "x" }],
    ] as const) {
      const { error } = await jamal.rpc(fn, args);
      expect(error?.code, fn).toBe("42501");
    }
    expect(await count("select count(*)::int as n from public.agent_audit")).toBe(0);
  });

  it("cannot read the key hash or write the new tables directly", async () => {
    await connect("read", "Probe");
    const own = await jamal
      .from("agent_connections")
      .select("id, label, access, revoked_at, downline_write_until");
    expect(own.error).toBeNull();
    expect(own.data).toHaveLength(1);
    expect(own.data![0].downline_write_until).toBeNull();
    expect((await jamal.from("agent_connections").select("key_hash")).error?.code).toBe("42501");
    expect((await jamal.from("agent_connections").select("*")).error?.code).toBe("42501");
    expect((await jamal.from("agent_pairings").select("id")).error?.code).toBe("42501");
    expect(
      (await jamal.from("agent_connections").update({ access: "write" }).eq("id", own.data![0].id))
        .error?.code,
    ).toBe("42501");
    expect(
      (
        await jamal
          .from("agent_connections")
          .update({ downline_write_until: new Date(Date.now() + 60_000).toISOString() })
          .eq("id", own.data![0].id)
      ).error?.code,
    ).toBe("42501");
    await admin.unsafe("delete from public.agent_connections");
  });
});

describe("pairing and the tools", () => {
  it("pairs once, then the agent works as Jamal and no further than he can see", async () => {
    const { data: pairing } = await jamal.rpc("create_agent_pairing", { p_access: "write" });
    expect(pairing.code).toMatch(/^[A-HJ-NP-Z2-9]{4}(-[A-HJ-NP-Z2-9]{4}){3}$/);
    const first = await post("/pair", { code: pairing.code, label: "Test agent" });
    const second = await post("/pair", { code: pairing.code, label: "Again" });
    expect(first.status).toBe(201);
    expect(second.status).toBe(403);
    const reply = await first.json();
    const key = reply.connection_key as string;
    expect(await count("select count(*)::int as n from public.agent_connections")).toBe(1);
    expect(
      await count(
        "select count(*)::int as n from public.agent_connections where key_hash = encode(sha256(convert_to($1, 'utf8')), 'hex')",
        key,
      ),
    ).toBe(1);
    expect(reply.connection).toMatchObject({
      connected_as_person: "Jamal Brown",
      access: "write",
      label: "Test agent",
    });

    // whoami
    const who = await (await post("/tools/whoami", {}, key)).json();
    expect(who.result.person.name).toBe("Jamal Brown");
    expect(who.result.access).toBe("write");

    // the prospects the agent sees are exactly the ones Jamal's own session sees
    const mine = await jamal.from("people").select("id").eq("biz_class", "prospect");
    const seen = (await (await post("/tools/list_prospects", { limit: 200 }, key)).json()).result
      .prospects as { id: string }[];
    expect(seen.map((p) => p.id).sort()).toEqual((mine.data ?? []).map((p) => p.id).sort());

    // one he cannot see: refused, and nothing changes
    const all = await admin.unsafe(
      "select id, notes from public.people where biz_class = 'prospect'",
    );
    const hidden = all.find((p) => !seen.some((s) => s.id === p.id));
    expect(hidden, "the seed has a prospect outside Jamal's view").toBeDefined();
    const refused = await post(
      "/tools/update_prospect",
      { id: hidden!.id, notes: "agent was here" },
      key,
    );
    expect(refused.status).toBe(422);
    const [after] = await admin.unsafe("select notes from public.people where id = $1", [
      hidden!.id,
    ]);
    expect(after.notes).toBe(hidden!.notes);

    // add and change one of his own; counts before and after
    const before = await count(
      "select count(*)::int as n from public.people where biz_class = 'prospect'",
    );
    const added = await (
      await post("/tools/add_prospect", { name: "Integration Prospect", phone: "555-0100" }, key)
    ).json();
    expect(added.ok).toBe(true);
    addedPeople.push(added.result.id);
    expect(
      await count("select count(*)::int as n from public.people where biz_class = 'prospect'"),
    ).toBe(before + 1);
    const [row] = await admin.unsafe(
      "select sponsor_id, biz_class from public.people where id = $1",
      [added.result.id],
    );
    expect(row).toEqual({ sponsor_id: "4", biz_class: "prospect" });
    const upd = await (
      await post(
        "/tools/update_prospect",
        { id: added.result.id, notes: "called", email: "pat@example.com" },
        key,
      )
    ).json();
    expect(upd.result).toMatchObject({ notes: "called", email: "pat@example.com" });
    const bad = await post("/tools/update_prospect", { id: added.result.id, sponsor_id: "1" }, key);
    expect(bad.status).toBe(400);
    expect((await bad.json()).error).toContain("sponsor_id: not a field of update_prospect");

    // events (iCalendar's terms) and the person's own answer
    const until = new Date(Date.now() + 180 * 86_400_000).toISOString().slice(0, 10);
    const list = (await (await post("/tools/list_upcoming_events", { until }, key)).json())
      .result as {
      from: string;
      until: string;
      timezone: string;
      events: {
        id: string;
        uid: string;
        summary: string;
        all_day: boolean;
        last_modified: string;
        my_answer: string | null;
        partstat: string;
      }[];
      series: { series_uid: string; rrule: string; exdates: string[] }[];
    };
    const events = list.events;
    expect(events.length).toBeGreaterThan(0);
    expect(list.timezone).toMatch(/^[A-Za-z_]+\/[A-Za-z_]+/);
    for (const e of events) {
      expect(e.uid).toMatch(/@events\.invalid$/);
      expect(e.summary).toBeTruthy();
      expect(e.last_modified).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
      expect(["ACCEPTED", "DECLINED", "TENTATIVE", "NEEDS-ACTION"]).toContain(e.partstat);
    }
    for (const s of list.series) {
      expect(s.series_uid).toMatch(/@series\.invalid$/);
      expect(s.rrule).toMatch(/^FREQ=(DAILY|WEEKLY|MONTHLY)/);
      expect(Array.isArray(s.exdates)).toBe(true);
    }
    // the same window as a file, and what changed since a far-off time (nothing), and a refused window
    const ics = (await (await post("/tools/export_events_ics", { until }, key)).json())
      .result as string;
    expect(ics).toMatch(/^BEGIN:VCALENDAR\r\nVERSION:2\.0\r\n/);
    expect(ics).toMatch(/END:VCALENDAR\r\n$/);
    expect(ics.match(/BEGIN:VEVENT/g)?.length ?? 0).toBeGreaterThan(0);
    for (const e of events.filter((x) => !("series_uid" in x)))
      expect(ics).toContain(`UID:${e.uid}`);
    const none = (
      await (
        await post("/tools/list_upcoming_events", { changed_since: "2999-01-01T00:00:00Z" }, key)
      ).json()
    ).result as { events: unknown[] };
    expect(none.events).toEqual([]);
    const refusedWindow = await post(
      "/tools/list_upcoming_events",
      { from: "2026-11-10", until: "2026-11-09" },
      key,
    );
    expect(refusedWindow.status).toBe(422);
    expect((await refusedWindow.json()).error).toBe("until must not be before from.");
    const ev = events[0];
    const [seeded] = await admin.unsafe(
      "select desire_to_attend from public.attendances where event_id = $1 and person_id = '4'",
      [ev.id],
    );
    const set = await (
      await post("/tools/set_event_answer", { event_id: ev.id, answer: "maybe" }, key)
    ).json();
    expect(set.result).toMatchObject({ event_id: ev.id, answer: "maybe" });
    expect(
      await count(
        "select count(*)::int as n from public.attendances where event_id = $1 and person_id = '4' and desire_to_attend = 'maybe'",
        ev.id,
      ),
    ).toBe(1);
    // put back what the seed had for that event
    if (seeded)
      await admin.unsafe(
        "update public.attendances set desire_to_attend = $2 where event_id = $1 and person_id = '4'",
        [ev.id, seeded.desire_to_attend],
      );
    else
      await admin.unsafe("delete from public.attendances where event_id = $1 and person_id = '4'", [
        ev.id,
      ]);

    // exactly one audit row per call that reached a tool, and one for the update refused for its
    // arguments (a field outside the whitelist leaves a trace)
    const tools = await admin.unsafe(
      "select tool, result from public.agent_audit where connection_id = $1 order by id",
      [reply.connection.id],
    );
    expect(tools.map((t) => t.tool)).toEqual([
      "whoami",
      "list_prospects",
      "update_prospect",
      "add_prospect",
      "update_prospect",
      "update_prospect",
      "list_upcoming_events",
      "export_events_ics",
      "list_upcoming_events",
      "list_upcoming_events",
      "set_event_answer",
    ]);
    expect(tools[2].result).toMatch(/^refused: no such prospect/);
    expect(tools[5].result).toMatch(/^refused: Invalid arguments: sponsor_id: not a field/);
    // and Jamal reads them through the Data API, the details included
    const mineAudit = await jamal
      .from("agent_audit")
      .select("tool, arguments")
      .eq("tool", "add_prospect");
    expect(mineAudit.data).toHaveLength(1);

    // the key is refused anywhere else
    expect((await handle(new Request(`${BASE}/tools`))).status).toBe(401);
    expect((await get("/tools", key.slice(0, -1) + "x")).status).toBe(401);
    const rest = await fetch(`${URL_}/rest/v1/people?select=id`, {
      headers: { apikey: KEY, authorization: `Bearer ${key}` },
    });
    expect(rest.status).toBeGreaterThanOrEqual(400);
    const authApi = await fetch(`${URL_}/auth/v1/user`, {
      headers: { apikey: KEY, authorization: `Bearer ${key}` },
    });
    expect(authApi.status).toBeGreaterThanOrEqual(400);
  });

  it("lists the team, looks one person up, changes only the own profile and logs learning, as Jamal", async () => {
    const { key, id } = await connect("write", "People agent");
    let calls = 0;
    const bodies: string[] = [];
    const call = async (tool: string, args: unknown) => {
      calls++;
      const res = await post(`/tools/${tool}`, args, key);
      const text = await res.text();
      bodies.push(text);
      return { status: res.status, json: JSON.parse(text) };
    };

    // list_team is exactly Jamal's registered downline, with levels
    const team = (await call("list_team", { limit: 200 })).json.result as {
      total: number;
      team: { id: string; level: number; full_name: string; stage: string }[];
      note?: string;
    };
    const expected = await admin.unsafe(
      `with recursive d (id, level) as (
         select id, 1 from public.people where sponsor_id = '4' and biz_class <> 'customer'
         union
         select p.id, d.level + 1 from public.people p join d on p.sponsor_id = d.id where p.biz_class <> 'customer')
       select d.id, d.level from d join public.people p on p.id = d.id
        where public.effective_biz_class(p.biz_class, p.business_start_date) in ('apprentice', 'ibo')
        order by 2, 1`,
    );
    expect(team.total).toBe(expected.length);
    expect(
      team.team.map((t) => `${t.id}:${t.level}`).sort(),
      "the agent's team is Jamal's downline, level by level",
    ).toEqual(expected.map((r) => `${r.id}:${r.level}`).sort());
    expect(team.team.every((t) => t.id !== "4" && ["apprentice", "ibo"].includes(t.stage))).toBe(
      true,
    );
    if (expected.length === 0)
      expect(team.note).toBe("You have no registered team members under you yet.");
    const mine = await call("list_customers", {});
    const customers = mine.json.result as { total: number; customers: { owner_id: string }[] };
    expect(customers.customers.every((c) => c.owner_id === "4")).toBe(true);

    // get_person: himself, a person of his team, and one he cannot see
    const self = (await call("get_person", { id: "4" })).json.result;
    expect(self).toMatchObject({ id: "4", kind: "self", full_name: "Jamal Brown" });
    if (team.team.length) {
      const first = team.team[0];
      const one = (await call("get_person", { id: first.id })).json.result;
      expect(one).toMatchObject({ id: first.id, kind: "team", level: first.level });
    }
    const visible = new Set<string>(["4", ...team.team.map((t) => t.id)]);
    const seenIds = [...visible];
    const [stranger] = await admin.unsafe(
      `select id from public.people where biz_class in ('apprentice', 'ibo') and id not in (${seenIds
        .map((_, i) => `$${i + 1}`)
        .join(", ")}) limit 1`,
      seenIds,
    );
    expect(stranger, "the seed has a registered person outside Jamal's view").toBeDefined();
    const hidden = await call("get_person", { id: stranger.id });
    expect(hidden.status).toBe(422);
    expect(hidden.json.error).toBe("No such person among the people you can see.");
    const nobody = await call("get_person", { id: "no-such-id" });
    expect(nobody.json.error).toBe(hidden.json.error);

    // update_my_profile: the allowed fields change, nothing else does
    const [before] = await admin.unsafe(
      "select name, phone, email, location, biz_class, sponsor_id, business_start_date, ibo_number, ltd_number, tags, stage_history from public.people where id = '4'",
    );
    const upd = await call("update_my_profile", { phone: "404-555-0199", location: "Decatur, GA" });
    expect(upd.status).toBe(200);
    expect(upd.json.result).toMatchObject({
      id: "4",
      full_name: "Jamal Brown",
      phone: "404-555-0199",
      location: "Decatur, GA",
    });
    const [after] = await admin.unsafe(
      "select name, phone, email, location, biz_class, sponsor_id, business_start_date, ibo_number, ltd_number, tags, stage_history from public.people where id = '4'",
    );
    expect({ ...after, phone: before.phone, location: before.location }).toEqual(before);
    expect(after.phone).toBe("404-555-0199");
    for (const field of ["biz_class", "sponsor_id", "ibo_number", "business_start_date"]) {
      const refused = await call("update_my_profile", { [field]: "x" });
      expect(refused.status, field).toBe(400);
      expect(refused.json.error, field).toContain(`${field}: not a field of update_my_profile`);
    }
    const [still] = await admin.unsafe(
      "select name, phone, email, location, biz_class, sponsor_id, business_start_date, ibo_number, ltd_number, tags, stage_history from public.people where id = '4'",
    );
    expect(still).toEqual(after);
    await admin.unsafe("update public.people set phone = $1, location = $2 where id = '4'", [
      before.phone,
      before.location,
    ]);

    // log_learning then list_learning, counts before and after
    const learningBefore = await count(
      "select count(*)::int as n from public.learning where person_id = '4'",
    );
    const logged = await call("log_learning", {
      kind: "podcast",
      title: "Integration show",
      amount: 25,
      unit: "minutes",
    });
    expect(logged.status).toBe(200);
    const entry = logged.json.result as { id: string };
    expect(logged.json.result).toMatchObject({
      kind: "podcast",
      title: "Integration show",
      amount: 25,
      unit: "minutes",
    });
    expect(
      await count("select count(*)::int as n from public.learning where person_id = '4'"),
    ).toBe(learningBefore + 1);
    const refusedUnit = await call("log_learning", { kind: "workshop", unit: "minutes" });
    expect(refusedUnit.status).toBe(422);
    expect(refusedUnit.json.error).toBe("a workshop takes no unit. Nothing was logged.");
    expect(
      await count("select count(*)::int as n from public.learning where person_id = '4'"),
    ).toBe(learningBefore + 1);
    const listed = (await call("list_learning", {})).json.result as {
      entries: { id: string }[];
      totals: { kind: string; unit: string; entries: number; amount: number }[];
    };
    expect(listed.entries.map((e) => e.id)).toContain(entry.id);
    expect(
      listed.totals.find((x) => x.kind === "podcast" && x.unit === "minutes")?.amount,
    ).toBeGreaterThanOrEqual(25);
    await admin.unsafe("delete from public.learning where id = $1", [entry.id]);

    // the numbers never leave
    const numbers = await admin.unsafe(
      "select ibo_number, ltd_number from public.people where ibo_number is not null or ltd_number is not null",
    );
    const text = bodies.join("\n");
    for (const n of numbers)
      for (const v of [n.ibo_number, n.ltd_number].filter(Boolean))
        expect(text, `no ${v} in any answer`).not.toContain(v as string);

    // one audit row per call
    expect(
      await count("select count(*)::int as n from public.agent_audit where connection_id = $1", id),
    ).toBe(calls);
  });

  it("refuses writes on a read connection, and records the refusal", async () => {
    const { key, id } = await connect("read", "Reader");
    expect((await post("/tools/list_prospects", {}, key)).status).toBe(200);
    const before = await count("select count(*)::int as n from public.people");
    const res = await post("/tools/add_prospect", { name: "Nope" }, key);
    expect(res.status).toBe(403);
    expect((await post("/tools/update_my_profile", { phone: "1" }, key)).status).toBe(403);
    expect((await post("/tools/log_learning", { kind: "workshop" }, key)).status).toBe(403);
    expect((await post("/tools/list_team", {}, key)).status).toBe(200);
    expect(await count("select count(*)::int as n from public.people")).toBe(before);
    const rows = await admin.unsafe(
      "select result from public.agent_audit where connection_id = $1 order by id",
      [id],
    );
    expect(rows).toHaveLength(5);
    expect(rows[0].result).toMatch(/ rows$/);
    expect(rows[1].result).toBe("refused: read-only connection");
    expect(rows[2].result).toBe("refused: read-only connection");
    expect(rows[3].result).toBe("refused: read-only connection");
    expect(rows[4].result).toMatch(/ rows$/);
  });

  it("adds, lists, ticks and notes card tasks as Jamal, on his own prospect, and a read connection only reads", async () => {
    const { key, id } = await connect("write", "Card agent");
    const added = await (
      await post("/tools/add_prospect", { name: "Card Integration Prospect" }, key)
    ).json();
    addedPeople.push(added.result.id);
    const cards = () =>
      count(
        "select count(*)::int as n from public.card_tasks where person_id = $1",
        added.result.id,
      );
    const notes = () =>
      count(
        "select count(*)::int as n from public.card_notes where person_id = $1",
        added.result.id,
      );
    expect(await cards()).toBe(0);

    // one read tool and one write tool, counts before and after
    const task = await (
      await post(
        "/tools/add_card_task",
        {
          person_id: added.result.id,
          title: "Text to confirm",
          due_date: "2026-11-19",
          due_time: "09:00",
        },
        key,
      )
    ).json();
    expect(task.ok).toBe(true);
    expect(await cards()).toBe(1);
    expect(task.result.task).toMatchObject({
      summary: "Text to confirm",
      status: "NEEDS-ACTION",
      due: "2026-11-19T09:00:00",
    });
    expect(typeof task.result.task.timezone).toBe("string");
    expect(task.result).toMatchObject({
      tasks_total: 1,
      tasks_done: 0,
      next_due: "2026-11-19T09:00:00",
    });

    const listed = (
      await (
        await post("/tools/list_card_tasks", { person_id: added.result.id, status: "all" }, key)
      ).json()
    ).result;
    expect(listed.total).toBe(1);
    expect(listed.tasks[0].id).toBe(task.result.task.id);

    const ticked = (
      await (await post("/tools/complete_card_task", { task_id: task.result.task.id }, key)).json()
    ).result;
    expect(ticked.task.status).toBe("COMPLETED");
    expect(ticked.tasks_done).toBe(1);
    expect(await cards()).toBe(1);

    const note = await (
      await post(
        "/tools/add_card_note",
        { person_id: added.result.id, body: "Called, will confirm" },
        key,
      )
    ).json();
    expect(note.result.notes_count).toBe(1);
    expect(await notes()).toBe(1);
    const card = (await (await post("/tools/get_card", { person_id: added.result.id }, key)).json())
      .result;
    expect(card.notes).toHaveLength(1);
    expect(card.tasks).toHaveLength(1);
    expect(Object.keys(card)).not.toContain("next_column");

    // refused in words, and nothing changes: a patch key outside the list, a time with no date
    const bad = await post(
      "/tools/update_card_task",
      { task_id: ticked.task.id, done: false },
      key,
    );
    expect(bad.status).toBe(400);
    expect((await bad.json()).error).toContain("done: not a field of update_card_task");
    const noDate = await post(
      "/tools/update_card_task",
      { task_id: ticked.task.id, due_date: null },
      key,
    );
    expect(noDate.status).toBe(422);
    expect(await cards()).toBe(1);

    // Jamal sees the same task through his own session (the Data API and the tools follow one rule)
    const mine = await jamal
      .from("card_tasks")
      .select("id, title, done")
      .eq("person_id", added.result.id);
    expect(mine.data).toEqual([{ id: task.result.task.id, title: "Text to confirm", done: true }]);
    expect(
      (await jamal.from("card_tasks").delete().eq("id", task.result.task.id)).error,
    ).toBeNull();
    expect(await cards()).toBe(0);

    // a read connection reads, and every write tool is refused
    const reader = await connect("read", "Card reader");
    expect((await post("/tools/list_cards", {}, reader.key)).status).toBe(200);
    for (const [name, args] of [
      ["add_card_task", { person_id: added.result.id, title: "No" }],
      ["add_card_note", { person_id: added.result.id, body: "No" }],
      ["complete_card_task", { task_id: "x" }],
      ["update_card_task", { task_id: "x", title: "No" }],
    ] as const)
      expect((await post(`/tools/${name}`, args, reader.key)).status, name).toBe(403);
    expect(await cards()).toBe(0);
    expect(await notes()).toBe(1);

    // one audit row per call; a card tool records the card's person where add_prospect records its prospect
    const rows = await admin.unsafe(
      "select tool, new_values ->> 'name' as name from public.agent_audit where connection_id = $1 order by id",
      [id],
    );
    expect(rows.map((r) => r.tool)).toEqual([
      "add_prospect",
      "add_card_task",
      "list_card_tasks",
      "complete_card_task",
      "add_card_note",
      "get_card",
      "update_card_task",
      "update_card_task",
    ]);
    expect(rows[1].name).toBe("Card Integration Prospect");
    expect(
      await count(
        "select count(*)::int as n from public.agent_audit where connection_id = $1",
        reader.id,
      ),
    ).toBe(5);
  });

  it("is cut off on the next call when the person revokes it, and when the team switches agents off", async () => {
    const { key, id } = await connect("write", "Revocable");
    expect((await post("/tools/whoami", {}, key)).status).toBe(200);

    await admin.unsafe(
      "update public.feature_switches set enabled = false where workspace_id = 'w1' and feature = 'agents'",
    );
    const off = await post("/tools/whoami", {}, key);
    expect(off.status).toBe(403);
    expect((await off.json()).error).toBe("Agents are not switched on for this team");
    expect(
      await count(
        "select count(*)::int as n from public.agent_audit where connection_id = $1 and result like 'refused: Agents are not switched on%'",
        id,
      ),
    ).toBe(1);
    const { error: noPairing } = await jamal.rpc("create_agent_pairing", { p_access: "write" });
    expect(noPairing?.message).toBe("Agents are not switched on for this team");
    await admin.unsafe(
      "update public.feature_switches set enabled = true where workspace_id = 'w1' and feature = 'agents'",
    );
    expect((await post("/tools/whoami", {}, key)).status).toBe(200);

    const { error } = await jamal.rpc("revoke_agent_connection", { p_id: id });
    expect(error).toBeNull();
    expect((await post("/tools/whoami", {}, key)).status).toBe(401);
    expect((await post("/mcp", { jsonrpc: "2.0", id: 1, method: "ping" }, key)).status).toBe(401);
  });

  it("is on for a team with no switch row and off for an explicit false row", async () => {
    const insert = (enabled: boolean) =>
      admin.unsafe(
        `insert into public.feature_switches (workspace_id, feature, enabled) values ('w1', 'agents', ${enabled}) on conflict (workspace_id, feature) do update set enabled = ${enabled}`,
      );
    await admin.unsafe(
      "delete from public.feature_switches where workspace_id = 'w1' and feature = 'agents'",
    );
    try {
      // no row: pairing, the key and a tool call all work, and the switch reads as on (no preview)
      const { key } = await connect("write", "No row");
      expect((await post("/tools/whoami", {}, key)).status).toBe(200);
      const none = await jamal.rpc("my_agent_access");
      expect(none.data).toMatchObject({ allowed: true, switch_on: true, preview: false });

      // an explicit false row: refused, as for a team that switched it off
      await insert(false);
      const off = await post("/tools/whoami", {}, key);
      expect(off.status).toBe(403);
      expect((await off.json()).error).toBe("Agents are not switched on for this team");
      const refused = await jamal.rpc("my_agent_access");
      expect(refused.data).toMatchObject({
        allowed: false,
        reason: "switched_off",
        switch_on: false,
      });
      const { error } = await jamal.rpc("create_agent_pairing", { p_access: "write" });
      expect(error?.message).toBe("Agents are not switched on for this team");
    } finally {
      await insert(true);
    }
  });

  it("answers MCP with the team's name as the server name", async () => {
    const { key } = await connect("write", "MCP agent");
    const init = await (
      await post(
        "/mcp",
        { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-06-18" } },
        key,
      )
    ).json();
    const [ws] = await admin.unsafe("select name from public.workspaces where id = 'w1'");
    expect(init.result.serverInfo.name).toBe(ws.name);
    const call = await (
      await post(
        "/mcp",
        { jsonrpc: "2.0", id: 2, method: "tools/call", params: { name: "whoami", arguments: {} } },
        key,
      )
    ).json();
    expect(JSON.parse(call.result.content[0].text).person.name).toBe("Jamal Brown");
  });

  it("runs Phase 3b tools (pipeline moves short of Registered, customers, check-ins) and notifies on task assignment", async () => {
    const { key } = await connect("write", "Phase 3b agent");

    // 1. Columns and moving a prospect short of Registered
    const colsRes = await post("/tools/list_pipeline_columns", {}, key);
    expect(colsRes.status).toBe(200);
    const colsBody = await colsRes.json();
    expect(colsBody.result.columns.some((c: { id: string }) => c.id === "first_meeting")).toBe(
      true,
    );
    expect(colsBody.result.columns.some((c: { band: string }) => c.band === "registered")).toBe(
      false,
    );

    const added = await (
      await post("/tools/add_prospect", { name: "Phase 3b Prospect" }, key)
    ).json();
    expect(added.ok).toBe(true);
    const prospectId = added.result.id as string;
    addedPeople.push(prospectId);

    const moved = await (
      await post(
        "/tools/move_pipeline_card",
        { person_id: prospectId, to_column: "first_meeting" },
        key,
      )
    ).json();
    expect(moved.ok).toBe(true);
    expect(moved.result.column.id).toBe("first_meeting");

    const regRefused = await post(
      "/tools/move_pipeline_card",
      { person_id: prospectId, to_column: "registered" },
      key,
    );
    expect(regRefused.status).toBe(422);
    const [stillProspect] = await admin.unsafe(
      "select biz_class from public.people where id = $1",
      [prospectId],
    );
    expect(stillProspect.biz_class).toBe("prospect");

    // 2. Customers (add and update)
    const cust = await (
      await post(
        "/tools/add_customer",
        { full_name: "Phase 3b Customer", phone: "555-0199", notes: "Initial" },
        key,
      )
    ).json();
    expect(cust.ok).toBe(true);
    const custId = cust.result.id as string;
    addedPeople.push(custId);

    const custUpd = await (
      await post(
        "/tools/update_customer",
        { id: custId, email: "buyer@demo.test", notes: null },
        key,
      )
    ).json();
    expect(custUpd.ok).toBe(true);
    expect(custUpd.result.email).toBe("buyer@demo.test");
    expect(custUpd.result.notes).toBeNull();

    // 3. Check-ins (log and list)
    const ci = await (
      await post("/tools/log_check_in", { person_id: prospectId, note: "Great call" }, key)
    ).json();
    expect(ci.ok).toBe(true);
    expect(ci.result.source).toBe("manual");
    const ciList = await (
      await post("/tools/list_check_ins", { person_id: prospectId }, key)
    ).json();
    expect(ciList.ok).toBe(true);
    expect(ciList.result.total).toBe(1);
    expect(ciList.result.check_ins[0].note).toBe("Great call");

    // 4. Task-assignment notification: Maria's agent assigns a task on Jamal's prospect to Jamal (requires active downline grant)
    const maria = await login("maria@demo.test");
    const { data: mPair } = await maria.rpc("create_agent_pairing", { p_access: "write" });
    const mRes = await (await post("/pair", { code: mPair.code, label: "Maria agent" })).json();
    const mKey = mRes.connection_key as string;
    const mConnId = mRes.connection.id as string;

    // Default OFF: upline write on downline card is refused until granted
    const refusedDownline = await post(
      "/tools/add_card_task",
      { person_id: prospectId, title: "Follow up tomorrow", assignee_id: "4" },
      mKey,
    );
    expect(refusedDownline.status).toBe(403);
    expect((await refusedDownline.json()).error).toContain(
      "Downline write permission is not active",
    );

    // Enable 60-minute downline grant; now task assignment works
    const { error: grantErr } = await maria.rpc("set_agent_connection_downline_grant", {
      p_id: mConnId,
      p_minutes: 60,
    });
    expect(grantErr).toBeNull();

    const taskRes = await (
      await post(
        "/tools/add_card_task",
        { person_id: prospectId, title: "Follow up tomorrow", assignee_id: "4" },
        mKey,
      )
    ).json();
    expect(taskRes.ok).toBe(true);
    const taskId = taskRes.result.task.id as string;
    const jamalNotes = await jamal
      .from("notifications")
      .select("type, actor_id, ref_id, read_at")
      .eq("type", "task_assigned")
      .eq("ref_id", taskId);
    expect(jamalNotes.error).toBeNull();
    expect(jamalNotes.data).toHaveLength(1);
    expect(jamalNotes.data![0]).toMatchObject({
      type: "task_assigned",
      actor_id: "1",
      ref_id: taskId,
      read_at: null,
    });
  });

  it("throttles an address after 8 wrong codes", async () => {
    const ip = "203.0.113.200";
    for (let i = 0; i < 8; i++)
      expect(
        (await post("/pair", { code: "WWWW-XXXX-YYYY-ZZZZ", label: "x" }, undefined, ip)).status,
      ).toBe(403);
    expect(
      (await post("/pair", { code: "WWWW-XXXX-YYYY-ZZZZ", label: "x" }, undefined, ip)).status,
    ).toBe(429);
  });

  it("runs the full OAuth 2.1 PKCE flow against Postgres (discover -> DCR -> consent -> token -> MCP -> refresh -> revoke)", async () => {
    const { sha256Base64Url } = await import("../../supabase/functions/agent/crypto.ts");
    const claudeCallback = "https://claude.ai/api/mcp/auth_callback";

    // 1. Unauthenticated /mcp returns 401 with RFC 9728 resource_metadata
    const probe = await post("/mcp", { jsonrpc: "2.0", id: 1, method: "ping" });
    expect(probe.status).toBe(401);
    expect(probe.headers.get("www-authenticate")).toContain(
      `resource_metadata="${BASE}/.well-known/oauth-protected-resource"`,
    );

    // 2. Protected resource & OIDC discovery documents
    const prm = await (
      await handle(new Request(`${BASE}/.well-known/oauth-protected-resource`))
    ).json();
    expect(prm.resource).toBe(`${BASE}/mcp`);
    expect(prm.authorization_servers).toEqual([BASE]);

    const oidc = await (
      await handle(new Request(`${BASE}/.well-known/openid-configuration`))
    ).json();
    expect(oidc.issuer).toBe(BASE);
    expect(oidc.authorization_endpoint).toBe("https://crm.example.test/oauth/authorize");
    expect(oidc.token_endpoint).toBe(`${BASE}/oauth/token`);
    expect(oidc.registration_endpoint).toBe(`${BASE}/oauth/register`);

    // 3. Dynamic Client Registration (RFC 7591)
    const regRes = await post(
      "/oauth/register",
      { client_name: "Claude", redirect_uris: [claudeCallback] },
      undefined,
      "198.51.100.90",
    );
    expect(regRes.status).toBe(201);
    const reg = await regRes.json();
    expect(reg.client_id).toMatch(/^crmoc_/);

    // 4. Signed-in user loads client metadata & approves on /oauth/authorize
    const clientRes = await jamal.rpc("get_agent_oauth_client", { p_client_id: reg.client_id });
    expect(clientRes.error).toBeNull();
    expect(clientRes.data).toMatchObject({
      client_id: reg.client_id,
      client_name: "Claude",
      redirect_uris: [claudeCallback],
    });

    const verifier = "verifier_" + randomBytes(32).toString("hex");
    const challenge = await sha256Base64Url(verifier);
    const codeRes = await jamal.rpc("create_agent_oauth_code", {
      p_client_id: reg.client_id,
      p_redirect_uri: claudeCallback,
      p_code_challenge: challenge,
      p_code_challenge_method: "S256",
      p_access: "write",
      p_resource: `${BASE}/mcp`,
    });
    expect(codeRes.error).toBeNull();
    const authCode = (codeRes.data as { code: string }).code;

    // 5. Exchange code for opaque crmak_ access token + crmrt_ refresh token
    const formPost = (path: string, params: Record<string, string>) =>
      handle(
        new Request(`${BASE}${path}`, {
          method: "POST",
          headers: {
            "content-type": "application/x-www-form-urlencoded",
            "x-forwarded-for": "198.51.100.90",
          },
          body: new URLSearchParams(params).toString(),
        }),
      );

    const tokRes = await formPost("/oauth/token", {
      grant_type: "authorization_code",
      code: authCode,
      code_verifier: verifier,
      redirect_uri: claudeCallback,
      client_id: reg.client_id,
      resource: `${BASE}/mcp`,
    });
    expect(tokRes.status).toBe(200);
    const tok = await tokRes.json();
    expect(tok.access_token).toMatch(/^crmak_/);
    expect(tok.refresh_token).toMatch(/^crmrt_/);
    expect(tok.scope).toBe("crm:write");

    // 6. Access token works on /mcp and is rejected by PostgREST (never a Supabase JWT)
    const who = await (
      await post(
        "/mcp",
        { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "whoami", arguments: {} } },
        tok.access_token,
      )
    ).json();
    expect(JSON.parse(who.result.content[0].text).person.name).toBe("Jamal Brown");

    // 7. Refresh token rotates both tokens on the SAME connection row
    const beforeIds = await admin.unsafe(
      "select id from public.agent_connections where oauth_client_id = $1",
      [reg.client_id],
    );
    expect(beforeIds).toHaveLength(1);

    const refRes = await formPost("/oauth/token", {
      grant_type: "refresh_token",
      refresh_token: tok.refresh_token,
      client_id: reg.client_id,
    });
    expect(refRes.status).toBe(200);
    const ref = await refRes.json();
    expect(ref.access_token).not.toBe(tok.access_token);
    expect(ref.refresh_token).not.toBe(tok.refresh_token);

    const afterIds = await admin.unsafe(
      "select id from public.agent_connections where oauth_client_id = $1",
      [reg.client_id],
    );
    expect(afterIds).toEqual(beforeIds);

    // Old access token fails, new one succeeds
    expect(
      (await post("/mcp", { jsonrpc: "2.0", id: 2, method: "ping" }, tok.access_token)).status,
    ).toBe(401);
    expect(
      (await post("/mcp", { jsonrpc: "2.0", id: 3, method: "ping" }, ref.access_token)).status,
    ).toBe(200);

    // 8. Revoking via /oauth/revoke immediately cuts off both access and refresh
    const rev = await formPost("/oauth/revoke", {
      token: ref.refresh_token,
      client_id: reg.client_id,
    });
    expect(rev.status).toBe(200);
    expect(
      (await post("/mcp", { jsonrpc: "2.0", id: 4, method: "ping" }, ref.access_token)).status,
    ).toBe(401);
    expect(
      (
        await formPost("/oauth/token", {
          grant_type: "refresh_token",
          refresh_token: ref.refresh_token,
          client_id: reg.client_id,
        })
      ).status,
    ).toBe(400);
  });
});

describe("Milestone 5: 3-level live access, 4h downline grants, reversible archive & full parity", () => {
  it("switches a connection live across read -> write -> delete -> read without re-pairing", async () => {
    const { key, id } = await connect("read", "Live Switcher");

    // 1. Starts read-only
    expect((await post("/tools/add_prospect", { name: "Too Early" }, key)).status).toBe(403);
    const who1 = await (await post("/tools/whoami", {}, key)).json();
    expect(who1.result).toMatchObject({ access: "read", downline_write_active: false });

    // 2. Upgrade live to write
    const upWrite = await jamal.rpc("set_agent_connection_access", {
      p_id: id,
      p_access: "write",
    });
    expect(upWrite.error).toBeNull();
    expect(upWrite.data).toMatchObject({ id, access: "write" });

    const add = await (
      await post(
        "/tools/add_prospect",
        { name: "Live Upgraded Prospect", list_tier: "A", rating: "hot", how_known: "Gym" },
        key,
      )
    ).json();
    expect(add.ok).toBe(true);
    const pid = add.result.id as string;
    addedPeople.push(pid);
    expect(add.result).toMatchObject({ list_tier: "A", rating: "hot", how_known: "Gym" });

    // Still refused delete-tier tools on write access
    const delRefused = await post("/tools/archive_contact", { id: pid }, key);
    expect(delRefused.status).toBe(403);
    expect((await delRefused.json()).error).toContain("delete access");

    // 3. Upgrade live to delete -> archive_contact & restore_contact work
    const upDel = await jamal.rpc("set_agent_connection_access", {
      p_id: id,
      p_access: "delete",
    });
    expect(upDel.error).toBeNull();
    expect(upDel.data).toMatchObject({ id, access: "delete" });

    const arch = await (await post("/tools/delete_contact", { id: pid }, key)).json();
    expect(arch.ok).toBe(true);
    expect(arch.result.archived_at).toBeTruthy();

    // Excluded from active list_prospects, present in list_archived_contacts
    const activeList = await (await post("/tools/list_prospects", { limit: 200 }, key)).json();
    expect(activeList.result.prospects.some((p: { id: string }) => p.id === pid)).toBe(false);
    const archivedList = await (
      await post("/tools/list_archived_contacts", { limit: 200 }, key)
    ).json();
    expect(archivedList.result.contacts.some((c: { id: string }) => c.id === pid)).toBe(true);

    // Safety floor: cannot archive self ("4")
    const selfRefused = await post("/tools/archive_contact", { id: "4" }, key);
    expect(selfRefused.status).toBe(422);
    expect((await selfRefused.json()).error).toContain("yourself");

    // Restore back to active
    const restored = await (await post("/tools/restore_contact", { id: pid }, key)).json();
    expect(restored.ok).toBe(true);
    expect(restored.result.restored).toBe(true);

    // 4. Downgrade live back to read -> immediate 403 cutoff on write & delete
    const downRead = await jamal.rpc("set_agent_connection_access", {
      p_id: id,
      p_access: "read",
    });
    expect(downRead.error).toBeNull();
    expect((await post("/tools/update_prospect", { id: pid, notes: "blocked" }, key)).status).toBe(
      403,
    );
    expect((await post("/tools/archive_contact", { id: pid }, key)).status).toBe(403);
    await jamal.rpc("revoke_agent_connection", { p_id: id });
  });

  it("enforces 4h-capped downline grant & upline_privacy subordination across real sessions", async () => {
    const maria = await login("maria@demo.test");
    const { data: mPair } = await maria.rpc("create_agent_pairing", { p_access: "delete" });
    const mPairRes = await (
      await post("/pair", { code: mPair.code, label: "Maria delete agent" })
    ).json();
    const mKey = mPairRes.connection_key as string;
    const mConnId = mPairRes.connection.id as string;

    // Create a prospect owned by Jamal
    const jConn = await connect("delete", "Jamal setup");
    const added = await (
      await post("/tools/add_prospect", { name: "Downline Grant Prospect" }, jConn.key)
    ).json();
    const pid = added.result.id as string;
    addedPeople.push(pid);

    const [prevPrivacy] = await admin.unsafe(
      "select contacts_access, recruiting_access, sales_access from public.upline_privacy where person_id = '4'",
    );

    try {
      // > 4h (241m) refused
      const overMax = await maria.rpc("set_agent_connection_downline_grant", {
        p_id: mConnId,
        p_minutes: 241,
      });
      expect(overMax.error?.code).toBe("22023");

      // Default OFF refuses upline write & delete on Jamal's prospect
      expect(
        (await post("/tools/update_prospect", { id: pid, notes: "no grant" }, mKey)).status,
      ).toBe(403);
      expect((await post("/tools/archive_contact", { id: pid }, mKey)).status).toBe(403);

      // Enable 30-min downline grant -> update + manual check-in + delete manual check-in work
      const grantOk = await maria.rpc("set_agent_connection_downline_grant", {
        p_id: mConnId,
        p_minutes: 30,
      });
      expect(grantOk.error).toBeNull();
      expect(grantOk.data.downline_write_until).toBeTruthy();

      const upd = await (
        await post("/tools/update_prospect", { id: pid, notes: "with grant" }, mKey)
      ).json();
      expect(upd.ok).toBe(true);
      const ci = await (
        await post("/tools/log_check_in", { person_id: pid, note: "Coach ping" }, mKey)
      ).json();
      expect(ci.ok).toBe(true);
      const delCi = await (
        await post("/tools/delete_check_in", { check_in_id: ci.result.id }, mKey)
      ).json();
      expect(delCi.ok).toBe(true);

      // Even with active 4h grant + delete access, upline_privacy ('view') blocks Maria!
      await jamal
        .from("upline_privacy")
        .upsert({ person_id: "4", contacts_access: "view", recruiting_access: "view" });
      const blockedByPrivacy = await post(
        "/tools/update_prospect",
        { id: pid, notes: "privacy blocks" },
        mKey,
      );
      expect(blockedByPrivacy.status).toBe(422);
      const archiveBlocked = await post("/tools/archive_contact", { id: pid }, mKey);
      expect(archiveBlocked.status).toBe(422);

      // Turn off grant -> immediate refusal again
      await maria.rpc("set_agent_connection_downline_grant", { p_id: mConnId, p_minutes: null });
      await jamal
        .from("upline_privacy")
        .upsert({ person_id: "4", contacts_access: "edit", recruiting_access: "edit" });
      expect(
        (await post("/tools/update_prospect", { id: pid, notes: "grant cleared" }, mKey)).status,
      ).toBe(403);
    } finally {
      await jamal.rpc("revoke_agent_connection", { p_id: jConn.id });
      await maria.rpc("revoke_agent_connection", { p_id: mConnId });
      if (prevPrivacy) {
        await admin.unsafe(
          "update public.upline_privacy set contacts_access = $1, recruiting_access = $2, sales_access = $3 where person_id = '4'",
          [prevPrivacy.contacts_access, prevPrivacy.recruiting_access, prevPrivacy.sales_access],
        );
      } else {
        await admin.unsafe("delete from public.upline_privacy where person_id = '4'");
      }
    }
  });

  it("runs sales, events, dual-board customer moves, 1h undo, and OAuth crm:delete cleanly", async () => {
    const { key, id } = await connect("delete", "Full Parity Agent");
    let createdEventId: string | null = null;
    let createdSaleId: string | null = null;
    let customerId: string | null = null;

    try {
      // 1. Customer + Sales parity + PV preservation on archive
      const custRes = await (
        await post(
          "/tools/add_customer",
          { full_name: "Sale Integration Buyer", list_tier: "B", rating: "warm" },
          key,
        )
      ).json();
      expect(custRes.ok).toBe(true);
      customerId = custRes.result.id as string;
      addedPeople.push(customerId);

      const saleRes = await (
        await post(
          "/tools/log_sale",
          { customer_id: customerId, product: "Bundle", amount: 120, pv: 40 },
          key,
        )
      ).json();
      expect(saleRes.ok).toBe(true);
      createdSaleId = saleRes.result.id as string;

      const updSale = await (
        await post("/tools/update_sale", { sale_id: createdSaleId, pv: 55 }, key)
      ).json();
      expect(updSale.result.pv).toBe(55);

      // Archive preserves historical sale
      expect((await post("/tools/archive_contact", { id: customerId }, key)).status).toBe(200);
      const salesList = await (
        await post("/tools/list_sales", { customer_id: customerId }, key)
      ).json();
      expect(salesList.result.total).toBe(1);
      expect((await post("/tools/restore_contact", { id: customerId }, key)).status).toBe(200);

      // Customer board columns + revisit move + undo
      const cCols = await (await post("/tools/list_customer_columns", {}, key)).json();
      expect(cCols.ok).toBe(true);
      const cMv = await (
        await post(
          "/tools/move_customer_card",
          {
            person_id: customerId,
            to_column: "not_now",
            revisit_at: "2026-12-25",
            revisit_note: "After holiday",
          },
          key,
        )
      ).json();
      expect(cMv.ok).toBe(true);
      const cUndo = await (
        await post("/tools/undo_customer_move", { move_id: cMv.result.move_id }, key)
      ).json();
      expect(cUndo.ok).toBe(true);
      expect(cUndo.result.undone).toBe(true);

      // Delete sale cleanly before person teardown
      const delSale = await (
        await post("/tools/delete_sale", { sale_id: createdSaleId }, key)
      ).json();
      expect(delSale.result.deleted).toBe(true);
      createdSaleId = null;

      // 2. Events parity (Maria leader creates, updates, deletes an event)
      const maria = await login("maria@demo.test");
      const { data: mPair } = await maria.rpc("create_agent_pairing", { p_access: "delete" });
      const mRes = await (await post("/pair", { code: mPair.code, label: "Maria Events" })).json();
      const mKey = mRes.connection_key as string;
      const evCr = await (
        await post(
          "/tools/create_event",
          { name: "Agent Test Workshop", date: "2027-01-15", format: "virtual" },
          mKey,
        )
      ).json();
      expect(evCr.ok).toBe(true);
      createdEventId = evCr.result.id as string;
      const evUpd = await (
        await post(
          "/tools/update_event",
          { event_id: createdEventId, notes: "Updated via agent" },
          mKey,
        )
      ).json();
      expect(evUpd.result.notes).toBe("Updated via agent");
      const evDel = await (
        await post("/tools/delete_event", { event_id: createdEventId }, mKey)
      ).json();
      expect(evDel.result.deleted).toBe(true);
      createdEventId = null;

      // 3. OAuth crm:delete scope + refresh preserves live access change
      const { sha256Base64Url } = await import("../../supabase/functions/agent/crypto.ts");
      const cb = "https://claude.ai/api/mcp/auth_callback";
      const regRes = await post(
        "/oauth/register",
        { client_name: "Claude Delete Test", redirect_uris: [cb] },
        undefined,
        "198.51.100.91",
      );
      const reg = await regRes.json();
      const verifier = "verifier_" + randomBytes(32).toString("hex");
      const challenge = await sha256Base64Url(verifier);
      const codeRes = await jamal.rpc("create_agent_oauth_code", {
        p_client_id: reg.client_id,
        p_redirect_uri: cb,
        p_code_challenge: challenge,
        p_code_challenge_method: "S256",
        p_access: "delete",
        p_resource: `${BASE}/mcp`,
      });
      expect(codeRes.error).toBeNull();
      const formPost = (path: string, params: Record<string, string>) =>
        handle(
          new Request(`${BASE}${path}`, {
            method: "POST",
            headers: {
              "content-type": "application/x-www-form-urlencoded",
              "x-forwarded-for": "198.51.100.91",
            },
            body: new URLSearchParams(params).toString(),
          }),
        );
      const tokRes = await formPost("/oauth/token", {
        grant_type: "authorization_code",
        code: (codeRes.data as { code: string }).code,
        code_verifier: verifier,
        redirect_uri: cb,
        client_id: reg.client_id,
        resource: `${BASE}/mcp`,
      });
      const tok = await tokRes.json();
      expect(tok.scope).toBe("crm:delete");

      const refRes = await formPost("/oauth/token", {
        grant_type: "refresh_token",
        refresh_token: tok.refresh_token,
        client_id: reg.client_id,
      });
      const ref = await refRes.json();
      expect(ref.scope).toBe("crm:delete");

      // Live downgrade to read persists across OAuth refresh
      const [oauthRow] = await admin.unsafe(
        "select id from public.agent_connections where oauth_client_id = $1",
        [reg.client_id],
      );
      await jamal.rpc("set_agent_connection_access", { p_id: oauthRow.id, p_access: "read" });
      const refAfterDowngrade = await (
        await formPost("/oauth/token", {
          grant_type: "refresh_token",
          refresh_token: ref.refresh_token,
          client_id: reg.client_id,
        })
      ).json();
      expect(refAfterDowngrade.scope).toBe("crm:read");
      await jamal.rpc("revoke_agent_connection", { p_id: oauthRow.id });
    } finally {
      await jamal.rpc("revoke_agent_connection", { p_id: id });
      if (createdSaleId)
        await admin.unsafe("delete from public.sales where id = $1", [createdSaleId]);
      if (createdEventId)
        await admin.unsafe("delete from public.events where id = $1", [createdEventId]);
    }
  });
});
