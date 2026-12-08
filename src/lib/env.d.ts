/// <reference types="vite/client" />

// Build-time settings read by src/lib/config.ts (see .env.local / CI env).
interface ImportMetaEnv {
  /** "local" (browser storage + demo picker) or "supabase" (real accounts). */
  readonly VITE_DATA_SOURCE?: string;
  readonly VITE_SUPABASE_URL?: string;
  readonly VITE_SUPABASE_ANON_KEY?: string;
  readonly VITE_AGENT_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}

/** Short git commit of the build (or "dev"); injected by vite.config.ts. */
declare const __APP_VERSION__: string;
