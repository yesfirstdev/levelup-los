import { toast } from "sonner";
import { RATING_LABEL, localDate } from "@/data";
import { downloadCsv, toCsv } from "@/lib/csvExport";
import { fmtUsd, stageWordOf, tagsOf, type PersonRow } from "./model";

/**
 * Download the given rows as a CSV. Preserves BizClass, PipelineStage and Tags
 * (never leaking the viewer's own tags) and adds unified contact tier, heat,
 * statuses, LTV, Monthly Avg Spend and Archived state.
 */
export function exportRowsCsv(rows: PersonRow[], label: string) {
  if (!rows.length) {
    toast("Nothing to export");
    return;
  }
  const data = rows.map((r) => {
    const p = r.person;
    const isContactRow = r.segment === "contacts";
    return {
      ID: p.id,
      Name: p.name,
      BizClass: stageWordOf(r),
      ListTier: r.listTier ?? "",
      Heat: r.rating ? RATING_LABEL[r.rating] : "",
      HowKnown: p.howKnown ?? "",
      CustomerStatus: isContactRow ? r.customerStatus.label : "",
      RecruitingStatus: isContactRow ? r.recruitingStatus.label : "",
      LTV: isContactRow ? fmtUsd(r.spend.ltv) : "",
      MonthlyAvgSpend: isContactRow ? fmtUsd(r.spend.monthlyAvgSpend) : "",
      ArchivedAt: p.archivedAt ?? "",
      "IBO#": p.iboNumber ?? "",
      "LTD#": p.ltdNumber ?? "",
      Location: p.location ?? "",
      Email: p.email ?? "",
      Phone: p.phone ?? "",
      Sponsor: isContactRow ? "" : (r.upline?.name ?? ""),
      Owner: isContactRow ? (r.upline?.name ?? "") : "",
      BusinessStartDate: p.businessStartDate ?? "",
      PipelineStage: p.pipelineStage ?? "",
      ShowRate: r.showRate.eligible ? `${r.showRate.pct}%` : "",
      LastContact: r.contact.date ?? "",
      NextFollowUp: r.followUp ?? "",
      MissingFields: r.missing.join("; "),
      Tags: tagsOf(r).join("; "),
    };
  });
  downloadCsv(`${label}-${localDate()}.csv`, toCsv(data));
  toast.success(`Exported ${data.length} ${data.length === 1 ? "row" : "rows"}`);
}
