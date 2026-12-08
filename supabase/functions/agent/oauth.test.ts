import { describe, expect, it } from "vitest";
import { createHandler } from "./app.ts";
import { isValidKey, isValidRefreshToken, sha256Base64Url } from "./crypto.ts";
import {
  ACCESS_TOKEN_TTL_SECONDS,
  isAllowedRedirectUri,
  normaliseAppUrl,
  parseExtraOrigins,
} from "./oauth.ts";
import { BASE, FakeDb, req } from "./test-support.ts";

const APP_URL = "https://crm.example.test";
const CLAUDE_CB = "https://claude.ai/api/mcp/auth_callback";
const VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk_extra_chars";
const AUTH_CODE = "crmac_" + "a".repeat(64);

const formReq = (
  path: string,
  params: Record<string, string>,
  headers: Record<string, string> = {},
) =>
  new Request(`${BASE}${path}`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded", ...headers },
    body: new URLSearchParams(params).toString(),
  });

describe("OAuth configuration helpers", () => {
  it("normalises app URLs and refuses unsafe schemes", () => {
    expect(normaliseAppUrl("https://crm.example.test/")).toBe("https://crm.example.test");
    expect(normaliseAppUrl("https://crm.example.test/subpath/")).toBe(
      "https://crm.example.test/subpath",
    );
    expect(normaliseAppUrl("http://localhost:5173/")).toBe("http://localhost:5173");
    expect(normaliseAppUrl("http://crm.example.test")).toBeNull();
    expect(normaliseAppUrl("javascript:alert(1)")).toBeNull();
    expect(normaliseAppUrl("https://crm.example.test/?a=1")).toBeNull();
    expect(normaliseAppUrl("")).toBeNull();
  });

  it("parses extra HTTPS redirect origins and ignores invalid entries", () => {
    expect(
      parseExtraOrigins(
        "https://a.example.test, http://bad.test, https://b.example.test/path, bad",
      ),
    ).toEqual(["https://a.example.test"]);
  });

  it("allows built-in hosted clients, ChatGPT dynamic callbacks, RFC 8252 loopback, and extra origins", () => {
    expect(isAllowedRedirectUri(CLAUDE_CB)).toBe(true);
    expect(isAllowedRedirectUri("https://claude.com/api/mcp/auth_callback")).toBe(true);
    expect(isAllowedRedirectUri("https://chatgpt.com/connector_platform_oauth_redirect")).toBe(
      true,
    );
    expect(isAllowedRedirectUri("https://chatgpt.com/connector/oauth/cb_123-abc")).toBe(true);
    expect(isAllowedRedirectUri("https://www.cursor.com/agents/mcp/oauth/callback")).toBe(true);
    expect(isAllowedRedirectUri("http://localhost:29352/callback")).toBe(true);
    expect(isAllowedRedirectUri("http://127.0.0.1:3334/oauth/callback")).toBe(true);
    expect(isAllowedRedirectUri("http://[::1]:8080/callback")).toBe(true);
    expect(
      isAllowedRedirectUri("https://custom.example.test/cb", ["https://custom.example.test"]),
    ).toBe(true);

    expect(isAllowedRedirectUri("https://evil.example.test/cb")).toBe(false);
    expect(isAllowedRedirectUri("https://chatgpt.com/other/path")).toBe(false);
    expect(isAllowedRedirectUri("https://claude.ai/api/mcp/auth_callback#frag")).toBe(false);
    expect(isAllowedRedirectUri("http://evil.example.test/callback")).toBe(false);
    expect(isAllowedRedirectUri("javascript:alert(1)")).toBe(false);
    expect(isAllowedRedirectUri("https://user:pass@claude.ai/api/mcp/auth_callback")).toBe(false);
  });
});

describe("OAuth discovery and gating", () => {
  it("stays off (404 + plain Bearer 401) when appUrl is omitted", async () => {
    const h = createHandler({ db: new FakeDb(), baseUrl: BASE });
    expect((await h(req("/.well-known/oauth-protected-resource"))).status).toBe(404);
    expect((await h(req("/.well-known/openid-configuration"))).status).toBe(404);
    expect((await h(req("/oauth/register", { method: "POST", body: {} }))).status).toBe(404);
    const r = await h(req("/mcp", { method: "POST", body: {} }));
    expect(r.status).toBe(401);
    expect(r.headers.get("www-authenticate")).toBe('Bearer realm="agent"');
  });

  it("advertises RFC 9728 and OIDC/RFC 8414 metadata when appUrl is configured", async () => {
    const h = createHandler({ db: new FakeDb(), baseUrl: BASE, appUrl: `${APP_URL}/` });

    const unauthMcp = await h(req("/mcp", { method: "POST", body: {} }));
    expect(unauthMcp.status).toBe(401);
    expect(unauthMcp.headers.get("www-authenticate")).toBe(
      `Bearer realm="agent", resource_metadata="${BASE}/.well-known/oauth-protected-resource"`,
    );

    const unauthTools = await h(req("/tools"));
    expect(unauthTools.status).toBe(401);
    expect(unauthTools.headers.get("www-authenticate")).toBe('Bearer realm="agent"');

    for (const p of [
      "/.well-known/oauth-protected-resource",
      "/.well-known/oauth-protected-resource/mcp",
    ]) {
      const prm = await h(req(p));
      expect(prm.status).toBe(200);
      expect(await prm.json()).toEqual({
        resource: `${BASE}/mcp`,
        authorization_servers: [BASE],
        bearer_methods_supported: ["header"],
        scopes_supported: ["crm:delete", "crm:write", "crm:read"],
      });
    }

    for (const p of [
      "/.well-known/openid-configuration",
      "/.well-known/oauth-authorization-server",
    ]) {
      const as = await h(req(p));
      expect(as.status).toBe(200);
      expect(await as.json()).toEqual({
        issuer: BASE,
        authorization_endpoint: `${APP_URL}/oauth/authorize`,
        token_endpoint: `${BASE}/oauth/token`,
        registration_endpoint: `${BASE}/oauth/register`,
        revocation_endpoint: `${BASE}/oauth/revoke`,
        response_types_supported: ["code"],
        response_modes_supported: ["query"],
        grant_types_supported: ["authorization_code", "refresh_token"],
        token_endpoint_auth_methods_supported: ["none"],
        code_challenge_methods_supported: ["S256"],
        scopes_supported: ["crm:delete", "crm:write", "crm:read"],
        authorization_response_iss_parameter_supported: true,
        client_id_metadata_document_supported: false,
      });
    }

    // Wrong methods and browser Origin are still refused.
    expect((await h(req("/.well-known/openid-configuration", { method: "POST" }))).status).toBe(
      405,
    );
    expect(
      (
        await h(
          req("/.well-known/openid-configuration", {
            headers: { origin: "https://evil.example.test" },
          }),
        )
      ).status,
    ).toBe(403);
  });
});

describe("POST /oauth/register (RFC 7591)", () => {
  it("registers Claude as a public PKCE client and defaults client_name from redirect host", async () => {
    const db = new FakeDb();
    const h = createHandler({ db, baseUrl: BASE, appUrl: APP_URL });

    const r = await h(
      req("/oauth/register", {
        method: "POST",
        body: { redirect_uris: [CLAUDE_CB, CLAUDE_CB] },
      }),
    );
    expect(r.status).toBe(201);
    const j = await r.json();
    expect(j.client_id).toMatch(/^crmoc_[A-Za-z0-9_-]{22}$/);
    expect(j.client_name).toBe("Claude");
    expect(j.redirect_uris).toEqual([CLAUDE_CB]);
    expect(j.token_endpoint_auth_method).toBe("none");
    expect(j.grant_types).toEqual(["authorization_code", "refresh_token"]);
    expect(j.response_types).toEqual(["code"]);
    expect(typeof j.client_id_issued_at).toBe("number");
  });

  it("refuses disallowed redirect URIs, confidential auth methods, bad grant types and throttled callers", async () => {
    const db = new FakeDb();
    const h = createHandler({ db, baseUrl: BASE, appUrl: APP_URL });

    const badUri = await h(
      req("/oauth/register", {
        method: "POST",
        body: { client_name: "Bad", redirect_uris: ["https://evil.example/cb"] },
      }),
    );
    expect(badUri.status).toBe(400);
    expect((await badUri.json()).error).toBe("invalid_redirect_uri");

    const confidential = await h(
      req("/oauth/register", {
        method: "POST",
        body: {
          client_name: "Claude",
          redirect_uris: [CLAUDE_CB],
          token_endpoint_auth_method: "client_secret_post",
        },
      }),
    );
    expect(confidential.status).toBe(400);
    expect((await confidential.json()).error).toBe("invalid_client_metadata");

    const badGrant = await h(
      req("/oauth/register", {
        method: "POST",
        body: {
          client_name: "Claude",
          redirect_uris: [CLAUDE_CB],
          grant_types: ["client_credentials"],
        },
      }),
    );
    expect(badGrant.status).toBe(400);
    expect((await badGrant.json()).error).toBe("invalid_client_metadata");

    db.registerThrottle = true;
    const throttled = await h(
      req("/oauth/register", {
        method: "POST",
        body: { client_name: "Claude", redirect_uris: [CLAUDE_CB] },
      }),
    );
    expect(throttled.status).toBe(429);
    expect(throttled.headers.get("retry-after")).toBe("3600");
  });
});

describe("POST /oauth/token and POST /oauth/revoke", () => {
  it("runs the full authorization_code -> MCP -> refresh_token -> revoke lifecycle", async () => {
    const db = new FakeDb();
    const h = createHandler({ db, baseUrl: BASE, appUrl: APP_URL });

    // 1. Register client
    const reg = await (
      await h(
        req("/oauth/register", {
          method: "POST",
          body: { client_name: "Claude", redirect_uris: [CLAUDE_CB] },
        }),
      )
    ).json();

    // 2. Simulate user approving on /oauth/authorize (stored in DB as code_hash + code_challenge)
    await db.addOAuthCode(AUTH_CODE, {
      clientId: reg.client_id,
      redirectUri: CLAUDE_CB,
      codeChallenge: await sha256Base64Url(VERIFIER),
      resource: `${BASE}/mcp`,
      access: "write",
    });

    // 3. Exchange authorization code (form-urlencoded, RFC 6749)
    const tokRes = await h(
      formReq("/oauth/token", {
        grant_type: "authorization_code",
        code: AUTH_CODE,
        code_verifier: VERIFIER,
        redirect_uri: CLAUDE_CB,
        client_id: reg.client_id,
        resource: `${BASE}/mcp`,
      }),
    );
    expect(tokRes.status).toBe(200);
    const tok = await tokRes.json();
    expect(isValidKey(tok.access_token)).toBe(true);
    expect(isValidRefreshToken(tok.refresh_token)).toBe(true);
    expect(tok.token_type).toBe("Bearer");
    expect(tok.expires_in).toBe(ACCESS_TOKEN_TTL_SECONDS);
    expect(tok.scope).toBe("crm:write");

    // 4. Replaying the same code fails
    const replay = await h(
      formReq("/oauth/token", {
        grant_type: "authorization_code",
        code: AUTH_CODE,
        code_verifier: VERIFIER,
        redirect_uri: CLAUDE_CB,
        client_id: reg.client_id,
      }),
    );
    expect(replay.status).toBe(400);
    expect((await replay.json()).error).toBe("invalid_grant");

    // 5. The issued access_token works on /mcp
    const ping = await h(
      req("/mcp", {
        method: "POST",
        key: tok.access_token,
        body: { jsonrpc: "2.0", id: 1, method: "ping" },
      }),
    );
    expect(ping.status).toBe(200);

    // 6. Refresh rotates both tokens on the same connection
    const refRes = await h(
      formReq("/oauth/token", {
        grant_type: "refresh_token",
        refresh_token: tok.refresh_token,
        client_id: reg.client_id,
      }),
    );
    expect(refRes.status).toBe(200);
    const ref = await refRes.json();
    expect(isValidKey(ref.access_token)).toBe(true);
    expect(ref.access_token).not.toBe(tok.access_token);
    expect(isValidRefreshToken(ref.refresh_token)).toBe(true);
    expect(ref.refresh_token).not.toBe(tok.refresh_token);
    expect(ref.scope).toBe("crm:write");

    // Old access token and old refresh token are rejected; new access token works
    expect(
      (
        await h(
          req("/mcp", {
            method: "POST",
            key: tok.access_token,
            body: { jsonrpc: "2.0", id: 2, method: "ping" },
          }),
        )
      ).status,
    ).toBe(401);
    expect(
      (
        await h(
          formReq("/oauth/token", {
            grant_type: "refresh_token",
            refresh_token: tok.refresh_token,
            client_id: reg.client_id,
          }),
        )
      ).status,
    ).toBe(400);
    expect(
      (
        await h(
          req("/mcp", {
            method: "POST",
            key: ref.access_token,
            body: { jsonrpc: "2.0", id: 3, method: "ping" },
          }),
        )
      ).status,
    ).toBe(200);

    // 7. Revoke (RFC 7009) immediately kills both access and refresh
    const rev = await h(
      formReq("/oauth/revoke", { token: ref.refresh_token, client_id: reg.client_id }),
    );
    expect(rev.status).toBe(200);
    expect(
      (
        await h(
          req("/mcp", {
            method: "POST",
            key: ref.access_token,
            body: { jsonrpc: "2.0", id: 4, method: "ping" },
          }),
        )
      ).status,
    ).toBe(401);
    expect(
      (
        await h(
          formReq("/oauth/token", {
            grant_type: "refresh_token",
            refresh_token: ref.refresh_token,
            client_id: reg.client_id,
          }),
        )
      ).status,
    ).toBe(400);

    // Unknown token revocation still returns 200 per RFC 7009 §2.2
    expect((await h(formReq("/oauth/revoke", { token: "nonsense" }))).status).toBe(200);
  });

  it("enforces PKCE verifier, resource indicator, unsupported grant types and throttling", async () => {
    const db = new FakeDb();
    db.blockAfter = 3;
    const h = createHandler({ db, baseUrl: BASE, appUrl: APP_URL });
    const reg = await (
      await h(
        req("/oauth/register", {
          method: "POST",
          body: { client_name: "Claude", redirect_uris: [CLAUDE_CB] },
        }),
      )
    ).json();

    await db.addOAuthCode(AUTH_CODE, {
      clientId: reg.client_id,
      redirectUri: CLAUDE_CB,
      codeChallenge: await sha256Base64Url(VERIFIER),
      resource: `${BASE}/mcp`,
      access: "read",
    });

    // Wrong resource -> invalid_target
    const badRes = await h(
      formReq("/oauth/token", {
        grant_type: "authorization_code",
        code: AUTH_CODE,
        code_verifier: VERIFIER,
        redirect_uri: CLAUDE_CB,
        client_id: reg.client_id,
        resource: "https://other.example/mcp",
      }),
    );
    expect(badRes.status).toBe(400);
    expect((await badRes.json()).error).toBe("invalid_target");

    // Unsupported grant_type
    const badGrant = await h(formReq("/oauth/token", { grant_type: "client_credentials" }));
    expect(badGrant.status).toBe(400);
    expect((await badGrant.json()).error).toBe("unsupported_grant_type");

    // Wrong verifier fails 3 times -> 4th attempt is throttled (429)
    for (let i = 0; i < 3; i++) {
      const r = await h(
        formReq(
          "/oauth/token",
          {
            grant_type: "authorization_code",
            code: AUTH_CODE,
            code_verifier: "wrong_" + "x".repeat(45),
            redirect_uri: CLAUDE_CB,
            client_id: reg.client_id,
          },
          { "x-forwarded-for": "198.51.100.77" },
        ),
      );
      expect(r.status).toBe(400);
      expect((await r.json()).error).toBe("invalid_grant");
    }
    const blocked = await h(
      formReq(
        "/oauth/token",
        {
          grant_type: "authorization_code",
          code: AUTH_CODE,
          code_verifier: VERIFIER,
          redirect_uri: CLAUDE_CB,
          client_id: reg.client_id,
        },
        { "x-forwarded-for": "198.51.100.77" },
      ),
    );
    expect(blocked.status).toBe(429);
  });

  it("issues and refreshes crm:delete tokens for delete-approved authorizations", async () => {
    const db = new FakeDb();
    const h = createHandler({ db, baseUrl: BASE, appUrl: APP_URL });
    const reg = await (
      await h(
        req("/oauth/register", {
          method: "POST",
          body: { client_name: "Claude Delete", redirect_uris: [CLAUDE_CB] },
        }),
      )
    ).json();

    await db.addOAuthCode(AUTH_CODE, {
      clientId: reg.client_id,
      redirectUri: CLAUDE_CB,
      codeChallenge: await sha256Base64Url(VERIFIER),
      resource: `${BASE}/mcp`,
      access: "delete",
    });

    const tokRes = await h(
      formReq("/oauth/token", {
        grant_type: "authorization_code",
        code: AUTH_CODE,
        code_verifier: VERIFIER,
        redirect_uri: CLAUDE_CB,
        client_id: reg.client_id,
        resource: `${BASE}/mcp`,
      }),
    );
    expect(tokRes.status).toBe(200);
    const tok = await tokRes.json();
    expect(tok.scope).toBe("crm:delete");

    const refRes = await h(
      formReq("/oauth/token", {
        grant_type: "refresh_token",
        refresh_token: tok.refresh_token,
        client_id: reg.client_id,
      }),
    );
    expect(refRes.status).toBe(200);
    const ref = await refRes.json();
    expect(ref.scope).toBe("crm:delete");
  });
});
