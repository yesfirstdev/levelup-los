import type { Row } from "@/lib/parseSpreadsheet";
import { isArchived, isTeamMember, type CrmPerson } from "@/stores/peopleStore";
import { contactOwnerId } from "@/data/access";

/**
 * Build mind-map rows from the shared roster so both use the same people.
 * `pvOf` gives each person's PV this month (the same figure their growth path
 * uses); the map adds it up into GPV.
 */
export function rosterToRows(people: CrmPerson[], pvOf: (id: string) => number = () => 0): Row[] {
  return people
    .filter((p) => (isTeamMember(p) || p.bizClass === "prospect") && !isArchived(p))
    .map((p) => ({
      ID: p.id,
      Name: p.name,
      SponsorID: p.sponsorId ?? "",
      PPV: pvOf(p.id),
      Customers: people.filter(
        (c) => c.bizClass === "customer" && !isArchived(c) && contactOwnerId(c) === p.id,
      ).length,
    }));
}
