/**
 * Your list and the customer pipeline against the local database: what each
 * role loads, list edits written through, moves going through
 * move_customer_card() (First sale makes the customer, On Ditto marks them),
 * undo, an upline working a downline's list, a crossline kept out, and a name
 * put on the recruiting pipeline too. Needs the local stack running and
 * seeded (`npm run db:reset`); cleans up after itself.
 */
import { createClient, type SupabaseClient } from "@supabase/supabase-js";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { IS_SUPABASE } from "@/lib/config";
import { getSupabase } from "@/lib/supabase";
import { refreshAccount, signOut } from "@/modules/login/auth";
import { useSessionStore } from "@/stores/sessionStore";
import { usePeopleStore } from "@/stores/peopleStore";
import { useCustomerPipelineStore } from "@/data/customerPipeline/store";
import {
  addEntryToRecruiting,
  addListEntry,
  logSale,
  moveCustomerCard,
  removeListEntry,
  updateListEntry,
} from "@/data";
import { useRemoteStore, whenIdle } from "@/data/remote";
import { fetchCustomerPipeline } from "@/data/remote/hydrate";
import { adminClient, must } from "./admin";

const PASSWORD = "demo-local";
const URL_ = import.meta.env.VITE_SUPABASE_URL as string;
const KEY = import.meta.env.VITE_SUPABASE_ANON_KEY as string;
const stamp = Date.now().toString(36);
type Who = "maria" | "anita" | "jamal" | "beau";

const clients: SupabaseClient[] = [];
const cleanup: (() => PromiseLike<unknown>)[] = [];

async function login(name: Who): Promise<SupabaseClient> {
  const c = createClient(URL_, KEY, {
    auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false },
  });
  const { error } = await c.auth.signInWithPassword({
    email: `${name}@demo.test`,
    password: PASSWORD,
  });
  if (error) throw error;
  clients.push(c);
  return c;
}

async function signInApp(name: Who): Promise<void> {
  await signOut();
  const { error } = await getSupabase().auth.signInWithPassword({
    email: `${name}@demo.test`,
    password: PASSWORD,
  });
  if (error) throw error;
  await refreshAccount();
  expect(useSessionStore.getState().status).toBe("ready");
  expect(useRemoteStore.getState().phase).toBe("ready");
}

async function cardColumn(c: SupabaseClient, entryId: string) {
  const { data } = await c
    .from("customer_cards")
    .select("column_id")
    .eq("entry_id", entryId)
    .maybeSingle();
  return data?.column_id ?? null;
}

/** Leaves nothing behind: cards, moves, sales, activity, and test person row. */
function cleanUpEntry(entryId: string) {
  const admin = adminClient();
  cleanup.push(
    () => must(admin.from("customer_moves").delete().eq("entry_id", entryId), "customer moves"),
    () => must(admin.from("customer_cards").delete().eq("entry_id", entryId), "customer card"),
    () => must(admin.from("pipeline_moves").delete().eq("person_id", entryId), "pipeline moves"),
    () => must(admin.from("pipeline_cards").delete().eq("person_id", entryId), "pipeline card"),
    () => must(admin.from("sales").delete().eq("customer_id", entryId), "sales"),
    () => must(admin.from("activity").delete().eq("related_person_id", entryId), "activity"),
    () => must(admin.from("people").delete().eq("id", entryId), "unified contact"),
  );
}

beforeAll(() => {
  expect(IS_SUPABASE).toBe(true);
});

afterAll(async () => {
  for (const step of cleanup.reverse()) {
    try {
      await step();
    } catch (e) {
      console.warn("[integration cleanup]", e);
    }
  }
  await signOut();
  await Promise.all(clients.map((c) => c.auth.signOut({ scope: "local" })));
});

describe("what each person loads", () => {
  it("Jamal: his contacts and Tasha's, his line's steps; not his upline's or a crossline's", async () => {
    const jamal = await login("jamal");
    const d = await fetchCustomerPipeline(jamal);
    expect(d.steps.map((s) => s.id).sort()).toEqual(["cs-pm2", "cs-sampled", "cs-sbox"]);
    expect(
      d.cards.every(
        (c) =>
          c.entryId.startsWith("le-4-") ||
          c.entryId.startsWith("le-700-") ||
          c.entryId === "c8" ||
          c.entryId === "c11",
      ),
    ).toBe(true);
    expect(new Set(d.moves.map((m) => m.ownerId))).toEqual(new Set(["4", "700"]));
    // Unified customer c11 (Lena Duarte) is Tasha's customer, visible to Jamal under open defaults.
    expect(d.cards.find((c) => c.entryId === "c11")?.column).toBe("first_sale");
    const c11 = await jamal
      .from("people")
      .select("id, biz_class, owner_id")
      .eq("id", "c11")
      .single();
    expect(c11.data).toEqual({ id: "c11", biz_class: "customer", owner_id: "700" });
  });

  it("Beau (candidate): no list at all", async () => {
    const d = await fetchCustomerPipeline(await login("beau"));
    expect(d.cards).toHaveLength(0);
    expect(d.moves).toHaveLength(0);
    expect(d.steps).toHaveLength(0);
  });

  it("signing in fills the store", async () => {
    await signInApp("jamal");
    const s = useCustomerPipelineStore.getState();
    expect(usePeopleStore.getState().people.some((p) => p.id === "le-700-1")).toBe(true);
    expect(s.steps).toHaveLength(3);
  });
});

describe("an upline working a downline's list", () => {
  it("Jamal adds a contact for Tasha, promotes in-place to First sale, undoes, and archives it", async () => {
    await signInApp("jamal");
    const jamal = await login("jamal");
    const r = addListEntry({ ownerId: "700", name: `List Test ${stamp}`, howKnown: "Gym" });
    expect(r.ok).toBe(true);
    if (!r.ok) return;
    const id = r.entry.id;
    cleanUpEntry(id);
    await whenIdle();
    const row = await jamal
      .from("people")
      .select("owner_id, sponsor_id, added_by, biz_class, archived_at")
      .eq("id", id)
      .single();
    expect(row.data).toEqual({
      owner_id: "700",
      sponsor_id: "700",
      added_by: "4",
      biz_class: "contact",
      archived_at: null,
    });

    expect(updateListEntry(id, { rating: "hot" })).toEqual({ ok: true });
    await whenIdle();
    const hot = await jamal.from("people").select("rating").eq("id", id).single();
    expect(hot.data?.rating).toBe("hot");

    const start = moveCustomerCard(id, "contact");
    expect(start.ok).toBe(true);
    await whenIdle();
    expect(await cardColumn(jamal, id)).toBe("contact");

    const sale = moveCustomerCard(id, "first_sale");
    expect(sale.ok && sale.becameCustomer).toBe(true);
    if (!sale.ok) return;
    // Unified model keeps the same id without duplicating public.people rows.
    expect(sale.customerId).toBe(id);
    await whenIdle();
    expect(await cardColumn(jamal, id)).toBe("first_sale");
    const person = await jamal
      .from("people")
      .select("biz_class, owner_id, name")
      .eq("id", id)
      .single();
    expect(person.data).toEqual({
      biz_class: "contact",
      owner_id: "700",
      name: `List Test ${stamp}`,
    });

    sale.undo();
    await whenIdle();
    expect(await cardColumn(jamal, id)).toBe("contact");
    const reverted = await jamal.from("people").select("biz_class").eq("id", id).single();
    expect(reverted.data?.biz_class).toBe("contact");

    start.undo();
    await whenIdle();
    expect(await cardColumn(jamal, id)).toBeNull();

    removeListEntry(id);
    await whenIdle();
    const archived = await jamal.from("people").select("archived_at").eq("id", id).single();
    expect(archived.data?.archived_at).toBeTruthy();
  });
});

describe("your own list", () => {
  it("Anita's first sale: promotes unified contact, logs sale, On Ditto; undo takes it all back", async () => {
    await signInApp("anita");
    const anita = await login("anita");
    const r = addListEntry({ name: `Own Test ${stamp}`, phone: "555-0199" });
    expect(r.ok).toBe(true);
    if (!r.ok) return;
    const id = r.entry.id;
    cleanUpEntry(id);

    const sale = moveCustomerCard(id, "first_sale");
    expect(sale.ok && sale.becameCustomer).toBe(true);
    if (!sale.ok) return;
    expect(sale.customerId).toBe(id);
    expect(usePeopleStore.getState().people.find((p) => p.id === id)?.ownerId).toBe("2");
    await whenIdle();
    expect(await cardColumn(anita, id)).toBe("first_sale");
    const person = await anita.from("people").select("biz_class, phone").eq("id", id).single();
    expect(person.data).toEqual({ biz_class: "contact", phone: "555-0199" });

    const logged = logSale({ customerId: id, product: "Nutrilite" });
    await whenIdle();
    expect((await anita.from("sales").select("id").eq("id", logged.id)).data).toHaveLength(1);

    const ditto = moveCustomerCard(id, "on_ditto");
    expect(ditto.ok && ditto.setDitto).toBe(true);
    if (!ditto.ok) return;
    await whenIdle();
    const on = await anita.from("people").select("ditto_since").eq("id", id).single();
    expect(on.data?.ditto_since).toBeTruthy();

    ditto.undo();
    await whenIdle();
    const off = await anita.from("people").select("ditto_since").eq("id", id).single();
    expect(off.data?.ditto_since).toBeNull();
    expect(usePeopleStore.getState().people.find((p) => p.id === id)?.dittoSince).toBeFalsy();

    sale.undo();
    await whenIdle();
    expect(
      (await anita.from("people").select("biz_class").eq("id", id).single()).data?.biz_class,
    ).toBe("contact");
    // Unified people row stays intact, so standalone logged sales remain attached to the contact.
    expect((await anita.from("sales").select("id").eq("id", logged.id)).data).toHaveLength(1);
    expect(await cardColumn(anita, id)).toBeNull();
  });

  it("a contact can go on the recruiting pipeline too with the same id", async () => {
    await signInApp("anita");
    const anita = await login("anita");
    const r = addListEntry({ name: `Both Test ${stamp}` });
    expect(r.ok).toBe(true);
    if (!r.ok) return;
    const id = r.entry.id;
    cleanUpEntry(id);
    await whenIdle();
    const rec = addEntryToRecruiting(id);
    expect(rec).toBeTruthy();
    expect(rec!.person.id).toBe(id);
    await whenIdle();
    const p = await anita
      .from("people")
      .select("biz_class, sponsor_id, owner_id")
      .eq("id", id)
      .single();
    expect(p.data).toEqual({ biz_class: "contact", sponsor_id: "2", owner_id: "2" });
    expect(
      (await anita.from("pipeline_cards").select("person_id").eq("person_id", id)).data,
    ).toHaveLength(1);
    rec!.undo();
    await whenIdle();
    expect(
      (await anita.from("pipeline_cards").select("person_id").eq("person_id", id)).data,
    ).toHaveLength(0);
  });
});

describe("crosslines", () => {
  it("Anita can't read, move, or insert David's contacts", async () => {
    const anita = await login("anita");
    const read = await anita.from("people").select("id").eq("owner_id", "3");
    expect(read.data).toHaveLength(0);
    const moved = await anita.rpc("move_customer_card", { p_entry_id: "le-3-1", p_to: "contact" });
    expect(moved.error?.code).toBe("P0002");
    const added = await anita.from("people").insert({
      id: `cross-${stamp}`,
      workspace_id: "w1",
      owner_id: "3",
      sponsor_id: "3",
      biz_class: "contact",
      name: "Sneaky",
    });
    expect(added.error?.code).toBe("42501");
  });
});
