/** A fake AgentDb for the unit tests (not imported by the function itself). */
import { sha256Hex } from "./crypto.ts";
import {
  DbError,
  type AgentDb,
  type Access,
  type Connection,
  type OAuthClient,
  type OAuthIssued,
  type Redeemed,
} from "./db.ts";

export const WORKSPACE = "Test Team";

export interface FakeOAuthCode {
  clientId: string;
  redirectUri: string;
  codeChallenge: string;
  resource: string | null;
  access: Access;
  used: boolean;
  expired: boolean;
  allowed: boolean;
}

export class FakeDb implements AgentDb {
  /** code hash -> state */
  pairings = new Map<
    string,
    { access: Access; used: boolean; expired: boolean; allowed: boolean }
  >();
  /** key hash -> connection */
  connections = new Map<
    string,
    Connection & {
      revoked: boolean;
      expiresAt: string | null;
      refreshHash: string | null;
      oauthClientId: string | null;
      allowed: boolean;
    }
  >();
  /** client_id -> OAuthClient */
  oauthClients = new Map<string, OAuthClient & { ipHash: string }>();
  /** code hash -> FakeOAuthCode */
  oauthCodes = new Map<string, FakeOAuthCode>();
  registerThrottle = false;
  failures: string[] = [];
  blockAfter = 8;
  lookups = 0;
  redeems = 0;
  toolCalls: { conn: Connection; sql: string; params: unknown[] }[] = [];
  refusals: { connectionId: string; tool: string; args: unknown; result: string }[] = [];
  /** What the next tool call returns, or throws. */
  toolResult: unknown | (() => unknown) = { ok: true };
  nextConnection = 1;

  async addPairing(
    code: string,
    access: Access = "write",
    over: Partial<{ used: boolean; expired: boolean; allowed: boolean }> = {},
  ) {
    this.pairings.set(await sha256Hex(code), {
      access,
      used: false,
      expired: false,
      allowed: true,
      ...over,
    });
  }
  async addOAuthCode(
    code: string,
    data: Omit<FakeOAuthCode, "used" | "expired" | "allowed"> &
      Partial<Pick<FakeOAuthCode, "used" | "expired" | "allowed">>,
  ) {
    this.oauthCodes.set(await sha256Hex(code), {
      used: false,
      expired: false,
      allowed: true,
      ...data,
    });
  }
  async addConnection(
    key: string,
    access: Access = "write",
    over: Partial<
      Connection & {
        revoked: boolean;
        expiresAt: string | null;
        refreshHash: string | null;
        oauthClientId: string | null;
        allowed: boolean;
      }
    > = {},
  ) {
    const c = {
      id: `00000000-0000-4000-8000-00000000c0${this.nextConnection++}`,
      userId: "00000000-0000-4000-8000-0000000a9002",
      personId: "p1",
      workspaceId: "w1",
      workspaceName: WORKSPACE,
      label: "Dot",
      access,
      revoked: false,
      expiresAt: null,
      refreshHash: null,
      oauthClientId: null,
      allowed: true,
      ...over,
    };
    this.connections.set(await sha256Hex(key), c);
    return c;
  }

  async lookupConnection(keyHash: string) {
    this.lookups++;
    const c = this.connections.get(keyHash);
    if (!c || c.revoked) return null;
    if (c.expiresAt && Date.parse(c.expiresAt) <= Date.now()) return null;
    return c;
  }
  async redeemPairing(codeHash: string, keyHash: string, label: string): Promise<Redeemed | null> {
    this.redeems++;
    const p = this.pairings.get(codeHash);
    if (!p || p.used || p.expired || !p.allowed) return null;
    p.used = true;
    const id = `00000000-0000-4000-8000-00000000c0${this.nextConnection++}`;
    this.connections.set(keyHash, {
      id,
      userId: "u",
      personId: "p1",
      workspaceId: "w1",
      workspaceName: WORKSPACE,
      label,
      access: p.access,
      revoked: false,
      expiresAt: null,
      refreshHash: null,
      oauthClientId: null,
      allowed: true,
    });
    return {
      connectionId: id,
      access: p.access,
      personName: "Alex Apprentice",
      workspaceName: WORKSPACE,
      createdAt: "2026-11-14T00:00:00Z",
    };
  }
  async pairBlocked(ipHash: string) {
    return this.failures.filter((f) => f === ipHash).length >= this.blockAfter;
  }
  async pairFailed(ipHash: string) {
    this.failures.push(ipHash);
  }
  async registerOAuthClient(
    clientId: string,
    clientName: string,
    redirectUris: string[],
    ipHash: string,
  ): Promise<OAuthClient> {
    if (this.registerThrottle) throw new DbError("54000", "Too many client registrations");
    const c: OAuthClient = {
      clientId,
      clientName,
      redirectUris,
      createdAt: "2026-11-18T00:00:00Z",
    };
    this.oauthClients.set(clientId, { ...c, ipHash });
    return c;
  }
  async redeemOAuthCode(input: {
    codeHash: string;
    clientId: string;
    redirectUri: string;
    codeChallenge: string;
    resource: string | null;
    keyHash: string;
    refreshHash: string;
    expiresAt: string;
  }): Promise<OAuthIssued | null> {
    const code = this.oauthCodes.get(input.codeHash);
    if (!code || code.used || code.expired || !code.allowed) return null;
    if (
      code.clientId !== input.clientId ||
      code.redirectUri !== input.redirectUri ||
      code.codeChallenge !== input.codeChallenge
    ) {
      return null;
    }
    const norm = (s: string | null) => (s ? s.trim().replace(/\/+$/, "") : null);
    if (
      norm(code.resource) &&
      norm(input.resource) &&
      norm(code.resource) !== norm(input.resource)
    ) {
      return null;
    }
    const client = this.oauthClients.get(code.clientId);
    if (!client) return null;
    code.used = true;
    const id = `00000000-0000-4000-8000-00000000c0${this.nextConnection++}`;
    this.connections.set(input.keyHash, {
      id,
      userId: "u",
      personId: "p1",
      workspaceId: "w1",
      workspaceName: WORKSPACE,
      label: client.clientName,
      access: code.access,
      revoked: false,
      expiresAt: input.expiresAt,
      refreshHash: input.refreshHash,
      oauthClientId: client.clientId,
      allowed: true,
    });
    return { connectionId: id, access: code.access, expiresAt: input.expiresAt };
  }
  async refreshOAuthConnection(input: {
    refreshHash: string;
    clientId: string | null;
    newKeyHash: string;
    newRefreshHash: string;
    expiresAt: string;
  }): Promise<OAuthIssued | null> {
    for (const [oldKeyHash, c] of this.connections.entries()) {
      if (c.refreshHash === input.refreshHash && !c.revoked && c.oauthClientId) {
        if (input.clientId && c.oauthClientId !== input.clientId) return null;
        if (!c.allowed) return null;
        this.connections.delete(oldKeyHash);
        c.refreshHash = input.newRefreshHash;
        c.expiresAt = input.expiresAt;
        this.connections.set(input.newKeyHash, c);
        return { connectionId: c.id, access: c.access, expiresAt: input.expiresAt };
      }
    }
    return null;
  }
  async revokeOAuthToken(tokenHash: string, clientId: string | null): Promise<boolean> {
    for (const [keyHash, c] of this.connections.entries()) {
      if ((keyHash === tokenHash || c.refreshHash === tokenHash) && !c.revoked) {
        if (clientId && c.oauthClientId !== clientId) continue;
        c.revoked = true;
        return true;
      }
    }
    return false;
  }
  async callTool(conn: Connection, sql: string, params: unknown[]) {
    this.toolCalls.push({ conn, sql, params });
    const r =
      typeof this.toolResult === "function"
        ? (this.toolResult as () => unknown)()
        : this.toolResult;
    return r;
  }
  async recordRefusal(connectionId: string, tool: string, args: unknown, result: string) {
    this.refusals.push({ connectionId, tool, args, result });
  }
}

export const throwing = (code: string, message: string) => () => {
  throw new DbError(code, message);
};

export const CODE = "ABCD-EFGH-JKLM-NPQR";
export const KEY_RE = /^crmak_[A-Za-z0-9_-]{43}$/;
export const BASE = "https://example-ref.supabase.co/functions/v1/agent";

export const req = (
  path: string,
  init: Omit<RequestInit, "body"> & { key?: string; body?: unknown } = {},
) => {
  const { key, body, ...rest } = init;
  const headers = new Headers(rest.headers);
  if (key) headers.set("authorization", `Bearer ${key}`);
  if (body !== undefined) headers.set("content-type", "application/json");
  return new Request(`${BASE}${path}`, {
    ...rest,
    headers,
    body: body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body),
  });
};
