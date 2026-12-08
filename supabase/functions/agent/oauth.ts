/**
 * OAuth 2.1 authorization-server endpoints for the agent connector (MCP 2025-11-25, RFC 9728,
 * RFC 8414 / OIDC Discovery, RFC 7591 DCR, RFC 7636 PKCE S256, RFC 7009 revocation, RFC 8707
 * resource indicators, RFC 9207 issuer identification).
 *
 * The browser consent screen lives in the web app (`/oauth/authorize`), which calls
 * `create_agent_oauth_code()` as the signed-in person. The Edge Function handles discovery,
 * Dynamic Client Registration, token exchange/refresh and revocation using the `agent_connector`
 * role, issuing our existing opaque `crmak_...` connection keys — never a Supabase user JWT.
 */
import {
  addressHash,
  cleanLabel,
  isValidAuthCode,
  isValidClientId,
  isValidCodeVerifier,
  isValidKey,
  isValidRefreshToken,
  newClientId,
  newKey,
  newRefreshToken,
  sha256Base64Url,
  sha256Hex,
} from "./crypto.ts";
import { DbError, type Access, type AgentDb } from "./db.ts";
import { empty, json, readFormOrJson, readJson } from "./http.ts";

/** Access tokens live 24 hours; clients rotate them seamlessly with the refresh token. */
export const ACCESS_TOKEN_TTL_SECONDS = 86_400;

export interface OAuthConfig {
  /** Hosted CRM base URL (no trailing slash), where `/oauth/authorize` is served. */
  appUrl: string;
  /** Optional extra HTTPS origins allowed in DCR `redirect_uris`. */
  extraRedirectOrigins: string[];
}

const BUILTIN_EXACT_REDIRECTS = new Set<string>([
  "https://claude.ai/api/mcp/auth_callback",
  "https://claude.com/api/mcp/auth_callback",
  "https://chatgpt.com/connector_platform_oauth_redirect",
  "https://www.cursor.com/agents/mcp/oauth/callback",
  "https://antigravity.google/oauth-callback",
]);

const CHATGPT_DYNAMIC_CALLBACK = /^\/connector\/oauth\/[A-Za-z0-9_-]{1,128}$/;
const LOOPBACK_HOSTS = new Set<string>(["localhost", "127.0.0.1", "[::1]"]);

export function normaliseAppUrl(raw: string | null | undefined): string | null {
  const s = (raw ?? "").trim().replace(/\/+$/, "");
  if (!s) return null;
  try {
    const u = new URL(s);
    if (u.protocol !== "https:" && !(u.protocol === "http:" && LOOPBACK_HOSTS.has(u.hostname))) {
      return null;
    }
    if (u.username || u.password || u.search || u.hash) return null;
    return s;
  } catch {
    return null;
  }
}

export function parseExtraOrigins(raw: string | null | undefined): string[] {
  if (!raw) return [];
  const out: string[] = [];
  for (const part of raw.split(",")) {
    const s = part.trim();
    if (!s) continue;
    try {
      const u = new URL(s);
      if (
        u.protocol === "https:" &&
        !u.username &&
        !u.password &&
        u.pathname === "/" &&
        !u.search &&
        !u.hash
      ) {
        out.push(u.origin);
      }
    } catch {
      // ignore invalid entries
    }
  }
  return out;
}

/**
 * Whether a redirect URI may be registered via Dynamic Client Registration:
 * built-in hosted AI clients, RFC 8252 loopback HTTP for local CLI/desktop tools, or an
 * operator-configured extra HTTPS origin. Never `javascript:`, `data:`, fragments, or open hosts.
 */
export function isAllowedRedirectUri(uri: string, extraOrigins: readonly string[] = []): boolean {
  if (typeof uri !== "string" || uri.length < 8 || uri.length > 500) return false;
  let u: URL;
  try {
    u = new URL(uri);
  } catch {
    return false;
  }
  if (u.hash || u.username || u.password) return false;
  if (u.protocol === "http:") {
    return LOOPBACK_HOSTS.has(u.hostname);
  }
  if (u.protocol !== "https:") return false;
  if (BUILTIN_EXACT_REDIRECTS.has(uri)) return true;
  if (
    u.origin === "https://chatgpt.com" &&
    CHATGPT_DYNAMIC_CALLBACK.test(u.pathname) &&
    !u.search
  ) {
    return true;
  }
  return extraOrigins.includes(u.origin);
}

function defaultClientName(redirectUris: string[]): string {
  for (const uri of redirectUris) {
    try {
      const host = new URL(uri).hostname;
      if (host === "claude.ai" || host === "claude.com") return "Claude";
      if (host === "chatgpt.com") return "ChatGPT";
      if (host === "www.cursor.com") return "Cursor";
      if (host === "antigravity.google") return "Antigravity";
    } catch {
      // fall through
    }
  }
  return "AI agent";
}

const scopeFor = (access: Access): string =>
  access === "delete" ? "crm:delete" : access === "write" ? "crm:write" : "crm:read";

/** RFC 9728 Protected Resource Metadata for `<baseUrl>/mcp`. */
export function protectedResourceMetadata(baseUrl: string): Record<string, unknown> {
  return {
    resource: `${baseUrl}/mcp`,
    authorization_servers: [baseUrl],
    bearer_methods_supported: ["header"],
    scopes_supported: ["crm:delete", "crm:write", "crm:read"],
  };
}

/**
 * Authorization Server Metadata (OIDC Discovery & RFC 8414). Served at both
 * `<baseUrl>/.well-known/openid-configuration` (which remote MCP clients fall back to on subpath
 * issuers like Supabase Edge Functions) and `<baseUrl>/.well-known/oauth-authorization-server`.
 */
export function authorizationServerMetadata(
  baseUrl: string,
  appUrl: string,
): Record<string, unknown> {
  return {
    issuer: baseUrl,
    authorization_endpoint: `${appUrl}/oauth/authorize`,
    token_endpoint: `${baseUrl}/oauth/token`,
    registration_endpoint: `${baseUrl}/oauth/register`,
    revocation_endpoint: `${baseUrl}/oauth/revoke`,
    response_types_supported: ["code"],
    response_modes_supported: ["query"],
    grant_types_supported: ["authorization_code", "refresh_token"],
    token_endpoint_auth_methods_supported: ["none"],
    code_challenge_methods_supported: ["S256"],
    scopes_supported: ["crm:delete", "crm:write", "crm:read"],
    authorization_response_iss_parameter_supported: true,
    client_id_metadata_document_supported: false,
  };
}

const oauthError = (
  error: string,
  description: string,
  status = 400,
  headers?: Record<string, string>,
) => json({ error, error_description: description }, status, headers);

/** POST /oauth/register: RFC 7591 Dynamic Client Registration for public PKCE clients. */
export async function registerClient(
  req: Request,
  db: AgentDb,
  config: OAuthConfig,
): Promise<Response> {
  const body = await readJson(req, 8 * 1024);
  if (!body.ok) {
    return oauthError(
      "invalid_client_metadata",
      body.status === 413 ? "Request body too large." : "Request body must be valid JSON.",
      body.status,
    );
  }
  const b = body.value as Record<string, unknown> | null;
  if (!b || typeof b !== "object" || Array.isArray(b)) {
    return oauthError("invalid_client_metadata", "Registration body must be a JSON object.");
  }

  if (
    !Array.isArray(b.redirect_uris) ||
    b.redirect_uris.length === 0 ||
    b.redirect_uris.length > 10
  ) {
    return oauthError("invalid_redirect_uri", "redirect_uris must be an array of 1 to 10 URIs.");
  }
  const seen = new Set<string>();
  const redirectUris: string[] = [];
  for (const item of b.redirect_uris) {
    if (typeof item !== "string" || !isAllowedRedirectUri(item, config.extraRedirectOrigins)) {
      return oauthError("invalid_redirect_uri", "One or more redirect_uris are not allowed.");
    }
    if (!seen.has(item)) {
      seen.add(item);
      redirectUris.push(item);
    }
  }

  if (b.token_endpoint_auth_method !== undefined && b.token_endpoint_auth_method !== "none") {
    return oauthError(
      "invalid_client_metadata",
      "Only public clients (token_endpoint_auth_method='none') are supported.",
    );
  }
  if (b.grant_types !== undefined) {
    const allowedGrants = new Set(["authorization_code", "refresh_token"]);
    if (
      !Array.isArray(b.grant_types) ||
      b.grant_types.length === 0 ||
      b.grant_types.some((g) => typeof g !== "string" || !allowedGrants.has(g))
    ) {
      return oauthError(
        "invalid_client_metadata",
        "grant_types may only contain 'authorization_code' and 'refresh_token'.",
      );
    }
  }
  if (b.response_types !== undefined) {
    if (
      !Array.isArray(b.response_types) ||
      b.response_types.length === 0 ||
      b.response_types.some((t) => t !== "code")
    ) {
      return oauthError("invalid_client_metadata", "response_types may only contain 'code'.");
    }
  }

  const clientName = cleanLabel(b.client_name) || defaultClientName(redirectUris);
  const clientId = newClientId();
  const ipHash = await addressHash(req.headers, "oauth_reg");

  try {
    const created = await db.registerOAuthClient(clientId, clientName, redirectUris, ipHash);
    const issuedAt =
      Math.floor(Date.parse(created.createdAt) / 1000) || Math.floor(Date.now() / 1000);
    return json(
      {
        client_id: created.clientId,
        client_name: created.clientName,
        redirect_uris: created.redirectUris,
        grant_types: ["authorization_code", "refresh_token"],
        response_types: ["code"],
        token_endpoint_auth_method: "none",
        client_id_issued_at: issuedAt,
      },
      201,
    );
  } catch (e) {
    if (e instanceof DbError && e.code === "54000") {
      return oauthError(
        "temporarily_unavailable",
        "Too many client registrations. Try again later.",
        429,
        {
          "retry-after": "3600",
        },
      );
    }
    throw e;
  }
}

/** Extract client_id from an optional HTTP Basic header (some clients send `client_id:` as Basic). */
function basicClientId(header: string | null): string | null {
  if (!header || !/^basic /i.test(header)) return null;
  try {
    const decoded = atob(header.slice(6).trim());
    const idx = decoded.indexOf(":");
    const id = idx === -1 ? decoded : decoded.slice(0, idx);
    return id ? decodeURIComponent(id) : null;
  } catch {
    return null;
  }
}

function resourceMatches(baseUrl: string, resource: string): boolean {
  const expected = `${baseUrl.replace(/\/+$/, "")}/mcp`;
  return resource.trim().replace(/\/+$/, "") === expected;
}

/** POST /oauth/token: authorization_code (PKCE S256) and refresh_token grants. */
export async function exchangeToken(req: Request, db: AgentDb, baseUrl: string): Promise<Response> {
  const ipHash = await addressHash(req.headers, "oauth_token");
  if (await db.pairBlocked(ipHash)) {
    return oauthError(
      "temporarily_unavailable",
      "Too many failed token attempts. Wait 10 minutes.",
      429,
      { "retry-after": "600" },
    );
  }

  const body = await readFormOrJson(req, 8 * 1024);
  if (!body.ok) {
    return oauthError(
      "invalid_request",
      body.status === 413 ? "Request body too large." : "Could not read token request body.",
      body.status,
    );
  }
  const p = body.params;
  const grantType = p.grant_type ?? "";
  const clientId = p.client_id || basicClientId(req.headers.get("authorization")) || "";
  const resource = p.resource?.trim() || null;

  if (resource && !resourceMatches(baseUrl, resource)) {
    return oauthError("invalid_target", "The requested resource does not match this MCP server.");
  }

  const failGrant = async (desc: string) => {
    await db.pairFailed(ipHash);
    return oauthError("invalid_grant", desc, 400);
  };

  if (grantType === "authorization_code") {
    const code = p.code ?? "";
    const codeVerifier = p.code_verifier ?? "";
    const redirectUri = p.redirect_uri ?? "";
    if (!code || !codeVerifier || !redirectUri || !clientId) {
      return oauthError(
        "invalid_request",
        "authorization_code grant requires code, code_verifier, redirect_uri and client_id.",
      );
    }
    if (
      !isValidAuthCode(code) ||
      !isValidCodeVerifier(codeVerifier) ||
      !isValidClientId(clientId)
    ) {
      return await failGrant("Invalid or expired authorization code.");
    }

    const accessToken = newKey();
    const refreshToken = newRefreshToken();
    const expiresAt = new Date(Date.now() + ACCESS_TOKEN_TTL_SECONDS * 1000).toISOString();

    const issued = await db.redeemOAuthCode({
      codeHash: await sha256Hex(code),
      clientId,
      redirectUri,
      codeChallenge: await sha256Base64Url(codeVerifier),
      resource,
      keyHash: await sha256Hex(accessToken),
      refreshHash: await sha256Hex(refreshToken),
      expiresAt,
    });
    if (!issued) {
      return await failGrant("Invalid, expired or already used authorization code.");
    }
    return json({
      access_token: accessToken,
      token_type: "Bearer",
      expires_in: ACCESS_TOKEN_TTL_SECONDS,
      refresh_token: refreshToken,
      scope: scopeFor(issued.access),
    });
  }

  if (grantType === "refresh_token") {
    const refreshToken = p.refresh_token ?? "";
    if (!refreshToken) {
      return oauthError("invalid_request", "refresh_token grant requires refresh_token.");
    }
    if (!isValidRefreshToken(refreshToken) || (clientId && !isValidClientId(clientId))) {
      return await failGrant("Invalid or revoked refresh token.");
    }

    const newAccessToken = newKey();
    const nextRefreshToken = newRefreshToken();
    const expiresAt = new Date(Date.now() + ACCESS_TOKEN_TTL_SECONDS * 1000).toISOString();

    const issued = await db.refreshOAuthConnection({
      refreshHash: await sha256Hex(refreshToken),
      clientId: clientId || null,
      newKeyHash: await sha256Hex(newAccessToken),
      newRefreshHash: await sha256Hex(nextRefreshToken),
      expiresAt,
    });
    if (!issued) {
      return await failGrant("Invalid or revoked refresh token.");
    }
    return json({
      access_token: newAccessToken,
      token_type: "Bearer",
      expires_in: ACCESS_TOKEN_TTL_SECONDS,
      refresh_token: nextRefreshToken,
      scope: scopeFor(issued.access),
    });
  }

  return oauthError(
    "unsupported_grant_type",
    "Supported grant types: authorization_code, refresh_token.",
  );
}

/** POST /oauth/revoke: RFC 7009 token revocation (always 200 for unknown tokens). */
export async function revokeToken(req: Request, db: AgentDb): Promise<Response> {
  const body = await readFormOrJson(req, 4 * 1024);
  if (!body.ok) {
    return oauthError(
      "invalid_request",
      body.status === 413 ? "Request body too large." : "Could not read revocation body.",
      body.status,
    );
  }
  const token = body.params.token ?? "";
  const clientId = body.params.client_id || basicClientId(req.headers.get("authorization")) || null;
  if (
    (isValidKey(token) || isValidRefreshToken(token)) &&
    (!clientId || isValidClientId(clientId))
  ) {
    await db.revokeOAuthToken(await sha256Hex(token), clientId);
  }
  return empty(200);
}
