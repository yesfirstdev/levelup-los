import { pageTitle } from "@/lib/brand";
import { useState } from "react";
import { createFileRoute, Link, useNavigate, useRouter } from "@tanstack/react-router";
import { quickCheckIn, toastWithUndo } from "@/components/log/quickLog";
import { displayPhone } from "@/lib/phone";
import {
  BookOpen,
  Check,
  GitBranch,
  IdCard,
  Mail,
  MapPin,
  Phone,
  RotateCcw,
  ShoppingBag,
  UserRoundSearch,
} from "lucide-react";
import { toast } from "sonner";
import {
  EMPTY_CONTACT_SPEND,
  archiveContact,
  canArchiveContactFor,
  canEditContactFor,
  canSeeRecruitingFor,
  canSeeTags,
  contactOwnerId,
  daysSince,
  effectiveBizClass,
  getPerson,
  getPersonShowRate,
  isArchived,
  isContact,
  isRegistered,
  learningStreak,
  localDate,
  missingRequiredFields,
  openLog,
  restoreContact,
  useAttendancesForPerson,
  useContactMetrics,
  useCurrentUser,
  useCustomerBoard,
  useCustomerColumns,
  useCustomerCounts,
  useCustomersOf,
  useDownline,
  useEvents,
  useLastContact,
  useLearning,
  usePerson,
  usePersonKinds,
  usePipelineColumns,
  useRecruitingBoard,
  useSponsorChain,
  useStageNames,
  useUnlocks,
  useUplinePrivacyMap,
  useVisiblePeople,
  type BoardCard,
  type CrmPerson,
} from "@/data";
import {
  Breadcrumbs,
  EmptyState,
  PersonTypeChip,
  RatingChip,
  SectionCard,
  Sensitive,
  StageChip,
  StatStrip,
  ToneChip,
  useIsDesktop,
  type Crumb,
} from "@/components/brand";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { SignInCard } from "@/modules/invites/SignInCard";
import { ProfilePathCard } from "@/modules/growth/GrowthPath";
import { PipelineCard } from "@/modules/people/PipelineCard";
import { ReferralsCard } from "@/modules/people/ReferralsCard";
import { StatsAccessCard } from "@/modules/pipeline/StatsSharing";
import { EventsCard, EventsTab, NextEventCard } from "@/modules/people/Events";
import { TeamCard } from "@/modules/people/TeamCard";
import { CustomersCard, CustomersTab } from "@/modules/people/Customers";
import {
  ArchivedContactBanner,
  CustomerStatusAndPurchasesCard,
  TierAndHeatCard,
} from "@/modules/people/ContactOverviewCards";
import {
  DeletePersonDialog,
  DetailsTab,
  TagList,
  type DetailsPermissions,
} from "@/modules/people/DetailsTab";
import { FeedList } from "@/modules/people/ActivityFeed";
import { usePersonFeed } from "@/modules/people/feed";
import { ProfileHero, type HeroAction } from "@/modules/people/Hero";
import { daysLabel, FIELD_LABEL, firstName, fmtMoney } from "@/modules/people/format";
import { fmtUsd } from "@/modules/people-list/model";

export const Route = createFileRoute("/people/$id")({
  // The name for the tab title; a person you can't see stays "Person".
  loader: ({ params }) => ({ name: getPerson(params.id)?.name }),
  head: ({ loaderData }) => ({
    meta: [{ title: pageTitle(loaderData?.name ?? "Person") }],
  }),
  component: PersonPage,
});

const PAGE = "grid gap-[18px] px-4 py-5 lg:px-[26px] lg:py-[22px]";

function PersonPage() {
  const { id } = Route.useParams();
  return <PersonProfile key={id} id={id} />;
}

function PersonProfile({ id }: { id: string }) {
  // Missing, crossline, and private contacts return undefined; archived contacts resolve cleanly.
  const person = usePerson(id);
  if (!person) {
    return (
      <div className={PAGE}>
        <ProfileCrumbs current="Person not found" />
        <EmptyState
          className="mt-6"
          icon={<UserRoundSearch />}
          title="Person not found"
          body="They may have been deleted, or they're not on your list or team."
          action={
            <Button asChild variant="soft">
              <Link to="/people">Back to People</Link>
            </Button>
          }
        />
      </div>
    );
  }
  return isContact(person) ? (
    <UnifiedContactProfile person={person} />
  ) : (
    <TeamMemberProfile person={person} />
  );
}

// ---------------------------------------------------------------------------
// Shared pieces
// ---------------------------------------------------------------------------

/** "People › <Name>" breadcrumb (never legacy /customers). */
function ProfileCrumbs({ current }: { current: string }) {
  const unlocks = useUnlocks();
  const parent: Crumb | null = unlocks.can.people
    ? { label: "People", link: { to: "/people" } }
    : null;
  if (!parent) return null;
  return <Breadcrumbs items={[parent, { label: current, sensitive: "name" }]} />;
}

function MissingChip({ person, onFix }: { person: CrmPerson; onFix?: () => void }) {
  const missing = missingRequiredFields(person);
  if (!missing.length) return null;
  const text = `Missing ${missing.map((k) => FIELD_LABEL[k] ?? k).join(", ")}`;
  const chip = (
    <ToneChip tone="warn" className="text-[11px]">
      {text}
    </ToneChip>
  );
  if (!onFix) return chip;
  return (
    <button
      type="button"
      onClick={onFix}
      className="rounded-full focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
      title="Fill in the missing details"
    >
      {chip}
    </button>
  );
}

const DESKTOP_TAB_LIST =
  "h-auto w-full justify-start gap-1 rounded-none border-b border-line bg-transparent p-0";
const DESKTOP_TAB =
  "-mb-px flex-none rounded-none border-b-2 border-transparent px-3 py-2 text-[13px] text-muted-foreground data-[state=active]:border-primary data-[state=active]:bg-transparent data-[state=active]:text-foreground data-[state=active]:shadow-none focus-visible:ring-offset-0";
const PHONE_TAB_LIST = "grid h-auto w-full rounded-[10px] bg-surface-2 p-[3px]";
const PHONE_TAB =
  "rounded-lg px-1 py-1.5 text-[11.5px] text-muted-foreground data-[state=active]:bg-card data-[state=active]:text-foreground";

function TabBar({
  tabs,
  isDesktop,
}: {
  tabs: { value: string; label: string; phone?: boolean }[];
  isDesktop: boolean;
}) {
  const shown = isDesktop ? tabs : tabs.filter((t) => t.phone !== false);
  return (
    <TabsList
      className={isDesktop ? DESKTOP_TAB_LIST : PHONE_TAB_LIST}
      style={
        isDesktop ? undefined : { gridTemplateColumns: `repeat(${shown.length}, minmax(0, 1fr))` }
      }
    >
      {shown.map((t) => (
        <TabsTrigger key={t.value} value={t.value} className={isDesktop ? DESKTOP_TAB : PHONE_TAB}>
          {t.label}
        </TabsTrigger>
      ))}
    </TabsList>
  );
}

const LINK_BUTTON =
  "rounded-sm text-primary hover:underline focus-visible:outline-2 focus-visible:outline-ring";

function RecentActivityCard({
  personId,
  onShowAll,
  isDesktop,
}: {
  personId: string;
  onShowAll: () => void;
  isDesktop: boolean;
}) {
  const feed = usePersonFeed(personId);
  const [expanded, setExpanded] = useState(false);
  const items = expanded ? feed : feed.slice(0, 5);
  const more = feed.length > 5;
  return (
    <SectionCard
      title="Recent activity"
      action={
        more ? (
          <button
            type="button"
            onClick={() => (isDesktop ? onShowAll() : setExpanded((v) => !v))}
            className={LINK_BUTTON}
          >
            {isDesktop ? "All" : expanded ? "Show less" : `Show all ${feed.length}`}
          </button>
        ) : undefined
      }
    >
      <FeedList items={items} showSub={expanded} removable={expanded} />
    </SectionCard>
  );
}

function TagsCard({ tags, onEdit }: { tags?: string[]; onEdit?: () => void }) {
  if (!tags?.length && !onEdit) return null;
  return (
    <SectionCard
      title="Tags"
      action={
        onEdit ? (
          <button type="button" onClick={onEdit} className={LINK_BUTTON}>
            {tags?.length ? "Edit" : "Add"}
          </button>
        ) : undefined
      }
    >
      {tags?.length ? (
        <TagList tags={tags} />
      ) : (
        <p className="text-[12.5px] text-muted-foreground">No tags yet.</p>
      )}
    </SectionCard>
  );
}

function ActivityTab({ personId }: { personId: string }) {
  const feed = usePersonFeed(personId);
  return (
    <SectionCard title={`Activity${feed.length ? ` (${feed.length})` : ""}`}>
      <FeedList items={feed} showSub removable />
    </SectionCard>
  );
}

type MetaItem = { key: string; icon: typeof MapPin; content: React.ReactNode };

// ---------------------------------------------------------------------------
// Tier 1 — Team member profile (apprentice / IBO)
// ---------------------------------------------------------------------------

type BizTab = "overview" | "events" | "customers" | "details" | "activity";

function TeamMemberProfile({ person }: { person: CrmPerson }) {
  const navigate = useNavigate();
  const me = useCurrentUser();
  const isDesktop = useIsDesktop();
  const isSelf = me.personId === person.id;
  const isCandidate = me.role === "candidate";
  const stage = effectiveBizClass(person);
  const name = firstName(person.name);

  const [tab, setTab] = useState<BizTab>("overview");
  const [editing, setEditing] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [addCustomer, setAddCustomer] = useState(false);
  const activeTab: BizTab = !isDesktop && tab === "activity" ? "overview" : tab;

  const perms: DetailsPermissions = {
    canEdit: true,
    canEditStage: !isCandidate && !isSelf,
    canEditIds: !isCandidate,
    canDelete: !isCandidate && !isSelf,
  };
  const canEditEvents = !isCandidate;

  const chain = useSponsorChain(person.id, 1);
  const sponsor = chain.length && chain[0].id === person.sponsorId ? chain[0] : undefined;

  const lastContact = useLastContact(person.id);
  const learning = useLearning(person.id);
  const attendances = useAttendancesForPerson(person.id);
  const events = useEvents();
  const rate = getPersonShowRate(person.id, attendances, events);
  const customerCount = useCustomerCounts()[person.id] ?? 0;
  const ownCustomers = useCustomersOf(person.id);
  const volume = ownCustomers.reduce((s, c) => s + (c.monthlyVolume ?? 0), 0);
  const contactDays = daysSince(lastContact);
  const learnDays = daysSince(learning[0]?.date);
  const teamSize = useDownline(person.id).filter(isRegistered).length;
  const streak = learningStreak(learning);

  const stats = [
    isSelf
      ? { value: streak === 1 ? "1 day" : `${streak} days`, label: "Learning streak" }
      : {
          value: daysLabel(contactDays),
          label:
            contactDays === 0
              ? "Last contact"
              : contactDays === null
                ? "No contact logged"
                : "Since last contact",
        },
    {
      value: rate.eligible ? `${rate.pct}%` : "None yet",
      label: rate.eligible
        ? `Event show rate (${rate.attended} of ${rate.eligible})`
        : "Event show rate",
    },
    {
      value: String(customerCount),
      label:
        (customerCount === 1 ? "Customer" : "Customers") +
        (ownCustomers.length ? ` · ${fmtMoney(volume)}/mo` : ""),
    },
    isSelf
      ? {
          value: String(teamSize),
          label: teamSize === 1 ? "Person on your team" : "People on your team",
        }
      : {
          value: daysLabel(learnDays),
          label:
            learnDays === 0
              ? "Learning logged"
              : learnDays === null
                ? "No learning logged"
                : "Since learning logged",
        },
  ];

  const openDetailsEdit = () => {
    setTab("details");
    setEditing(true);
  };
  const openCustomers = (add?: boolean) => {
    setTab("customers");
    if (add) setAddCustomer(true);
  };

  const actions: HeroAction[] = isSelf
    ? [
        {
          label: "Log learning",
          short: "Learning",
          icon: BookOpen,
          primary: true,
          onClick: () => openLog({ tab: "learning" }),
        },
      ]
    : [
        {
          label: "Check in",
          icon: Check,
          primary: true,
          onClick: () =>
            void quickCheckIn(person.id, `Checked in with ${name}`, {
              description: "Logged for today",
            }),
        },
      ];

  const meta = [
    sponsor && {
      key: "sponsor",
      icon: GitBranch,
      content: (
        <span>
          Sponsored by{" "}
          <Link
            to="/people/$id"
            params={{ id: sponsor.id }}
            className="rounded-sm font-semibold text-primary hover:underline focus-visible:outline-2 focus-visible:outline-ring"
          >
            <Sensitive kind="name">{sponsor.name}</Sensitive>
          </Link>
        </span>
      ),
    },
    person.location && {
      key: "loc",
      icon: MapPin,
      content: <Sensitive kind="address">{person.location}</Sensitive>,
    },
    person.phone && {
      key: "phone",
      icon: Phone,
      content: <Sensitive kind="phone">{displayPhone(person.phone)}</Sensitive>,
    },
    (person.iboNumber || person.ltdNumber) && {
      key: "ids",
      icon: IdCard,
      content: (
        <Sensitive kind="id-number">
          {[
            person.iboNumber && `IBO# ${person.iboNumber}`,
            person.ltdNumber && `LTD# ${person.ltdNumber}`,
          ]
            .filter(Boolean)
            .join(" · ")}
        </Sensitive>
      ),
    },
  ].filter(Boolean) as MetaItem[];

  const tabs = [
    { value: "overview", label: "Overview" },
    { value: "events", label: "Events" },
    { value: "customers", label: "Customers" },
    { value: "details", label: "Details" },
    { value: "activity", label: "Activity", phone: false },
  ];

  return (
    <div className={PAGE}>
      <ProfileCrumbs current={person.name} />

      <ProfileHero
        person={person}
        stage={stage}
        isDesktop={isDesktop}
        chips={
          <>
            <StageChip stage={stage} />
            <MissingChip person={person} onFix={openDetailsEdit} />
          </>
        }
        phoneSub={
          sponsor ? (
            <span className="truncate">
              under <Sensitive kind="name">{sponsor.name}</Sensitive>
            </span>
          ) : undefined
        }
        meta={meta}
        contact={!isSelf}
        actions={actions}
        onEditDetails={openDetailsEdit}
        onDelete={perms.canDelete ? () => setDeleteOpen(true) : undefined}
      />
      {perms.canDelete && (
        <DeletePersonDialog
          person={person}
          open={deleteOpen}
          onOpenChange={setDeleteOpen}
          onDeleted={() => navigate({ to: "/people" })}
        />
      )}

      {isDesktop && <StatStrip items={stats} />}

      <Tabs value={activeTab} onValueChange={(v) => setTab(v as BizTab)} className="grid gap-4">
        <TabBar tabs={tabs} isDesktop={isDesktop} />

        <TabsContent value="overview" className="mt-0">
          {isDesktop ? (
            <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1.55fr)_minmax(0,1fr)]">
              <div className="grid min-w-0 content-start gap-4">
                <ProfilePathCard person={person} canEdit={perms.canEditStage} />
                <PipelineCard person={person} />
                <ReferralsCard person={person} />
                <EventsCard
                  person={person}
                  canEdit={canEditEvents}
                  onShowAll={() => setTab("events")}
                />
              </div>
              <div className="grid min-w-0 content-start gap-4">
                <SignInCard person={person} />
                <TeamCard person={person} />
                <CustomersCard person={person} onOpenTab={openCustomers} />
                <RecentActivityCard
                  personId={person.id}
                  isDesktop
                  onShowAll={() => setTab("activity")}
                />
                {canSeeTags(person, me.personId) && (
                  <TagsCard tags={person.tags} onEdit={openDetailsEdit} />
                )}
              </div>
            </div>
          ) : (
            <div className="grid gap-3">
              <SignInCard person={person} />
              <ProfilePathCard person={person} canEdit={perms.canEditStage} compact />
              <PipelineCard person={person} />
              <ReferralsCard person={person} />
              <NextEventCard person={person} canEdit={canEditEvents} />
              <StatStrip items={stats} />
              <TeamCard person={person} />
              <CustomersCard person={person} onOpenTab={openCustomers} />
              <RecentActivityCard
                personId={person.id}
                isDesktop={false}
                onShowAll={() => undefined}
              />
              {canSeeTags(person, me.personId) && (
                <TagsCard tags={person.tags} onEdit={openDetailsEdit} />
              )}
            </div>
          )}
        </TabsContent>

        <TabsContent value="events" className="mt-0">
          <EventsTab person={person} canEdit={canEditEvents} />
        </TabsContent>

        <TabsContent value="customers" className="mt-0">
          <CustomersTab person={person} addOpen={addCustomer} setAddOpen={setAddCustomer} />
        </TabsContent>

        <TabsContent value="details" className="mt-0">
          <div className="grid gap-4">
            <DetailsTab person={person} perms={perms} editing={editing} setEditing={setEditing} />
            {isSelf && <StatsAccessCard />}
          </div>
        </TabsContent>

        {isDesktop && (
          <TabsContent value="activity" className="mt-0">
            <ActivityTab personId={person.id} />
          </TabsContent>
        )}
      </Tabs>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tier 2 — Unified Contact profile (contact / prospect / customer)
// ---------------------------------------------------------------------------

type ContactTab = "overview" | "purchases" | "events" | "details" | "activity";

function findBoardCard(
  board: { bands: { columns: { cards: BoardCard[] }[] }[] } | null,
  personId: string,
): BoardCard | null {
  if (!board) return null;
  for (const band of board.bands) {
    for (const col of band.columns) {
      const hit = col.cards.find((c) => c.personId === personId);
      if (hit) return hit;
    }
  }
  return null;
}

function UnifiedContactProfile({ person }: { person: CrmPerson }) {
  const navigate = useNavigate();
  const router = useRouter();
  const me = useCurrentUser();
  const isDesktop = useIsDesktop();
  const visiblePeople = useVisiblePeople({ includeArchived: true });
  const privacyMap = useUplinePrivacyMap();
  const archived = isArchived(person);

  const viewer = { personId: me.personId, role: me.role };
  const isCandidate = me.role === "candidate";
  const canEdit = !isCandidate && canEditContactFor(viewer, person, privacyMap, visiblePeople);
  const canSeeRec = !isCandidate && canSeeRecruitingFor(viewer, person, privacyMap, visiblePeople);
  const canArchive =
    !isCandidate && canArchiveContactFor(viewer, person, privacyMap, visiblePeople);

  const ownerId = contactOwnerId(person);
  const owner = usePerson(ownerId ?? undefined);
  const spend = useContactMetrics(person.id) ?? EMPTY_CONTACT_SPEND;
  const kind = usePersonKinds()(person);
  const customerNames = useStageNames("customer");
  const recruitingNames = useStageNames("recruiting");
  const custCols = useCustomerColumns(me.personId);
  const recCols = usePipelineColumns(me.personId);
  const currentMonth = localDate().slice(0, 7);
  const custBoard = useCustomerBoard("team", currentMonth);
  const recBoard = useRecruitingBoard("team", currentMonth);
  const custCard = findBoardCard(custBoard, person.id);
  const recCard = findBoardCard(recBoard, person.id);

  const effectiveRating = person.rating ?? recCard?.rating ?? null;
  const customerStatusLabel = custCard
    ? (custCols.find((c) => c.id === custCard.column)?.label ?? customerNames.band(custCard.band))
    : person.bizClass === "customer"
      ? person.dittoSince
        ? customerNames.name("on_ditto")
        : customerNames.name("first_sale")
      : "Not contacted yet";
  const recruitingStatusLabel = !canSeeRec
    ? "Private"
    : recCard
      ? (recCols.find((c) => c.id === recCard.column)?.label ?? recruitingNames.band(recCard.band))
      : "Not in pipeline";

  const [tab, setTab] = useState<ContactTab>("overview");
  const [editing, setEditing] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const activeTab: ContactTab = !isDesktop && tab === "activity" ? "overview" : tab;

  const perms: DetailsPermissions = {
    canEdit: canEdit && !archived,
    canEditStage: false,
    canEditIds: false,
    canDelete: canEdit && canArchive,
  };
  const openDetailsEdit =
    canEdit && !archived
      ? () => {
          setTab("details");
          setEditing(true);
        }
      : undefined;

  const handleArchive = () => {
    const res = archiveContact(person.id);
    if (res.ok) {
      toastWithUndo(`${person.name} archived`, res.undo, {
        undoneMessage: `${person.name} restored`,
      });
      void router.invalidate();
    } else {
      toast.error(res.error);
    }
  };

  const handleRestore = () => {
    const res = restoreContact(person.id);
    if (res.ok) {
      toastWithUndo(`${person.name} restored`, res.undo, {
        undoneMessage: `${person.name} archived again`,
      });
      void router.invalidate();
    } else {
      toast.error(res.error);
    }
  };

  const stats = [
    {
      value: fmtUsd(spend.ltv),
      label: "Lifetime value (LTV)",
    },
    {
      value: spend.monthlyAvgSpend > 0 ? `${fmtUsd(spend.monthlyAvgSpend)}/mo` : "$0/mo",
      label: "Monthly Avg Spend",
    },
    {
      value: customerStatusLabel,
      label: "Customer status",
    },
    {
      value: recruitingStatusLabel,
      label: "Recruiting status",
    },
  ];

  const actions: HeroAction[] = archived
    ? canArchive
      ? [
          {
            label: "Restore",
            short: "Restore",
            icon: RotateCcw,
            primary: true,
            onClick: handleRestore,
          },
        ]
      : []
    : canEdit
      ? [
          {
            label: "Log sale",
            short: "Sale",
            icon: ShoppingBag,
            onClick: () => openLog({ tab: "sale", personId: person.id }),
          },
          {
            label: "Log contact",
            short: "Contact",
            icon: Check,
            primary: true,
            onClick: () => openLog({ tab: "customer", personId: person.id }),
          },
        ]
      : [];

  const ownsIt = owner?.id === me.personId;
  const ownerLink = owner ? (
    <Link
      to="/people/$id"
      params={{ id: owner.id }}
      className="rounded-sm font-semibold text-primary hover:underline focus-visible:outline-2 focus-visible:outline-ring"
    >
      <Sensitive kind="name">{owner.name}</Sensitive>
    </Link>
  ) : null;

  const meta = [
    ownerLink && {
      key: "owner",
      icon: GitBranch,
      content: ownsIt ? <span>Your contact</span> : <span>Contact of {ownerLink}</span>,
    },
    person.location && {
      key: "loc",
      icon: MapPin,
      content: <Sensitive kind="address">{person.location}</Sensitive>,
    },
    person.phone && {
      key: "phone",
      icon: Phone,
      content: <Sensitive kind="phone">{displayPhone(person.phone)}</Sensitive>,
    },
    person.email && {
      key: "email",
      icon: Mail,
      content: (
        <span className="truncate">
          <Sensitive kind="email">{person.email}</Sensitive>
        </span>
      ),
    },
  ].filter(Boolean) as MetaItem[];

  const tabs = [
    { value: "overview", label: "Overview" },
    { value: "purchases", label: "Purchases" },
    { value: "events", label: "Events" },
    { value: "details", label: "Details" },
    { value: "activity", label: "Activity", phone: false },
  ];

  return (
    <div className={PAGE}>
      <ProfileCrumbs current={person.name} />

      <ProfileHero
        person={person}
        stage={effectiveBizClass(person)}
        isDesktop={isDesktop}
        chips={
          <>
            {archived && <ToneChip tone="neutral">Archived</ToneChip>}
            {person.bizClass === "customer" ? (
              <StageChip stage="customer" />
            ) : (
              <PersonTypeChip type={kind.type ?? "contact"} />
            )}
            {person.listTier && <ToneChip tone="neutral">{person.listTier}-list</ToneChip>}
            <RatingChip rating={effectiveRating} />
            <MissingChip person={person} onFix={openDetailsEdit} />
          </>
        }
        phoneSub={
          ownsIt ? (
            <span>Your contact</span>
          ) : ownerLink ? (
            <span className="truncate">of {ownerLink}</span>
          ) : undefined
        }
        meta={meta}
        contact
        actions={actions}
        onEditDetails={openDetailsEdit}
        onArchive={!archived && canArchive ? handleArchive : undefined}
        onRestore={archived && canArchive ? handleRestore : undefined}
        onDelete={perms.canDelete ? () => setDeleteOpen(true) : undefined}
      />

      {archived && <ArchivedContactBanner canRestore={canArchive} onRestore={handleRestore} />}

      {perms.canDelete && (
        <DeletePersonDialog
          person={person}
          open={deleteOpen}
          onOpenChange={setDeleteOpen}
          onDeleted={() => navigate({ to: "/people" })}
        />
      )}

      <StatStrip items={stats} />

      <Tabs value={activeTab} onValueChange={(v) => setTab(v as ContactTab)} className="grid gap-4">
        <TabBar tabs={tabs} isDesktop={isDesktop} />

        <TabsContent value="overview" className="mt-0">
          {isDesktop ? (
            <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1.55fr)_minmax(0,1fr)]">
              <div className="grid min-w-0 content-start gap-4">
                <CustomerStatusAndPurchasesCard
                  person={person}
                  canEdit={canEdit}
                  archived={archived}
                />
                <PipelineCard person={person} />
                <ReferralsCard person={person} />
                <EventsCard
                  person={person}
                  canEdit={canEdit && !archived}
                  onShowAll={() => setTab("events")}
                />
              </div>
              <div className="grid min-w-0 content-start gap-4">
                <TierAndHeatCard
                  person={person}
                  effectiveRating={effectiveRating}
                  canEdit={canEdit}
                  archived={archived}
                />
                <RecentActivityCard
                  personId={person.id}
                  isDesktop
                  onShowAll={() => setTab("activity")}
                />
                {canSeeTags(person, me.personId) && (
                  <TagsCard tags={person.tags} onEdit={openDetailsEdit} />
                )}
              </div>
            </div>
          ) : (
            <div className="grid gap-3">
              <TierAndHeatCard
                person={person}
                effectiveRating={effectiveRating}
                canEdit={canEdit}
                archived={archived}
              />
              <CustomerStatusAndPurchasesCard
                person={person}
                canEdit={canEdit}
                archived={archived}
              />
              <PipelineCard person={person} />
              <ReferralsCard person={person} />
              <NextEventCard person={person} canEdit={canEdit && !archived} />
              <RecentActivityCard
                personId={person.id}
                isDesktop={false}
                onShowAll={() => undefined}
              />
              {canSeeTags(person, me.personId) && (
                <TagsCard tags={person.tags} onEdit={openDetailsEdit} />
              )}
            </div>
          )}
        </TabsContent>

        <TabsContent value="purchases" className="mt-0">
          <CustomerStatusAndPurchasesCard
            person={person}
            canEdit={canEdit}
            archived={archived}
            title="Purchases"
          />
        </TabsContent>

        <TabsContent value="events" className="mt-0">
          <EventsTab person={person} canEdit={canEdit && !archived} />
        </TabsContent>

        <TabsContent value="details" className="mt-0">
          <DetailsTab person={person} perms={perms} editing={editing} setEditing={setEditing} />
        </TabsContent>

        {isDesktop && (
          <TabsContent value="activity" className="mt-0">
            <ActivityTab personId={person.id} />
          </TabsContent>
        )}
      </Tabs>
    </div>
  );
}
