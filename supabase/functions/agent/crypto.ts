/** Hashing, key and code handling (web-standard crypto only: the same in Deno and Node). */

const enc = new TextEncoder();

export async function sha256Hex(s: string): Promise<string> {
  const d = await crypto.subtle.digest("SHA-256", enc.encode(s));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function base64Url(bytes: Uint8Array): string {
  let bin = "";
  for (const x of bytes) bin += String.fromCharCode(x);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export async function sha256Base64Url(s: string): Promise<string> {
  const d = await crypto.subtle.digest("SHA-256", enc.encode(s));
  return base64Url(new Uint8Array(d));
}

/** `crmak_` plus 43 URL-safe characters (256 random bits). Only its SHA-256 is ever stored. */
export const KEY_PREFIX = "crmak_";
const KEY_SHAPE = /^crmak_[A-Za-z0-9_-]{43}$/;
const KEY_RE = /^bearer (crmak_[A-Za-z0-9_-]{43})$/i;

/** `crmrt_` plus 43 URL-safe characters (256 random bits). Only its SHA-256 is ever stored. */
export const REFRESH_PREFIX = "crmrt_";
const REFRESH_SHAPE = /^crmrt_[A-Za-z0-9_-]{43}$/;

/** `crmoc_` plus 22 URL-safe characters (128 random bits): Dynamic Client Registration id. */
export const CLIENT_ID_PREFIX = "crmoc_";
const CLIENT_ID_SHAPE = /^crmoc_[A-Za-z0-9_-]{22,64}$/;

/** `crmac_` plus 64 hex characters (256 random bits): one-time OAuth authorization code. */
const AUTH_CODE_SHAPE = /^crmac_[0-9a-f]{64}$/;

/** RFC 7636 §4.1 code_verifier: 43-128 unreserved characters. */
const CODE_VERIFIER_SHAPE = /^[A-Za-z0-9._~-]{43,128}$/;

export function newKey(): string {
  return KEY_PREFIX + base64Url(crypto.getRandomValues(new Uint8Array(32)));
}

export function newRefreshToken(): string {
  return REFRESH_PREFIX + base64Url(crypto.getRandomValues(new Uint8Array(32)));
}

export function newClientId(): string {
  return CLIENT_ID_PREFIX + base64Url(crypto.getRandomValues(new Uint8Array(16)));
}

export const isValidKey = (s: string): boolean => KEY_SHAPE.test(s);
export const isValidRefreshToken = (s: string): boolean => REFRESH_SHAPE.test(s);
export const isValidClientId = (s: string): boolean => CLIENT_ID_SHAPE.test(s);
export const isValidAuthCode = (s: string): boolean => AUTH_CODE_SHAPE.test(s);
export const isValidCodeVerifier = (s: string): boolean => CODE_VERIFIER_SHAPE.test(s);

/** The key in an Authorization header, or null when the shape is wrong (no database call then). */
export function bearerKey(header: string | null): string | null {
  const m = KEY_RE.exec(header ?? "");
  return m ? m[1] : null;
}

const CODE_ALPHABET = /^[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{16}$/;

/** A pairing code as typed (case, dashes and spaces ignored), or null when it cannot be one. */
export function normaliseCode(raw: string): string | null {
  const c = raw.toUpperCase().replace(/[^A-Z0-9]/g, "");
  return CODE_ALPHABET.test(c) ? c : null;
}

/** The address a request came from, hashed so no address is ever stored. */
export function clientAddress(headers: Headers): string {
  const cf = headers.get("cf-connecting-ip")?.trim();
  if (cf) return cf;
  const real = headers.get("x-real-ip")?.trim();
  if (real) return real;
  const forwarded = (headers.get("x-forwarded-for") ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  return forwarded.at(-1) ?? "";
}
export async function addressHash(headers: Headers, scope = "pair"): Promise<string> {
  return (await sha256Hex(`${scope}|${clientAddress(headers)}`)).slice(0, 32);
}

/** A label for a connection: control characters out, trimmed, at most 80 characters. */
export function cleanLabel(raw: unknown): string {
  if (typeof raw !== "string") return "";
  return raw
    .replace(/\p{Cc}/gu, "")
    .trim()
    .slice(0, 80);
}
