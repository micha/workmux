// Model-free lifecycle tests against the installed extension with a bounded fake publisher.
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { default: extension } = await import(pathToFileURL(process.argv[2]).href);
const originalWrite = process.stdout.write;
const originalTimeout = globalThis.setTimeout;
const originalClearTimeout = globalThis.clearTimeout;
const ttyDescriptor = Object.getOwnPropertyDescriptor(process.stdout, "isTTY");
const environment = new Map(["TMUX", "TMUX_PANE", "WORKMUX_TEAM_ROLE", "WORKMUX_TEAM_LAUNCH_ID"]
  .map((key) => [key, process.env[key]]));
const timers = new Set();
const runtimes = [];
const accepted = { code: 0, stdout: "accepted\n", stderr: "", killed: false, truncated: false };
const flush = () => new Promise((resolve) => setImmediate(resolve));
let output = "";
let checks = 0;

function target(socket = "/tmp/publisher socket ,;$private", pane = "%42", server = "1234") {
  process.env.TMUX = `${socket},${server},0`;
  process.env.TMUX_PANE = pane;
  delete process.env.WORKMUX_TEAM_ROLE;
  delete process.env.WORKMUX_TEAM_LAUNCH_ID;
}

function runtime({ mode = "tui", hasUI = true, idle = true, emitterThrows = false } = {}) {
  const handlers = new Map();
  const commands = new Map();
  const calls = [];
  const diagnostics = [];
  const notices = [];
  const branch = [];
  let result = accepted;
  let failure;
  let hold = false;
  const pending = [];
  let executing = 0;
  let maxExecuting = 0;
  const context = {
    mode, hasUI, cwd: "/private/work area ;$not-an-argument", isIdle: () => idle,
    sessionManager: { getBranch: () => branch },
    ui: { notify: (message, level) => notices.push({ message, level }) },
  };
  extension({
    on: (name, handler) => handlers.set(name, handler),
    registerCommand: (name, command) => commands.set(name, command),
    getCommands: () => [],
    appendEntry: (customType, data) => branch.push({ type: "custom", customType, data }),
    events: { emit: (name, value) => {
      assert.equal(name, "workmux:diagnostic");
      diagnostics.push(value);
      if (emitterThrows) throw new Error("diagnostic consumer failed");
    } },
    async exec(command, args, options) {
      if (command !== "workmux") return { code: 1, stdout: "", stderr: "" };
      calls.push({ command, args, options });
      executing++;
      maxExecuting = Math.max(maxExecuting, executing);
      try {
        if (hold) await new Promise((resolve) => { pending.push(resolve); });
        if (failure) throw failure;
        return result;
      } finally {
        executing--;
      }
    },
  });
  const rt = {
    calls, diagnostics, notices, context,
    get maxExecuting() { return maxExecuting; },
    raw: (name, event = {}, ctx = context) => handlers.get(name)(event, ctx),
    async fire(name, event = {}, ctx = context) {
      await handlers.get(name)(event, ctx);
      await flush();
    },
    async command(name, args = "") {
      await commands.get(name).handler(args, context);
      await flush();
    },
    hold: (value) => { hold = value; },
    idle: (value) => { idle = value; },
    result: (value) => { result = value; failure = undefined; },
    fail: (error) => { failure = error; },
    release: () => { const resolve = pending.shift(); assert.ok(resolve, "an exec must be pending"); resolve(); },
    releaseAll: () => { while (pending.length) pending.shift()(); },
  };
  runtimes.push(rt);
  return rt;
}

const value = (call) => call.args[4];
const option = (call, name) => call.args[call.args.indexOf(name) + 1];
const renewalTimers = () => [...timers].filter((timer) => timer.milliseconds === 15_000);
async function tickRenewal() {
  const current = renewalTimers();
  assert.equal(current.length, 1, "only the current active publisher has a renewal timer");
  timers.delete(current[0]);
  current[0].callback();
  await flush();
}
async function shutdown(rt) {
  await rt.fire("session_shutdown", { reason: "quit" });
  assert.equal(renewalTimers().length, 0, "shutdown removes active renewal timers");
  assert.equal(value(rt.calls.at(-1)), "exit");
  assert.deepEqual(rt.diagnostics.filter((event) => event.component === "publisher").at(-1),
    { component: "publisher", result: "accepted", reason: "acknowledged" }, "release requires an actual acknowledgment");
}
function verifyCall(call) {
  assert.equal(call.command, "workmux");
  assert.deepEqual(call.args.slice(0, 4), ["--socket", "/tmp/publisher socket ,;$private", "agent", "publish"]);
  assert.equal(option(call, "--pane"), "%42");
  assert.equal(option(call, "--server-pid"), "1234");
  assert.equal(option(call, "--pid"), String(process.pid));
  assert.match(option(call, "--instance"), /^[0-9a-f]{32}$/);
  assert.match(option(call, "--epoch"), /^[1-9][0-9]*$/);
  assert.match(option(call, "--seq"), /^[1-9][0-9]*$/);
  assert.equal(call.options.timeout, 2000);
  assert.ok(Number.isInteger(call.options.maxBuffer) && call.options.maxBuffer > 0 && call.options.maxBuffer <= 4096);
  assert.equal(call.args.includes("--root"), false);
  assert.equal(call.args.includes("state"), false, "no legacy/manual fallback");
  assert.equal(call.args.some((arg) => arg.includes("private/work area")), false);
}

try {
  Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });
  process.stdout.write = (chunk, ...args) => {
    output += String(chunk);
    const callback = args.find((arg) => typeof arg === "function");
    if (callback) queueMicrotask(() => callback());
    return true;
  };
  globalThis.setTimeout = (callback, milliseconds, ...args) => {
    if (![15_000, 3000, 2000].includes(milliseconds)) return originalTimeout(callback, milliseconds, ...args);
    const timer = { callback: () => callback(...args), milliseconds, unref() { return this; } };
    timers.add(timer);
    return timer;
  };
  globalThis.clearTimeout = (timer) => {
    if (!timers.delete(timer)) originalClearTimeout(timer);
  };

  target();
  const rt = runtime();
  await rt.fire("agent_start");
  assert.equal(rt.calls.length, 0, "only interactive session_start captures a publisher target");
  await rt.fire("session_start", { reason: "startup" });
  assert.equal(value(rt.calls.at(-1)), "idle");
  assert.equal(renewalTimers().length, 0, "idle publishers are not polled");
  verifyCall(rt.calls[0]);
  const first = rt.calls[0];
  await rt.fire("agent_start");
  assert.equal(value(rt.calls.at(-1)), "working");
  await tickRenewal();
  assert.equal(value(rt.calls.at(-1)), "working", "renewal repeats a complete active value");
  assert.equal(rt.calls.length, 3);
  await rt.fire("ui_prompt_start", { title: "Private prompt must not enter diagnostics" });
  assert.equal(value(rt.calls.at(-1)), "waiting");
  await tickRenewal();
  assert.equal(value(rt.calls.at(-1)), "waiting");
  // Environment mutation cannot redirect a running publisher to a different socket or pane.
  target("/tmp/replacement", "%99", "9999");
  await rt.fire("ui_prompt_end");
  assert.equal(value(rt.calls.at(-1)), "working");
  await rt.fire("agent_before_settle", { outcome: "error" });
  await rt.fire("agent_settled");
  assert.equal(value(rt.calls.at(-1)), "error");
  assert.equal(renewalTimers().length, 0, "settlements have no renewal timer");
  for (let index = 0; index < rt.calls.length; index++) {
    const call = rt.calls[index];
    verifyCall(call);
    assert.equal(option(call, "--instance"), option(first, "--instance"));
    assert.equal(option(call, "--epoch"), option(first, "--epoch"));
    if (index) assert.ok(BigInt(option(call, "--seq")) > BigInt(option(rt.calls[index - 1], "--seq")));
  }
  await shutdown(rt);
  assert.equal(value(rt.calls.at(-1)), "exit");
  checks++;

  // Slow publication coalesces hundreds of obsolete boundaries without blocking Pi.
  target();
  const bounded = runtime();
  await bounded.fire("session_start", { reason: "startup" });
  bounded.hold(true);
  let returned = false;
  Promise.resolve(bounded.raw("agent_start")).then(() => { returned = true; });
  await flush();
  assert.equal(returned, true, "agent_start does not await slow host publication");
  for (let index = 0; index < 100; index++) {
    bounded.raw("ui_prompt_start", { title: `Question ${index}` });
    bounded.raw("ui_prompt_end");
  }
  bounded.raw("agent_before_settle", { outcome: "completed" });
  await bounded.fire("agent_settled");
  assert.deepEqual(bounded.calls.map(value), ["idle", "working"]);
  assert.equal(renewalTimers().length, 0, "settlement cancels even the in-flight active value's timer");
  bounded.hold(false);
  bounded.release();
  await flush();
  assert.deepEqual(bounded.calls.map(value), ["idle", "working", "completed"]);
  assert.equal(bounded.maxExecuting, 1);
  assert.equal(renewalTimers().length, 0, "obsolete completion cannot resurrect active renewal");
  await shutdown(bounded);
  checks++;

  // A prompt closing after settlement cannot overwrite the settlement.
  target();
  const lifecycle = runtime();
  await lifecycle.fire("session_start", { reason: "startup" });
  for (const [event, outcome] of [[{}, "completed"], [{ aborted: true }, "interrupted"]]) {
    await lifecycle.fire("agent_start");
    await lifecycle.fire("ui_prompt_start", { title: "Question" });
    await lifecycle.fire("agent_settled", event);
    const before = lifecycle.calls.length;
    await lifecycle.fire("ui_prompt_end");
    assert.equal(lifecycle.calls.length, before);
    assert.equal(value(lifecycle.calls.at(-1)), outcome);
  }
  await lifecycle.fire("agent_start");
  await lifecycle.fire("ui_prompt_start", { title: "Question" });
  await lifecycle.fire("ui_prompt_end");
  assert.equal(value(lifecycle.calls.at(-1)), "working");
  await lifecycle.fire("agent_before_settle", { outcome: "error" });
  await lifecycle.fire("agent_start"); // retry/continuation resets a retained error
  await lifecycle.fire("agent_settled");
  assert.equal(value(lifecycle.calls.at(-1)), "completed");
  await shutdown(lifecycle);
  checks++;

  // A starting run is busy before agent_start; idle selectors are not active questions.
  target();
  const starting = runtime();
  await starting.fire("session_start", { reason: "startup" });
  const beforeIdlePrompt = starting.calls.length;
  await starting.fire("ui_prompt_start", { title: "Idle selector" });
  await starting.fire("ui_prompt_end");
  assert.equal(starting.calls.length, beforeIdlePrompt);
  starting.idle(false);
  await starting.fire("ui_prompt_start", { title: "Starting-run approval" });
  assert.equal(value(starting.calls.at(-1)), "waiting");
  await starting.fire("agent_start");
  assert.equal(value(starting.calls.at(-1)), "waiting", "run startup cannot hide its open prompt");
  await starting.fire("ui_prompt_end");
  assert.equal(value(starting.calls.at(-1)), "working");
  await starting.fire("agent_settled");
  await shutdown(starting);
  checks++;

  // Failed acknowledgments do not count as success or trigger an unbounded immediate retry.
  for (const [name, result, reason] of [
    ["nonzero", { ...accepted, code: 1 }, "exit-code"],
    ["killed", { ...accepted, killed: true }, "killed"],
    ["truncated", { ...accepted, truncated: true }, "truncated"],
    ["missing marker", { ...accepted, stdout: "" }, "acknowledgment"],
    ["extra output", { ...accepted, stdout: "private text\naccepted\n" }, "acknowledgment"],
    ["missing newline", { ...accepted, stdout: "accepted" }, "acknowledgment"],
    ["extra newline", { ...accepted, stdout: "accepted\n\n" }, "acknowledgment"],
    ["exception", undefined, "execution"],
  ]) {
    target();
    const failing = runtime();
    await failing.fire("session_start", { reason: "startup" });
    if (result) failing.result(result);
    else failing.fail(new Error("private subprocess diagnostic"));
    await failing.fire("agent_start");
    assert.deepEqual(failing.diagnostics.filter((event) => event.component === "publisher").at(-1),
      { component: "publisher", result: "failed", reason }, name);
    const before = failing.calls.length;
    await flush();
    assert.equal(failing.calls.length, before, `${name}: no immediate replay`);
    failing.result(accepted);
    await tickRenewal();
    assert.equal(value(failing.calls.at(-1)), "working");
    assert.deepEqual(failing.diagnostics.filter((event) => event.component === "publisher").at(-1),
      { component: "publisher", result: "accepted", reason: "acknowledged" });
    assert.equal(JSON.stringify(failing.diagnostics).includes("private"), false);
    await shutdown(failing);
    checks++;
  }

  target();
  const lostFinal = runtime();
  await lostFinal.fire("session_start", { reason: "startup" });
  await lostFinal.fire("agent_start");
  lostFinal.result({ ...accepted, code: 1 });
  await lostFinal.fire("agent_before_settle", { outcome: "error" });
  await lostFinal.fire("agent_settled");
  assert.equal(value(lostFinal.calls.at(-1)), "error");
  assert.equal(renewalTimers().length, 0, "a lost final update does not introduce idle polling");
  const failedFinalCalls = lostFinal.calls.length;
  await flush();
  assert.equal(lostFinal.calls.length, failedFinalCalls, "the host lease, not final-state replay, handles a lost settlement");
  lostFinal.result(accepted);
  await shutdown(lostFinal);
  checks++;

  // Reload creates an owner before asynchronous work and cannot reuse its predecessor's epoch.
  target();
  const reloaded = runtime();
  await reloaded.fire("session_start", { reason: "startup" });
  const predecessor = reloaded.calls[0];
  await reloaded.fire("agent_start");
  await reloaded.fire("session_start", { reason: "reload" });
  const replacement = reloaded.calls.at(-1);
  assert.equal(value(replacement), "idle");
  assert.notEqual(option(replacement, "--instance"), option(predecessor, "--instance"));
  assert.ok(BigInt(option(replacement, "--epoch")) > BigInt(option(predecessor, "--epoch")));
  assert.equal(renewalTimers().length, 0);
  await reloaded.fire("agent_start");
  await tickRenewal();
  assert.equal(option(reloaded.calls.at(-1), "--instance"), option(replacement, "--instance"));
  await shutdown(reloaded);
  checks++;

  // Replacement survives the predecessor's expired cleanup and late ignored-abort completion.
  target();
  const racing = runtime();
  await racing.fire("session_start", { reason: "startup" });
  const obsoleteInstance = option(racing.calls[0], "--instance");
  racing.hold(true);
  await racing.fire("agent_start");
  await racing.fire("ui_prompt_start", { title: "Obsolete pending question" });
  racing.hold(false);
  await racing.fire("session_start", { reason: "reload" });
  await racing.fire("agent_start");
  const liveInstance = option(racing.calls.at(-1), "--instance");
  assert.notEqual(liveInstance, obsoleteInstance);
  assert.equal(value(racing.calls.at(-1)), "working");
  const liveTimer = renewalTimers()[0];
  assert.equal(renewalTimers().length, 1);
  const retiredDeadline = [...timers].filter((timer) => timer.milliseconds === 2000);
  assert.equal(retiredDeadline.length, 1);
  timers.delete(retiredDeadline[0]);
  retiredDeadline[0].callback();
  await flush();
  const beforeRetiredCompletion = racing.calls.length;
  const beforeRetiredDiagnostic = racing.diagnostics.length;
  racing.release();
  await flush();
  assert.equal(racing.calls.length, beforeRetiredCompletion, "retired pending waiting/exit values never replay");
  assert.equal(racing.diagnostics.length, beforeRetiredDiagnostic);
  assert.deepEqual(racing.calls.filter((call) => option(call, "--instance") === obsoleteInstance).map(value),
    ["idle", "working"]);
  assert.deepEqual(renewalTimers(), [liveTimer], "old cleanup cannot clear the replacement's timer");
  await tickRenewal();
  assert.equal(option(racing.calls.at(-1), "--instance"), liveInstance);
  assert.equal(value(racing.calls.at(-1)), "working");
  await shutdown(racing);
  checks++;

  // Shutdown drops obsolete pending values and serializes its release after a bounded active call.
  target();
  const stopping = runtime();
  await stopping.fire("session_start", { reason: "startup" });
  stopping.hold(true);
  await stopping.fire("agent_start");
  await stopping.fire("ui_prompt_start", { title: "Never replay this" });
  const stopped = stopping.raw("session_shutdown", { reason: "quit" });
  await flush();
  assert.equal(renewalTimers().length, 0);
  stopping.hold(false);
  stopping.release();
  await stopped;
  await flush();
  assert.deepEqual(stopping.calls.map(value), ["idle", "working", "exit"]);
  assert.equal(stopping.maxExecuting, 1);
  const afterStop = stopping.calls.length;
  await stopping.fire("agent_start");
  await stopping.fire("ui_prompt_end");
  assert.equal(stopping.calls.length, afterStop, "shutdown cannot resurrect the publisher");
  checks++;

  // Shutdown has its own deadline even when the SDK has not reaped an aborted exec.
  target();
  const stuck = runtime();
  await stuck.fire("session_start", { reason: "startup" });
  stuck.hold(true);
  await stuck.fire("agent_start");
  await stuck.fire("ui_prompt_start", { title: "Drop pending waiting state" });
  const stuckStop = stuck.raw("session_shutdown", { reason: "quit" });
  await flush();
  const stopDeadlines = [...timers].filter((timer) => timer.milliseconds === 2000);
  assert.equal(stopDeadlines.length, 1);
  timers.delete(stopDeadlines[0]);
  stopDeadlines[0].callback();
  await stuckStop;
  const afterDeadline = stuck.calls.length;
  const diagnosticCount = stuck.diagnostics.length;
  assert.deepEqual(stuck.calls.map(value), ["idle", "working"]);
  assert.equal(stuck.calls.at(-1).options.signal.aborted, true);
  stuck.hold(false);
  stuck.release();
  await flush();
  assert.equal(stuck.calls.length, afterDeadline, "an expired shutdown must not spawn its unsent exit later");
  assert.equal(stuck.diagnostics.length, diagnosticCount, "late reaping produces no obsolete diagnostics");
  assert.equal(renewalTimers().length, 0);
  checks++;

  // Failed optional diagnostics never break publication or lifecycle events.
  target();
  const observerFailure = runtime({ emitterThrows: true });
  await observerFailure.fire("session_start", { reason: "startup" });
  await observerFailure.fire("agent_start");
  await observerFailure.fire("agent_settled");
  assert.equal(value(observerFailure.calls.at(-1)), "completed");
  await shutdown(observerFailure);
  checks++;

  // Diagnostic UI failures are best-effort and cannot prevent the actual OSC attempt.
  target();
  const brokenUI = runtime();
  await brokenUI.fire("session_start", { reason: "startup" });
  brokenUI.context.ui.notify = () => { throw new Error("private UI failure"); };
  const diagnostic = brokenUI.command("workmux-notify-test");
  const diagnosticTimer = [...timers].find((timer) => timer.milliseconds === 3000);
  assert.ok(diagnosticTimer);
  timers.delete(diagnosticTimer);
  diagnosticTimer.callback();
  await diagnostic;
  assert.ok(brokenUI.diagnostics.some((event) => event.component === "notification" && event.result === "attempted"));
  await shutdown(brokenUI);
  checks++;

  // A diagnostic scheduled by a replaced runtime cannot ring or write in its successor.
  for (const boundary of ["shutdown", "reload"]) {
    target();
    const obsoleteDiagnostic = runtime();
    await obsoleteDiagnostic.fire("session_start", { reason: "startup" });
    output = "";
    const command = obsoleteDiagnostic.command("workmux-notify-test");
    const timer = [...timers].find((timer) => timer.milliseconds === 3000);
    assert.ok(timer);
    if (boundary === "shutdown") await obsoleteDiagnostic.fire("session_shutdown", { reason: "quit" });
    else await obsoleteDiagnostic.fire("session_start", { reason: "reload" });
    const before = obsoleteDiagnostic.diagnostics.length;
    timers.delete(timer);
    timer.callback();
    await command;
    assert.equal(output, "", `${boundary}: obsolete delayed diagnostic stays silent`);
    assert.equal(obsoleteDiagnostic.diagnostics.length, before);
    await shutdown(obsoleteDiagnostic);
    checks++;
  }

  // Noninteractive sessions have neither a publisher nor diagnostic/terminal activity.
  for (const mode of ["rpc", "json", "print"]) {
    target();
    const silent = runtime({ mode });
    output = "";
    await silent.fire("session_start", { reason: "startup" });
    await silent.fire("agent_start");
    await silent.fire("ui_prompt_start", { title: "hidden" });
    await silent.fire("ui_prompt_end");
    await silent.fire("agent_before_settle", { outcome: "error" });
    await silent.fire("agent_settled");
    await silent.fire("session_shutdown", { reason: "quit" });
    await silent.command("workmux-notify-test");
    assert.equal(silent.calls.length, 0);
    assert.equal(silent.diagnostics.length, 0);
    assert.equal(output, "");
    checks++;
  }

  // Capture only a valid startup target; never discover a server or recover through manual state.
  for (const [tmux, pane] of [
    [undefined, "%42"], ["relative,1234,0", "%42"], ["/tmp/socket,1234", "%42"],
    ["/tmp/socket,0,0", "%42"], ["/tmp/socket,1234,0\n", "%42"],
    ["/tmp/socket,1234,0", undefined], ["/tmp/socket,1234,0", "42"],
    ["/tmp/socket,1234,0", "%42\n"],
  ]) {
    target();
    if (tmux === undefined) delete process.env.TMUX;
    else process.env.TMUX = tmux;
    if (pane === undefined) delete process.env.TMUX_PANE;
    else process.env.TMUX_PANE = pane;
    const invalid = runtime();
    await invalid.fire("session_start", { reason: "startup" });
    await invalid.fire("agent_start");
    await invalid.fire("ui_prompt_start", { title: "No valid publisher target" });
    await invalid.fire("agent_settled");
    await invalid.fire("session_shutdown", { reason: "quit" });
    assert.equal(invalid.calls.length, 0);
    assert.equal(renewalTimers().length, 0);
    checks++;
  }
  for (const guard of ["tty", "hasUI"]) {
    target();
    const silent = runtime({ hasUI: guard !== "hasUI" });
    if (guard === "tty") Object.defineProperty(process.stdout, "isTTY", { value: false, configurable: true });
    output = "";
    await silent.fire("session_start", { reason: "startup" });
    await silent.fire("agent_start");
    await silent.fire("ui_prompt_start", { title: "Headless startup" });
    await silent.fire("agent_settled");
    await silent.fire("session_shutdown", { reason: "quit" });
    assert.equal(silent.calls.length, 0);
    assert.equal(silent.diagnostics.length, 0);
    assert.equal(output, "");
    Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });
    checks++;
  }

  // A short question is a lifecycle event even if no state sample can observe it.
  target();
  const short = runtime();
  await short.fire("session_start", { reason: "startup" });
  await short.command("workmux-notifications", "never");
  await short.fire("agent_start");
  output = "";
  short.raw("ui_prompt_start", { title: "Secret question" });
  short.raw("ui_prompt_end");
  await flush();
  assert.equal(output, "\x07", "native BEL does not depend on desktop policy or snapshot sampling");
  assert.ok(short.diagnostics.some((event) => event.component === "notification" &&
    event.result === "suppressed" && event.reason === "policy"));
  assert.equal(JSON.stringify(short.diagnostics).includes("Secret"), false);
  await shutdown(short);
  checks++;

  // OSC writes distinguish attempted from detectable failure, never claim delivery.
  for (const failure of ["none", "throw", "callback"]) {
    target();
    const writing = runtime();
    await writing.fire("session_start", { reason: "startup" });
    await writing.command("workmux-notifications", "always");
    const capture = process.stdout.write;
    process.stdout.write = (chunk, ...args) => {
      if (!String(chunk).includes("]9;")) return capture(chunk, ...args);
      if (failure === "throw") throw new Error("private write detail");
      const callback = args.find((arg) => typeof arg === "function");
      assert.ok(callback, "write callback is required to detect asynchronous failure");
      queueMicrotask(() => callback(failure === "callback" ? new Error("private callback detail") : undefined));
      return true;
    };
    await writing.fire("agent_settled");
    process.stdout.write = capture;
    const notifications = writing.diagnostics.filter((event) => event.component === "notification");
    assert.deepEqual(notifications.map((event) => event.result), failure === "none" ? ["attempted"] : ["attempted", "failed"]);
    assert.ok(notifications.every((event) => event.reason === "write"));
    assert.equal(JSON.stringify(notifications).includes("private"), false);
    assert.equal(value(writing.calls.at(-1)), "completed", "a failed desktop write does not block state publication");
    await shutdown(writing);
    checks++;
  }
} finally {
  for (const rt of runtimes) {
    rt.hold(false);
    rt.releaseAll();
    // Completed test runtimes are already stopped; this also clears timers after an assertion failure.
    void rt.raw("session_shutdown", { reason: "quit" });
  }
  process.stdout.write = originalWrite;
  globalThis.setTimeout = originalTimeout;
  globalThis.clearTimeout = originalClearTimeout;
  if (ttyDescriptor) Object.defineProperty(process.stdout, "isTTY", ttyDescriptor);
  else delete process.stdout.isTTY;
  for (const [key, value] of environment) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
}
console.log(`PASS: ${checks} publisher lifecycle checks`);
