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
const ctx = {
  mode: "tui", hasUI: true, cwd: directory, isIdle: () => true,
  sessionManager: { getBranch: () => [] },
};
const originalWrite = process.stdout.write;
const ttyDescriptor = Object.getOwnPropertyDescriptor(process.stdout, "isTTY");
let output = "";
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

async function notification(outcome, allowed) {
  await fire("agent_start", {});
  await fire("agent_before_settle", { outcome });
  output = "";
  await fire("agent_settled", {});
  assert.equal(output.startsWith("\x07"), true, "every outcome retains tmux's alert bell");
  assert.equal(output.includes("]9;"), allowed, `auto/${outcome}: verified live membership decides OSC 9`);
  if (!allowed) assert.equal(output, "\x07");
}

try {
  process.stdout.write = (chunk) => { output += chunk; return true; };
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
    await notification("completed", false);
    await notification("aborted", false);
    await notification("error", true);
    output = "";
    await fire("ui_prompt_start", { title: "Approve?" });
    assert.ok(output.includes("]9;"), "all three verified roles retain blocking-dialog notifications");
    await fire("ui_prompt_end", {});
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
  await notification("completed", true);
  select(pane, roles[2], launch);
  tmux("set-option", "-p", "-t", pane, registered, `${launch}:${process.pid + 1}`);
  assert.equal(await guidance(), undefined, "another process's registration must not apply");
  await notification("completed", true);
  tmux("set-option", "-p", "-t", pane, registered, `${launch}:${process.pid}`);
  failExec = true;
  assert.equal(await guidance(), undefined);
  failExec = false;
  assert.ok(await guidance());

  tmux("set-option", "-wu", "-t", window, team); // team clear removes this assignment.
  assert.equal(await guidance(), undefined, "clearing a team stops the guidance on the next turn");
  await notification("completed", true);
  await notification("aborted", true);
  tmux("set-option", "-w", "-t", window, team, "not JSON");
  assert.equal(await guidance(), undefined);
  tmux("set-option", "-w", "-t", window, team, metadata);
  assert.ok(await guidance());
  tmux("break-pane", "-d", "-s", pane);
  assert.equal(await guidance(), undefined, "a moved pane is not a member in its new window");
  await notification("completed", true);

  select(ids[0], roles[0], launches[0]);
  assert.ok(await guidance());
  tmux("respawn-pane", "-k", "-t", ids[0], "sleep 60");
  assert.equal(await guidance(), undefined, "retained options cannot authorize a repurposed pane");
  await notification("completed", true);
} finally {
  process.stdout.write = originalWrite;
  if (ttyDescriptor) Object.defineProperty(process.stdout, "isTTY", ttyDescriptor);
  else delete process.stdout.isTTY;
  try { tmux("kill-server"); } catch { /* already stopped */ }
  rmSync(directory, { recursive: true, force: true });
}
console.log("PASS: Pi team prompt checks");
