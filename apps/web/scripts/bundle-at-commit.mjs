/**
 * Initial JavaScript, gzipped, of the team-site home page and the widget page at one commit
 * (M8 PR 6 item 3: "on `main` before PR 4 and after it").
 *
 * What it does, in order, and nothing else:
 *   1. Checks that every package in the commit's `apps/web/package-lock.json` is installed in
 *      `--node-modules` at the same version and integrity (read from that folder's
 *      `.package-lock.json`). Any mismatch stops the run: no install, no network.
 *   2. `git worktree add --detach <dir> <commit>` (no branch is created). `git worktree add` may
 *      also clear stale worktree records; the branches stay.
 *   3. Copies `--node-modules` into the worktree as an APFS clone (`cp -cR`: copy-on-write, so it
 *      takes almost no disk). A symlink does not work: Turbopack's `root` is the repository root
 *      (`next.config.ts`) and it does not compile files outside it.
 *   4. `npm run build` (team site, `out/index.html`), then `npm run build:ui` (product build,
 *      `out-ui/widget.html`) if that commit's package.json has it, with
 *      `NEXT_TELEMETRY_DISABLED=1` and no `NEXT_PUBLIC_BASE_PATH`.
 *   5. Measures each page with this tree's `scripts/measure-js.mjs` (copied into the worktree so
 *      the `next` version it prints is the worktree's own), then removes the worktree and its build
 *      output (`git worktree remove --force`), also when a step fails.
 *
 *   node scripts/bundle-at-commit.mjs <commit> [--dir <temporary worktree>] [--node-modules <path>]
 *
 * `--dir` defaults to `<repository's parent>/vectapilot-bundle-<commit>`; it must not exist yet and
 * must be outside the repository. `--node-modules` defaults to this `apps/web/node_modules`.
 * macOS (APFS) only, because of `cp -c`. Run with Node 24 (`.nvmrc`).
 *
 * If the run is interrupted (Ctrl-C ends Node before the cleanup runs), the worktree and its build
 * output stay behind (disk): `git worktree remove --force <dir>`, then `git worktree prune`.
 */

import { execFileSync } from "node:child_process";
import { copyFileSync, existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { parseArgs } from "node:util";

const { positionals, values } = parseArgs({
  allowPositionals: true,
  options: { dir: { type: "string" }, "node-modules": { type: "string" } },
});
const [commit] = positionals;
if (commit === undefined || positionals.length !== 1) {
  console.error("usage: node scripts/bundle-at-commit.mjs <commit> [--dir <path>] [--node-modules <path>]");
  process.exit(2);
}

const here = path.dirname(new URL(import.meta.url).pathname);
const webDir = path.resolve(here, "..");
const git = (...args) => execFileSync("git", args, { cwd: webDir, encoding: "utf8" }).trim();
const repoRoot = git("rev-parse", "--show-toplevel");
const sha = git("rev-parse", "--verify", `${commit}^{commit}`);
const short = sha.slice(0, 7);
const nodeModules = path.resolve(values["node-modules"] ?? path.join(webDir, "node_modules"));
const dir = path.resolve(values.dir ?? path.join(path.dirname(repoRoot), `vectapilot-bundle-${short}`));

if (existsSync(dir)) throw new Error(`${dir} exists already`);
if ((dir + path.sep).startsWith(repoRoot + path.sep)) throw new Error("--dir must be outside the repository");

// 1. The lock check.
const installed = JSON.parse(readFileSync(path.join(nodeModules, ".package-lock.json"), "utf8")).packages;
const lock = JSON.parse(git("show", `${sha}:apps/web/package-lock.json`)).packages;
const problems = [];
let checked = 0;
for (const [key, entry] of Object.entries(lock)) {
  if (key === "") continue;
  const have = installed[key];
  if (have === undefined) {
    if (!entry.optional) problems.push(`${key}: not installed`);
    continue;
  }
  if (have.version !== entry.version || have.integrity !== entry.integrity) {
    problems.push(`${key}: installed ${have.version}, lock ${entry.version}`);
  }
  checked += 1;
}
const extra = Object.keys(installed).filter((key) => lock[key] === undefined);
console.log(`commit ${sha}`);
console.log(
  `lock check: ${checked} packages equal (version and integrity), ${problems.length} differ; ` +
    `installed but not in this lock: ${extra.length ? extra.join(", ") : "none"}`,
);
if (problems.length) {
  console.error(problems.join("\n"));
  process.exit(1);
}

// 2-5. Build and measure, always cleaning up.
const env = { ...process.env, NEXT_TELEMETRY_DISABLED: "1" };
delete env.NEXT_PUBLIC_BASE_PATH;
delete env.VECTAPILOT_UI_BUILD;
git("worktree", "add", "--detach", dir, sha);
try {
  const tmpWeb = path.join(dir, "apps", "web");
  execFileSync("cp", ["-cR", nodeModules, path.join(tmpWeb, "node_modules")]);
  copyFileSync(path.join(here, "measure-js.mjs"), path.join(tmpWeb, "scripts", "measure-js.mjs"));
  const run = (cmd, args) => execFileSync(cmd, args, { cwd: tmpWeb, env, stdio: ["ignore", "pipe", "inherit"] });
  const scripts = JSON.parse(readFileSync(path.join(tmpWeb, "package.json"), "utf8")).scripts;

  run("npm", ["run", "build"]);
  process.stdout.write(`npm run build → `);
  process.stdout.write(run("node", ["scripts/measure-js.mjs", "out", "index.html"]));
  if (scripts["build:ui"] === undefined) {
    console.log("npm run build:ui → no such script at this commit (no widget page)");
  } else {
    run("npm", ["run", "build:ui"]);
    process.stdout.write(`npm run build:ui → `);
    process.stdout.write(run("node", ["scripts/measure-js.mjs", "out-ui", "widget.html"]));
  }
} finally {
  git("worktree", "remove", "--force", dir);
}
