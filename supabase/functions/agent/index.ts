// The agent connector's Deno entry (Supabase Edge Function `agent`): wiring only. All logic is in
// the plain modules next to this file, which vitest tests without Deno (app.ts, tools.ts, pg.ts, ...).
// It connects to Postgres as the role `agent_connector` through the transaction pooler, using the
// function secret AGENT_DB_URL; without it every request is answered 503 (fail closed).
import postgres from "npm:postgres@3.4.9";
import { createHandler } from "./app.ts";
import { parseExtraOrigins } from "./oauth.ts";
import { createPostgresDb, type SqlClient } from "./pg.ts";

function redactUrl(msg: string, secretUrl: string): string {
  return msg
    .replaceAll(secretUrl, "<url>")
    .replace(/postgres(?:ql)?:\/\/[^\s'"]+/gi, "<postgres-url>");
}

const supabaseUrl = (Deno.env.get("SUPABASE_URL") ?? "").trim().replace(/\/+$/, "");
const url = Deno.env.get("AGENT_DB_URL");

// A small lazy pool per isolate; `prepare: false` because the transaction pooler cannot keep
// prepared statements.
let sql: SqlClient | null = null;
if (url && supabaseUrl) {
  try {
    sql = postgres(url, {
      max: 3,
      prepare: false,
      idle_timeout: 30,
      max_lifetime: 300,
      connect_timeout: 10,
    }) as unknown as SqlClient;
  } catch (e) {
    console.error("agent connector: AGENT_DB_URL is not usable:", redactUrl(String(e), url));
  }
} else if (!supabaseUrl) {
  console.error("agent connector: SUPABASE_URL is not configured; failing closed");
}

const handler = createHandler({
  db: sql ? createPostgresDb(sql) : null,
  baseUrl: supabaseUrl ? `${supabaseUrl}/functions/v1/agent` : "",
  appUrl: Deno.env.get("AGENT_APP_URL"),
  extraRedirectOrigins: parseExtraOrigins(Deno.env.get("AGENT_OAUTH_EXTRA_REDIRECT_ORIGINS")),
});

Deno.serve(handler);
