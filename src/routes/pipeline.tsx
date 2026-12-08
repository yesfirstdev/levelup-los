import { pageTitle } from "@/lib/brand";
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { PipelinePage } from "@/modules/pipeline/PipelinePage";

export interface PipelineSearch {
  board?: "customer" | "recruiting";
  scope?: "team" | "mine";
  view?: "board" | "list";
  person?: string;
  /** Legacy compatibility param from old Conversions tab links; opens Hotspots cleanly. */
  tab?: "conversions";
}

function parsePersonParam(value: unknown): string | undefined {
  if (typeof value === "string" && value.trim()) return value.trim();
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return undefined;
}

export const Route = createFileRoute("/pipeline")({
  validateSearch: (search: Record<string, unknown>): PipelineSearch => ({
    board: search.board === "customer" || search.board === "recruiting" ? search.board : undefined,
    scope: search.scope === "team" || search.scope === "mine" ? search.scope : undefined,
    view: search.view === "board" || search.view === "list" ? search.view : undefined,
    person: parsePersonParam(search.person),
    tab: search.tab === "conversions" ? "conversions" : undefined,
  }),
  head: () => ({ meta: [{ title: pageTitle("Pipeline") }] }),
  component: PipelineRoute,
});

function PipelineRoute() {
  const search = Route.useSearch();
  const navigate = useNavigate({ from: Route.fullPath });

  const updateSearch = (patch: Partial<PipelineSearch>) => {
    navigate({
      search: (prev) => {
        const next: PipelineSearch = { ...prev, ...patch };
        return {
          board: next.board,
          scope: next.scope,
          view: next.view,
          person: next.person,
        };
      },
      replace: true,
      resetScroll: false,
    });
  };

  return (
    <PipelinePage
      board={search.board}
      scope={search.scope}
      view={search.view}
      personId={search.person}
      initialHotspotsOpen={search.tab === "conversions"}
      onUpdateSearch={updateSearch}
    />
  );
}
