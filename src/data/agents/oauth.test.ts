import { describe, expect, it } from "vitest";
import {
  buildAuthorizeRedirect,
  defaultAccessFromScope,
  displayRedirectHost,
  isRegisteredRedirectUri,
  parseOAuthAuthorizeSearch,
  redirectUriMatches,
  resourceMatchesMcp,
} from "./oauth";

const CLIENT_ID = "crmoc_" + "A".repeat(22);
const CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM";
const CLAUDE_CB = "https://claude.ai/api/mcp/auth_callback";

describe("parseOAuthAuthorizeSearch", () => {
  it("parses a valid PKCE S256 authorization request", () => {
    const r = parseOAuthAuthorizeSearch({
      response_type: "code",
      client_id: CLIENT_ID,
      redirect_uri: CLAUDE_CB,
      code_challenge: CHALLENGE,
      code_challenge_method: "S256",
      state: "xyz",
      scope: "crm:read",
      resource: "https://proj.supabase.co/functions/v1/agent/mcp",
    });
    expect(r).toEqual({
      ok: true,
      params: {
        clientId: CLIENT_ID,
        redirectUri: CLAUDE_CB,
        codeChallenge: CHALLENGE,
        codeChallengeMethod: "S256",
        state: "xyz",
        scope: "crm:read",
        resource: "https://proj.supabase.co/functions/v1/agent/mcp",
      },
    });
  });

  it("refuses missing/invalid response_type, client_id, PKCE, or redirect_uri", () => {
    const base = {
      response_type: "code",
      client_id: CLIENT_ID,
      redirect_uri: CLAUDE_CB,
      code_challenge: CHALLENGE,
      code_challenge_method: "S256",
    };
    expect(parseOAuthAuthorizeSearch({ ...base, response_type: "token" }).ok).toBe(false);
    expect(parseOAuthAuthorizeSearch({ ...base, client_id: "bad" }).ok).toBe(false);
    expect(parseOAuthAuthorizeSearch({ ...base, code_challenge_method: "plain" }).ok).toBe(false);
    expect(parseOAuthAuthorizeSearch({ ...base, code_challenge: "short" }).ok).toBe(false);
    expect(parseOAuthAuthorizeSearch({ ...base, redirect_uri: "javascript:alert(1)" }).ok).toBe(
      false,
    );
    expect(parseOAuthAuthorizeSearch({ ...base, redirect_uri: `${CLAUDE_CB}#frag` }).ok).toBe(
      false,
    );
  });
});

describe("redirectUriMatches", () => {
  it("requires exact equality for HTTPS callbacks", () => {
    expect(redirectUriMatches(CLAUDE_CB, CLAUDE_CB)).toBe(true);
    expect(redirectUriMatches(CLAUDE_CB, `${CLAUDE_CB}/extra`)).toBe(false);
    expect(redirectUriMatches(CLAUDE_CB, `${CLAUDE_CB}?x=1`)).toBe(false);
    expect(redirectUriMatches(CLAUDE_CB, "https://claude.com/api/mcp/auth_callback")).toBe(false);
  });

  it("allows ephemeral port differences on RFC 8252 loopback HTTP callbacks", () => {
    expect(redirectUriMatches("http://127.0.0.1/callback", "http://127.0.0.1:49375/callback")).toBe(
      true,
    );
    expect(
      redirectUriMatches(
        "http://localhost:3334/oauth/callback",
        "http://localhost:9999/oauth/callback",
      ),
    ).toBe(true);
    expect(redirectUriMatches("http://[::1]:8000/cb", "http://[::1]:9000/cb")).toBe(true);
    expect(redirectUriMatches("http://localhost:3334/cb", "http://localhost:3334/other")).toBe(
      false,
    );
    expect(redirectUriMatches("http://localhost/cb", "http://localhost.evil.com/cb")).toBe(false);
    expect(redirectUriMatches("http://127.0.0.1/cb", "http://127.0.0.1:99999/cb")).toBe(false);
  });

  it("checks membership across registered redirect URIs", () => {
    expect(
      isRegisteredRedirectUri([CLAUDE_CB, "http://127.0.0.1/cb"], "http://127.0.0.1:5123/cb"),
    ).toBe(true);
    expect(isRegisteredRedirectUri([CLAUDE_CB], "https://evil.example/cb")).toBe(false);
  });
});

describe("scope, host, resource and redirect helpers", () => {
  it("picks default access from scope", () => {
    expect(defaultAccessFromScope(undefined)).toBe("write");
    expect(defaultAccessFromScope("crm:write")).toBe("write");
    expect(defaultAccessFromScope("crm:read crm:write")).toBe("write");
    expect(defaultAccessFromScope("crm:read")).toBe("read");
    expect(defaultAccessFromScope("crm:delete")).toBe("delete");
    expect(defaultAccessFromScope("crm:read crm:write crm:delete")).toBe("delete");
  });

  it("appends code/error, state and RFC 9207 iss to the redirect URL", () => {
    expect(
      buildAuthorizeRedirect(CLAUDE_CB, {
        code: "crmac_123",
        state: "st",
        iss: "https://proj.supabase.co/functions/v1/agent",
      }),
    ).toBe(
      "https://claude.ai/api/mcp/auth_callback?code=crmac_123&state=st&iss=https%3A%2F%2Fproj.supabase.co%2Ffunctions%2Fv1%2Fagent",
    );
  });

  it("formats display hosts and matches resource indicators", () => {
    expect(displayRedirectHost(CLAUDE_CB)).toBe("claude.ai");
    expect(displayRedirectHost("http://localhost:3334/oauth/callback")).toBe("localhost:3334");
    expect(
      resourceMatchesMcp(
        "https://proj.supabase.co/functions/v1/agent/mcp",
        "https://proj.supabase.co/functions/v1/agent/mcp/",
      ),
    ).toBe(true);
    expect(
      resourceMatchesMcp(
        "https://proj.supabase.co/functions/v1/agent/mcp",
        "https://other.supabase.co/functions/v1/agent/mcp",
      ),
    ).toBe(false);
    expect(resourceMatchesMcp("https://proj.supabase.co/functions/v1/agent/mcp", undefined)).toBe(
      true,
    );
  });
});
