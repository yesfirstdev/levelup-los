/**
 * Customer pipeline demo seed. Every date is relative to now.
 *
 * All contacts live in `public.people` (from `seedPeople()` + `./seedContacts.ts`);
 * customer cards and moves point directly at `people.id` (`c1`..`c8`, `c11` for
 * customers, and `le-*` for non-customer contacts). About six months of history
 * (`xl-*` IDs) keep the conversion funnel populated.
 */
import { addDays, getDate, startOfMonth, subMonths } from "date-fns";
import { localDate } from "@/lib/dates";
import type { CrmPerson } from "@/stores/peopleStore";
import type { SeedFollowup } from "../cardTasks/types";
import { chainOf, columnsFor, isRevisitOutcomeColumn } from "../pipeline/rules";
import type { BoardDef, PipelineColumn } from "../pipeline/types";
import {
  CUSTOMER_LEADER_ID,
  CUSTOMER_STEP_IDS,
  flattenedCustomerSpecs,
  type CustomerContactSpec,
} from "./seedContacts";
import {
  CUSTOMER_BOARD,
  CUSTOMER_MILESTONES,
  NOT_CONTACTED,
  NOT_NOW,
  REFERRAL_SOURCE,
  STARTER_CUSTOMER_STEPS,
  type CustomerBand,
  type CustomerCard,
  type CustomerMilestone,
  type CustomerMove,
  type CustomerPipelineData,
  type CustomerStep,
} from "./types";

export { CUSTOMER_LEADER_ID, CUSTOMER_STEP_IDS };

function makeRng(seed: number) {
  let t = seed;
  return () => {
    t += 0x6d2b79f5;
    let r = Math.imul(t ^ (t >>> 15), t | 1);
    r ^= r + Math.imul(r ^ (r >>> 7), r | 61);
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
  };
}

/** Booked times ("HH:MM") by name. */
const TIMES: Record<string, string> = { "Lena Orr": "17:00", "Jay Holloway": "18:30" };

/** History-only contacts worked and since removed (counts only). */
const HISTORY: Record<string, number[]> = {
  "1": [5, 6, 7, 8, 9, 6],
  "2": [4, 4, 5, 6, 6, 4],
  "3": [3, 3, 4, 3, 4, 2],
  "4": [1, 2, 2, 2, 3, 2],
  "6": [2, 2, 3, 3, 3, 2],
};

/** Milestone path to a column: which earlier bands a card passed through, and how long ago. */
function pathTo(column: string, bandOf: (c: string) => CustomerBand): CustomerBand[] {
  const band = bandOf(column);
  if (band === "start") return [];
  if (band === "out")
    return column === "do_not_contact" || column === REFERRAL_SOURCE || column === NOT_NOW
      ? ["contact"]
      : ["contact", "first_meeting"];
  const i = CUSTOMER_MILESTONES.indexOf(band as CustomerMilestone);
  return CUSTOMER_MILESTONES.slice(0, column === band ? i : i + 1);
}

export function seedCustomerPipeline(people: CrmPerson[], now = new Date()): CustomerPipelineData {
  return buildCustomerSeed(people, now).data;
}

/** What the demo's customer cards carry beyond the board: tasks and notes (src/data/cardTasks/seed.ts). */
export function seedCustomerFollowups(people: CrmPerson[], now = new Date()): SeedFollowup[] {
  return buildCustomerSeed(people, now).followups;
}

function buildCustomerSeed(
  people: CrmPerson[],
  now: Date,
): { data: CustomerPipelineData; followups: SeedFollowup[] } {
  const rng = makeRng(20261014);
  const followups: SeedFollowup[] = [];
  const exists = new Set(people.map((p) => p.id));
  const stamp = (daysAgo: number, hour = 11) => {
    const d = addDays(now, -daysAgo);
    d.setHours(hour, Math.floor(rng() * 50), 0, 0);
    return d.getTime() > now.getTime() ? now.toISOString() : d.toISOString();
  };

  const created = stamp(150, 9);
  const pos: Record<string, number> = {};
  const steps: CustomerStep[] = STARTER_CUSTOMER_STEPS.map((s) => ({
    id: CUSTOMER_STEP_IDS[
      s.label === "Sampled product"
        ? "sampled"
        : s.label === "Product meeting 2+"
          ? "meeting2"
          : "sampleBox"
    ],
    ownerId: CUSTOMER_LEADER_ID,
    band: s.band,
    label: s.label,
    position: (pos[s.band] = (pos[s.band] ?? -1) + 1),
    createdAt: created,
  }));
  const colCache = new Map<string, PipelineColumn<string>[]>();
  const columnsOf = (ownerId: string) => {
    let c = colCache.get(ownerId);
    if (!c) {
      c = columnsFor(
        chainOf(people, ownerId),
        steps,
        [],
        CUSTOMER_BOARD as BoardDef<string>,
      ) as PipelineColumn<string>[];
      colCache.set(ownerId, c);
    }
    return c;
  };
  const stepBand = new Map(steps.map((s) => [s.id, s.band as CustomerBand]));
  const bandOf = (c: string): CustomerBand => {
    if (c === NOT_CONTACTED) return "start";
    if (c === "not_interested" || c === "do_not_contact" || c === REFERRAL_SOURCE || c === NOT_NOW)
      return "out";
    return stepBand.get(c) ?? (c as CustomerBand);
  };

  const cards: CustomerCard[] = [];
  const moves: CustomerMove[] = [];
  let n = 0;
  const addMove = (
    entryId: string,
    ownerId: string,
    from: string | null,
    to: string,
    at: string,
  ): void => {
    moves.push({
      id: `cm${++n}`,
      entryId,
      ownerId,
      from,
      to,
      band: bandOf(to),
      movedAt: at,
      movedBy: ownerId,
      createdCustomerId: null,
      setDitto: false,
    });
  };

  const addSpec = (id: string, ownerId: string, spec: CustomerContactSpec): void => {
    const [name, , , , column, days, , next, nextIn, note, revisitDays, revisitNote] = spec;
    const path = pathTo(column, bandOf);
    const gaps: number[] = [];
    let acc = days;
    for (let k = path.length - 1; k >= 0; k--) gaps[k] = acc += 3 + Math.floor(rng() * 4);
    const firstDay = (gaps[0] ?? days) + 2 + Math.floor(rng() * 5);
    // Keep same PRNG sequence shape as before.
    stamp(firstDay, 8);
    void (rng() < 0.6);

    if (column === NOT_CONTACTED) return;
    let from: string | null = null;
    path.forEach((band, k) => {
      addMove(id, ownerId, from, band, stamp(gaps[k], 10));
      from = band;
    });
    const enteredAt = stamp(days, 15);
    addMove(id, ownerId, from, column, enteredAt);
    cards.push({
      entryId: id,
      column,
      enteredAt,
      revisitAt:
        isRevisitOutcomeColumn(column) && revisitDays !== undefined
          ? localDate(addDays(now, revisitDays))
          : null,
      revisitNote: isRevisitOutcomeColumn(column) ? (revisitNote ?? null) : null,
      updatedAt: enteredAt,
    });
    const col = next ? columnsOf(ownerId).find((c) => c.id === next) : undefined;
    followups.push({
      cardId: id,
      ownerId,
      title: col?.label ?? (next ? "Next step" : null),
      dueDate: next && nextIn !== undefined ? localDate(addDays(now, nextIn)) : null,
      dueTime: (next && nextIn !== undefined && TIMES[name]) || null,
      note: note ?? null,
      noteAt: enteredAt,
    });
  };

  const flat = flattenedCustomerSpecs();
  for (const item of flat) {
    if (!item.isReferralSection && exists.has(item.ownerId) && exists.has(item.id)) {
      addSpec(item.id, item.ownerId, item.spec);
    }
  }

  // History: contacts worked and since removed (counts only).
  const thisMonth = startOfMonth(now);
  for (const [ownerId, perMonth] of Object.entries(HISTORY)) {
    if (!exists.has(ownerId)) continue;
    perMonth.forEach((count, m) => {
      const start = subMonths(thisMonth, perMonth.length - 1 - m);
      const span = m === perMonth.length - 1 ? getDate(now) : 28;
      for (let k = 0; k < count; k++) {
        const id = `xl-${ownerId}-${m}-${k}`;
        const day0 = addDays(start, Math.floor(rng() * Math.max(1, span - 1)));
        const at = (d: Date) => {
          const t = new Date(d);
          t.setHours(10 + Math.floor(rng() * 8), Math.floor(rng() * 60), 0, 0);
          return t.getTime() > now.getTime() ? now.toISOString() : t.toISOString();
        };
        let day = day0;
        addMove(id, ownerId, null, "contact", at(day));
        let last = "contact";
        for (const next of ["first_meeting", "first_sale", "on_ditto"] as const) {
          const p = next === "first_meeting" ? 0.55 : next === "first_sale" ? 0.45 : 0.4;
          if (rng() > p) break;
          const later = addDays(day, 2 + Math.floor(rng() * 6));
          if (later > now) break;
          day = later;
          addMove(id, ownerId, last, next, at(day));
          last = next;
        }
      }
    });
  }

  for (const item of flat) {
    if (item.isReferralSection && exists.has(item.ownerId) && exists.has(item.id)) {
      addSpec(item.id, item.ownerId, item.spec);
    }
  }

  return { data: { steps, hides: [], cards, moves }, followups };
}
