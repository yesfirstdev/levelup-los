/**
 * The Dashboard "Today" list: one prioritised list of things that need the
 * user today, merged from several sources. Pure (no hooks, no stores) so it
 * can be unit-tested; the card component feeds it hook results.
 *
 * Ranking (higher score first):
 *   1. Event tickets whose planned purchase date has passed   1000 + days late
 *   2. Event follow-ups that are overdue, due today/tomorrow   800–900+
 *      Card tasks due today or overdue (assigned to you, or    750 + days late
 *      unassigned on a card you own; both boards; the team's
 *      calendar, src/data/cardTasks dueTasksFor; "Do not contact"
 *      and off-board cards left out; tick it, or open the card)
 *   3. Apprentices at their IBO anniversary (due / 30 days)    700 / 500
 *      Missed an event they came to last time (uplines)       650 - days since
 *      (src/data/eventTypes/missed.ts; cleared for every upline by a
 *      check-in or an "already handled" note)
 *   4. Contact overdue: team members (days, `teamDays`) and customers
 *      (days, `customerDays`) 100 × days / threshold; prospects (months, by
 *      their card: Hot / Warm / Cold, Not interested; src/data/pipeline/
 *      checkIns.ts) 100 × days since contact / days in the interval
 *      Apprentices 90 days out                                 150
 *      Referral sources with no names after a week (own cards)  90 + days over 7 (max 99)
 *      ("Ask Sarah for names", src/data/referrals)
 *   5. Invite your customers to an upcoming event whose        200 - days until
 *      category welcomes them (the soonest two events)
 * Ties fall back to the person's name.
 *
 * Groups (`TodayFilter`, the card's chips) go by who the item is about, by
 * their effective stage, not by where the item came from:
 *   - team:      registered people (apprentices and IBOs, you included):
 *                check-ins, IBO anniversaries. A prospect is never here.
 *   - customers: your customers: contact reminders and card tasks on names
 *                that already buy (a reorder, On Ditto).
 *   - pipeline:  people still in progress, in two sub-sections (`TodaySub`):
 *                recruiting (prospects: check-ins, card tasks) and customer
 *                (names on your customer pipeline: card tasks).
 *   - events:    tickets, RSVP follow-ups (customers on the list too), missed
 *                events (team members and customers), and inviting your
 *                customers.
 */
import { addYears, differenceInCalendarDays } from "date-fns";
import {
  DEFAULT_CHECK_IN_MONTHS,
  prospectCheckIn,
  type CheckInBasis,
  type CheckInCard,
  type CheckInMonths,
} from "@/data/pipeline/checkIns";
import {
  apprenticeAlertLevel,
  effectiveBizClass,
  localDate,
  parseDate,
  categoryLookup,
  compareStart,
  startingCategories,
  welcomesCustomers,
  type ApprenticeAlert,
  type Attendance,
  type CrmEvent,
  type CrmPerson,
  type DueTask,
  type EventCategory,
  type MissedStreak,
  type ReferralReminder,
  type Role,
  type Sale,
} from "@/data";

/** Today's groups, in the order they're shown. */
export const TODAY_FILTERS = ["team", "customers", "pipeline", "events"] as const;
export type TodayFilter = (typeof TODAY_FILTERS)[number];
/** Pipeline's two sub-sections. */
export type TodaySub = "recruiting" | "customer";

interface Base {
  key: string;
  filter: TodayFilter;
  /** Pipeline items only: which pipeline. */
  sub?: TodaySub;
  score: number;
  person: CrmPerson;
  /** The item is about the viewer themself (own ticket, own anniversary). */
  self: boolean;
}

interface ContactDue {
  /** Days since last contact (or since joining when never contacted); null if unknown. */
  days: number | null;
  never: boolean;
  /** Team members and customers: the day count. Prospects: the length in days of their interval. */
  threshold: number;
}

export type TodayItem =
  | (Base & {
      kind: "ticket";
      attendance: Attendance;
      event: CrmEvent;
      /** Planned purchase date that has passed. */
      dueDate: string;
      daysLate: number;
    })
  | (Base & {
      kind: "followup";
      attendance: Attendance;
      event: CrmEvent;
      dueDate: string;
      /** Days until the follow-up (0 = today, negative = overdue). */
      daysUntil: number;
    })
  | (Base & ContactDue & { kind: "customer"; lastSale?: Sale })
  /** A registered team member past the team contact threshold. */
  | (Base & ContactDue & { kind: "team" })
  /** A prospect (recruiting pipeline) past the check-in interval their card's rating selects. */
  | (Base & ContactDue & { kind: "prospect"; months: number; basis: CheckInBasis })
  | (Base & {
      kind: "missed";
      /** Came to `streak.lastAttended`, missed `streak.latest` (and maybe more). */
      streak: MissedStreak;
      /** Days since the latest missed event. */
      daysAgo: number;
    })
  | (Base & {
      kind: "task";
      /** An open card task due today or overdue (the team's calendar) that is the viewer's. */
      task: DueTask;
    })
  | (Base & {
      /** "Ask Sarah for names": a referral source of the viewer's with nobody referred yet. */
      kind: "referral";
      reminder: ReferralReminder;
    })
  | (Base & {
      kind: "anniversary";
      level: Exclude<ApprenticeAlert, null>;
      /** The day they become an IBO ("YYYY-MM-DD"). */
      date: string;
      daysLeft: number;
      /** IBO# / LTD# on file. */
      numbersOnFile: boolean;
    })
  | (Base & {
      /** Invite your customers to an upcoming event they're welcome at. */
      kind: "invite";
      event: CrmEvent;
      /** Your customers not on the event's list yet ("Do not contact" left out). */
      customers: CrmPerson[];
      daysUntil: number;
    });

export type TodayKind = TodayItem["kind"];

export interface TodayInput {
  viewerId: string;
  role: Role;
  /** Every person the viewer may see (team, self and own customers). */
  people: CrmPerson[];
  /** personId -> last contact date. */
  lastContact: Map<string, string>;
  settings: { teamDays: number; customerDays: number };
  /**
   * The viewer's four prospect check-in intervals in months (`useCheckInSettings()`):
   * Hot, Warm, Cold, Not interested. Defaults to 3 / 6 / 12 / 12.
   */
  checkIns?: CheckInMonths;
  /** The recruiting board's cards (`usePipelineCards()`): a prospect's column, rating and `droppedAt` choose their interval. */
  cards?: readonly (CheckInCard & { personId: string })[];
  /** Events (any order); only unfinished ones are used. */
  events: CrmEvent[];
  /** Visible attendance rows (any event). */
  attendances: Attendance[];
  /** Visible sales, for "last bought" on customer rows. */
  sales: Sale[];
  /** People hidden from reminders ("Do not contact" on the customer board). */
  doNotContact?: ReadonlySet<string>;
  /**
   * Open missed-event follow-ups (`useMissedFollowUps()`: registered team
   * members and customers of yours or your team's, never the viewer;
   * customers in "Do not contact" are already left out).
   */
  missed?: MissedStreak[];
  /**
   * The team's event categories (archived ones too), for "Invite your
   * customers" (`welcomesCustomers`). Defaults to the six starting ones.
   */
  categories?: readonly EventCategory[];
  /**
   * Open card tasks due today or overdue that are the viewer's (`useDueTasks()`, both boards; cards
   * off the board and in "Do not contact" already left out).
   */
  tasks?: DueTask[];
  /**
   * The viewer's referral sources (both boards) who've passed on no names
   * after a week (`useReferralReminders()`, "Do not contact" already left out).
   */
  referrals?: ReferralReminder[];
  /** Events whose "invite your customers" suggestion was put off ("Not now"). */
  dismissedInvites?: ReadonlySet<string>;
  /** "Now"; defaults to the current time. */
  now?: Date;
}

/** Follow-ups due within this many days (today and tomorrow) show up. */
const FOLLOW_UP_WINDOW = 1;
/** Customer invites cover events in the next this many days… */
export const INVITE_WINDOW_DAYS = 14;
/** …and at most this many of them (the soonest). */
export const MAX_INVITES = 2;

const diff = (a: string, b: string) => differenceInCalendarDays(parseDate(a), parseDate(b));

/** Registered: an apprentice or IBO (an apprentice past their year counts as an IBO). */
function registered(p: CrmPerson, now: Date): boolean {
  const stage = effectiveBizClass(p, now);
  return stage === "apprentice" || stage === "ibo";
}

/** Build and rank the Today list. */
export function buildTodayItems(input: TodayInput): TodayItem[] {
  const now = input.now ?? new Date();
  const today = localDate(now);
  const skip = input.doNotContact;
  const byId = new Map(input.people.filter((p) => !skip?.has(p.id)).map((p) => [p.id, p] as const));
  const everyone = new Map(input.people.map((p) => [p.id, p] as const));
  const cards = new Map((input.cards ?? []).map((c) => [c.personId, c] as const));
  const items: TodayItem[] = [];

  // 1 + 2. Event tickets and follow-ups on events that haven't finished
  // (anyone on the list: team, prospects and customers alike).
  const upcoming = new Map(
    input.events.filter((e) => (e.endDate ?? e.date) >= today).map((e) => [e.id, e]),
  );
  for (const a of input.attendances) {
    const event = upcoming.get(a.eventId);
    const person = byId.get(a.personId);
    if (!event || !person || a.hasTicket || a.desireToAttend === "no") continue;
    if (input.role === "candidate" && a.personId !== input.viewerId) continue;
    const self = a.personId === input.viewerId;
    const base = { person, self, event, attendance: a, filter: "events" as const };

    if (a.plannedPurchaseDate && a.plannedPurchaseDate < today) {
      const daysLate = diff(today, a.plannedPurchaseDate);
      items.push({
        ...base,
        key: `ticket:${a.id}`,
        kind: "ticket",
        dueDate: a.plannedPurchaseDate,
        daysLate,
        score: 1000 + daysLate,
      });
      continue;
    }
    // Earliest of the follow-up / planned purchase dates that falls due by tomorrow.
    const due = [a.followUpDate, a.plannedPurchaseDate]
      .filter((d): d is string => !!d)
      .map((d) => d.slice(0, 10))
      .filter((d) => diff(d, today) <= FOLLOW_UP_WINDOW)
      .sort()[0];
    if (due) {
      const daysUntil = diff(due, today);
      items.push({
        ...base,
        key: `followup:${a.id}`,
        kind: "followup",
        dueDate: due,
        daysUntil,
        score: daysUntil > 0 ? 800 : 900 - daysUntil,
      });
    }
  }

  if (input.role === "candidate") return rank(items);

  // Missed an event they came to last time (team members, never the viewer).
  for (const streak of input.missed ?? []) {
    const person = everyone.get(streak.personId);
    if (!person || person.id === input.viewerId) continue;
    const daysAgo = Math.max(0, diff(today, streak.latest.endDate ?? streak.latest.date));
    items.push({
      key: `missed:${streak.key}`,
      kind: "missed",
      filter: "events",
      person,
      self: false,
      streak,
      daysAgo,
      score: 650 - daysAgo,
    });
  }

  // Card tasks that are due (assigned to the viewer, or unassigned on a card they own).
  for (const t of input.tasks ?? []) {
    // A list name isn't a person: stand in with its name (the row opens the card on the board).
    const person: CrmPerson =
      (t.board === "recruiting" ? everyone.get(t.cardId) : undefined) ??
      ({
        id: t.cardId,
        name: t.name,
        bizClass: t.board === "customer" ? "customer" : "prospect",
      } as CrmPerson);
    if (skip?.has(person.id)) continue;
    const base = {
      key: `task:${t.taskId}`,
      kind: "task" as const,
      person,
      self: false,
      task: t,
      score: 750 + Math.min(49, t.daysLate),
    };
    // A name that already buys is your customer (a reorder, On Ditto).
    if (t.board === "customer" && t.customerId) items.push({ ...base, filter: "customers" });
    else
      items.push({
        ...base,
        filter: "pipeline",
        sub: t.board === "customer" ? "customer" : "recruiting",
      });
  }

  // Referral sources with no names yet: a gentle "Ask … for names" under Pipeline.
  for (const r of input.referrals ?? []) {
    const person: CrmPerson =
      (r.board === "recruiting" ? everyone.get(r.cardId) : undefined) ??
      ({ id: r.cardId, name: r.name, bizClass: "prospect" } as CrmPerson);
    if (skip?.has(person.id)) continue;
    items.push({
      key: `referral:${r.board}:${r.cardId}`,
      kind: "referral",
      filter: "pipeline",
      sub: r.board === "customer" ? "customer" : "recruiting",
      person,
      self: false,
      reminder: r,
      // Gentle: under every overdue contact (100+), a little higher the longer it waits.
      score: 90 + Math.min(9, r.days - 7),
    });
  }

  for (const p of input.people) {
    if (skip?.has(p.id) || p.archivedAt) continue;
    // 3. Customers past the contact threshold (own customers only).
    if (effectiveBizClass(p, now) === "customer") {
      const owner = p.ownerId ?? p.sponsorId;
      if (owner && owner !== input.viewerId) continue;
      const { days, never } = daysSinceContact(p, input.lastContact, today);
      const t = input.settings.customerDays;
      if (days === null || days > t) {
        const lastSale = input.sales
          .filter((s) => s.customerId === p.id)
          .reduce<Sale | undefined>(
            (best, s) => (!best || s.date > best.date ? s : best),
            undefined,
          );
        items.push({
          key: `customer:${p.id}`,
          kind: "customer",
          filter: "customers",
          person: p,
          self: false,
          days,
          never,
          threshold: t,
          lastSale,
          score: contactScore(days, t),
        });
      }
      continue;
    }

    // 4. Apprentices close to their IBO anniversary (including the viewer).
    const level = apprenticeAlertLevel(p, now);
    if (level && p.businessStartDate) {
      const date = localDate(addYears(parseDate(p.businessStartDate), 1));
      items.push({
        key: `anniversary:${p.id}`,
        kind: "anniversary",
        filter: "team",
        person: p,
        self: p.id === input.viewerId,
        level,
        date,
        daysLeft: Math.max(0, diff(date, today)),
        numbersOnFile: !!p.iboNumber?.trim() && !!p.ltdNumber?.trim(),
        score: level === "due" ? 700 : level === "30d" ? 500 : 150,
      });
    }

    // 5. Past the contact threshold (never the viewer). Registered people
    // (Team) use the team-members day count; prospects (Pipeline ›
    // Recruiting) use the interval their card's rating selects, in months.
    if (p.id === input.viewerId) continue;
    if (registered(p, now)) {
      const { days, never } = daysSinceContact(p, input.lastContact, today);
      const t = input.settings.teamDays;
      if (days !== null && days <= t) continue;
      items.push({
        person: p,
        self: false,
        days,
        never,
        threshold: t,
        key: `team:${p.id}`,
        kind: "team",
        filter: "team",
        score: contactScore(days, t),
      });
      continue;
    }
    if (effectiveBizClass(p, now) !== "prospect") continue;
    const check = prospectCheckIn(
      p,
      input.lastContact.get(p.id),
      cards.get(p.id),
      input.checkIns ?? DEFAULT_CHECK_IN_MONTHS,
      today,
    );
    if (!check.due) continue;
    items.push({
      person: p,
      self: false,
      days: check.days,
      never: check.never,
      threshold: check.intervalDays,
      months: check.months ?? 0,
      basis: check.basis ?? "unrated",
      key: `prospect:${p.id}`,
      kind: "prospect",
      filter: "pipeline",
      sub: "recruiting",
      score: contactScore(check.days, check.intervalDays),
    });
  }

  // 6. Invite your customers to the next events they're welcome at.
  items.push(...inviteItems(input, now, today));

  return rank(items);
}

function rank(items: TodayItem[]): TodayItem[] {
  return items.sort((a, b) => b.score - a.score || a.person.name.localeCompare(b.person.name));
}

/**
 * "Invite your customers": one item per upcoming event your customers are
 * welcome at (its category's `welcomesCustomers`: at first info sessions,
 * trainings and the monthly meeting) in the next
 * `INVITE_WINDOW_DAYS`, while some of your customers aren't on its list; the
 * soonest `MAX_INVITES` events, not ones put off with "Not now".
 */
function inviteItems(input: TodayInput, now: Date, today: string): TodayItem[] {
  const mine = input.people.filter(
    (p) =>
      p.ownerId === input.viewerId &&
      effectiveBizClass(p, now) === "customer" &&
      !p.archivedAt &&
      !input.doNotContact?.has(p.id),
  );
  if (!mine.length) return [];
  const me =
    input.people.find((p) => p.id === input.viewerId) ??
    ({ id: input.viewerId, name: "You", bizClass: "apprentice" } as CrmPerson);
  const categoryOf = categoryLookup(input.categories ?? startingCategories());
  const soon = input.events
    .filter((e) => {
      const until = diff(e.date, today);
      return (
        welcomesCustomers(categoryOf(e)) &&
        until >= 0 &&
        until <= INVITE_WINDOW_DAYS &&
        !input.dismissedInvites?.has(e.id)
      );
    })
    .sort((a, b) => compareStart(a, b) || a.name.localeCompare(b.name));
  const out: TodayItem[] = [];
  for (const event of soon) {
    if (out.length >= MAX_INVITES) break;
    const listed = new Set(
      input.attendances.filter((a) => a.eventId === event.id).map((a) => a.personId),
    );
    const customers = mine
      .filter((c) => !listed.has(c.id))
      .sort((a, b) => a.name.localeCompare(b.name));
    if (!customers.length) continue;
    const daysUntil = diff(event.date, today);
    out.push({
      key: `invite:${event.id}`,
      kind: "invite",
      filter: "events",
      person: me,
      self: true,
      event,
      customers,
      daysUntil,
      score: 200 - daysUntil,
    });
  }
  return out;
}

/**
 * Days since the last contact. People never contacted count from the day they
 * joined (so someone added yesterday isn't "overdue"); null when neither date
 * is known.
 */
function daysSinceContact(
  p: CrmPerson,
  lastContact: Map<string, string>,
  today: string,
): { days: number | null; never: boolean } {
  const last = lastContact.get(p.id);
  if (last) return { days: diff(today, last), never: false };
  return { days: p.joinedDate ? diff(today, p.joinedDate) : null, never: true };
}

function contactScore(days: number | null, threshold: number): number {
  if (days === null) return 100;
  return Math.round((100 * days) / Math.max(1, threshold));
}

/** Item counts per filter chip. */
export function countByFilter(items: TodayItem[]): Record<"all" | TodayFilter, number> {
  const out = { all: items.length, team: 0, customers: 0, events: 0, pipeline: 0 };
  for (const it of items) out[it.filter]++;
  return out;
}

export interface TodayGroup {
  filter: TodayFilter;
  items: TodayItem[];
  /** Pipeline only: Recruiting, then Customer (empty ones left out). */
  subs?: { sub: TodaySub; items: TodayItem[] }[];
}

/**
 * The list split into its groups (Team, Customers, Pipeline, Events; empty
 * ones left out), each keeping the list's order (most urgent first).
 * Pipeline also has them split into Recruiting and Customer (same order).
 */
export function groupToday(items: TodayItem[]): TodayGroup[] {
  const out: TodayGroup[] = [];
  for (const filter of TODAY_FILTERS) {
    const mine = items.filter((i) => i.filter === filter);
    if (!mine.length) continue;
    if (filter !== "pipeline") {
      out.push({ filter, items: mine });
      continue;
    }
    const subs = (["recruiting", "customer"] as const)
      .map((sub) => ({ sub, items: mine.filter((i) => (i.sub ?? "recruiting") === sub) }))
      .filter((g) => g.items.length > 0);
    out.push({ filter, items: mine, subs });
  }
  return out;
}
