/**
 * Card tasks and notes hooks (re-exported from "@/data"). Visibility is the cards' own: a card the
 * viewer may not see has no tasks or notes for them.
 */
import { useMemo } from "react";
import { isArchived, isContact, usePeopleStore } from "@/stores/peopleStore";
import { contactOwnerId } from "../access";
import { useVisibleIds } from "../people";
import { useViewer } from "../session";
import { canSeeContactFor, canSeeRecruitingFor, useUplinePrivacyMap } from "../uplinePrivacy";
import { useWorkspaceTimezone } from "../workspaceTimezone";
import { useChatPeople } from "../chat/hooks";
import { useCustomerPipelineStore } from "../customerPipeline/store";
import { useDoNotContactIds } from "../customerPipeline/hooks";
import { visibleCustomerContacts } from "../customerPipeline/rules";
import { usePipelineStore } from "../pipeline/store";
import { registeredInProgressIds } from "../pipeline/afterRegistered";
import { useRemoteStore } from "../remote/extras";
import { useBoardDef } from "../stageNames/hooks";
import { useCardTasksStore } from "./store";
import {
  assigneeChoices,
  dueTasksFor,
  EMPTY_SUMMARY,
  notesOf,
  summarize,
  summarizeAll,
  tasksOf,
  type CardSummary,
  type DueTask,
} from "./rules";
import type { CardBoard, CardNote, CardRef, CardTask } from "./types";

const NONE_TASKS: CardTask[] = [];
const NONE_NOTES: CardNote[] = [];
const NONE_DUE: DueTask[] = [];

/** A card's tasks, in order. */
export function useCardTasks(ref: CardRef | null): CardTask[] {
  const tasks = useCardTasksStore((s) => s.tasks);
  return useMemo(() => (ref ? tasksOf(tasks, ref) : NONE_TASKS), [tasks, ref?.board, ref?.id]); // eslint-disable-line react-hooks/exhaustive-deps
}

/** A card's notes, newest first. */
export function useCardNotes(ref: CardRef | null): CardNote[] {
  const notes = useCardTasksStore((s) => s.notes);
  return useMemo(() => (ref ? notesOf(notes, ref) : NONE_NOTES), [notes, ref?.board, ref?.id]); // eslint-disable-line react-hooks/exhaustive-deps
}

/** Who owns a card, by the unified people store: contact's owner or team member's sponsor. */
function useOwnerOf(): (ref: CardRef) => string | null {
  const people = usePeopleStore((s) => s.people);
  return useMemo(() => {
    const owners = new Map(
      people.map((p) => [p.id, isContact(p) ? contactOwnerId(p) : (p.sponsorId ?? null)]),
    );
    return (ref) => owners.get(ref.id) ?? null;
  }, [people]);
}

/** One card's summary (the card panel and the profile). */
export function useCardSummary(ref: CardRef): CardSummary {
  const tasks = useCardTasks(ref);
  const notes = useCardNotes(ref);
  const timeZone = useWorkspaceTimezone();
  const ownerOf = useOwnerOf();
  const owner = ownerOf(ref);
  return useMemo(
    () =>
      tasks.length || notes.length
        ? summarize(tasks, notes, { now: new Date(), timeZone, ownerId: owner })
        : EMPTY_SUMMARY,
    [tasks, notes, timeZone, owner],
  );
}

/**
 * The summaries of every card on one board that has a task or a note, by the card's own id.
 * A card with none has no entry: nothing is drawn for it.
 */
export function useCardSummaries(board: CardBoard): ReadonlyMap<string, CardSummary> {
  const tasks = useCardTasksStore((s) => s.tasks);
  const notes = useCardTasksStore((s) => s.notes);
  const timeZone = useWorkspaceTimezone();
  const ownerOf = useOwnerOf();
  return useMemo(() => {
    const all = summarizeAll(
      tasks.filter((t) => (board === "recruiting" ? t.personId : t.entryId)),
      notes.filter((n) => (board === "recruiting" ? n.personId : n.entryId)),
      { now: new Date(), timeZone, ownerOf },
    );
    const prefix = `${board}:`;
    return new Map([...all].map(([k, v]) => [k.slice(prefix.length), v] as const));
  }, [tasks, notes, timeZone, ownerOf, board]);
}

/** The two people a task on this card may go to: the card's owner and you (one when they are the same). */
export function useAssigneeChoices(ref: CardRef): string[] {
  const viewer = useViewer();
  const ownerOf = useOwnerOf();
  const owner = ownerOf(ref);
  return useMemo(() => (viewer ? assigneeChoices(owner, viewer.personId) : []), [viewer, owner]);
}

/**
 * The viewer's open tasks due today or overdue (in the team's calendar), for Home: assigned to them,
 * or unassigned on a card they own. Archived contacts, cards off the board, and "Do not contact"
 * cards leave theirs out.
 */
export function useDueTasks(): DueTask[] {
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  const ids = useVisibleIds();
  const tasks = useCardTasksStore((s) => s.tasks);
  const people = usePeopleStore((s) => s.people);
  const cards = usePipelineStore((s) => s.cards);
  const steps = usePipelineStore((s) => s.steps);
  const hides = usePipelineStore((s) => s.hides);
  const moves = usePipelineStore((s) => s.moves);
  const uplineRows = useRemoteStore((s) => s.chain);
  const def = useBoardDef("recruiting");
  const uplines = useMemo(() => uplineRows.map((c) => c.personId), [uplineRows]);
  const customerCards = useCustomerPipelineStore((s) => s.cards);
  const skip = useDoNotContactIds();
  const timeZone = useWorkspaceTimezone();
  return useMemo(() => {
    if (!viewer || viewer.role === "candidate" || !tasks.some((t) => !t.done && t.dueDate))
      return NONE_DUE;
    const map = new Map<string, { ownerId: string; name: string; customerId?: string | null }>();
    const stored = new Map(cards.map((c) => [c.personId, c]));
    // Registered people whose card is in progress after Registered (none unless a team has steps there).
    const inProgress = registeredInProgressIds(
      people.filter((p) => p.sponsorId && ids.has(p.id) && !skip.has(p.id)),
      { people, steps, hides, cards, moves, uplines, def, timeZone, now: new Date() },
    );
    for (const p of people) {
      if (!ids.has(p.id) || isArchived(p) || skip.has(p.id)) continue;
      const c = stored.get(p.id);
      if (c?.droppedAt || c?.column === "do_not_contact") continue;
      if (isContact(p)) {
        const owner = contactOwnerId(p);
        const onBoard = p.bizClass === "prospect" || Boolean(c);
        if (!owner || !onBoard || !canSeeRecruitingFor(viewer, p, privacy, people)) continue;
        map.set(`recruiting:${p.id}`, { ownerId: owner, name: p.name });
      } else if (inProgress.has(p.id) && p.sponsorId) {
        map.set(`recruiting:${p.id}`, { ownerId: p.sponsorId, name: p.name });
      }
    }
    const storedCustomer = new Map(customerCards.map((c) => [c.entryId, c]));
    for (const p of visibleCustomerContacts(people, viewer, privacy)) {
      if (skip.has(p.id)) continue;
      if (storedCustomer.get(p.id)?.column === "do_not_contact") continue;
      const owner = contactOwnerId(p);
      if (!owner) continue;
      map.set(`customer:${p.id}`, {
        ownerId: owner,
        name: p.name,
        customerId: p.bizClass === "customer" ? p.id : null,
      });
    }
    const due = dueTasksFor(tasks, viewer.personId, map, { now: new Date(), timeZone });
    return due.length ? due : NONE_DUE;
  }, [
    viewer,
    privacy,
    ids,
    tasks,
    people,
    cards,
    customerCards,
    skip,
    timeZone,
    steps,
    hides,
    moves,
    uplines,
    def,
  ]);
}

/**
 * Who a task or note names: the person's name and stage, for anyone on the team (the card's owner or
 * an upline who is not in the viewer's own view come from the directory). Undefined for nobody.
 */
export function usePersonLookup(): (
  id: string | null | undefined,
) => { name: string; stage: import("@/stores/peopleStore").BizClass | undefined } | undefined {
  const people = useChatPeople();
  return useMemo(
    () => (id) => {
      const p = id ? people.get(id) : undefined;
      return p ? { name: p.name, stage: p.stage } : undefined;
    },
    [people],
  );
}

export interface CardTaskLookup {
  task: CardTask;
  board: CardBoard;
  cardId: string;
  cardName: string | null;
}

/** Visible card tasks keyed by id, with their board and card subject's name (for Inbox notifications). */
export function useCardTaskIndex(): ReadonlyMap<string, CardTaskLookup> {
  const tasks = useCardTasksStore((s) => s.tasks);
  const people = usePeopleStore((s) => s.people);
  const ids = useVisibleIds();
  const viewer = useViewer();
  const privacy = useUplinePrivacyMap();
  return useMemo(() => {
    const out = new Map<string, CardTaskLookup>();
    if (!viewer || viewer.role === "candidate") return out;
    const byId = new Map(people.map((p) => [p.id, p]));
    for (const task of tasks) {
      if (task.personId && ids.has(task.personId)) {
        const p = byId.get(task.personId);
        if (p && (!isContact(p) || canSeeRecruitingFor(viewer, p, privacy, people))) {
          out.set(task.id, {
            task,
            board: "recruiting",
            cardId: task.personId,
            cardName: p.name,
          });
        }
      } else if (task.entryId && ids.has(task.entryId)) {
        const p = byId.get(task.entryId);
        if (p && isContact(p) && canSeeContactFor(viewer, p, privacy, people)) {
          out.set(task.id, {
            task,
            board: "customer",
            cardId: task.entryId,
            cardName: p.name,
          });
        }
      }
    }
    return out;
  }, [tasks, people, ids, viewer, privacy]);
}
