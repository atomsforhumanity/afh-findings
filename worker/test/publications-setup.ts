// Before the publications tests: embed the shared fonts and favicon, and release sample SI
// with the real Python CLI (scripts/make_si_fixture.py), so the tests serve what it writes.
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export default function setup(): void {
  const worker = join(dirname(fileURLToPath(import.meta.url)), "..");
  execFileSync("node", [join(worker, "scripts", "embed-static.mjs")], { stdio: "inherit" });
  execFileSync(
    "uv",
    ["run", "--project", join(worker, ".."), "python", join(worker, "..", "scripts", "make_si_fixture.py"),
     join(worker, "test", "fixtures", "si-bucket.json")],
    { stdio: "inherit" },
  );
}
