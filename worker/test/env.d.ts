declare namespace Cloudflare {
  interface Env {
    // findings.afh.org (wrangler.jsonc)
    FINDINGS: R2Bucket;
    SITE_URL: string;
    FEEDBACK_URL?: string;
    // publications.afh.org (wrangler.publications.jsonc)
    LIVE: R2Bucket;
    STAGING: R2Bucket;
    STAGING_HOST: string;
    STACKS_API: string;
    STACKS_SITE: string;
    STACKS_ORG: string;
    IMAGE_RESIZE?: string;
    REDIRECTS?: { from: string; to: string; except?: string[] }[];
  }
}
