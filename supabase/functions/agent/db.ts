/**
 * What the agent function needs from the database, as a small interface so the logic
 * (routing, validation, pairing, the tool registry, MCP) can be tested with a fake and
 * never imports a database driver. `pg.ts` is the real implementation; `index.ts` is the
 * only Deno-specific file.
 *
 * Every method corresponds to one SQL function: the `agent_private.connector_*` functions
 * the connector role may execute, or one `public.agent_*` tool run as the person.
 */

export type Access = "read" | "write" | "delete";

/** A live connection, found by the hash of its key. */
export interface Connection {
  id: string;
  /** The login (auth user) the tools run as. */
  userId: string;
  personId: string;
  workspaceId: string;
  workspaceName: string;
  label: string;
  access: Access;
}

/** A pairing code that was redeemed: the connection it created. */
export interface Redeemed {
  connectionId: string;
  access: Access;
  personName: string | null;
  workspaceName: string | null;
  createdAt: string;
}

/** What went wrong inside a tool call (a Postgres error, reduced to what the router needs). */
export class DbError extends Error {
  constructor(
    public readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "DbError";
  }
}

/** An OAuth 2.1 client created via Dynamic Client Registration. */
export interface OAuthClient {
  clientId: string;
  clientName: string;
  redirectUris: string[];
  createdAt: string;
}

/** An OAuth token issuance (code redemption or refresh rotation). */
export interface OAuthIssued {
  connectionId: string;
  access: Access;
  expiresAt: string;
}

export interface AgentDb {
  /** The unrevoked, unexpired connection for a key hash, touching last_used_at at most once a minute. */
  lookupConnection(keyHash: string): Promise<Connection | null>;
  /** Redeem a pairing code and create the connection; null when the code cannot be redeemed. */
  redeemPairing(codeHash: string, keyHash: string, label: string): Promise<Redeemed | null>;
  /** Too many failed attempts from this (hashed) address? */
  pairBlocked(ipHash: string): Promise<boolean>;
  pairFailed(ipHash: string): Promise<void>;
  /** Register an OAuth 2.1 public client (RFC 7591). Throws DbError('54000') when throttled. */
  registerOAuthClient(
    clientId: string,
    clientName: string,
    redirectUris: string[],
    ipHash: string,
  ): Promise<OAuthClient>;
  /** Redeem a one-time OAuth authorization code with verified PKCE S256 challenge. */
  redeemOAuthCode(input: {
    codeHash: string;
    clientId: string;
    redirectUri: string;
    codeChallenge: string;
    resource: string | null;
    keyHash: string;
    refreshHash: string;
    expiresAt: string;
  }): Promise<OAuthIssued | null>;
  /** Rotate access + refresh token on an active OAuth connection. */
  refreshOAuthConnection(input: {
    refreshHash: string;
    clientId: string | null;
    newKeyHash: string;
    newRefreshHash: string;
    expiresAt: string;
  }): Promise<OAuthIssued | null>;
  /** Revoke an OAuth connection by access-token hash or refresh-token hash (RFC 7009). */
  revokeOAuthToken(tokenHash: string, clientId: string | null): Promise<boolean>;
  /**
   * Run one tool as the person, in one transaction: the login's claims and the connection id
   * as settings, `set local role authenticated`, then the SQL. Returns the first column of the
   * first row (the tool's jsonb). Throws DbError.
   */
  callTool(conn: Connection, sql: string, params: unknown[]): Promise<unknown>;
  /** Audit row for a call that never produced one (the tool raised, or was not reached). */
  recordRefusal(connectionId: string, tool: string, args: unknown, result: string): Promise<void>;
}
