/**
 * Pure OAuth 2.1 authorization-screen helpers: parsing and validating `/oauth/authorize` query
 * parameters, matching registered redirect URIs (including RFC 8252 §7.3 loopback port tolerance),
 * choosing the initial access level from `scope`, and building the callback redirect URL with
 * RFC 9207 `iss`.
 */
import type { AgentAccess } from "./text";

export interface OAuthAuthorizeParams {
  clientId: string;
  redirectUri: string;
  codeChallenge: string;
  codeChallengeMethod: "S256";
  state?: string;
  scope?: string;
  resource?: string;
}

export type ParseOAuthResult =
  { ok: true; params: OAuthAuthorizeParams } | { ok: false; error: string };

const CLIENT_ID_RE = /^crmoc_[A-Za-z0-9_-]{22,64}$/;
const CHALLENGE_RE = /^[A-Za-z0-9_-]{43,128}$/;
const LOOPBACK_RE = /^http:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?(\/.*)?$/;

const str = (v: unknown) => (typeof v === "string" ? v.trim() : "");

/** Parse and validate query parameters sent to `/oauth/authorize`. */
export function parseOAuthAuthorizeSearch(search: Record<string, unknown>): ParseOAuthResult {
  const responseType = str(search.response_type);
  if (responseType !== "code") {
    return { ok: false, error: "This sign-in link is missing response_type=code." };
  }
  const clientId = str(search.client_id);
  if (!CLIENT_ID_RE.test(clientId)) {
    return { ok: false, error: "This app sent an invalid client_id." };
  }
  const redirectUri = str(search.redirect_uri);
  if (!redirectUri || redirectUri.length > 500 || redirectUri.includes("#")) {
    return { ok: false, error: "This app sent an invalid redirect_uri." };
  }
  try {
    const u = new URL(redirectUri);
    if (u.protocol !== "https:" && u.protocol !== "http:") {
      return { ok: false, error: "This app sent an unsupported redirect_uri." };
    }
  } catch {
    return { ok: false, error: "This app sent a malformed redirect_uri." };
  }
  const method = str(search.code_challenge_method);
  if (method !== "S256") {
    return { ok: false, error: "PKCE with code_challenge_method=S256 is required." };
  }
  const codeChallenge = str(search.code_challenge);
  if (!CHALLENGE_RE.test(codeChallenge)) {
    return { ok: false, error: "This app sent an invalid PKCE code_challenge." };
  }
  const resource = str(search.resource) || undefined;
  if (resource && resource.length > 500) {
    return { ok: false, error: "This app sent an invalid resource parameter." };
  }
  return {
    ok: true,
    params: {
      clientId,
      redirectUri,
      codeChallenge,
      codeChallengeMethod: "S256",
      state: str(search.state) || undefined,
      scope: str(search.scope) || undefined,
      resource,
    },
  };
}

/**
 * Mirrors `agent_private.redirect_uri_matches`: exact equality for HTTPS callbacks, and RFC 8252
 * §7.3 port-flexible matching for loopback HTTP callbacks (`localhost`, `127.0.0.1`, `[::1]`).
 */
export function redirectUriMatches(registered: string, requested: string): boolean {
  if (!registered || !requested || requested.includes("#")) return false;
  if (registered === requested) return true;
  const reg = LOOPBACK_RE.exec(registered);
  const req = LOOPBACK_RE.exec(requested);
  if (!reg || !req) return false;
  if (req[2]) {
    const port = Number(req[2]);
    if (!Number.isInteger(port) || port < 1 || port > 65535) return false;
  }
  return reg[1] === req[1] && (reg[3] ?? "") === (req[3] ?? "");
}

/** Whether `requested` matches any of the client's registered redirect URIs. */
export function isRegisteredRedirectUri(
  redirectUris: readonly string[],
  requested: string,
): boolean {
  return redirectUris.some((u) => redirectUriMatches(u, requested));
}

/** Default access level on the consent screen based on the requested OAuth scope. */
export function defaultAccessFromScope(scope?: string): AgentAccess {
  if (!scope) return "write";
  const tokens = scope.split(/\s+/).filter(Boolean);
  if (tokens.includes("crm:delete")) return "delete";
  if (tokens.includes("crm:write")) return "write";
  if (tokens.includes("crm:read")) return "read";
  return "write";
}

/** Append authorization response params (`code` / `error`, `state`, `iss`) to a verified callback URL. */
export function buildAuthorizeRedirect(
  redirectUri: string,
  params: Record<string, string | undefined>,
): string {
  const url = new URL(redirectUri);
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== "") url.searchParams.set(k, v);
  }
  return url.toString();
}

/** Friendly host label for the consent screen (e.g. `claude.ai` or `localhost`). */
export function displayRedirectHost(redirectUri: string): string {
  try {
    const u = new URL(redirectUri);
    return u.port ? `${u.hostname}:${u.port}` : u.hostname;
  } catch {
    return redirectUri;
  }
}

/** Whether a `resource` parameter (if present) points at this deployment's MCP endpoint. */
export function resourceMatchesMcp(mcpUrl: string, resource?: string): boolean {
  if (!resource) return true;
  return resource.trim().replace(/\/+$/, "") === mcpUrl.trim().replace(/\/+$/, "");
}
