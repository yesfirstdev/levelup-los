import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { format } from "date-fns";
import { ClockAlert, MoveRight, Undo2, UserMinus } from "lucide-react";
import { RatingChip, SectionCard, ToneChip, Sensitive } from "@/components/brand";
import { Button } from "@/components/ui/button";
import { toastWithUndo } from "@/components/log/quickLog";
import {
  canSeeRecruitingFor,
  dropPipelineCard,
  isArchived,
  isContact,
  moveChoices,
  parseDate,
  restorePipelineCard,
  useCardSummary,
  useCurrentUser,
  useProspectPipeline,
  useStageNames,
  useUplinePrivacyMap,
  useVisiblePeople,
  type CrmPerson,
} from "@/data";
import { MoveMenu } from "@/modules/pipeline/moveCard";
import { useMoveCard } from "@/modules/pipeline/useMoveCard";
import { ageLong } from "@/modules/pipeline/format";
import { CardFollowups } from "@/modules/pipeline/CardFollowups";
import { CardMeta } from "@/modules/pipeline/CardMeta";

const LINK =
  "rounded-sm text-primary hover:underline focus-visible:outline-2 focus-visible:outline-ring";

/**
 * Recruiting status, move menu, tasks/notes and pipeline history.
 * For Contacts, always renders Recruiting status (respecting upline privacy)
 * so both customer & recruiting appear side-by-side on the unified profile.
 */
export function PipelineCard({ person }: { person: CrmPerson }) {
  const me = useCurrentUser();
  const people = useVisiblePeople({ includeArchived: true });
  const privacyMap = useUplinePrivacyMap();
  const p = useProspectPipeline(person.id);
  const names = useStageNames("recruiting");
  const { move, dialog } = useMoveCard(p?.columns ?? []);
  const summary = useCardSummary({ board: "recruiting", id: person.id });
  const [all, setAll] = useState(false);

  const contactPerson = isContact(person);
  const viewer = { personId: me.personId, role: me.role };
  const canSeeRec =
    me.role !== "candidate" &&
    (!contactPerson || canSeeRecruitingFor(viewer, person, privacyMap, people));

  if (!canSeeRec) return null;

  if (!p) {
    if (!contactPerson) return null;
    return (
      <SectionCard
        title="Recruiting status"
        action={
          !isArchived(person) ? (
            <Link to="/pipeline" search={{ board: "recruiting" }} className={LINK}>
              Recruiting pipeline
            </Link>
          ) : undefined
        }
      >
        <p className="text-[13px] text-muted-foreground">
          {isArchived(person)
            ? "Archived contact — not active on the recruiting pipeline."
            : "Not in the recruiting pipeline yet."}
        </p>
      </SectionCard>
    );
  }

  const history = all ? p.history : p.history.slice(0, 4);

  return (
    <SectionCard
      title={contactPerson ? "Recruiting status" : "Pipeline"}
      action={
        <Link to="/pipeline" search={{ board: "recruiting", person: person.id }} className={LINK}>
          Open board
        </Link>
      }
    >
      {p.onBoard && p.column && (
        <div className="grid gap-2 rounded-[10px] bg-surface-2 px-3.5 py-3">
          <span className="text-[10px] font-extrabold uppercase tracking-[.08em] text-faint">
            {names.band(p.column.band)}
          </span>
          <div className="flex flex-wrap items-center gap-2 text-[14px]">
            <b>{p.ownStep ?? p.column.label}</b>
            <RatingChip rating={person.rating ?? p.card?.rating} />
            {p.stale && (
              <ToneChip tone="warn" icon={ClockAlert}>
                No movement in {ageLong(p.days)}
              </ToneChip>
            )}
          </div>
          <span className="text-[12px] text-muted-foreground">
            {p.days === 0 ? "Moved here today" : `Here for ${ageLong(p.days)}`}
          </span>
          <CardMeta summary={summary} ownerId={person.sponsorId ?? person.ownerId ?? null} />
          {p.canMove && (
            <MoveMenu
              columns={moveChoices("prospect", p.columns)}
              current={p.column.id}
              align="start"
              onMove={(to) => move(person.id, person.name, to)}
            >
              <Button variant="soft" size="sm" className="justify-self-start">
                <MoveRight /> Move to…
              </Button>
            </MoveMenu>
          )}
        </div>
      )}
      {p.onBoard && p.column && <CardFollowups card={{ board: "recruiting", id: person.id }} />}
      {p.registered && (
        <div className="grid gap-2 rounded-[10px] bg-surface-2 px-3.5 py-3">
          <span className="text-[10px] font-extrabold uppercase tracking-[.08em] text-faint">
            {names.band(p.registered.column.band)}
          </span>
          <div className="flex flex-wrap items-center gap-2 text-[14px]">
            <b>{p.registered.column.label}</b>
            {p.registered.stale && (
              <ToneChip tone="warn" icon={ClockAlert}>
                No movement in {ageLong(p.registered.days)}
              </ToneChip>
            )}
          </div>
          <span className="text-[12px] text-muted-foreground">
            {p.registered.days === 0
              ? "Moved here today"
              : `Here for ${ageLong(p.registered.days)}`}
          </span>
          <CardMeta summary={summary} ownerId={person.sponsorId ?? null} />
          {p.canMove && (
            <div className="flex flex-wrap gap-2">
              <MoveMenu
                columns={moveChoices("registered", p.columns)}
                bands={[{ id: "registered", label: names.name("registered") }]}
                current={p.registered.column.id}
                align="start"
                onMove={(to) => move(person.id, person.name, to)}
              >
                <Button variant="soft" size="sm" className="justify-self-start">
                  <MoveRight /> Move to…
                </Button>
              </MoveMenu>
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  const undo = dropPipelineCard(person.id);
                  if (undo)
                    toastWithUndo(`${person.name} taken off the board`, undo, {
                      description: "They stay on your People list.",
                      undoneMessage: "Back on the board",
                    });
                }}
              >
                <UserMinus /> Take off the board
              </Button>
            </div>
          )}
        </div>
      )}
      {p.registered && <CardFollowups card={{ board: "recruiting", id: person.id }} />}
      {p.registeredDropped && p.canMove && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] bg-surface-2 px-3.5 py-3 text-[13px]">
          <span className="text-muted-foreground">Taken off the board for now.</span>
          <Button size="sm" variant="soft" onClick={() => restorePipelineCard(person.id)}>
            <Undo2 /> Put back
          </Button>
        </div>
      )}
      {p.dropped && p.canMove && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] bg-surface-2 px-3.5 py-3 text-[13px]">
          <span className="text-muted-foreground">Taken off the board for now.</span>
          <Button size="sm" variant="soft" onClick={() => restorePipelineCard(person.id)}>
            <Undo2 /> Put back
          </Button>
        </div>
      )}
      {history.length > 0 ? (
        <ol className="grid gap-1.5 text-[12.5px]" aria-label="Pipeline history">
          {history.map((h) => (
            <li key={h.id} className="flex items-baseline gap-2">
              <span
                className={
                  h.to === h.milestone
                    ? "size-2 shrink-0 translate-y-[-1px] rounded-full bg-amber-strong"
                    : "size-2 shrink-0 translate-y-[-1px] rounded-full bg-track"
                }
                aria-hidden="true"
              />
              <span className="min-w-0 flex-1">
                <b className="font-semibold">{h.toLabel}</b>
                <span className="text-muted-foreground">
                  {" "}
                  · by <Sensitive kind="name">{h.by}</Sensitive>
                </span>
              </span>
              <span className="shrink-0 text-[11.5px] text-faint">
                {format(parseDate(h.at), "MMM d")}
              </span>
            </li>
          ))}
        </ol>
      ) : p.registered ? null : (
        <p className="text-[12.5px] text-muted-foreground">
          Not moved yet: they started in {names.name("contact")}.
        </p>
      )}
      {p.history.length > 4 && (
        <button
          type="button"
          onClick={() => setAll((v) => !v)}
          className={`${LINK} justify-self-start text-[12.5px] font-semibold`}
        >
          {all ? "Show less" : `Show all ${p.history.length}`}
        </button>
      )}
      {dialog}
    </SectionCard>
  );
}
