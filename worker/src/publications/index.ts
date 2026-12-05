// publications.afh.org (and publications-staging.afh.org): AFH's publications on The Stacks,
// each joined to the supporting information (SI) this site hosts.
//
//   /                         every publication, newest first, from The Stacks' public API
//   /<slug>/                  one publication: abstract, versions, DOI, citation and its SI
//   /<slug>/v<N>/...          SI version N, served exactly as uploaded; never changes once
//                             released on the live site (written by `afh-publish si push`)
//   /index.json /feed.xml     the catalog for machines, and an Atom feed
//   /sitemap.xml /robots.txt /_static/*
//
// Only versions sealed by their _release.json are served, and only the files it lists, so a
// half-finished upload is never visible. No header forbids framing: SI figures are embedded
// in posts on The Stacks and in other SI pages.

import { STATIC_FILES } from "../generated/static";
import { loadCatalog, loadRelease, loadReleases } from "./catalog";
import * as pages from "./pages";
import { redirectFor } from "./redirects";
import type { Env, Release, ReleaseFile } from "./types";

const SHORT = "public, max-age=300";
const HTML_FILE = "public, max-age=3600";
const IMMUTABLE = "public, max-age=31536000, immutable";
const BASE_HEADERS: Record<string, string> = {
  "x-content-type-options": "nosniff",
  "referrer-policy": "strict-origin-when-cross-origin",
};

export { resetCatalog } from "./catalog";

interface Ctx extends pages.View {
  bucket: R2Bucket;
}

function respond(body: BodyInit | null, status: number, type: string, ctx: Ctx, cache = SHORT, extra: Record<string, string> = {}): Response {
  const headers: Record<string, string> = { ...BASE_HEADERS, "content-type": type, "cache-control": ctx.staging ? "no-store" : cache, ...extra };
  if (ctx.staging) headers["x-robots-tag"] = "noindex, nofollow";
  return new Response(body, { status, headers });
}

const html = (body: string, ctx: Ctx, status = 200) => respond(body, status, "text/html; charset=utf-8", ctx);
const redirect = (to: string, ctx: Ctx) => respond(null, 301, "text/plain; charset=utf-8", ctx, SHORT, { location: to });
const notFound = (ctx: Ctx) => html(pages.notFound(ctx), ctx, 404);

const decoded = new Map<string, Uint8Array>();

function serveStatic(rel: string, ctx: Ctx): Response {
  const file = STATIC_FILES[rel];
  if (!file || rel === "bar.js") return notFound(ctx);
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
  return respond(body, 200, file.type, ctx, rel.endsWith(".woff2") ? IMMUTABLE : "public, max-age=3600");
}

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const url = new URL(req.url);
    const siteHost = new URL(env.SITE_URL).hostname;
    if (url.hostname !== siteHost && url.hostname !== env.STAGING_HOST) {
      // An old SI address routed here: send it to the release, or on to its origin.
      const to = req.method === "GET" || req.method === "HEAD" ? redirectFor(url, env.REDIRECTS ?? []) : null;
      if (to) return new Response(null, { status: 301, headers: { location: to, "cache-control": "public, max-age=86400" } });
      return fetch(req);
    }
    const staging = url.hostname === env.STAGING_HOST;
    const ctx: Ctx = { env, staging, bucket: staging ? env.STAGING : env.LIVE, site: staging ? `https://${env.STAGING_HOST}` : env.SITE_URL.replace(/\/$/, "") };
    if (req.method !== "GET" && req.method !== "HEAD") {
      return respond("Method not allowed", 405, "text/plain; charset=utf-8", ctx, SHORT, { allow: "GET, HEAD" });
    }
    try {
      const res = await route(req, url, ctx);
      return req.method === "HEAD" ? new Response(null, { status: res.status, headers: res.headers }) : res;
    } catch (err) {
      console.error(err);
      return respond("Something went wrong. Please try again.", 500, "text/plain; charset=utf-8", ctx, "no-store");
    }
  },
} satisfies ExportedHandler<Env>;

async function route(req: Request, url: URL, ctx: Ctx): Promise<Response> {
  let path: string;
  try {
    path = decodeURIComponent(url.pathname);
  } catch {
    return notFound(ctx);
  }
  switch (path) {
    case "/": {
      const catalog = await loadCatalog(ctx.env, ctx.staging);
      return html(pages.home(catalog, ctx, url.searchParams.get("type")), ctx);
    }
    case "/index.json": {
      const catalog = await loadCatalog(ctx.env, ctx.staging);
      return respond(JSON.stringify(pages.catalogJson(catalog, ctx), null, 1), 200, "application/json; charset=utf-8", ctx, SHORT, {
        "access-control-allow-origin": "*",
      });
    }
    case "/feed.xml":
      return respond(pages.feed(await loadCatalog(ctx.env, ctx.staging), ctx), 200, "application/atom+xml; charset=utf-8", ctx);
    case "/sitemap.xml":
      return respond(pages.sitemap(await loadCatalog(ctx.env, ctx.staging), ctx), 200, "application/xml; charset=utf-8", ctx);
    case "/robots.txt":
      return respond(
        ctx.staging ? "User-agent: *\nDisallow: /\n" : `User-agent: *\nAllow: /\nSitemap: ${ctx.site}/sitemap.xml\n`,
        200,
        "text/plain; charset=utf-8",
        ctx,
      );
    case "/favicon.ico":
      return serveStatic("favicon.svg", ctx);
  }
  if (path.startsWith("/_static/")) return serveStatic(path.slice("/_static/".length), ctx);

  const m = /^\/([a-z0-9]+(?:-[a-z0-9]+)*)(\/.*)?$/.exec(path);
  if (!m) return notFound(ctx);
  const [, slug, rest] = m;
  if (rest === undefined) return redirect(`/${slug}/${url.search}`, ctx);
  if (/(^|\/)\.\.?(\/|$)/.test(rest)) return notFound(ctx);

  if (rest === "/") {
    const catalog = await loadCatalog(ctx.env, ctx.staging);
    const pub = catalog.publications.find((p) => p.slug === slug) ?? null;
    const si = catalog.si.get(slug);
    const releases = si?.releases ?? (await loadReleases(ctx.bucket, slug, !ctx.staging));
    const shared = si?.shared ?? [];
    if (!pub && !releases.length && !shared.length) return notFound(ctx);
    return html(pages.publication(pub, slug, releases, shared, catalog, ctx), ctx);
  }

  const vm = /^\/v(\d+)(\/.*)?$/.exec(rest);
  if (!vm) return notFound(ctx);
  const version = Number(vm[1]);
  if (vm[2] === undefined) return redirect(`/${slug}/v${version}/${url.search}`, ctx);
  const release = await loadRelease(ctx.bucket, slug, version, !ctx.staging);
  if (!release) return notFound(ctx);
  return serveFile(req, ctx, release, vm[2].slice(1));
}

async function serveFile(req: Request, ctx: Ctx, release: Release, relIn: string): Promise<Response> {
  if (relIn === "_release.json") {
    return respond(JSON.stringify(release, null, 1), 200, "application/json; charset=utf-8", ctx, IMMUTABLE, { "access-control-allow-origin": "*" });
  }
  return release.files ? serveListed(req, ctx, release, release.files, relIn) : serveLarge(req, ctx, release, relIn);
}

/** A version that lists its files in _release.json: only those files are served. */
async function serveListed(req: Request, ctx: Ctx, release: Release, files: ReleaseFile[], relIn: string): Promise<Response> {
  let rel = relIn;
  const base = `/${release.slug}/v${release.version}/`;
  const isDir = rel === "" || rel.endsWith("/");
  const dir = rel.replace(/\/$/, "");
  const inDir = (f: { path: string }) => (dir === "" ? true : f.path.startsWith(`${dir}/`));
  if (isDir || (!files.some((f) => f.path === rel) && files.some(inDir))) {
    if (!isDir) return redirect(`${base}${rel}/`, ctx);
    const index = dir === "" ? "index.html" : `${dir}/index.html`;
    if (files.some((f) => f.path === index)) {
      rel = index;
    } else if (files.some(inDir)) {
      const pub = await publicationFor(ctx, release.slug);
      return html(pages.listing(release, dir, listedEntries(files, dir), pub, ctx), ctx);
    } else {
      return notFound(ctx);
    }
  }
  const file = files.find((f) => f.path === rel);
  if (!file) return notFound(ctx);
  return sendObject(req, ctx, `${base.slice(1)}${rel}`, file.type);
}

/** A version too big to list its files inline (more than 2,000): every object under the
 * sealed prefix is served, and folders are listed from the bucket. */
async function serveLarge(req: Request, ctx: Ctx, release: Release, rel: string): Promise<Response> {
  const prefix = `${release.slug}/v${release.version}/`;
  if (rel === "" || rel.endsWith("/")) {
    const index = await sendObject(req, ctx, `${prefix}${rel}index.html`, "text/html; charset=utf-8");
    if (index.status !== 404) return index;
    const page = await ctx.bucket.list({ prefix: `${prefix}${rel}`, delimiter: "/", limit: 1000 });
    if (!page.objects.length && !page.delimitedPrefixes.length) return notFound(ctx);
    const entries = [
      ...page.delimitedPrefixes.map((p) => ({ name: p.slice(prefix.length + rel.length).replace(/\/$/, ""), size: null, isDir: true })),
      ...page.objects
        .filter((o) => !(rel === "" && (o.key.endsWith("/_release.json"))))
        .map((o) => ({ name: o.key.slice(prefix.length + rel.length), size: o.size, isDir: false })),
    ];
    const pub = await publicationFor(ctx, release.slug);
    return html(pages.listing(release, rel.replace(/\/$/, ""), entries, pub, ctx, page.truncated), ctx);
  }
  const res = await sendObject(req, ctx, `${prefix}${rel}`, null);
  if (res.status !== 404) return res;
  const folder = await ctx.bucket.list({ prefix: `${prefix}${rel}/`, limit: 1 });
  return folder.objects.length ? redirect(`/${prefix}${rel}/`, ctx) : res;
}

async function publicationFor(ctx: Ctx, slug: string) {
  const catalog = await loadCatalog(ctx.env, ctx.staging);
  return catalog.publications.find((p) => p.slug === slug) ?? null;
}

function listedEntries(files: ReleaseFile[], dir: string): pages.ListEntry[] {
  const prefix = dir ? `${dir}/` : "";
  const entries = new Map<string, pages.ListEntry>();
  for (const f of files) {
    if (!f.path.startsWith(prefix)) continue;
    const [head, ...more] = f.path.slice(prefix.length).split("/");
    const e = entries.get(head) ?? { name: head, size: 0, isDir: more.length > 0, title: more.length ? undefined : f.title };
    e.size = (e.size ?? 0) + f.size;
    entries.set(head, e);
  }
  return [...entries.values()];
}

async function sendObject(req: Request, ctx: Ctx, key: string, type: string | null): Promise<Response> {
  const isHtml = /\.html?$/i.test(key);
  const range = req.headers.has("range") && !isHtml ? req.headers : undefined;
  const obj = await ctx.bucket.get(key, { onlyIf: req.headers, range });
  if (obj === null) return notFound(ctx);
  const headers = new Headers(BASE_HEADERS);
  obj.writeHttpMetadata(headers);
  if (!headers.get("content-type")) headers.set("content-type", type || "application/octet-stream");
  headers.set("cache-control", ctx.staging ? "no-store" : isHtml ? HTML_FILE : IMMUTABLE);
  headers.set("access-control-allow-origin", "*");
  headers.set("etag", obj.httpEtag);
  if (ctx.staging) headers.set("x-robots-tag", "noindex, nofollow");
  if (!("body" in obj)) return new Response(null, { status: 304, headers });
  if (range && obj.range && "offset" in obj.range) {
    const offset = obj.range.offset ?? 0;
    const length = obj.range.length ?? obj.size - offset;
    headers.set("content-range", `bytes ${offset}-${offset + length - 1}/${obj.size}`);
    headers.set("content-length", String(length));
    return new Response(obj.body, { status: 206, headers });
  }
  headers.set("accept-ranges", "bytes");
  headers.set("content-length", String(obj.size)); // also on HEAD, for download tools
  return new Response(obj.body, { status: 200, headers });
}
