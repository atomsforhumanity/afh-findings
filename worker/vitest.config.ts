import { cloudflareTest } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [cloudflareTest({ wrangler: { configPath: "./wrangler.jsonc" } })],
  test: { exclude: ["test/publications.test.ts", "node_modules/**"], globalSetup: ["./test/global-setup.ts"] },
});
