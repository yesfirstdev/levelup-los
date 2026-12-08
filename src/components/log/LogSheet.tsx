import { useState } from "react";
import { useNavigate } from "@tanstack/react-router";
import { toast } from "sonner";
import {
  Activity,
  BookOpen,
  CalendarCheck,
  CalendarDays,
  CalendarPlus,
  ChevronRight,
  MessageCircle,
  Phone,
  Presentation,
  Repeat,
  ShoppingBag,
  Store,
  UserPlus,
  Users,
} from "lucide-react";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { useIsDesktop } from "@/hooks/use-media-query";
import { cn } from "@/lib/utils";
import { EventFormDialog } from "@/modules/events/EventFormDialog";
import {
  getLearning,
  getTeamChatId,
  sendMessage,
  useCanManageEvents,
  useChatAccess,
  useCurrentUser,
  useFeature,
  useUiStore,
  useUnlocks,
  type CrmEvent,
  type LogTab,
} from "@/data";
import { OptionGrid, type Option } from "./parts";
import { ContactForm, LearningForm, NewContactForm, RecruitTouchForm, SaleForm } from "./forms";
import { AttendanceForm } from "./AttendanceForm";

type Recruit = "new" | "plan" | "followup" | "meeting";
type Sell = "sale" | "customer" | "reorder";
type Root = "activity" | "learning" | "checkin" | "event";

type Step =
  | { view: "menu" }
  | { view: "activity" }
  | { view: "recruiting"; kind?: Recruit }
  | { view: "selling"; kind?: Sell }
  | { view: "learning" }
  | { view: "checkin" }
  | { view: "events" }
  | { view: "attendance" };

/** Map the legacy `openLog({ tab })` targets onto the new flow. */
function initialStep(tab?: LogTab): Step {
  switch (tab) {
    case "learning":
      return { view: "learning" };
    case "checkin":
      return { view: "checkin" };
    case "customer":
      return { view: "selling", kind: "customer" };
    case "sale":
      return { view: "selling", kind: "sale" };
    case "attendance":
      return { view: "attendance" };
    default:
      return { view: "menu" };
  }
}

const ROOT: Option<Root>[] = [
  { value: "activity", label: "Activity", hint: "Recruiting or selling", icon: Activity },
  { value: "learning", label: "Learning", hint: "Pages, podcasts, workshops", icon: BookOpen },
  { value: "checkin", label: "Check-in", hint: "With your team", icon: MessageCircle },
  { value: "event", label: "Events", hint: "Who came, or a new event", icon: CalendarDays },
];
/** The Activity option before the recruiting pipeline unlocks: straight to selling. */
const SELLING_ROOT: Option<Root> = {
  value: "activity",
  label: "Selling",
  hint: "Customers and sales",
  icon: Store,
};
const EVENTS: Option<"attendance" | "new">[] = [
  {
    value: "attendance",
    label: "Went to an event",
    hint: "In person or virtual",
    icon: CalendarCheck,
  },
  { value: "new", label: "New event", hint: "Night Owls to conferences", icon: CalendarPlus },
];
const AREAS: Option<"recruiting" | "selling">[] = [
  { value: "recruiting", label: "Recruiting", hint: "Prospects and plans", icon: Users },
  { value: "selling", label: "Selling", hint: "Customers and sales", icon: Store },
];
const RECRUIT: Option<Recruit>[] = [
  { value: "new", label: "New contact", hint: "Met someone new", icon: UserPlus },
  { value: "plan", label: "Showed the plan", hint: "Plan or meeting", icon: Presentation },
  { value: "followup", label: "Follow-up", hint: "Called or met again", icon: Phone },
  { value: "meeting", label: "Booked a meeting", hint: "Date set", icon: CalendarCheck },
];
const SELL: Option<Sell>[] = [
  { value: "sale", label: "Made a sale", hint: "To a customer", icon: ShoppingBag },
  { value: "customer", label: "Customer contact", hint: "Checked in", icon: MessageCircle },
  { value: "reorder", label: "Reorder", hint: "Repeat order", icon: Repeat },
];

/**
 * The global Log sheet: Log → Activity → Recruiting or Selling → what
 * happened, plus Learning, Check-in and New event. Anything logged can be
 * shared to Daily wins as a win card pointing at the same record. Rendered
 * once by the AppShell; open it with `openLog({ tab?, personId? })` (legacy
 * tabs map to: learning, checkin, customer → Selling › Customer contact,
 * sale → Selling › Made a sale). Right side sheet on desktop, bottom sheet on
 * phones.
 */
export function LogSheet() {
  const { open, tab, personId, editLearningId } = useUiStore((s) => s.logSheet);
  const closeLog = useUiStore((s) => s.closeLog);
  const desktop = useIsDesktop();
  const navigate = useNavigate();
  const access = useChatAccess();
  const chats = useFeature("chats");
  const [eventOpen, setEventOpen] = useState(false);

  const onEventCreated = (e: CrmEvent) => {
    navigate({ to: "/events/$id", params: { id: e.id } });
    if (!access.eligible || !chats) return;
    toast.success(`${e.name} created`, {
      action: {
        label: "Post in Main chat",
        onClick: () => {
          const r = sendMessage({
            conversationId: getTeamChatId("main"),
            card: { type: "event", eventId: e.id },
          });
          if (r) toast.success("Posted in Main chat");
        },
      },
    });
  };

  return (
    <>
      <Sheet open={open} onOpenChange={(o) => !o && closeLog()}>
        <SheetContent
          side={desktop ? "right" : "bottom"}
          // Escape in an open dropdown (e.g. the book list) closes just the dropdown.
          onEscapeKeyDown={(e) => {
            if ((e.target as HTMLElement).getAttribute?.("aria-expanded") === "true")
              e.preventDefault();
          }}
          className={cn(
            "flex flex-col gap-0 p-0",
            desktop ? "w-full sm:max-w-md" : "max-h-[92dvh] rounded-t-card pb-safe",
          )}
        >
          {!desktop && (
            <span
              className="mx-auto mt-2.5 h-1 w-10 shrink-0 rounded-full bg-line"
              aria-hidden="true"
            />
          )}
          <SheetHeader className="border-b border-line px-5 pb-3 pt-3.5 text-left lg:pt-4">
            <SheetTitle className="text-base font-extrabold">Log</SheetTitle>
            <SheetDescription className="text-[12.5px]">
              Record activity, learning or a check-in.
              {chats && access.eligible && " Share it as a win in one tap."}
            </SheetDescription>
          </SheetHeader>
          {/* Remount each time the sheet opens so it starts at the requested step. */}
          {open && (
            <LogFlow
              key={`${tab ?? ""}:${personId ?? ""}:${editLearningId ?? ""}`}
              tab={tab}
              personId={personId}
              editLearningId={editLearningId}
              onNewEvent={() => {
                closeLog();
                setEventOpen(true);
              }}
            />
          )}
        </SheetContent>
      </Sheet>
      <EventFormDialog open={eventOpen} onOpenChange={setEventOpen} onCreated={onEventCreated} />
    </>
  );
}

function LogFlow({
  tab,
  personId,
  editLearningId,
  onNewEvent,
}: {
  tab?: LogTab;
  personId?: string;
  editLearningId?: string;
  onNewEvent: () => void;
}) {
  const user = useCurrentUser();
  // Editing a logged entry: the sheet is only that form (no other tabs, no way
  // back to the menu), and the entry is read once, as it was when opened.
  const [editing] = useState(() => {
    const found = editLearningId ? getLearning(editLearningId) : undefined;
    return found?.personId === user.personId ? found : undefined;
  });
  const candidate = user.role === "candidate";
  const [step, setStep] = useState<Step>(() => (editing ? { view: "learning" } : initialStep(tab)));
  const manage = useCanManageEvents();
  // Recruiting unlocks with the recruiting pipeline (First sponsor); before
  // that, Activity is selling only.
  const recruiting = useUnlocks().can.pipeline;
  const root = candidate
    ? ROOT.filter((o) => o.value !== "activity")
    : recruiting
      ? ROOT
      : ROOT.map((o) => (o.value === "activity" ? SELLING_ROOT : o));
  const eventOptions = manage ? EVENTS : EVENTS.filter((o) => o.value !== "new");

  const crumbs: { label: string; to?: Step }[] = editing
    ? []
    : [{ label: "Log", to: { view: "menu" } }];
  if (
    recruiting &&
    (step.view === "activity" || step.view === "recruiting" || step.view === "selling")
  ) {
    crumbs.push({ label: "Activity", to: { view: "activity" } });
  }
  if (step.view === "recruiting") crumbs.push({ label: "Recruiting" });
  if (step.view === "selling") crumbs.push({ label: "Selling" });
  if (step.view === "learning") crumbs.push({ label: "Learning" });
  if (step.view === "checkin") crumbs.push({ label: "Check-in" });
  if (step.view === "events" || step.view === "attendance")
    crumbs.push({ label: "Events", to: { view: "events" } });
  if (step.view === "attendance") crumbs.push({ label: "Went to an event" });

  return (
    <div className="min-h-0 flex-1 overflow-y-auto px-5 pb-5 pt-3.5">
      {step.view !== "menu" && (
        <nav aria-label="Log steps" className="mb-3">
          <ol className="flex flex-wrap items-center gap-1.5 text-[11.5px] text-muted-foreground">
            {crumbs.map((c, i) => {
              const last = i === crumbs.length - 1;
              return (
                <li key={c.label} className="flex items-center gap-1.5">
                  {last || !c.to ? (
                    <b className="font-bold text-foreground" aria-current="step">
                      {c.label}
                    </b>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setStep(c.to!)}
                      className="rounded hover:text-foreground hover:underline focus-visible:outline-2 focus-visible:outline-ring"
                    >
                      {c.label}
                    </button>
                  )}
                  {!last && <ChevronRight className="size-3" aria-hidden="true" />}
                </li>
              );
            })}
          </ol>
        </nav>
      )}

      {step.view === "menu" && (
        <OptionGrid
          label="What do you want to log?"
          options={root}
          onChange={(v) => {
            if (v === "event") setStep({ view: "events" });
            else if (v === "activity") setStep({ view: recruiting ? "activity" : "selling" });
            else setStep({ view: v });
          }}
        />
      )}

      {step.view === "activity" && (
        <OptionGrid
          label="Recruiting or selling"
          options={AREAS}
          onChange={(v) => setStep({ view: v })}
        />
      )}

      {step.view === "recruiting" && (
        <div className="grid gap-4">
          <OptionGrid
            label="Entry type"
            options={RECRUIT}
            value={step.kind}
            onChange={(kind) => setStep({ view: "recruiting", kind })}
          />
          {step.kind === "new" && <NewContactForm key="new" />}
          {step.kind && step.kind !== "new" && (
            <RecruitTouchForm
              key={step.kind}
              kind={
                step.kind === "plan" ? "plan" : step.kind === "followup" ? "followup" : "meeting"
              }
            />
          )}
        </div>
      )}

      {step.view === "selling" && (
        <div className="grid gap-4">
          <OptionGrid
            label="Entry type"
            options={SELL}
            value={step.kind}
            onChange={(kind) => setStep({ view: "selling", kind })}
          />
          {step.kind === "sale" && (
            <SaleForm key="sale" initialCustomerId={tab === "sale" ? personId : undefined} />
          )}
          {step.kind === "reorder" && <SaleForm key="reorder" reorder />}
          {step.kind === "customer" && (
            <ContactForm
              key="customer"
              kind="customer"
              initialPersonId={tab === "customer" ? personId : undefined}
            />
          )}
        </div>
      )}

      {step.view === "events" && (
        <OptionGrid
          label="Events"
          options={eventOptions}
          onChange={(v) => (v === "new" ? onNewEvent() : setStep({ view: "attendance" }))}
        />
      )}
      {step.view === "attendance" && (
        <AttendanceForm initialPersonId={tab === "attendance" ? personId : undefined} />
      )}

      {step.view === "learning" && <LearningForm editing={editing} />}
      {step.view === "checkin" && (
        <ContactForm kind="team" initialPersonId={tab === "checkin" ? personId : undefined} />
      )}
    </div>
  );
}

export { LogButton } from "./LogButton";
