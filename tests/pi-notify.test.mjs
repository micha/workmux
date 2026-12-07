// Test the installed resource without a Pi session, model calls, or real terminal output.
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { default: extension } = await import(pathToFileURL(process.argv[2]).href);
const handlers = new Map();
const commands = new Map();
const calls = [];
let failExec = false;
let executing = 0;
let maxExecuting = 0;
extension({
  on: (name, handler) => handlers.set(name, handler),
  registerCommand: (name, definition) => commands.set(name, definition),
  exec: async (command, args, options) => {
    calls.push({ command, args, options });
    executing++;
    maxExecuting = Math.max(maxExecuting, executing);
    try {
      await Promise.resolve();
      if (failExec) throw new Error("workmux not installed");
      return { code: 0, stdout: "", stderr: "", killed: false };
    } finally {
      executing--;
    }
  },
});
const originalWrite = process.stdout.write;
const ttyDescriptor = Object.getOwnPropertyDescriptor(process.stdout, "isTTY");
const originalTmux = process.env.TMUX;
const originalPane = process.env.TMUX_PANE;
const originalRole = process.env.WORKMUX_TEAM_ROLE;
const originalLaunch = process.env.WORKMUX_TEAM_LAUNCH_ID;
const originalTimeout = globalThis.setTimeout;
let output = "";
let checks = 0;
const ctx = {
  mode: "tui", cwd: "/work/repos/example", isIdle: () => true,
  sessionManager: { getBranch: () => [] }, ui: { notify() {} },
};
const fire = (name, event = {}, context = ctx) => handlers.get(name)(event, context);
const state = () => calls.at(-1).args[2];

try {
  process.stdout.write = (chunk) => { output += chunk; return true; };
  Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });
  delete process.env.TMUX;
  delete process.env.WORKMUX_TEAM_ROLE;
  delete process.env.WORKMUX_TEAM_LAUNCH_ID;
  await fire("agent_start");
  await fire("agent_settled");
  assert.equal(output, "\x07\x1b]9;Pi (example): Finished — ready for input\x07");
  assert.equal(calls.length, 0); checks++;

  output = "";
  process.env.TMUX = "/tmp/test,1,0";
  process.env.TMUX_PANE = "%42";
  await fire("ui_prompt_start", { title: "Approve deployment?" });
  assert.equal(output, "\x07\x1bPtmux;\x1b\x1b]9;Pi (example): Input needed — Approve deployment?\x07\x1b\\"); checks++;

  output = "";
  await fire("ui_prompt_start", { kind: "custom" });
  assert.ok(output.includes("Input needed")); checks++;

  output = "";
  await fire("ui_prompt_start", { title: "Bad\x1b]9;injected\x07\n title" });
  assert.equal((output.match(/\x1b/g) || []).length, 4);
  assert.equal((output.match(/\x07/g) || []).length, 2); checks++;

  for (const mode of ["rpc", "json", "print"]) {
    const before = calls.length;
    output = "";
    await fire("agent_start", {}, { ...ctx, mode });
    await fire("ui_prompt_start", {}, { ...ctx, mode });
    await fire("ui_prompt_end", {}, { ...ctx, mode });
    await fire("agent_settled", {}, { ...ctx, mode });
    await fire("session_shutdown", {}, { ...ctx, mode });
    await commands.get("workmux-notify-test").handler("", { ...ctx, mode });
    assert.equal(output, "");
    assert.equal(calls.length, before); checks++;
  }

  Object.defineProperty(process.stdout, "isTTY", { value: false, configurable: true });
  const beforeNoTty = calls.length;
  output = "";
  await fire("agent_start");
  await fire("ui_prompt_start");
  await fire("agent_settled");
  assert.equal(output, "");
  assert.equal(calls.length, beforeNoTty); checks++;
  Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });

  for (const [outcome, expected, expectedState] of [["error", "stopped with an error", "attention"],
                                                  ["aborted", "interrupted", "attention"],
                                                  ["completed", "Finished", "finished"]]) {
    output = "";
    await fire("agent_before_settle", { outcome });
    assert.equal(output, "");
    await fire("agent_settled");
    assert.ok(output.includes(expected));
    assert.equal(state(), expectedState); checks++;
  }

  await fire("agent_before_settle", { outcome: "error" });
  await fire("agent_start");
  output = "";
  await fire("agent_settled");
  assert.ok(output.includes("Finished"));
  assert.equal(state(), "finished"); checks++;

  await fire("session_start");
  assert.equal(state(), "idle");
  await fire("session_start", {}, { ...ctx, isIdle: () => false });
  assert.equal(state(), "working"); checks++;

  const start = calls.length;
  // Real Pi UI events can overlap. Verify order without awaiting each handler.
  const pending = [fire("agent_start"), fire("ui_prompt_start", { title: "Question" }),
                   fire("ui_prompt_end"), fire("agent_settled")];
  await Promise.all(pending);
  assert.deepEqual(calls.slice(start).map((call) => call.args[2]), ["working", "attention", "working", "finished"]);
  assert.equal(maxExecuting, 1);
  for (const call of calls.slice(start)) {
    assert.equal(call.command, "workmux");
    assert.deepEqual(call.args.slice(3), ["--pane", "%42", "--pid", String(process.pid), "--root", ctx.cwd]);
    assert.equal(call.options.timeout, 2000);
  }
  checks++;

  const beforeMenu = calls.length;
  await fire("ui_prompt_start", { title: "Manual menu while idle" });
  await fire("ui_prompt_end");
  assert.equal(calls.length, beforeMenu); checks++;

  failExec = true;
  await fire("agent_start"); // Missing executable must not break the run.
  failExec = false;
  await fire("agent_settled");
  assert.equal(state(), "finished"); checks++;

  await fire("session_shutdown");
  assert.equal(state(), "idle"); checks++;
  delete process.env.TMUX_PANE;
  const beforeNoPane = calls.length;
  await fire("agent_start");
  await fire("agent_settled");
  assert.equal(calls.length, beforeNoPane); checks++;

  output = "";
  globalThis.setTimeout = (callback, milliseconds) => {
    assert.equal(milliseconds, 3000);
    queueMicrotask(callback);
  };
  await commands.get("workmux-notify-test").handler("", ctx);
  assert.ok(output.includes("Notification test")); checks++;
  assert.equal(handlers.has("agent_end"), false); checks++;

  await policyChecks();
} finally {
  process.stdout.write = originalWrite;
  globalThis.setTimeout = originalTimeout;
  if (ttyDescriptor) Object.defineProperty(process.stdout, "isTTY", ttyDescriptor);
  else delete process.stdout.isTTY;
  if (originalTmux === undefined) delete process.env.TMUX;
  else process.env.TMUX = originalTmux;
  if (originalPane === undefined) delete process.env.TMUX_PANE;
  else process.env.TMUX_PANE = originalPane;
  if (originalRole === undefined) delete process.env.WORKMUX_TEAM_ROLE;
  else process.env.WORKMUX_TEAM_ROLE = originalRole;
  if (originalLaunch === undefined) delete process.env.WORKMUX_TEAM_LAUNCH_ID;
  else process.env.WORKMUX_TEAM_LAUNCH_ID = originalLaunch;
}
console.log(`PASS: ${checks} extension checks`);

async function policyChecks() {
  const modes = ["never", "blocked", "always", "auto"];
  const roles = ["lead", "teammate 1", "teammate 2"];
  const launch = "a".repeat(32);
  const pane = "%42";
  const metadata = (role) => {
    const panes = ["%40", "%41", "%43"];
    panes[roles.indexOf(role)] = pane;
    return JSON.stringify({ panes });
  };
  let role = "lead";
  let verified = false;
  let failTeam = false;
  let roleWait;
  const select = (membership) => {
    role = roles.includes(membership) ? membership : "lead";
    verified = roles.includes(membership);
    process.env.TMUX = "/tmp/notification test ,;$socket,1,0";
    process.env.TMUX_PANE = pane;
    if (membership === "ordinary") {
      delete process.env.WORKMUX_TEAM_ROLE;
      delete process.env.WORKMUX_TEAM_LAUNCH_ID;
    } else {
      process.env.WORKMUX_TEAM_ROLE = role;
      process.env.WORKMUX_TEAM_LAUNCH_ID = launch;
    }
  };
  const entry = (mode) => ({ type: "custom", customType: "workmux-notifications", data: { mode } });
  function runtime(initialBranch = []) {
    let branch = [...initialBranch];
    const handlers = new Map();
    const commands = new Map();
    const calls = [];
    const entries = [];
    const notices = [];
    const context = {
      ...ctx, hasUI: true,
      sessionManager: {
        getBranch: () => branch,
        getEntries: () => { throw new Error("must restore only the active branch"); },
      },
      ui: { notify: (message, level) => notices.push({ message, level }) },
    };
    extension({
      on: (name, handler) => handlers.set(name, handler),
      registerCommand: (name, command) => commands.set(name, command),
      getCommands: () => [], // Keep the unrelated reload transport inactive.
      appendEntry(customType, data) {
        const saved = { type: "custom", customType, data };
        entries.push(saved);
        branch.push(saved);
      },
      async exec(command, args, options) {
        calls.push({ command, args, options });
        if (command === "workmux") return { code: 0, stdout: "" };
        assert.equal(command, "tmux");
        if (args.includes("display-message")) {
          assert.equal(args.length, 7);
          assert.deepEqual(args.slice(0, 6), ["-S", "/tmp/notification test ,;$socket",
            "display-message", "-p", "-t", pane]);
          assert.deepEqual(options, { timeout: 1000, maxBuffer: 4096 });
          if (roleWait) await roleWait;
          if (failTeam) throw new Error("tmux disappeared");
          return { code: 0, stdout: verified
            ? `0\t${launch}\t${launch}:${process.pid}\t1\t${metadata(role)}\n` : "" };
        }
        return { code: 0, stdout: "" };
      },
    });
    return {
      calls, entries, notices, context,
      setBranch: (entries) => { branch = [...entries]; },
      fire: (name, event = {}, ctx = context) => handlers.get(name)(event, ctx),
      command: (args, ctx = context) => commands.get("workmux-notifications").handler(args, ctx),
      diagnostic: (ctx = context) => commands.get("workmux-notify-test").handler("", ctx),
      completions: (prefix) => commands.get("workmux-notifications").getArgumentCompletions(prefix),
    };
  }
  const state = (rt) => rt.calls.filter((call) => call.command === "workmux").at(-1)?.args[2];
  const queries = (rt) => rt.calls.filter((call) => call.command === "tmux");
  const desktop = (allowed, label) => {
    assert.equal(output.startsWith("\x07"), true, `${label}: native BEL is unconditional`);
    assert.equal(output.includes("]9;"), allowed, `${label}: OSC 9 policy`);
    assert.equal((output.match(/\x07/g) || []).length, allowed ? 2 : 1, `${label}: exact BEL count`);
    if (!allowed) assert.equal(output, "\x07", label);
  };
  const status = async (rt, configured, effective) => {
    const saved = rt.entries.length;
    output = "";
    await rt.command("");
    assert.equal(output, "", "status must not ring or emit desktop notifications");
    assert.equal(rt.entries.length, saved, "status must not persist a change");
    assert.match(rt.notices.at(-1).message, new RegExp(`\\b${effective}\\b`));
    assert.match(rt.notices.at(-1).message, configured === "auto" ? /auto/ : /session override/);
  };

  // Explicit modes are independent of role. Auto requires live verification, not just environment claims.
  for (const membership of ["ordinary", "claimed", ...roles]) {
    select(membership);
    for (const mode of modes) {
      const rt = runtime();
      await rt.command(mode);
      assert.deepEqual(rt.entries, [entry(mode)]);
      const effective = mode === "auto" ? verified ? "blocked" : "always" : mode;
      await status(rt, mode, effective);
      for (const outcome of ["completed", "aborted", "error"]) {
        await rt.fire("agent_start");
        output = "";
        await rt.fire("agent_before_settle", { outcome });
        assert.equal(output, "", "pre-settlement must not notify");
        await rt.fire("agent_settled");
        desktop(effective === "always" || effective === "blocked" && outcome === "error",
          `${membership}/${mode}/${outcome}`);
        assert.equal(state(rt), outcome === "completed" ? "finished" : "attention");
        checks++;
      }
      await rt.fire("agent_start");
      output = "";
      const beforePromptQueries = queries(rt).length;
      const prompt = rt.fire("ui_prompt_start", { title: "Approve?" });
      desktop(effective !== "never", `${membership}/${mode}/synchronous prompt`);
      assert.equal(queries(rt).length, beforePromptQueries, "blocking prompts must not wait for a role lookup");
      await prompt;
      assert.equal(state(rt), "attention");
      output = "";
      await rt.fire("ui_prompt_end");
      assert.equal(output, "");
      assert.equal(state(rt), "working");
      checks++;
      if (membership === "ordinary" || mode !== "auto") {
        assert.equal(queries(rt).length, 0, "no team probe is needed for an explicit policy or ordinary Pi");
      }
    }
  }

  select("ordinary");
  const rt = runtime();
  await status(rt, "auto", "always");
  assert.deepEqual((await rt.completions("")).map(({ value, label }) => [value, label]),
    modes.map((mode) => [mode, mode]));
  assert.deepEqual((await rt.completions("a")).map(({ value }) => value), ["always", "auto"]);
  assert.deepEqual((await rt.completions("bl")).map(({ value }) => value), ["blocked"]);
  assert.equal(await rt.completions("invalid"), null);
  for (const invalid of ["sometimes", "always never", "NEVER", "auto\0"]) {
    await rt.command(invalid);
    assert.match(rt.notices.at(-1).message, /never.*blocked.*always.*auto/);
    assert.equal(rt.entries.length, 0, "invalid arguments do not persist");
    await status(rt, "auto", "always");
  }
  await rt.command("\tblocked\n");
  assert.deepEqual(rt.entries, [entry("blocked")]);
  await status(rt, "blocked", "blocked");
  await rt.command("invalid");
  assert.deepEqual(rt.entries, [entry("blocked")]);
  await status(rt, "blocked", "blocked");
  checks++;

  const malformed = [
    { type: "custom", customType: "unrelated", data: { mode: "never" } },
    { type: "custom_message", customType: "workmux-notifications", data: { mode: "never" } },
    { type: "custom", customType: "workmux-notifications" },
    { type: "custom", customType: "workmux-notifications", data: null },
    { type: "custom", customType: "workmux-notifications", data: "never" },
    entry("invented"), entry(1),
  ];
  // Runtime replacement covers reload, fresh sessions, resume, fork, and an ephemeral session.
  for (const [reason, branch, configured, effective] of [
    ["reload", [entry("always"), entry("never"), ...malformed], "never", "never"],
    ["new", [], "auto", "always"],
    ["resume", [entry("never"), entry("blocked")], "blocked", "blocked"],
    ["fork", [entry("always")], "always", "always"],
    ["startup", malformed, "auto", "always"],
    ["startup", [entry("never"), entry("auto")], "auto", "always"],
  ]) {
    const restored = runtime(branch);
    await restored.fire("session_start", { reason });
    await status(restored, configured, effective);
    assert.equal(restored.entries.length, 0, "restoring state never appends entries");
    checks++;
  }
  rt.setBranch([entry("never"), entry("always"), ...malformed]);
  await rt.fire("session_tree");
  await status(rt, "always", "always");
  rt.setBranch([entry("never")]);
  await rt.fire("session_tree");
  await status(rt, "never", "never");
  rt.setBranch([]);
  await rt.fire("session_tree");
  await status(rt, "auto", "always");
  checks++;

  // The same policy gate applies outside tmux; only OSC wrapping/report targets differ.
  delete process.env.TMUX;
  delete process.env.TMUX_PANE;
  for (const mode of modes) {
    const direct = runtime();
    await direct.command(mode);
    for (const outcome of ["completed", "aborted", "error"]) {
      await direct.fire("agent_start");
      await direct.fire("agent_before_settle", { outcome });
      output = "";
      await direct.fire("agent_settled");
      desktop(mode === "always" || mode === "auto" || mode === "blocked" && outcome === "error",
        `direct/${mode}/${outcome}`);
      assert.equal(output.includes("\x1bPtmux;"), false);
      assert.equal(direct.calls.length, 0);
      checks++;
    }
  }

  // Preferences and diagnostic bypass must never weaken output/reporting mode and TTY guards.
  select("lead");
  for (const mode of modes) {
    const guarded = runtime();
    await guarded.command(mode);
    for (const runMode of ["rpc", "json", "print", "tui"]) {
      const context = { ...guarded.context, mode: runMode };
      if (runMode === "tui") Object.defineProperty(process.stdout, "isTTY", { value: false, configurable: true });
      const before = guarded.calls.length;
      output = "";
      await guarded.fire("agent_start", {}, context);
      await guarded.fire("ui_prompt_start", {}, context);
      await guarded.fire("ui_prompt_end", {}, context);
      for (const outcome of ["completed", "aborted", "error"]) {
        await guarded.fire("agent_before_settle", { outcome }, context);
        await guarded.fire("agent_settled", {}, context);
      }
      await guarded.fire("session_shutdown", {}, context);
      await guarded.diagnostic(context);
      assert.equal(output, "");
      assert.equal(guarded.calls.length, before);
      Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });
      checks++;
    }
    output = "";
    await guarded.diagnostic();
    desktop(true, `${mode}/diagnostic bypass`);
    assert.ok(output.includes("Notification test"));
    checks++;
  }

  // A slow role lookup must not delay the native bell or serialized state publication.
  select("teammate 2");
  const delayed = runtime();
  await delayed.fire("agent_start");
  let release;
  roleWait = new Promise((resolve) => { release = resolve; });
  output = "";
  const settlement = delayed.fire("agent_settled");
  assert.equal(output, "\x07", "ring BEL before waiting on tmux");
  await Promise.resolve();
  assert.equal(state(delayed), "finished", "publish final state before the role query completes");
  release();
  await settlement;
  desktop(false, "delayed verified auto");
  roleWait = undefined;

  // A later run's outcome must not rewrite an earlier notification still awaiting membership.
  select("claimed");
  const captured = runtime();
  await captured.fire("agent_start");
  let releaseCaptured;
  roleWait = new Promise((resolve) => { releaseCaptured = resolve; });
  output = "";
  const capturedSettlement = captured.fire("agent_settled");
  assert.equal(output, "\x07");
  await captured.fire("agent_before_settle", { outcome: "error" });
  assert.equal(state(captured), "finished", "the original outcome is published before the later mutation");
  releaseCaptured();
  await capturedSettlement;
  desktop(true, "unverified auto after overlapping outcome mutation");
  assert.ok(output.includes("Finished — ready for input"));
  assert.equal(output.includes("stopped with an error"), false);
  assert.deepEqual(captured.calls.filter((call) => call.command === "workmux").map((call) => call.args[2]),
    ["working", "finished"]);
  roleWait = undefined;
  checks++;

  failTeam = true;
  await delayed.fire("agent_start");
  output = "";
  await delayed.fire("agent_settled");
  desktop(true, "failed membership check restores ordinary auto notifications");
  failTeam = false;
  checks++;
}
