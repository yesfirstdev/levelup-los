import { Link } from "@tanstack/react-router";
import { PersonAvatar, RatingChip, Sensitive, TierBadge, ToneChip } from "@/components/brand";
import { Checkbox } from "@/components/ui/checkbox";
import { sensitive } from "@/lib/sensitive";
import { cn } from "@/lib/utils";
import { ContactText, FlagChips, RowStageChip, ShowRateText, UplineLink } from "./cells";
import { fmtUsd, type PersonRow, type Segment } from "./model";
import { RowActions } from "./RowActions";

const TH =
  "h-9 px-2 text-left align-middle text-[11px] font-bold uppercase tracking-[.06em] text-muted-foreground first:pl-4 last:pr-4 sm:first:pl-[18px] sm:last:pr-[18px]";
const TD = "px-2 py-2.5 align-middle first:pl-4 last:pr-4 sm:first:pl-[18px] sm:last:pr-[18px]";
export const CHECKBOX_FOCUS = "size-[18px] focus-visible:ring-2 focus-visible:ring-offset-2";

/** Desktop table (≥ 1024px). Sits flush inside a SectionCard. */
export function PeopleTable({
  rows,
  segment,
  viewerId,
  selected,
  onToggle,
  onToggleAll,
}: {
  rows: PersonRow[];
  segment: Segment;
  viewerId: string;
  selected: Set<string>;
  onToggle: (id: string) => void;
  onToggleAll: () => void;
}) {
  const contacts = segment === "contacts";
  const selectable = rows.filter((r) => !r.isSelf);
  const selCount = selectable.filter((r) => selected.has(r.person.id)).length;
  const allState =
    selCount === 0 ? false : selCount === selectable.length ? true : ("indeterminate" as const);

  return (
    <div className="-mx-4 -mb-4 overflow-x-auto sm:-mx-[18px]">
      <table className="w-full min-w-[820px] border-collapse text-[12.5px]">
        <thead>
          <tr className="border-y border-line bg-surface-2/60">
            <th className={cn(TH, "w-9 whitespace-nowrap")}>
              <Checkbox
                checked={allState}
                onCheckedChange={onToggleAll}
                disabled={selectable.length === 0}
                aria-label={allState === true ? "Clear selection" : "Select everyone in this list"}
                className={CHECKBOX_FOCUS}
              />
            </th>
            <th className={cn(TH, "whitespace-nowrap")}>{contacts ? "Contact" : "Team member"}</th>
            {contacts ? (
              <>
                <th className={cn(TH, "whitespace-nowrap")}>Tier · Heat</th>
                <th className={TH}>Customer status</th>
                <th className={TH}>Recruiting status</th>
                <th className={cn(TH, "whitespace-nowrap")}>LTV</th>
                <th className={TH}>Monthly Avg Spend</th>
                <th className={cn(TH, "whitespace-nowrap")}>Last contact</th>
              </>
            ) : (
              <>
                <th className={cn(TH, "whitespace-nowrap")}>Sponsor</th>
                <th className={cn(TH, "whitespace-nowrap")}>Last contact</th>
                <th className={cn(TH, "whitespace-nowrap")}>Show rate</th>
                <th className={cn(TH, "whitespace-nowrap")}>Flags</th>
              </>
            )}
            <th className={cn(TH, "w-10 text-right whitespace-nowrap")}>
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const p = r.person;
            const checked = selected.has(p.id);
            const sub = contacts
              ? [p.howKnown, p.location, p.email].filter(Boolean).join(" · ")
              : [p.location, p.iboNumber].filter(Boolean).join(" · ");
            return (
              <tr
                key={p.id}
                data-state={checked ? "selected" : undefined}
                className="border-b border-line transition-colors last:border-b-0 hover:bg-surface-2/60 data-[state=selected]:bg-primary-soft/50"
              >
                <td className={TD}>
                  {!r.isSelf && (
                    <Checkbox
                      checked={checked}
                      onCheckedChange={() => onToggle(p.id)}
                      aria-label={`Select ${p.name}`}
                      className={CHECKBOX_FOCUS}
                    />
                  )}
                </td>
                <td className={cn(TD, "max-w-[230px]")}>
                  <div className="flex min-w-0 items-center gap-2.5">
                    <PersonAvatar name={p.name} stage={r.stage} />
                    <div className="min-w-0">
                      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                        <Link
                          to="/people/$id"
                          params={{ id: p.id }}
                          className="truncate rounded-sm font-semibold hover:text-primary hover:underline focus-visible:outline-2 focus-visible:outline-ring"
                        >
                          <Sensitive kind="name">{p.name}</Sensitive>
                        </Link>
                        {!contacts && <RowStageChip row={r} />}
                        {r.archived && <ToneChip tone="neutral">Archived</ToneChip>}
                        {r.isSelf && (
                          <span className="text-[11px] font-semibold text-muted-foreground">
                            You
                          </span>
                        )}
                      </div>
                      {sub && (
                        <div
                          className="truncate text-[11.5px] text-muted-foreground"
                          {...sensitive(contacts ? "note" : "address")}
                        >
                          {sub}
                        </div>
                      )}
                    </div>
                  </div>
                </td>
                {contacts ? (
                  <>
                    <td className={cn(TD, "whitespace-nowrap")}>
                      {r.listTier || r.rating ? (
                        <div className="flex flex-wrap items-center gap-1.5">
                          <TierBadge tier={r.listTier} />
                          <RatingChip rating={r.rating} />
                        </div>
                      ) : (
                        <span className="text-[12.5px] text-faint">—</span>
                      )}
                    </td>
                    <td className={TD}>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-[12.5px] font-medium">{r.customerStatus.label}</span>
                        {r.customerStatus.onDitto && r.customerStatus.key !== "on_ditto" && (
                          <ToneChip tone="good">On Ditto</ToneChip>
                        )}
                      </div>
                    </td>
                    <td className={TD}>
                      <span
                        className={cn(
                          "text-[12.5px]",
                          r.recruitingStatus.isPrivate || !r.recruitingStatus.inPipeline
                            ? "text-muted-foreground"
                            : "font-medium",
                        )}
                      >
                        {r.recruitingStatus.label}
                      </span>
                    </td>
                    <td className={cn(TD, "whitespace-nowrap tabular-nums font-semibold")}>
                      {fmtUsd(r.spend.ltv)}
                    </td>
                    <td
                      className={cn(
                        TD,
                        "whitespace-nowrap tabular-nums text-[12.5px] text-muted-foreground",
                      )}
                    >
                      {r.spend.monthlyAvgSpend > 0 ? `${fmtUsd(r.spend.monthlyAvgSpend)}/mo` : "$0"}
                    </td>
                    <td className={TD}>
                      <ContactText row={r} />
                    </td>
                  </>
                ) : (
                  <>
                    <td className={cn(TD, "whitespace-nowrap text-[12.5px]")}>
                      <UplineLink row={r} viewerId={viewerId} />
                    </td>
                    <td className={TD}>
                      <ContactText row={r} />
                    </td>
                    <td className={TD}>
                      <ShowRateText row={r} />
                    </td>
                    <td className={cn(TD, "max-w-[240px]")}>
                      <FlagChips row={r} />
                    </td>
                  </>
                )}
                <td className={cn(TD, "pr-4 sm:pr-[18px]")}>
                  <RowActions row={r} />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
