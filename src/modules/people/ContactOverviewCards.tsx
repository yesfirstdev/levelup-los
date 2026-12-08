import { Link } from "@tanstack/react-router";
import { ArchiveRestore, ShoppingBag } from "lucide-react";
import {
  EMPTY_CONTACT_SPEND,
  canViewDetailedSalesFor,
  contactOwnerId,
  localDate,
  openLog,
  updatePerson,
  useContactMetrics,
  useCurrentUser,
  useCustomerBoard,
  useCustomerColumns,
  useSales,
  useStageNames,
  useUplinePrivacyMap,
  type ContactRating,
  type CrmPerson,
  type ListTier,
} from "@/data";
import {
  EmptyState,
  LIST_TIER_LABEL,
  RatingChip,
  RatingPicker,
  SectionCard,
  Sensitive,
  TierPicker,
  ToneChip,
} from "@/components/brand";
import { Button } from "@/components/ui/button";
import { CardFollowups } from "@/modules/pipeline/CardFollowups";
import { fmtUsd } from "@/modules/people-list/model";
import { firstName, fmtDate, fmtMoney } from "./format";

const LINK =
  "rounded-sm text-primary hover:underline focus-visible:outline-2 focus-visible:outline-ring";

/** Tier, Heat, and How-known card on a unified Contact profile. */
export function TierAndHeatCard({
  person,
  effectiveRating,
  canEdit,
  archived,
}: {
  person: CrmPerson;
  effectiveRating: ContactRating | null;
  canEdit: boolean;
  archived: boolean;
}) {
  const editable = canEdit && !archived;
  return (
    <SectionCard title="Contact fit & heat">
      <div className="grid gap-3.5 text-[13px]">
        <div className="grid gap-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs font-semibold text-muted-foreground">List tier</span>
            {person.listTier && (
              <span className="text-xs font-bold text-primary-ink">
                {person.listTier}-list · {LIST_TIER_LABEL[person.listTier]}
              </span>
            )}
          </div>
          {editable ? (
            <TierPicker
              value={person.listTier ?? null}
              allowClear
              label="List tier"
              onChange={(listTier: ListTier | null) =>
                updatePerson(person.id, { listTier: listTier ?? undefined })
              }
            />
          ) : !person.listTier ? (
            <span className="text-faint">Not set</span>
          ) : null}
        </div>

        <div className="grid gap-1.5 border-t border-line pt-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs font-semibold text-muted-foreground">Heat</span>
            {!editable && <RatingChip rating={effectiveRating} />}
          </div>
          {editable ? (
            <RatingPicker
              value={effectiveRating}
              label="Heat"
              onChange={(rating: ContactRating | null) =>
                updatePerson(person.id, { rating: rating ?? undefined })
              }
            />
          ) : !effectiveRating ? (
            <span className="text-faint">Not rated</span>
          ) : null}
        </div>

        <div className="grid gap-1 border-t border-line pt-3">
          <span className="text-xs font-semibold text-muted-foreground">How you know them</span>
          {person.howKnown ? (
            <p className="font-medium">
              <Sensitive kind="note">{person.howKnown}</Sensitive>
            </p>
          ) : (
            <span className="text-faint">Not set</span>
          )}
        </div>
      </div>
    </SectionCard>
  );
}

/** Customer pipeline status, LTV, Monthly Avg Spend, purchase history, and customer tasks/notes. */
export function CustomerStatusAndPurchasesCard({
  person,
  canEdit,
  archived,
  showFollowups = true,
  title = "Customer status & purchases",
}: {
  person: CrmPerson;
  canEdit: boolean;
  archived: boolean;
  showFollowups?: boolean;
  title?: string;
}) {
  const me = useCurrentUser();
  const privacyMap = useUplinePrivacyMap();
  const sales = useSales(person.id);
  const spend = useContactMetrics(person.id) ?? EMPTY_CONTACT_SPEND;
  const customerNames = useStageNames("customer");
  const columns = useCustomerColumns(me.personId);
  const board = useCustomerBoard("team", localDate().slice(0, 7));

  const ownerId = contactOwnerId(person);
  const canSeeDetailedSales =
    !ownerId ||
    canViewDetailedSalesFor({ personId: me.personId, role: me.role }, ownerId, privacyMap, true);

  let cardLabel =
    person.bizClass === "customer"
      ? person.dittoSince
        ? customerNames.name("on_ditto")
        : customerNames.name("first_sale")
      : "Not contacted yet";
  let cardColumnId: string | null = null;
  if (board) {
    for (const band of board.bands) {
      for (const col of band.columns) {
        const hit = col.cards.find((c) => c.personId === person.id);
        if (hit) {
          cardColumnId = hit.column;
          cardLabel =
            columns.find((c) => c.id === hit.column)?.label ?? customerNames.band(band.milestone);
        }
      }
    }
  }
  const onDitto = !!person.dittoSince || cardColumnId === "on_ditto";

  return (
    <SectionCard
      title={title}
      action={
        <div className="flex flex-wrap items-center gap-3">
          {!archived && (
            <Link to="/pipeline" search={{ board: "customer", person: person.id }} className={LINK}>
              Customer pipeline
            </Link>
          )}
          {canEdit && !archived && (
            <button
              type="button"
              onClick={() => openLog({ tab: "sale", personId: person.id })}
              className={LINK}
            >
              Log sale
            </button>
          )}
        </div>
      }
    >
      <div className="grid gap-3 rounded-[10px] bg-surface-2 px-3.5 py-3 sm:grid-cols-3">
        <div className="grid gap-0.5">
          <span className="text-[11px] font-semibold uppercase tracking-[.06em] text-faint">
            Customer status
          </span>
          <div className="flex flex-wrap items-center gap-1.5 text-[13.5px] font-bold">
            <span>{cardLabel}</span>
            {onDitto && cardLabel !== customerNames.name("on_ditto") && (
              <ToneChip tone="good">{customerNames.name("on_ditto")}</ToneChip>
            )}
          </div>
        </div>
        <div className="grid gap-0.5">
          <span className="text-[11px] font-semibold uppercase tracking-[.06em] text-faint">
            Lifetime value (LTV)
          </span>
          <span className="text-[15px] font-extrabold tabular-nums">{fmtUsd(spend.ltv)}</span>
        </div>
        <div className="grid gap-0.5">
          <span className="text-[11px] font-semibold uppercase tracking-[.06em] text-faint">
            Monthly Avg Spend
          </span>
          <span className="text-[15px] font-extrabold tabular-nums">
            {spend.monthlyAvgSpend > 0 ? `${fmtUsd(spend.monthlyAvgSpend)}/mo` : "$0/mo"}
          </span>
        </div>
      </div>

      {!canSeeDetailedSales ? (
        <p className="rounded-lg border border-dashed border-line px-3.5 py-3 text-[12.5px] text-muted-foreground">
          Detailed orders are private to the contact&rsquo;s owner.
        </p>
      ) : sales.length === 0 ? (
        <EmptyState
          icon={<ShoppingBag />}
          title="No purchases yet"
          body={
            <>
              Log <Sensitive kind="name">{firstName(person.name)}</Sensitive>&rsquo;s orders to
              track lifetime value and monthly spend.
            </>
          }
        />
      ) : (
        <ul>
          {sales.map((s) => (
            <li
              key={s.id}
              className="grid grid-cols-[32px_minmax(0,1fr)_auto] items-center gap-3 border-t border-line py-2.5 first:border-t-0 first:pt-0 last:pb-0"
            >
              <span className="grid size-8 place-items-center rounded-[9px] bg-stage-customer-soft text-stage-customer-ink">
                <ShoppingBag className="size-4" aria-hidden="true" />
              </span>
              <div className="min-w-0">
                <p className="truncate text-[13px] font-semibold">{s.product}</p>
                <p className="text-xs text-muted-foreground">{fmtDate(s.date)}</p>
              </div>
              <span className="text-right text-[13px] font-bold tabular-nums">
                {s.amount !== undefined ? fmtMoney(s.amount) : ""}
                {s.pv ? (
                  <span className="block text-[11.5px] font-medium text-muted-foreground">
                    {s.pv} PV
                  </span>
                ) : null}
              </span>
            </li>
          ))}
        </ul>
      )}

      {showFollowups && !archived && (
        <div className="border-t border-line pt-3">
          <CardFollowups card={{ board: "customer", id: person.id }} />
        </div>
      )}
    </SectionCard>
  );
}

/** Hero-adjacent notice when viewing an archived contact. */
export function ArchivedContactBanner({
  canRestore,
  onRestore,
}: {
  canRestore: boolean;
  onRestore: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-card border border-line bg-surface-2 px-4 py-3 text-[13px]">
      <div className="flex items-center gap-2.5">
        <ToneChip tone="neutral">Archived</ToneChip>
        <span className="text-muted-foreground">
          Hidden from your active People list and check-ins. Historical purchases and PV remain
          intact.
        </span>
      </div>
      {canRestore && (
        <Button size="sm" variant="soft" onClick={onRestore}>
          <ArchiveRestore className="size-3.5" aria-hidden="true" />
          Restore contact
        </Button>
      )}
    </div>
  );
}
