/** The one code path for a tool call: the plain HTTP surface and MCP both end here. */
import { DbError, type AgentDb, type Connection } from "./db.ts";
import { findTool, validateArgs } from "./tools.ts";

export type Outcome = { ok: true; result: unknown } | { ok: false; status: number; error: string };

/** Messages our own SQL raises for a refused call; anything else a database says is not repeated. */
const OWN_REFUSALS =
  /^(agent functions can only|agent connection|this connection is read-only|This connection does not have delete access|Downline write permission is not active|Agents are not switched on|Only registered team members|This login is not attached|Candidates cannot manage agent connections)/;
const GENERIC_REFUSAL = "This request was refused.";
const ACCESS_RANK: Record<Connection["access"], number> = { read: 1, write: 2, delete: 3 };

export async function runTool(
  db: AgentDb,
  conn: Connection,
  name: string,
  rawArgs: unknown,
  log: (msg: string) => void = console.error,
  now: () => Date = () => new Date(),
): Promise<Outcome> {
  const tool = findTool(name);
  if (!tool)
    return { ok: false, status: 404, error: `Unknown tool '${name}'. GET /tools lists them.` };
  const audit = async (result: string, args: unknown) => {
    try {
      await db.recordRefusal(conn.id, tool.name, args, result);
    } catch (e) {
      log(`audit of a refusal failed: ${String(e)}`);
    }
  };

  const v = validateArgs(tool, rawArgs);
  if (!v.ok) {
    // Refused before the database: still one audit row, so an attempt to change a field the
    // connector never changes (stage, sponsor, ...) leaves a trace. The arguments are kept only
    // when small (the body may be up to 64 KB).
    const raw = JSON.stringify(rawArgs ?? null) ?? "null";
    await audit(
      `refused: ${v.error}`.slice(0, 500),
      raw.length <= 2000 ? rawArgs : { truncated: true, characters: raw.length },
    );
    return { ok: false, status: 400, error: v.error };
  }

  if (ACCESS_RANK[conn.access] < ACCESS_RANK[tool.access]) {
    const isDelete = tool.access === "delete";
    await audit(
      isDelete ? "refused: delete access required" : "refused: read-only connection",
      v.args,
    );
    return {
      ok: false,
      status: 403,
      error: isDelete
        ? "This connection does not have delete access. The person can change access in Settings."
        : "This connection is read-only. The person can change access in Settings.",
    };
  }

  try {
    const r = await db.callTool(conn, tool.sql, tool.params(v.args));
    // A refusal the tool understood (already audited in SQL): {"error": "..."}
    if (
      r &&
      typeof r === "object" &&
      !Array.isArray(r) &&
      typeof (r as { error?: unknown }).error === "string"
    ) {
      return { ok: false, status: 422, error: (r as { error: string }).error };
    }
    if (!tool.format) return { ok: true, result: r };
    // Formatting only: the SQL function already audited the call, so a failure here is logged and
    // answered, without a second audit row.
    try {
      return { ok: true, result: tool.format(r, now()) };
    } catch (e) {
      log(`tool ${tool.name} could not format its result: ${String(e)}`);
      return { ok: false, status: 500, error: "The request could not be completed." };
    }
  } catch (e) {
    const code = e instanceof DbError ? e.code : "";
    const message = e instanceof Error ? e.message : String(e);
    if (code === "42501" || code === "28000") {
      await audit(`refused: ${message}`.slice(0, 500), v.args);
      return {
        ok: false,
        status: 403,
        error: OWN_REFUSALS.test(message) ? message : GENERIC_REFUSAL,
      };
    }
    log(`tool ${tool.name} failed: ${code} ${message}`);
    await audit("failed: the request could not be completed", v.args);
    return { ok: false, status: 500, error: "The request could not be completed." };
  }
}
