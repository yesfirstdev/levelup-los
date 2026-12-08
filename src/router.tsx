import { QueryClient } from "@tanstack/react-query";
import { createRouter } from "@tanstack/react-router";
import { parseFlatSearch, stringifyFlatSearch } from "@/lib/searchParams";
import { routeTree } from "./routeTree.gen";

export const queryClient = new QueryClient();

export const router = createRouter({
  routeTree,
  // Matches Vite's `base` so routes work under a sub-path (GitHub Pages).
  basepath: import.meta.env.BASE_URL,
  context: { queryClient },
  parseSearch: parseFlatSearch,
  stringifySearch: stringifyFlatSearch,
  scrollRestoration: true,
  defaultPreload: "intent",
  defaultPreloadStaleTime: 0,
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
