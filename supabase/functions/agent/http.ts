/** Response and body helpers. No CORS headers anywhere: no browser calls this function. */

const BASE_HEADERS = { "cache-control": "no-store", "x-content-type-options": "nosniff" };

export function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...BASE_HEADERS, ...headers },
  });
}

export function empty(status: number, headers: Record<string, string> = {}): Response {
  return new Response(null, { status, headers: { ...BASE_HEADERS, ...headers } });
}

export type Body = { ok: true; value: unknown; raw: string } | { ok: false; status: number };

/**
 * Read and throw away the rest of a body we refuse to use (nothing is kept: memory stays flat).
 * Answering 413 with the upload still in flight, or cancelling the stream, left the gateway's
 * connection in a state where the next request with a body hung until the client gave up (seen
 * on the hosted function: bodies over 64 KB, every second request hung for tens of seconds), so a
 * refused body is always read to its end first.
 */
const MAX_DRAIN_BYTES = 2 * 1024 * 1024;

async function drain(reader: ReadableStreamDefaultReader<Uint8Array> | null): Promise<void> {
  if (!reader) return;
  let drained = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return;
      drained += value?.byteLength ?? 0;
      if (drained >= MAX_DRAIN_BYTES) {
        await reader.cancel().catch(() => {});
        return;
      }
    }
  } catch {
    // nothing more to do: the reply goes out anyway
  }
}

/** Read a text body of at most `max` bytes (always draining oversized bodies first). */
export async function readText(
  req: Request,
  max: number,
): Promise<{ ok: true; raw: string } | { ok: false; status: number }> {
  const declared = Number(req.headers.get("content-length") ?? "0");
  if (declared > max) {
    await drain(req.body ? req.body.getReader() : null);
    return { ok: false, status: 413 };
  }
  let raw = "";
  if (req.body) {
    const reader = req.body.getReader();
    const dec = new TextDecoder();
    let size = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > max) {
        await drain(reader);
        return { ok: false, status: 413 };
      }
      raw += dec.decode(value, { stream: true });
    }
    raw += dec.decode();
  }
  return { ok: true, raw };
}

/** Read a JSON body of at most `max` bytes; an empty body is `null`. */
export async function readJson(req: Request, max: number): Promise<Body> {
  const r = await readText(req, max);
  if (!r.ok) return r;
  if (r.raw.trim() === "") return { ok: true, value: null, raw: r.raw };
  try {
    return { ok: true, value: JSON.parse(r.raw), raw: r.raw };
  } catch {
    return { ok: false, status: 400 };
  }
}

export type ParamsBody =
  { ok: true; params: Record<string, string> } | { ok: false; status: number };

/**
 * Read an OAuth form (`application/x-www-form-urlencoded`, RFC 6749) or JSON object body of at
 * most `max` bytes into flat string parameters.
 */
export async function readFormOrJson(req: Request, max: number): Promise<ParamsBody> {
  const r = await readText(req, max);
  if (!r.ok) return r;
  const ct = (req.headers.get("content-type") ?? "").toLowerCase();
  if (ct.includes("application/json")) {
    if (r.raw.trim() === "") return { ok: true, params: {} };
    try {
      const parsed = JSON.parse(r.raw);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        return { ok: false, status: 400 };
      }
      const params: Record<string, string> = {};
      for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
        if (typeof v === "string") params[k] = v;
      }
      return { ok: true, params };
    } catch {
      return { ok: false, status: 400 };
    }
  }
  const sp = new URLSearchParams(r.raw);
  const params: Record<string, string> = {};
  for (const [k, v] of sp.entries()) params[k] = v;
  return { ok: true, params };
}
