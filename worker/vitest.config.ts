import { cloudflareTest } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

// findings.afh.org: test/findings/ against wrangler.jsonc. publications.afh.org has its own
// config (vitest.publications.config.ts), since each Worker runs with its own bindings.
export default defineConfig({
  plugins: [cloudflareTest({ wrangler: { configPath: "./wrangler.jsonc" } })],
  test: { include: ["test/findings/**/*.test.ts"], globalSetup: ["./test/global-setup.ts"] },
});
