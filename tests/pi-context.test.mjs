// Exercise context publication against private tmux, without Pi or model calls.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const { default: extension } = await import(pathToFileURL(process.argv[2]).href);
const directory = mkdtempSync(join(tmpdir(), "wmux-pi-context-"));
const socket = join(directory, "context ,;$ socket");
const tmux = (...args) => execFileSync("tmux", ["-S", socket, ...args], {
  encoding: "utf8", stdio: ["ignore", "pipe", "pipe"], timeout: 2500,
  env: { ...process.env, HOME: directory, XDG_CONFIG_HOME: directory, XDG_RUNTIME_DIR: directory,
    ENV: "/dev/null", BASH_ENV: "/dev/null" },
}).replace(/\n$/, "");
const expected = "@workmux_team_expected_launch";
const registered = "@workmux_team_registration";
const contextOption = "@workmux_team_context";
const launch = "a".repeat(32);
const replacement = "b".repeat(32);
const originalWrite = process.stdout.write;
const ttyDescriptor = Object.getOwnPropertyDescriptor(process.stdout, "isTTY");
const originalEnv = new Map(["TMUX", "TMUX_PANE", "WORKMUX_TEAM_ROLE", "WORKMUX_TEAM_LAUNCH_ID"]
  .map((name) => [name, process.env[name]]));
let output = "";
let pane;
const notificationEntry = { type: "custom", customType: "workmux-notifications", data: { mode: "never" } };
const context = {
  mode: "tui", hasUI: true, cwd: directory, isIdle: () => true,
  sessionManager: { getBranch: () => [notificationEntry] }, ui: { notify() {} },
};
function runtime() {
  const handlers = new Map();
  const calls = [];
  let usage = { percent: 50, tokens: 100, contextWindow: 200 };
  let resultOverride;
  let throwExec = false;
  let wait;
  let executing = 0;
  let maxExecuting = 0;
  const ctx = { ...context, getContextUsage: () => usage };
  extension({
    on: (name, handler) => handlers.set(name, handler),
    registerCommand() {},
    getCommands: () => [], // Reload transport is unrelated to these tests.
    async exec(command, args, options) {
      calls.push({ command, args, options });
      if (command === "workmux") return { code: 0, stdout: "" };
      assert.equal(command, "tmux");
      assert.deepEqual(args.slice(0, 2), ["-S", socket]);
      assert.deepEqual(options, { timeout: 1000, maxBuffer: 4096 });
      const isContext = args.at(-1).includes(contextOption);
      if (isContext) {
        executing++;
        maxExecuting = Math.max(maxExecuting, executing);
      }
      try {
        if (isContext && wait) await wait;
        if (throwExec) throw new Error("tmux unavailable");
        if (resultOverride) return resultOverride;
        return { code: 0, stdout: tmux(...args.slice(2)) + "\n" };
      } finally {
        if (isContext) executing--;
      }
    },
  });
  return {
    calls, ctx,
    emit: (name, event = {}, suppliedContext = ctx) => handlers.get(name)(event, suppliedContext),
    async fire(name, event = {}, suppliedContext = ctx) {
      await handlers.get(name)(event, suppliedContext);
      // Ordinary context hooks intentionally do not await their queued writes.
      // Drain asynchronous callbacks once; private tmux execution above is synchronous.
      await new Promise((resolve) => setImmediate(resolve));
    },
    usage: (value) => { usage = value; },
    fail: (value) => { throwExec = value; },
    result: (value) => { resultOverride = value; },
    wait: (value) => { wait = value; },
    maxExecuting: () => maxExecuting,
    reports: () => calls.filter((call) => call.command === "tmux" && call.args.at(-1).includes(contextOption)),
  };
}
const option = () => tmux("show-options", "-pqv", "-t", pane, contextOption);
const set = (name, value) => tmux("set-option", "-p", "-t", pane, name, value);
const claim = () => {
  process.env.TMUX = `${socket},123,0`;
  process.env.TMUX_PANE = pane;
  process.env.WORKMUX_TEAM_ROLE = "lead";
  process.env.WORKMUX_TEAM_LAUNCH_ID = launch;
  set(expected, launch);
  set(registered, `${launch}:${process.pid}`);
};
const payload = (percent) => ({ launch, pid: process.pid, percent });
const assertUsage = (percent) => assert.deepEqual(JSON.parse(option()), payload(percent));

try {
  process.stdout.write = (chunk) => { output += chunk; return true; };
  Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });
  pane = tmux("-f", "/dev/null", "new-session", "-dP", "-s", "context", "-F", "#{pane_id}",
    `sleep 60 # ${launch}`);
  claim();
  set(registered, "");
  const rt = runtime();
  await rt.fire("session_start", { reason: "startup" });
  assert.equal(tmux("show-options", "-pqv", "-t", pane, registered), `${launch}:${process.pid}`);
  assertUsage(50);
  assert.equal(rt.reports().length, 1, "startup publishes only after the matching registration");
  assert.equal(output, "", "context publication itself emits no terminal output");

  // Every requested lifecycle boundary reads Pi's API, including idle sessions.
  const events = ["turn_end", "agent_settled", "session_compact", "session_tree", "model_select"];
  for (const [index, event] of events.entries()) {
    const percent = [49.99, 50, 64.999, 65, 125.5][index];
    rt.usage({ percent, tokens: 0, contextWindow: 1 });
    await rt.fire(event);
    assertUsage(percent); // Use API percent, never infer it from tokens or event payloads.
  }
  const activityBefore = rt.calls.filter((call) => call.command === "workmux").length;
  const before = rt.reports().length;
  output = "";
  for (const event of ["turn_end", "session_compact", "session_tree", "model_select"]) await rt.fire(event);
  assert.equal(rt.reports().length, before, "unchanged successful utilization is deduplicated across events");
  assert.equal(rt.calls.filter((call) => call.command === "workmux").length, activityBefore,
    "context-only events do not publish activity or change native alerts");
  assert.equal(output, "");

  for (const usage of [undefined, null, {}, { percent: null }, { percent: undefined },
    { percent: NaN }, { percent: Infinity }, { percent: -Infinity }, { percent: -0.1 },
    { percent: "65" }, { percent: true }]) {
    rt.usage({ percent: 80 });
    await rt.fire("turn_end");
    assertUsage(80);
    rt.usage(usage);
    await rt.fire("turn_end");
    assert.equal(option(), "", `unknown/invalid usage clears stale metadata: ${JSON.stringify(usage)}`);
  }
  rt.usage({ percent: 70 });
  await rt.fire("turn_end");
  rt.usage({ tokens: null, percent: null });
  await rt.fire("session_compact");
  assert.equal(option(), "", "compaction with unknown usage clears the previous warning");
  rt.usage({ percent: 55 });
  await rt.fire("turn_end");
  assertUsage(55);
  await rt.fire("model_select", {}, { ...rt.ctx, getContextUsage() { throw new Error("usage unavailable"); } });
  assert.equal(option(), "", "a throwing usage API is best-effort and clears stale utilization");
  rt.usage({ percent: 0 });
  await rt.fire("turn_end");
  assertUsage(0);
  await rt.fire("session_shutdown");
  assert.equal(option(), "", "shutdown removes the context option, rather than reporting zero");
  await rt.fire("session_start", { reason: "reload" });
  assertUsage(0);
  assert.equal(rt.calls.filter((call) => call.command === "tmux" && call.args.at(-1).includes("registration") &&
    !call.args.at(-1).includes(contextOption)).length, 1, "reload does not claim the launch again");

  // Guarded no-ops must not poison deduplication; changed owners are never touched.
  for (const [name, value] of [[expected, replacement], [registered, `${launch}:${process.pid + 1}`],
    [registered, ""], [registered, `${replacement}:${process.pid}`]]) {
    claim();
    set(name, value);
    set(contextOption, "replacement metadata");
    const guarded = runtime();
    await guarded.fire("turn_end");
    await guarded.fire("turn_end");
    assert.equal(option(), "replacement metadata");
    assert.equal(guarded.reports().length, 2, "unmatched guards remain retryable");
    await guarded.fire("session_shutdown");
    assert.equal(option(), "replacement metadata", "shutdown cannot clear another owner's metadata");
    claim();
    await guarded.fire("turn_end");
    assertUsage(50);
  }

  // Throwing, incomplete, killed, and failed commands are best-effort and retryable.
  claim();
  const failing = runtime();
  for (const result of ["throw", { code: 1, stdout: "accepted\n" },
    { code: 0, stdout: "accepted\n", killed: true }, { code: 0, stdout: "accepted\n", truncated: true },
    { code: 0, stdout: "unexpected" }]) {
    set(contextOption, "untouched");
    failing.fail(result === "throw");
    failing.result(typeof result === "object" ? result : undefined);
    await failing.fire("turn_end");
    assert.equal(option(), "untouched");
    failing.fail(false);
    failing.result(undefined);
    await failing.fire("turn_end");
    assertUsage(50);
    await failing.fire("session_shutdown");
  }

  // An unacknowledged write can have applied before its command was interrupted.
  const uncertain = runtime();
  await uncertain.fire("turn_end");
  assertUsage(50);
  uncertain.usage({ percent: 65 });
  set(contextOption, JSON.stringify(payload(65)));
  uncertain.result({ code: 0, stdout: "accepted\n", truncated: true });
  await uncertain.fire("turn_end");
  uncertain.result(undefined);
  uncertain.usage({ percent: 50 });
  await uncertain.fire("turn_end");
  assertUsage(50); // The earlier successful 50% value must not suppress this correction.

  // Concurrent events retain their own values and execute context writes in order.
  claim();
  const queued = runtime();
  let release;
  queued.wait(new Promise((resolve) => { release = resolve; }));
  const pending = [];
  for (const percent of [50, 65, 12]) {
    queued.usage({ percent });
    pending.push(queued.fire("turn_end"));
  }
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(queued.reports().length, 1);
  release();
  await Promise.all(pending);
  assert.equal(queued.maxExecuting(), 1);
  assertUsage(12);
  assert.deepEqual(queued.reports().map((call) => JSON.parse(/'([^']+)'/.exec(call.args.at(-1))[1]).percent),
    [50, 65, 12]);

  // Ordinary lifecycle handlers finish even while their context write is blocked.
  const nonblocking = runtime();
  let releaseNonblocking;
  nonblocking.wait(new Promise((resolve) => { releaseNonblocking = resolve; }));
  for (const [index, event] of ["session_start", ...events].entries()) {
    nonblocking.usage({ percent: 55 + index });
    let returned = false;
    Promise.resolve(nonblocking.emit(event, { reason: "reload" })).then(() => { returned = true; });
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(returned, true, `${event} does not await the pending context publication`);
  }
  assert.equal(nonblocking.reports().length, 1, "pending context writes remain serialized");
  let shutdownReturned = false;
  const shutdown = nonblocking.emit("session_shutdown").then(() => { shutdownReturned = true; });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(shutdownReturned, false, "shutdown waits for queued context writes before clearing");
  releaseNonblocking();
  await shutdown;
  assert.equal(option(), "", "shutdown flushes and clears the queued utilization");

  // Capture target/launch before an await and recheck ownership in tmux afterward.
  const racing = runtime();
  let releaseRace;
  racing.wait(new Promise((resolve) => { releaseRace = resolve; }));
  const pendingRace = racing.fire("turn_end");
  await new Promise((resolve) => setImmediate(resolve));
  set(expected, replacement);
  set(registered, `${replacement}:${process.pid}`);
  set(contextOption, "new owner");
  process.env.WORKMUX_TEAM_LAUNCH_ID = replacement;
  releaseRace();
  await pendingRace;
  assert.equal(option(), "new owner", "an old queued report cannot overwrite a replacement launch");
  assert.ok(racing.reports()[0].args[6].includes(`${launch}:${process.pid}`));

  // Non-interactive modes, missing UI/TTY, malformed claims and targets never report.
  claim();
  const quiet = runtime();
  const assertQuiet = async (ctx = quiet.ctx) => {
    const count = quiet.reports().length;
    for (const event of [...events, "session_start", "session_shutdown"]) await quiet.fire(event, { reason: "reload" }, ctx);
    assert.equal(quiet.reports().length, count);
  };
  for (const mode of ["rpc", "json", "print"]) await assertQuiet({ ...quiet.ctx, mode });
  await assertQuiet({ ...quiet.ctx, hasUI: false });
  Object.defineProperty(process.stdout, "isTTY", { value: false, configurable: true });
  await assertQuiet();
  Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });
  for (const [name, value] of [["WORKMUX_TEAM_ROLE", undefined], ["WORKMUX_TEAM_ROLE", "invented"],
    ["WORKMUX_TEAM_LAUNCH_ID", undefined], ["WORKMUX_TEAM_LAUNCH_ID", `${launch}\n`],
    ["TMUX", undefined], ["TMUX", "relative,1,0"], ["TMUX", `${socket},1,0\n`],
    ["TMUX_PANE", "%0\n"], ["TMUX_PANE", undefined]]) {
    claim();
    if (value === undefined) delete process.env[name];
    else process.env[name] = value;
    await assertQuiet();
  }
} finally {
  process.stdout.write = originalWrite;
  if (ttyDescriptor) Object.defineProperty(process.stdout, "isTTY", ttyDescriptor);
  else delete process.stdout.isTTY;
  for (const [name, value] of originalEnv) {
    if (value === undefined) delete process.env[name];
    else process.env[name] = value;
  }
  try { tmux("kill-server"); } catch { /* already stopped */ }
  rmSync(directory, { recursive: true, force: true });
}
console.log("PASS: Pi team context publication checks");
