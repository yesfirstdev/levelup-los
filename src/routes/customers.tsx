import { pageTitle } from "@/lib/brand";
import { createFileRoute, Navigate, redirect } from "@tanstack/react-router";

export interface CustomersSearch {
  tab?: "list" | "customers";
  /** Legacy param preserved for external link compatibility. */
  owner?: string;
}

export const Route = createFileRoute("/customers")({
  validateSearch: (search: Record<string, unknown>): CustomersSearch => ({
    tab: search.tab === "list" || search.tab === "customers" ? search.tab : undefined,
    // The router parses a numeric-looking value (`owner=700`) as a number.
    owner:
      (typeof search.owner === "string" && search.owner) || typeof search.owner === "number"
        ? String(search.owner)
        : undefined,
  }),
  beforeLoad: ({ search }) => {
    if (search.tab === "customers") {
      throw redirect({
        to: "/people",
        search: { cust: "customers", sort: "monthlyAvg" },
        replace: true,
      });
    }
    if (search.tab === "list") {
      throw redirect({
        to: "/people",
        replace: true,
      });
    }
    throw redirect({
      to: "/pipeline",
      search: { board: "customer" },
      replace: true,
    });
  },
  head: () => ({
    meta: [{ title: pageTitle("Customers") }],
  }),
  component: CustomersRedirectRoute,
});

function CustomersRedirectRoute() {
  const search = Route.useSearch();
  if (search.tab === "customers") {
    return <Navigate to="/people" search={{ cust: "customers", sort: "monthlyAvg" }} replace />;
  }
  if (search.tab === "list") {
    return <Navigate to="/people" replace />;
  }
  return <Navigate to="/pipeline" search={{ board: "customer" }} replace />;
}
