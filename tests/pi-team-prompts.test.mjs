// Exercise the installed extension against a private tmux server, without Pi or a model call.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const { default: extension } = await import(pathToFileURL(process.argv[2]).href);
const directory = mkdtempSync(join(tmpdir(), "wmux-pi-team-"));
const socket = join(directory, "team ,;$.sock");
const tmux = (...args) => execFileSync("tmux", ["-S", socket, ...args], {
  encoding: "utf8", stdio: ["ignore", "pipe", "pipe"], timeout: 2500,
  env: { ...process.env, HOME: directory, XDG_CONFIG_HOME: directory, XDG_RUNTIME_DIR: directory,
         ENV: "/dev/null", BASH_ENV: "/dev/null" },
}).replace(/\n$/, "");

const expected = "@workmux_team_expected_launch";
const registered = "@workmux_team_registration";
const team = "@workmux-team";
const roles = ["lead", "teammate 1", "teammate 2"];
const headings = ["### Lead", "### Teammate 1 · liaison", "### Teammate 2"];
const ctx = { mode: "tui", hasUI: true, cwd: directory, isIdle: () => true };
const handlers = new Map();
let queries = 0;
let failExec = false;
extension({
  on: (name, handler) => handlers.set(name, handler),
  registerCommand() {},
  getCommands: () => [],
  async exec(command, args, options) {
    if (command === "workmux") return { code: 0, stdout: "" };
    assert.equal(command, "tmux");
    assert.deepEqual(args.slice(0, 2), ["-S", socket]);
    assert.deepEqual(options, { timeout: 1000, maxBuffer: 4096 });
    if (args[2] === "display-message") queries++;
    if (failExec) throw new Error("tmux unavailable");
    return { code: 0, stdout: tmux(...args.slice(2)) + "\n" };
  },
});

const fire = (name, event, context = ctx) => handlers.get(name)(event, context);
const promptOptions = { appendSystemPrompt: "User's prompt", sections: { another_extension: "Keep me" } };
async function guidance(context = ctx) {
  // Reuse the options to also verify stale guidance is removed after a team is cleared.
  await fire("before_agent_start", { messageType: "custom", systemPromptOptions: promptOptions }, context);
  assert.equal(promptOptions.appendSystemPrompt, "User's prompt");
  assert.equal(promptOptions.sections.another_extension, "Keep me");
  return promptOptions.sections.workmux_team;
}
function select(pane, role, launch) {
  process.env.TMUX_PANE = pane;
  process.env.WORKMUX_TEAM_ROLE = role;
  process.env.WORKMUX_TEAM_LAUNCH_ID = launch;
}

try {
  Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });
  process.env.TMUX = `${socket},123,0`;
  delete process.env.WORKMUX_TEAM_ROLE;
  assert.equal(await guidance(), undefined);
  assert.equal(queries, 0, "ordinary Pi must not query tmux for team guidance");

  const launches = ["a".repeat(32), "b".repeat(32), "c".repeat(32)];
  const ids = [tmux("-f", "/dev/null", "new-session", "-dP", "-F", "#{pane_id}",
    `sleep 60 # ${launches[0]}`)];
  for (const launch of launches.slice(1)) {
    // Managed start commands include a team ID followed by the launch ID.
    ids.push(tmux("split-window", "-dP", "-t", ids[0], "-F", "#{pane_id}",
      `sleep 60 # ${"d".repeat(32)}.${launch}`));
  }
  const window = tmux("display-message", "-p", "-t", ids[0], "#{window_id}");
  const metadata = JSON.stringify({ panes: ids });
  tmux("set-option", "-w", "-t", window, team, metadata);
  for (const [index, pane] of ids.entries()) {
    const launch = launches[index];
    select(pane, roles[index], launch);
    tmux("set-option", "-p", "-t", pane, expected, launch);
    await fire("session_start", { reason: "startup" });
    const text = await guidance();
    assert.match(text, /Cross-check each other’s work/);
    assert.deepEqual(headings.filter((heading) => text.includes(heading)), [headings[index]]);
    assert.equal(await guidance(), text, "repeated turns must not duplicate guidance");
  }

  const pane = ids[2];
  const launch = launches[2];
  const before = queries;
  for (const mode of ["rpc", "json", "print"]) assert.equal(await guidance({ ...ctx, mode }), undefined);
  assert.equal(await guidance({ ...ctx, hasUI: false }), undefined);
  Object.defineProperty(process.stdout, "isTTY", { value: false, configurable: true });
  assert.equal(await guidance(), undefined);
  Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });
  select(pane, "invented", launch);
  assert.equal(await guidance(), undefined);
  select(pane, roles[2], launch + "\n");
  assert.equal(await guidance(), undefined);
  assert.equal(queries, before);

  select(pane, roles[1], launch);
  assert.equal(await guidance(), undefined, "the claimed role must match the pane's slot");
  select(pane, roles[2], launch);
  tmux("set-option", "-p", "-t", pane, registered, `${launch}:${process.pid + 1}`);
  assert.equal(await guidance(), undefined, "another process's registration must not apply");
  tmux("set-option", "-p", "-t", pane, registered, `${launch}:${process.pid}`);
  failExec = true;
  assert.equal(await guidance(), undefined);
  failExec = false;
  assert.ok(await guidance());

  tmux("set-option", "-wu", "-t", window, team); // team clear removes this assignment.
  assert.equal(await guidance(), undefined, "clearing a team stops the guidance on the next turn");
  tmux("set-option", "-w", "-t", window, team, "not JSON");
  assert.equal(await guidance(), undefined);
  tmux("set-option", "-w", "-t", window, team, metadata);
  assert.ok(await guidance());
  tmux("break-pane", "-d", "-s", pane);
  assert.equal(await guidance(), undefined, "a moved pane is not a member in its new window");

  select(ids[0], roles[0], launches[0]);
  assert.ok(await guidance());
  tmux("respawn-pane", "-k", "-t", ids[0], "sleep 60");
  assert.equal(await guidance(), undefined, "retained options cannot authorize a repurposed pane");
} finally {
  try { tmux("kill-server"); } catch { /* already stopped */ }
  rmSync(directory, { recursive: true, force: true });
}
console.log("PASS: Pi team prompt checks");
