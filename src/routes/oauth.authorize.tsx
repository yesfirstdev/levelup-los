import { createFileRoute } from "@tanstack/react-router";
import { brand } from "@/brand/brand";
import { pageTitle } from "@/lib/brand";
import { OAuthAuthorizePage } from "@/modules/agents/OAuthAuthorizePage";

export const Route = createFileRoute("/oauth/authorize")({
  head: () => ({
    meta: [
      { title: pageTitle("Connect AI agent") },
      { name: "description", content: `Authorize an AI agent to connect to ${brand.name}.` },
    ],
  }),
  validateSearch: (s: Record<string, unknown>) => s,
  component: OAuthAuthorizeRoute,
});

function OAuthAuthorizeRoute() {
  const search = Route.useSearch();
  return <OAuthAuthorizePage search={search} />;
}
