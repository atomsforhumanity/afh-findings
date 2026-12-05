import { cloudflareTest } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [cloudflareTest({ wrangler: { configPath: "./wrangler.publications.jsonc" } })],
  test: { include: ["test/publications/**/*.test.ts"], globalSetup: ["./test/publications-setup.ts"] },
});
