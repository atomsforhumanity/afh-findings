// findings.afh.org: a read-only view of the R2 bucket that `afh-publish finding` publishes into.
//
//   /                       all findings (from _registry/index.json)
//   /Fnnnn/...              the latest version, served in place
//   /Fnnnn/vN/...           a fixed version (never changes)
//   /Fnnnn[/vN]/_about      files, checksums, history and citation
//   /about /feed.xml /index.json /index.csv /sitemap.xml /robots.txt /_static/bar.js
//
// Only versions listed in the registry are served, so a half-finished upload is never
// visible. Withdrawn findings answer 410 everywhere.

import { CACHE, decodePath, forMethod, hasDotSegment, methodNotAllowed, respond as send, serveObject, serveStatic, serverError } from "../shared/http";
import { atom, csv, publicIndex, sitemap } from "./feeds";
import { headHtml, injectHead, pageMeta } from "./meta";
import * as pages from "./pages";
import type { Env, FindingEntry, Index, Manifest } from "./types";

const INDEX_KEY = "_registry/index.json";
const INDEX_TTL_MS = 15_000;
const SHORT = "public, max-age=60";

let indexCache: { index: Index; at: number } | null = null;
const manifestCache = new Map<string, Manifest>();

export function resetCaches(): void {
  indexCache = null;
  manifestCache.clear();
}

async function loadIndex(env: Env): Promise<Index> {
  const now = Date.now();
  if (indexCache && now - indexCache.at < INDEX_TTL_MS) return indexCache.index;
  const obj = await env.FINDINGS.get(INDEX_KEY);
  const index: Index = obj ? await obj.json() : { schema: "afh-findings-index/1", updated: null, findings: {} };
  indexCache = { index, at: now };
  return index;
}

async function loadManifest(env: Env, id: string, version: number): Promise<Manifest | null> {
  const key = `${id}/v${version}/finding.json`;
  const hit = manifestCache.get(key);
  if (hit) return hit;
  const obj = await env.FINDINGS.get(key);
  if (!obj) return null;
  const manifest: Manifest = await obj.json();
  if (manifestCache.size > 500) manifestCache.clear();
  manifestCache.set(key, manifest);
  return manifest;
}

const respond = (body: BodyInit | null, status: number, type: string, cache = SHORT, headers: Record<string, string> = {}) =>
  send(body, status, type, { cache, headers });
const html = (body: string, status = 200) => respond(body, status, "text/html; charset=utf-8");
const redirect = (to: string, status = 301) => respond(null, status, "text/plain", SHORT, { location: to });
const notFound = () => respond(pages.notFound(), 404, "text/html; charset=utf-8", CACHE.notFound);
const staticFile = (rel: string) => serveStatic(rel) ?? notFound();

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    if (req.method !== "GET" && req.method !== "HEAD") return methodNotAllowed();
    try {
      return forMethod(req, await route(req, env));
    } catch (err) {
      return serverError(err);
    }
  },
} satisfies ExportedHandler<Env>;

async function route(req: Request, env: Env): Promise<Response> {
  const url = new URL(req.url);
  const path = decodePath(url);
  if (path === null) return notFound();
  const site = env.SITE_URL.replace(/\/$/, "");
  switch (path) {
    case "/":
      return html(pages.home(publicIndex(await loadIndex(env))));
    case "/about":
    case "/about/":
      return html(pages.about(site, env.FEEDBACK_URL));
    case "/index.json":
      return respond(JSON.stringify(publicIndex(await loadIndex(env)), null, 1), 200, "application/json; charset=utf-8", SHORT, {
        "access-control-allow-origin": "*",
      });
    case "/index.csv":
      return respond(csv(publicIndex(await loadIndex(env)), site), 200, "text/csv; charset=utf-8");
    case "/feed.xml":
      return respond(atom(await loadIndex(env), site), 200, "application/atom+xml; charset=utf-8");
    case "/sitemap.xml":
      return respond(sitemap(await loadIndex(env), site), 200, "application/xml; charset=utf-8");
    case "/robots.txt":
      return respond(`User-agent: *\nAllow: /\nSitemap: ${site}/sitemap.xml\n`, 200, "text/plain; charset=utf-8");
    case "/favicon.ico":
      return staticFile("favicon.svg");
  }
  if (path.startsWith("/_static/")) return staticFile(path.slice("/_static/".length));

  const m = /^\/(F\d{4})(\/.*)?$/.exec(path);
  if (!m) return notFound();
  const [, id, rest] = m;
  if (rest === undefined) return redirect(`/${id}/${url.search}`);
  if (hasDotSegment(rest)) return notFound();

  const index = await loadIndex(env);
  const finding = index.findings[id];
  if (!finding) return notFound();
  if (finding.state === "withdrawn") return respond(pages.withdrawn(finding), 410, "text/html; charset=utf-8");

  let version = finding.latest;
  let sub = rest; // starts with "/"
  let pinned = false;
  const vm = /^\/v(\d+)(\/.*)?$/.exec(rest);
  if (vm) {
    version = Number(vm[1]);
    if (!finding.versions.some((v) => v.version === version)) return notFound();
    if (vm[2] === undefined) return redirect(`/${id}/v${version}/${url.search}`);
    sub = vm[2];
    pinned = true;
  }
  return serveVersion(req, env, finding, version, sub, pinned, site);
}

async function serveVersion(
  req: Request,
  env: Env,
  finding: FindingEntry,
  version: number,
  sub: string,
  pinned: boolean,
  site: string,
): Promise<Response> {
  const manifest = await loadManifest(env, finding.id, version);
  if (!manifest) return notFound();
  const urlBase = pinned ? `/${finding.id}/v${version}/` : `/${finding.id}/`;
  const meta = pageMeta(finding, manifest, env);
  const canonicalFor = (rel: string) => `/${finding.id}/${rel}`;

  let rel = sub.slice(1);
  if (rel === "_about" || rel === "_about/") {
    const page = pages.findingAbout(finding, manifest, site);
    return injectHead(html(page), headHtml(meta, site, canonicalFor("_about"), false));
  }
  if (rel === "") rel = manifest.entry;

  const isDir = rel.endsWith("/");
  const dir = rel.replace(/\/$/, "");
  const hasChildren = manifest.files.some((f) => f.path.startsWith(`${dir}/`));
  if (isDir || (hasChildren && !manifest.files.some((f) => f.path === rel))) {
    if (!isDir) return redirect(`${urlBase}${rel}/`);
    if (manifest.files.some((f) => f.path === `${dir}/index.html`)) {
      rel = `${dir}/index.html`;
    } else if (hasChildren) {
      return injectHead(html(pages.listing(manifest, urlBase, dir)), headHtml(meta, site, canonicalFor(`${dir}/`), false));
    } else {
      return notFound();
    }
  }

  const key = `${finding.id}/v${version}/${rel}`;
  const isHtml = /\.html?$/i.test(rel);
  // Pages get the site's <head> added, so they are neither ranged nor conditional: the
  // stored ETag doesn't describe what is sent.
  const res = await serveObject(req, env.FINDINGS, key, {
    cache: pinned && !isHtml ? CACHE.immutable : SHORT,
    fallbackType: isHtml ? "text/html; charset=utf-8" : undefined,
    ranges: !isHtml,
    conditional: !isHtml,
  });
  if (res === null) return notFound();
  if (!isHtml || res.status !== 200) return res;
  // The page grows by the injected <head>, so the stored length no longer applies.
  const headers = new Headers(res.headers);
  headers.delete("content-length");
  const page = new Response(res.body, { status: res.status, headers });
  return injectHead(page, headHtml(meta, site, canonicalFor(rel === manifest.entry ? "" : rel)));
}
