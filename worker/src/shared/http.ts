// HTTP for both sites: responses, paths, the static files built into the Worker, and files
// served from R2 with conditional requests and byte ranges done right.

import { STATIC_FILES } from "../generated/static";

export const CACHE = {
  immutable: "public, max-age=31536000, immutable",
  hour: "public, max-age=3600",
  notFound: "public, max-age=30", // short, so a version sealed a moment later shows up
  none: "no-store",
};

export const BASE_HEADERS: Record<string, string> = {
  "x-content-type-options": "nosniff",
  "referrer-policy": "strict-origin-when-cross-origin",
};

export interface ResponseOptions {
  cache?: string;
  headers?: Record<string, string>;
}

export function respond(body: BodyInit | null, status: number, type: string, opts: ResponseOptions = {}): Response {
  const headers: Record<string, string> = { ...BASE_HEADERS, "content-type": type, ...opts.headers };
  if (opts.cache) headers["cache-control"] = opts.cache;
  return new Response(body, { status, headers });
}

/** HEAD gets GET's headers without the body. */
export function forMethod(req: Request, res: Response): Response {
  return req.method === "HEAD" ? new Response(null, { status: res.status, headers: res.headers }) : res;
}

export function methodNotAllowed(): Response {
  return respond("Method not allowed", 405, "text/plain; charset=utf-8", { cache: CACHE.none, headers: { allow: "GET, HEAD" } });
}

export function serverError(err: unknown): Response {
  console.error(err);
  return respond("Something went wrong. Please try again.", 500, "text/plain; charset=utf-8", { cache: CACHE.none });
}

/** The request path, percent-decoded once; null if it doesn't decode. */
export function decodePath(url: URL): string | null {
  try {
    return decodeURIComponent(url.pathname);
  } catch {
    return null;
  }
}

/** True for paths with a "." or ".." segment, which never name a published file. */
export const hasDotSegment = (path: string): boolean => /(^|\/)\.\.?(\/|$)/.test(path);

/** A relative file path made safe for an href: each segment percent-encoded, slashes kept. */
export const encodePath = (path: string): string => path.split("/").map(encodeURIComponent).join("/");

const decoded = new Map<string, Uint8Array>();

/** A file from ../static, built into the Worker (fonts, fonts.css, favicon, bar.js). */
export function serveStatic(rel: string, opts: { deny?: string[]; headers?: Record<string, string> } = {}): Response | null {
  const file = STATIC_FILES[rel];
  if (!file || opts.deny?.includes(rel)) return null;
  let body: BodyInit;
  if (file.base64 !== undefined) {
    let bytes = decoded.get(rel);
    if (!bytes) {
      bytes = Uint8Array.from(atob(file.base64), (c) => c.charCodeAt(0));
      decoded.set(rel, bytes);
    }
    body = bytes;
  } else {
    body = file.text ?? "";
  }
  // Font files are named by family and never change in place; the rest can change on deploy.
  const cache = rel.endsWith(".woff2") ? CACHE.immutable : CACHE.hour;
  return respond(body, 200, file.type, { cache, headers: opts.headers });
}

export interface ObjectOptions {
  cache: string;
  fallbackType?: string; // when the object has no stored content type
  ranges?: boolean; // false for pages that are rewritten after reading (findings HTML)
  conditional?: boolean; // false likewise: the stored ETag doesn't describe what is sent
  headers?: Record<string, string>;
}

/** One satisfiable "bytes=" range, or null to serve the whole file (several ranges, or a
 * header that doesn't parse, are ignored as RFC 9110 allows). */
export interface ByteRange {
  offset?: number;
  length?: number;
  suffix?: number;
}

export function parseRange(header: string | null): ByteRange | null {
  const m = header ? /^bytes=(\d*)-(\d*)$/.exec(header.trim()) : null;
  if (!m || (m[1] === "" && m[2] === "")) return null;
  if (m[1] === "") return { suffix: Number(m[2]) };
  const offset = Number(m[1]);
  if (m[2] === "") return { offset };
  const end = Number(m[2]);
  return end >= offset ? { offset, length: end - offset + 1 } : null;
}

/** Whether the precondition R2 reported failing was If-Match/If-Unmodified-Since (412) rather
 * than If-None-Match/If-Modified-Since (304). */
function preconditionFailed(req: Request, obj: R2Object): boolean {
  const ifMatch = req.headers.get("if-match");
  if (ifMatch && ifMatch.trim() !== "*" && !ifMatch.split(",").some((t) => t.trim().replace(/^W\//, "") === obj.httpEtag)) return true;
  const since = req.headers.get("if-unmodified-since");
  return !ifMatch && since !== null && obj.uploaded.getTime() > Date.parse(since);
}

/**
 * An R2 object as an HTTP response: stored metadata and ETag, 304 for a matching
 * If-None-Match/If-Modified-Since, 412 for a failed If-Match/If-Unmodified-Since, 206 for
 * one byte range and 416 for one past the end. Null if the key doesn't exist.
 */
export async function serveObject(req: Request, bucket: R2Bucket, key: string, opts: ObjectOptions): Promise<Response | null> {
  const range = opts.ranges === false ? null : parseRange(req.headers.get("range"));
  if (range) {
    const head = await bucket.head(key);
    if (!head) return null;
    const start = typeof range.suffix === "number" ? Math.max(0, head.size - range.suffix) : range.offset ?? 0;
    if (start >= head.size) {
      return respond(null, 416, "text/plain; charset=utf-8", { cache: CACHE.none, headers: { ...opts.headers, "content-range": `bytes */${head.size}` } });
    }
    // Clamp a range that runs past the end to the object, as RFC 9110 asks.
    if (typeof range.offset === "number" && typeof range.length === "number") range.length = Math.min(range.length, head.size - range.offset);
  }
  const conditional = opts.conditional !== false;
  const obj = await bucket.get(key, { ...(conditional ? { onlyIf: req.headers } : {}), ...(range ? { range: range as R2Range } : {}) });
  if (obj === null) return null;

  const headers = new Headers({ ...BASE_HEADERS, ...opts.headers });
  obj.writeHttpMetadata(headers);
  if (!headers.get("content-type")) headers.set("content-type", opts.fallbackType ?? "application/octet-stream");
  headers.set("cache-control", opts.cache);
  if (conditional) headers.set("etag", obj.httpEtag);
  headers.set("accept-ranges", opts.ranges === false ? "none" : "bytes");
  if (!("body" in obj)) return new Response(null, { status: preconditionFailed(req, obj) ? 412 : 304, headers });
  if (range) {
    // From the request's own range and the object's size, not obj.range, whose shape
    // differs between R2 and its local emulation.
    const offset = typeof range.suffix === "number" ? Math.max(0, obj.size - range.suffix) : range.offset ?? 0;
    const length = Math.min(typeof range.length === "number" ? range.length : Infinity, obj.size - offset);
    headers.set("content-range", `bytes ${offset}-${offset + length - 1}/${obj.size}`);
    headers.set("content-length", String(length));
    return new Response(obj.body, { status: 206, headers });
  }
  headers.set("content-length", String(obj.size));
  return new Response(obj.body, { status: 200, headers });
}
