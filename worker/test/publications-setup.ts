// Before the publications tests: embed the shared fonts and favicon.
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export default function setup(): void {
  const worker = join(dirname(fileURLToPath(import.meta.url)), "..");
  execFileSync("node", [join(worker, "scripts", "embed-static.mjs")], { stdio: "inherit" });
}
