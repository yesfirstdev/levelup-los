/// <reference types="vitest/config" />
import { execSync } from "node:child_process";
import { defineConfig, loadEnv, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import tsconfigPaths from "vite-tsconfig-paths";
import { tanstackRouter } from "@tanstack/router-plugin/vite";
import { brand } from "./src/brand/brand";

const escapeHtml = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
// Inside a JS string literal in index.html's inline script.
const escapeJs = (s: string) => JSON.stringify(s).slice(1, -1);

/** Same resolution as src/lib/config.ts so production builds fold IS_SUPABASE at compile time. */
function buildDataSource(env: Record<string, string | undefined>): "local" | "supabase" {
  const configured = Boolean(env.VITE_SUPABASE_URL?.trim() && env.VITE_SUPABASE_ANON_KEY?.trim());
  const explicit = env.VITE_DATA_SOURCE?.trim().toLowerCase();
  if (explicit === "local") return "local";
  if (explicit === "supabase") return configured ? "supabase" : "local";
  return configured ? "supabase" : "local";
}

/** Fills the %BRAND_*% placeholders in index.html from src/brand/brand.ts. */
function brandHtml(): Plugin {
  const values: Record<string, string> = {
    "%BRAND_NAME%": escapeHtml(brand.name),
    "%BRAND_DESCRIPTION%": escapeHtml(brand.description),
    "%BRAND_THEME_COLOR%": escapeHtml(brand.themeColor.initial),
    "%BRAND_STORAGE_PREFIX%": escapeJs(brand.storagePrefix),
    "%BRAND_GLASS%": brand.glass ? "on" : "off",
    "%BRAND_BACKDROP%": brand.backgroundImage ? "on" : "off",
  };
  // Starts fetching the background picture while the scripts load (src/lib/appearance.ts
  // keeps the same hints in step when the picture changes). Same media split as .app-backdrop.
  const portraitQuery = "(max-aspect-ratio: 1 / 1), (max-width: 760px)";
  const base = process.env.BASE_PATH ?? "/";
  const preload = (file: string, media?: string) => ({
    tag: "link",
    attrs: {
      rel: "preload",
      as: "image",
      href: base + file,
      "data-appearance-preload": "",
      ...(media ? { media } : {}),
    },
    injectTo: "head" as const,
  });
  const preloads = () => {
    const landscape = brand.backgroundImage;
    if (!landscape) return [];
    const portrait = brand.backgroundImagePortrait;
    return portrait && portrait !== landscape
      ? [preload(landscape, `not all and ${portraitQuery}`), preload(portrait, portraitQuery)]
      : [preload(landscape)];
  };
  return {
    name: "brand-html",
    transformIndexHtml: {
      order: "pre",
      handler: (html) => ({
        html: html.replace(/%BRAND_[A-Z_]+%/g, (token) => {
          if (!(token in values)) throw new Error(`Unknown index.html placeholder ${token}`);
          return values[token];
        }),
        tags: preloads(),
      }),
    },
  };
}

/**
 * The build's version, saved with each feedback report: the short git commit
 * (CI's GITHUB_SHA, else the local checkout's HEAD), or "dev" when neither is known.
 */
function appVersion(): string {
  const sha = process.env.GITHUB_SHA?.trim();
  if (sha) return sha.slice(0, 7);
  try {
    const out = execSync("git rev-parse --short HEAD", { stdio: ["ignore", "pipe", "ignore"] });
    return out.toString().trim() || "dev";
  } catch {
    return "dev";
  }
}

function vendorChunk(id: string): string | undefined {
  if (!id.includes("node_modules")) return undefined;
  if (id.includes("/react-dom/") || id.includes("/react/") || id.includes("/scheduler/")) {
    return "vendor-react";
  }
  if (id.includes("/@tanstack/")) return "vendor-router";
  if (id.includes("/@supabase/")) return "vendor-supabase";
  if (id.includes("/@radix-ui/")) return "vendor-radix";
  if (id.includes("/lucide-react/")) return "vendor-lucide";
  if (
    id.includes("/zustand/") ||
    id.includes("/date-fns/") ||
    id.includes("/sonner/") ||
    id.includes("/zod/") ||
    id.includes("/clsx/") ||
    id.includes("/tailwind-merge/") ||
    id.includes("/class-variance-authority/")
  ) {
    return "vendor-utils";
  }
  return undefined;
}

// Plain browser-only SPA. File-based routes live in src/routes; the router
// plugin regenerates src/routeTree.gen.ts on dev/build (it must run before
// the React plugin).
export default defineConfig(({ command, mode }) => {
  const env = { ...loadEnv(mode, process.cwd(), ""), ...process.env };
  return {
    // Served from the domain root locally; GitHub Pages builds set BASE_PATH to
    // "/<repo name>/" (see .github/workflows/pages.yml).
    base: process.env.BASE_PATH ?? "/",
    // Brand-owned static files (favicon.svg); see src/brand/README.md.
    publicDir: "src/brand/public",
    define: {
      __APP_VERSION__: JSON.stringify(appVersion()),
      __BUILD_DATA_SOURCE__:
        command === "build" ? JSON.stringify(buildDataSource(env)) : "undefined",
    },
    plugins: [
      brandHtml(),
      tanstackRouter({ target: "react", autoCodeSplitting: true }),
      react(),
      tailwindcss(),
      tsconfigPaths(),
    ],
    build: {
      rollupOptions: {
        output: {
          manualChunks: vendorChunk,
        },
      },
    },
    optimizeDeps: {
      // Scan every source file up front so deps used only by lazily split routes
      // (recharts, xlsx, ...) are pre-bundled at startup instead of triggering a
      // mid-session re-optimize + reload (which shows up as "Invalid hook call").
      entries: ["index.html", "src/**/*.{ts,tsx}", "!src/**/*.test.ts"],
    },
    test: {
      include: ["src/**/*.test.ts", "supabase/functions/**/*.test.ts"],
      environment: "node",
    },
  };
});
