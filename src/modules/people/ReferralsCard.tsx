import { SectionCard } from "@/components/brand";
import {
  REFERRAL_SOURCE,
  contactOwnerId,
  isContact,
  useProspectPipeline,
  useReferrals,
  useReferrerOf,
  useViewer,
  type CrmPerson,
  type Ref,
} from "@/data";
import { ReferralsBlock } from "@/modules/pipeline/Referrals";

/**
 * "Referred by …" and "Referred N people" on a profile. Every Contact gets it;
 * Team members show it when there is something to display.
 */
export function ReferralsCard({ person }: { person: CrmPerson }) {
  const viewer = useViewer();
  const target: Ref = { kind: "person", id: person.id };
  const referrer = useReferrerOf(target);
  const referrals = useReferrals(target);
  const pipeline = useProspectPipeline(person.id);
  if (!viewer || viewer.role === "candidate") return null;
  const contact = isContact(person);
  if (!contact && !referrer && referrals.length === 0) return null;
  const source = pipeline?.onBoard === true && pipeline.card?.column === REFERRAL_SOURCE;
  const ownerId = contact ? contactOwnerId(person) : null;
  return (
    <SectionCard title="Referrals">
      <ReferralsBlock
        target={target}
        name={person.name}
        ownerId={ownerId}
        board={person.bizClass === "customer" ? "customer" : "recruiting"}
        source={source}
      />
    </SectionCard>
  );
}
