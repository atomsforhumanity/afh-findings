// publications.afh.org: the shapes it reads. Releases are written by `afh-findings si push`
// (src/afh_findings/si.py); publications come from The Stacks' public API
// (https://api.thestacks.org/api/v1/docs).

export interface Env {
  LIVE: R2Bucket;
  STAGING: R2Bucket;
  SITE_URL: string; // https://publications.afh.org
  STAGING_HOST: string; // publications-staging.afh.org
  STACKS_API: string; // https://api.thestacks.org/api/v1
  STACKS_SITE: string; // https://thestacks.org
  STACKS_ORG: string; // atoms-for-humanity
  IMAGE_RESIZE?: string; // non-empty: resize Stacks figures through /cdn-cgi/image/
}

export interface ReleaseFile {
  path: string;
  size: number;
  sha256: string;
  type: string;
  title?: string; // an HTML page's <title>
}

export interface Release {
  schema: string;
  slug: string;
  version: number;
  site: "live" | "staging";
  released: string;
  publisher: string | null;
  tool: string;
  entry: string | null;
  feature?: string | null; // an HTML page shown live on the publication's page
  files: ReleaseFile[];
}

export interface Contributor {
  firstName: string | null;
  lastName: string | null;
  orcid: string | null;
  inByline: boolean;
  priority: number;
  roles?: string[];
}

export interface StacksVersion {
  versionNumber: number;
  doi: string | null;
  createdAt: string;
  versionDesc: string | null;
}

export interface MediaAsset {
  kind: string;
  mimeType: string;
  publicUrl: string;
  width: number | null;
  height: number | null;
}

export interface LinkedAsset {
  type: string;
  url: string;
  name: string | null;
}

/** One publication, merged from the org listing and the publication's own record. */
export interface Publication {
  slug: string;
  title: string;
  subtitle: string | null;
  abstract: string | null;
  doi: string | null;
  createdAt: string;
  kind: string; // Result, Method, Dataset, ... (The Stacks' type, from its first tag)
  topics: string[];
  contributors: Contributor[];
  latestVersion: number;
  versions: StacksVersion[];
  license: string | null;
  image: MediaAsset | null;
  linkedAssets: LinkedAsset[];
  numComments: number;
  stats: Record<string, number> | null;
}

/** A publication's SI on this site: its released versions, oldest first. */
export interface SI {
  slug: string;
  releases: Release[];
}

export interface Catalog {
  publications: Publication[]; // newest first
  si: Map<string, SI>;
  stacksOk: boolean; // false when The Stacks didn't answer and the list may be stale
  builtAt: number;
}
