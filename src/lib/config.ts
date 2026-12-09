/**
 * Build-time app configuration.
 *
 * The data source is chosen when the app is built, so page code is identical
 * in both modes:
 *  - "local": browser storage + the demo-user picker (GitHub Pages demo, and
 *    any build without Supabase settings).
 *  - "supabase": real accounts through Supabase Auth.
 *
 * `VITE_DATA_SOURCE` picks one explicitly; otherwise the app uses Supabase
 * when both `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` are set.
 */

export type DataSource = "local" | "supabase";

export interface DataSourceEnv {
  VITE_DATA_SOURCE?: string;
  VITE_SUPABASE_URL?: string;
  VITE_SUPABASE_ANON_KEY?: string;
}

/**
 * Pure resolution of the data source from env values. An explicit
 * "supabase" without both connection values falls back to "local" (with a
 * warning) rather than shipping a build that can't sign anyone in.
 */
export function resolveDataSource(env: DataSourceEnv): {
  source: DataSource;
  warning?: string;
} {
  const url = env.VITE_SUPABASE_URL?.trim();
  const key = env.VITE_SUPABASE_ANON_KEY?.trim();
  const configured = Boolean(url && key);
  const explicit = env.VITE_DATA_SOURCE?.trim().toLowerCase();

  if (explicit === "local") return { source: "local" };
  if (explicit === "supabase") {
    return configured
      ? { source: "supabase" }
      : {
          source: "local",
          warning:
            "VITE_DATA_SOURCE=supabase but VITE_SUPABASE_URL / VITE_SUPABASE_ANON_KEY are missing; using local browser storage.",
        };
  }
  const warning = explicit
    ? `Unknown VITE_DATA_SOURCE "${env.VITE_DATA_SOURCE}"; expected "local" or "supabase".`
    : undefined;
  return { source: configured ? "supabase" : "local", warning };
}

declare const __BUILD_DATA_SOURCE__: DataSource | undefined;

const buildSource: DataSource | undefined =
  typeof __BUILD_DATA_SOURCE__ === "string" ? __BUILD_DATA_SOURCE__ : undefined;
const metaEnv: DataSourceEnv =
  typeof import.meta.env === "object" && import.meta.env ? import.meta.env : {};
const resolved = buildSource ? { source: buildSource } : resolveDataSource(metaEnv);
if (resolved.warning) console.warn(`[config] ${resolved.warning}`);

/** Where data and sign-in come from (fixed at build time). */
export const DATA_SOURCE: DataSource = buildSource ?? resolved.source;
export const IS_SUPABASE = DATA_SOURCE === "supabase";
/** Browser-storage demo with the demo-user picker and "Reset demo data". */
export const IS_LOCAL_DEMO = DATA_SOURCE === "local";

export const SUPABASE_URL = import.meta.env?.VITE_SUPABASE_URL?.trim() ?? "";
export const SUPABASE_ANON_KEY = import.meta.env?.VITE_SUPABASE_ANON_KEY?.trim() ?? "";

/**
 * Pure: absolute URL of an in-app path, respecting the deploy base
 * (e.g. "/crm/" on GitHub Pages). `path` is relative to the app root;
 * a leading "/" is ignored.
 */
export function absoluteAppUrl(origin: string, base: string, path: string): string {
  const root = base.endsWith("/") ? base : `${base}/`;
  return new URL(`${root}${path.replace(/^\/+/, "")}`, origin).toString();
}

/** Absolute URL of an in-app path for this deployment (for emails and shareable links). */
export function appUrl(path: string): string {
  return absoluteAppUrl(window.location.origin, import.meta.env?.BASE_URL ?? "/", path);
}
