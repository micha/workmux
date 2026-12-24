// Test the installed resource without a Pi session, model calls, or real terminal output.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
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
    if (command === "workmux") executing++;
    maxExecuting = Math.max(maxExecuting, executing);
    try {
      await Promise.resolve();
      if (failExec) throw new Error("workmux not installed");
      return { code: 0, stdout: command === "workmux" ? "accepted\n" : "", stderr: "", killed: false };
    } finally {
      if (command === "workmux") executing--;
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
  mode: "tui", hasUI: true, cwd: "/work/repos/example", isIdle: () => true,
  sessionManager: { getBranch: () => [] }, ui: { notify() {} },
};
const fire = async (name, event = {}, context = ctx) => {
  await handlers.get(name)(event, context);
  await flushNotifications();
};
const publications = () => calls.filter((call) => call.command === "workmux");
const state = () => publications().at(-1)?.args[4];
// Prompt notifications are deliberately fire-and-forget; drain their short mock lookup.
const flushNotifications = () => new Promise((resolve) => setImmediate(resolve));
const wrapped = (payload) => `\x07\x1bPtmux;\x1b\x1b]9;${payload}\x07\x1b\\`;

try {
  process.stdout.write = (chunk) => { output += chunk; return true; };
  Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });
  delete process.env.TMUX;
  delete process.env.WORKMUX_TEAM_ROLE;
  delete process.env.WORKMUX_TEAM_LAUNCH_ID;
  await fire("agent_start");
  await fire("agent_settled");
  assert.equal(output, "\x07\x1b]9;✓ Pi (example)\x07");
  assert.equal(calls.length, 0); checks++;

  output = "";
  process.env.TMUX = "/tmp/test,1,0";
  process.env.TMUX_PANE = "%42";
  await fire("session_start", { reason: "startup" });
  await fire("ui_prompt_start", { title: "Approve deployment?" });
  assert.equal(output, wrapped("⚠ Pi (example) — Approve deployment?")); checks++;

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
  await fire("session_start", { reason: "startup" });

  for (const [outcome, expected, expectedState] of [["error", "⚠ Pi (example) — Error", "error"],
                                                  ["aborted", "⚠ Pi (example) — Interrupted", "interrupted"],
                                                  ["completed", "✓ Pi (example)", "completed"]]) {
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
  assert.equal(output, wrapped("✓ Pi (example)"));
  assert.equal(state(), "completed"); checks++;

  await fire("session_start");
  assert.equal(state(), "idle");
  await fire("session_start", {}, { ...ctx, isIdle: () => false });
  assert.equal(state(), "working"); checks++;

  const start = publications().length;
  maxExecuting = executing;
  // Overlapping boundaries coalesce obsolete pending reports, not lifecycle notifications.
  const pending = [fire("agent_start"), fire("ui_prompt_start", { title: "Question" }),
                   fire("ui_prompt_end"), fire("agent_settled")];
  await Promise.all(pending);
  const overlapping = publications().slice(start);
  assert.equal(overlapping.at(-1).args[4], "completed");
  assert.ok(overlapping.length <= 2, "one in-flight publication and only the newest pending value");
  assert.equal(maxExecuting, 1);
  for (const call of overlapping) {
    assert.equal(call.command, "workmux");
    assert.deepEqual(call.args.slice(0, 4), ["--socket", "/tmp/test", "agent", "publish"]);
    assert.equal(call.args[call.args.indexOf("--pane") + 1], "%42");
    assert.equal(call.args[call.args.indexOf("--server-pid") + 1], "1");
    assert.equal(call.args[call.args.indexOf("--pid") + 1], String(process.pid));
    assert.equal(call.args.includes("--root"), false);
    assert.equal(call.options.timeout, 2000);
  }
  checks++;

  const beforeMenu = publications().length;
  await fire("ui_prompt_start", { title: "Manual menu while idle" });
  await fire("ui_prompt_end");
  assert.equal(publications().length, beforeMenu); checks++;

  failExec = true;
  await fire("agent_start"); // Missing executable must not break the run.
  failExec = false;
  await fire("agent_settled");
  assert.equal(state(), "completed"); checks++;

  await fire("session_shutdown");
  assert.equal(state(), "exit"); checks++;
  delete process.env.TMUX_PANE;
  const beforeNoPane = calls.length;
  await fire("agent_start");
  await fire("agent_settled");
  assert.equal(calls.length, beforeNoPane); checks++;

  await fire("session_start", { reason: "startup" });
  output = "";
  globalThis.setTimeout = (callback, milliseconds) => {
    assert.equal(milliseconds, 3000);
    queueMicrotask(callback);
  };
  await commands.get("workmux-notify-test").handler("", ctx);
  assert.ok(output.includes("Notification test")); checks++;
  assert.equal(handlers.has("agent_end"), false); checks++;
  globalThis.setTimeout = originalTimeout;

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
  let location = ["dml", "2", "2", "Process title", "∴teammate 1", "task window"];
  let displayResult;
  let rawDisplay;
  const locationText = "dml ✦ 2.2:∴teammate 1";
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
    const diagnostics = [];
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
      events: { emit: (name, diagnostic) => {
        assert.equal(name, "workmux:diagnostic");
        diagnostics.push(diagnostic);
      } },
      appendEntry(customType, data) {
        const saved = { type: "custom", customType, data };
        entries.push(saved);
        branch.push(saved);
      },
      async exec(command, args, options) {
        calls.push({ command, args, options });
        if (command === "workmux") return { code: 0, stdout: "accepted\n" };
        assert.equal(command, "tmux");
        if (args.includes("display-message")) {
          assert.equal(args.length, 7);
          assert.deepEqual(args.slice(0, 6), ["-S", "/tmp/notification test ,;$socket",
            "display-message", "-p", "-t", pane]);
          assert.deepEqual(options, { timeout: 1000, maxBuffer: 4096 });
          const format = args[6];
          const needsLocation = format.includes("session_name");
          const needsTeam = format.includes("@workmux_team_expected_launch");
          assert.ok(needsLocation || needsTeam, "display lookup must have a purpose");
          if (needsLocation) {
            for (const field of ["session_name", "pane_title", "window_name"]) {
              assert.ok(format.includes(`#{s/[\t\r\n]/ /:${field}}`), `${field}: sanitize real delimiters in tmux`);
            }
            assert.ok(format.includes("#{s/[\t\r\n]/ /;T:pane-border-format}"), "expand and sanitize border text in tmux");
            assert.ok(format.includes("pane-border-status") && format.includes("pane_floating_flag"),
              "only visible border text contributes to the label");
          }
          if (roleWait) await roleWait;
          if (failTeam) throw new Error("tmux disappeared");
          const fields = [
            ...(needsLocation ? location : []),
            ...(needsTeam ? verified
              ? ["0", launch, `${launch}:${process.pid}`, "1", metadata(role)]
              : ["0", "", "", "0", ""] : []),
          ];
          return { code: 0, stdout: rawDisplay ?? fields.join("\t") + "\n", ...displayResult };
        }
        return { code: 0, stdout: "" };
      },
    });
    // Pi always starts a runtime before delivering lifecycle activity.
    void handlers.get("session_start")({ reason: "startup" }, context);
    return {
      calls, entries, notices, diagnostics, context,
      setBranch: (entries) => { branch = [...entries]; },
      raw: (name, event = {}, ctx = context) => handlers.get(name)(event, ctx),
      fire: async (name, event = {}, ctx = context) => {
        await handlers.get(name)(event, ctx);
        await flushNotifications();
      },
      command: async (args, ctx = context) => {
        await commands.get("workmux-notifications").handler(args, ctx);
        await flushNotifications();
      },
      diagnostic: (ctx = context) => commands.get("workmux-notify-test").handler("", ctx),
      completions: (prefix) => commands.get("workmux-notifications").getArgumentCompletions(prefix),
    };
  }
  const state = (rt) => rt.calls.filter((call) => call.command === "workmux").at(-1)?.args[4];
  const queries = (rt) => rt.calls.filter((call) => call.command === "tmux" && call.args[2] === "display-message");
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

  // Exercise the shared lifecycle examples through Pi itself; snapshots do not trigger policy.
  const cases = JSON.parse(readFileSync(new URL("./fixtures/activity/cases.json", import.meta.url), "utf8"));
  for (const fixture of cases.filter((fixture) => fixture.notification !== null)) {
    const expected = fixture.notification;
    select(expected.team ? "lead" : "ordinary");
    const lifecycle = runtime();
    await lifecycle.command(expected.mode);
    if (fixture.name !== "idle-selector") await lifecycle.fire("agent_start");
    if (expected.event !== "prompt" && expected.event !== "interrupted") {
      await lifecycle.fire("agent_before_settle", { outcome: expected.event });
    }
    const capture = process.stdout.write;
    if (expected.desktop === "failed") {
      process.stdout.write = (chunk, ...args) => {
        if (String(chunk).includes("]9;")) throw new Error("synthetic OSC write failure");
        return capture(chunk, ...args);
      };
    }
    output = "";
    const before = lifecycle.diagnostics.length;
    try {
      const event = expected.event === "prompt"
        ? lifecycle.raw("ui_prompt_start", { title: "Synthetic fixture prompt" })
        : lifecycle.raw("agent_settled", { aborted: expected.event === "interrupted" });
      assert.equal(output, expected.bell ? "\x07" : "", `${fixture.name}: native bell precedes async work`);
      await event;
      await flushNotifications();
      const decisions = lifecycle.diagnostics.slice(before).filter((entry) => entry.component === "notification");
      assert.equal(decisions.at(-1)?.result, expected.desktop, `${fixture.name}: actual notification result`);
      assert.deepEqual(decisions.map((entry) => entry.result), expected.desktop === "failed"
        ? ["attempted", "failed"] : [expected.desktop], fixture.name);
      if (expected.desktop === "suppressed") assert.equal(output, "\x07", fixture.name);
      if (expected.desktop === "attempted") assert.equal(output.includes("]9;"), true, fixture.name);
    } finally {
      process.stdout.write = capture;
      await lifecycle.fire("session_shutdown", { reason: "quit" });
    }
    checks++;
  }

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
        const beforeOutcomeQueries = queries(rt).length;
        await rt.fire("agent_start");
        output = "";
        await rt.fire("agent_before_settle", { outcome });
        assert.equal(output, "", "pre-settlement must not notify");
        await rt.fire("agent_settled");
        const allowed = effective === "always" || effective === "blocked" && outcome === "error";
        desktop(allowed, `${membership}/${mode}/${outcome}`);
        if (allowed) assert.equal(output, wrapped(outcome === "completed" ? `✓ ${locationText}`
          : `⚠ ${locationText} — ${outcome === "error" ? "Error" : "Interrupted"}`));
        assert.equal(queries(rt).length - beforeOutcomeQueries,
          allowed || mode === "auto" && outcome !== "error" ? 1 : 0,
          "one combined lookup at most; suppressed explicit outcomes do not query tmux");
        assert.equal(state(rt), outcome === "aborted" ? "interrupted" : outcome);
        checks++;
      }
      await rt.fire("agent_start");
      output = "";
      const beforePromptQueries = queries(rt).length;
      const prompt = rt.fire("ui_prompt_start", { title: "Approve?" });
      assert.equal(output, "\x07", "prompt bell is synchronous even when location is asynchronous");
      await prompt;
      await flushNotifications();
      desktop(effective !== "never", `${membership}/${mode}/prompt`);
      if (effective !== "never") assert.equal(output, wrapped(`⚠ ${locationText} — Approve?`));
      assert.equal(queries(rt).length - beforePromptQueries, effective !== "never" ? 1 : 0,
        "a prompt uses one location-only lookup, with none under never");
      assert.equal(state(rt), "waiting");
      output = "";
      await rt.fire("ui_prompt_end");
      assert.equal(output, "");
      assert.equal(state(rt), "working");
      checks++;
      if (membership === "ordinary" || mode !== "auto") {
        assert.ok(queries(rt).every((call) => !call.args[6].includes("@workmux_team_expected_launch")),
          "no team probe is needed for an explicit policy or ordinary Pi");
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

  // Real Pi aborts skip agent_before_settle. event.aborted overrides a retained outcome.
  for (const membership of ["ordinary", "claimed", ...roles]) {
    select(membership);
    for (const mode of modes) {
      const aborted = runtime();
      await aborted.command(mode);
      await aborted.fire("agent_start");
      output = "";
      await aborted.fire("agent_settled", { aborted: true });
      const allowed = mode === "always" || mode === "auto" && !verified;
      desktop(allowed, `${membership}/${mode}/native aborted settlement`);
      if (allowed) assert.equal(output, wrapped(`⚠ ${locationText} — Interrupted`));
      assert.equal(state(aborted), "interrupted");
      checks++;
    }
  }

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
      const allowed = mode === "always" || mode === "auto" || mode === "blocked" && outcome === "error";
      desktop(allowed, `direct/${mode}/${outcome}`);
      if (allowed) assert.equal(output, `\x07\x1b]9;${outcome === "completed" ? "✓ Pi (example)"
        : `⚠ Pi (example) — ${outcome === "error" ? "Error" : "Interrupted"}`}\x07`);
      assert.equal(output.includes("\x1bPtmux;"), false);
      assert.equal(direct.calls.length, 0);
      checks++;
    }
  }

  const root = runtime();
  output = "";
  await root.fire("agent_settled", {}, { ...root.context, cwd: "/" });
  assert.equal(output, "\x07\x1b]9;✓ Pi (/)\x07", "empty basename uses cwd itself");
  checks++;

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
    await guarded.fire("session_start", { reason: "startup" });
    output = "";
    const beforeDiagnostic = queries(guarded).length;
    await guarded.diagnostic();
    desktop(true, `${mode}/diagnostic bypass`);
    assert.equal(output, wrapped(`${locationText} — Notification test`));
    assert.equal(queries(guarded).length - beforeDiagnostic, 1);
    assert.equal(queries(guarded).at(-1).args[6].includes("@workmux_team_expected_launch"), false,
      "diagnostic bypass never needs team policy");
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
  assert.equal(state(delayed), "completed", "publish final state before the role query completes");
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
  assert.equal(state(captured), "completed", "the original outcome is published before the later mutation");
  releaseCaptured();
  await capturedSettlement;
  desktop(true, "unverified auto after overlapping outcome mutation");
  assert.equal(output, wrapped(`✓ ${locationText}`));
  assert.equal(output.includes("Error"), false);
  assert.deepEqual(captured.calls.filter((call) => call.command === "workmux").map((call) => call.args[4]),
    ["idle", "working", "completed"]);
  roleWait = undefined;
  checks++;

  failTeam = true;
  await delayed.fire("agent_start");
  output = "";
  await delayed.fire("agent_settled");
  desktop(true, "failed membership check restores ordinary auto notifications");
  failTeam = false;
  checks++;

  // Location is a live tmux display identity, not cwd, Pi's session name, or the role environment.
  select("ordinary");
  const located = runtime();
  await located.command("always");
  for (const [session, title, border, window, expected] of [
    ["dml", "Process title", "#[fg=blue]∴teammate 1#[default]", "task", "dml ✦ 2.2:∴teammate 1"],
    ["dml", "Real title", '2#[default] "Real title"', "task", "dml ✦ 2.2:Real title"],
    ["dml", "Real title", '#[reverse]2#[default] "Real title"', "task", "dml ✦ 2.2:Real title"],
    ["dml", "Real title", '2#[default] "Real title"#[align=right]#[range=control|2]X#[norange]', "task", "dml ✦ 2.2:Real title"],
    ["dml", "Real title", '#[reverse]2#[default] "Real title"#[align=right]#[range=control|2]X', "task", "dml ✦ 2.2:Real title"],
    ["dml", "  trimmed title  ", "", "task", "dml ✦ 2.2:trimmed title"],
    ["dml", "", "#[fg=red]  #[default]", "  window fallback  ", "dml ✦ 2.2:window fallback"],
    ["dml", "\x00\x07\x9f", "#[fg=red]\x1b#[default]", " window fallback ", "dml ✦ 2.2:window fallback"],
    ["dml", "ignored", "#[fg=red]##[literal] ##hash#[default]", "task", "dml ✦ 2.2:#[literal] #hash"],
    [" d\x1bml\x00 ", "ignored", " label\x07\x9f  text ", "task", "d ml ✦ 2.2:label text"],
    ["dml", "", "", "", "dml ✦ 2.2"],
    ["", "", "", "", "2.2"],
    ["", "title", "", "", "2.2:title"],
  ]) {
    location = [session, "2", "2", title, border, window];
    output = "";
    await located.fire("agent_settled");
    assert.equal(output, wrapped(`✓ ${expected}`), `pane label: ${JSON.stringify([title, border, window])}`);
    checks++;
  }

  location = ["dml", "2", "2", "Process title", "∴teammate 1", "task window"];
  for (const [title, expected] of [
    [undefined, "Input needed"], ["", "Input needed"], [" \t\r\n\x00\x07\x1b\x7f\x9f ", "Input needed"],
    ["  Approve\n\t deployment?  ", "Approve deployment?"],
    ["Do\x1b]9;not inject\x07\x9b this", "Do ]9;not inject this"],
  ]) {
    output = "";
    await located.fire("ui_prompt_start", { title });
    await flushNotifications();
    assert.equal(output, wrapped(`⚠ ${locationText} — ${expected}`));
    assert.equal((output.match(/\x1b/g) ?? []).length, 4, "no injected escapes");
    await located.fire("ui_prompt_end");
    checks++;
  }

  // Bounded payloads are sanitized after composition, including long locations/cwd and titles.
  for (const longField of ["session", "border", "prompt", "cwd"]) {
    location = [longField === "session" ? "s".repeat(400) : "dml", "2", "2", "title",
      longField === "border" ? "b".repeat(400) : "label", "window"];
    const context = { ...located.context, cwd: longField === "cwd" ? `/work/${"c".repeat(400)}` : ctx.cwd };
    if (longField === "cwd") delete process.env.TMUX;
    output = "";
    if (longField === "prompt") {
      await located.fire("ui_prompt_start", { title: "p".repeat(400) }, context);
      await flushNotifications();
    } else await located.fire("agent_settled", {}, context);
    const payload = /\x1b(?:\x1b)?\]9;([^\x07]*)\x07/.exec(output)?.[1];
    assert.ok(payload, "OSC has a text payload");
    assert.equal(payload.length, 240, `final ${longField} payload is capped`);
    assert.doesNotMatch(payload, /[\x00-\x1f\x7f-\x9f]/);
    process.env.TMUX = "/tmp/notification test ,;$socket,1,0";
    checks++;
  }

  location = ["dml", "2", "2", "Process title", "∴teammate 1", "task window"];
  const goodRow = location.join("\t") + "\n";
  for (const [name, result, raw, throws] of [
    ["nonzero", { code: 1 }, goodRow, false],
    ["timed out", { code: 143, killed: true }, goodRow, false],
    ["killed success", { killed: true }, goodRow, false],
    ["truncated success", { truncated: true }, goodRow, false],
    ["missing executable", undefined, undefined, true],
    ["empty", undefined, "", false],
    ["too few fields", undefined, "dml\t2\t2", false],
    ["extra fields", undefined, goodRow.trimEnd() + "\textra\n", false],
    ["extra row", undefined, goodRow + goodRow, false],
    ["embedded LF", undefined, goodRow.replace("dml", "d\nml"), false],
    ["embedded CR", undefined, goodRow.replace("dml", "d\rml"), false],
    ["bad window index", undefined, goodRow.replace("\t2\t", "\tbad\t"), false],
    ["bad pane index", undefined, ["dml", "2", "-1", "title", "label", "window"].join("\t"), false],
    ["missing index", undefined, ["dml", "", "2", "title", "label", "window"].join("\t"), false],
  ]) {
    displayResult = result;
    rawDisplay = raw;
    failTeam = throws;
    output = "";
    await located.fire("agent_settled");
    assert.equal(output, wrapped("✓ Pi (example)"), `${name}: fallback is best-effort`);
    assert.equal(state(located), "completed", `${name}: reports still work`);
    checks++;
  }
  displayResult = undefined;
  rawDisplay = undefined;
  failTeam = false;

  // Malformed location fields invalidate a combined snapshot even if its team suffix is valid.
  select("lead");
  const malformedCombined = runtime();
  rawDisplay = ["dml", "bad", "2", "title", "label", "window", "0", launch,
    `${launch}:${process.pid}`, "1", metadata(role)].join("\t") + "\n";
  output = "";
  await malformedCombined.fire("agent_settled");
  assert.equal(output, wrapped("✓ Pi (example)"), "invalid combined row must not authorize notification suppression");
  assert.equal(queries(malformedCombined).length, 1);
  assert.equal(state(malformedCombined), "completed");
  rawDisplay = undefined;
  select("ordinary");
  checks++;

  // Only a valid interactive pane target authorizes the bounded display lookup.
  for (const [tmux, pane, hasUI] of [
    [undefined, "%42", true], ["relative,1,0", "%42", true],
    ["/tmp/sock,1", "%42", true], ["/tmp/sock,1,0\n", "%42", true],
    ["/tmp/sock,1,0", undefined, true], ["/tmp/sock,1,0", "%42\n", true],
    ["/tmp/sock,1,0", "42", true], ["/tmp/sock,1,0", "%42", false],
  ]) {
    if (tmux === undefined) delete process.env.TMUX;
    else process.env.TMUX = tmux;
    if (pane === undefined) delete process.env.TMUX_PANE;
    else process.env.TMUX_PANE = pane;
    const before = queries(located).length;
    output = "";
    await located.fire("agent_settled", {}, { ...located.context, hasUI });
    assert.equal(output, !hasUI ? "" : tmux ? wrapped("✓ Pi (example)") : "\x07\x1b]9;✓ Pi (example)\x07");
    assert.equal(queries(located).length, before, "invalid target never spawns a display query");
    checks++;
  }

  // Prompts do not return/await the OSC promise. They report attention immediately,
  // handle lookup rejection, and recheck mode/TTY before writing delayed bytes.
  select("ordinary");
  for (const guard of ["none", "mode", "tty", "failure", "shutdown", "reload"]) {
    const pendingPrompt = runtime();
    await pendingPrompt.command("always");
    await pendingPrompt.fire("agent_start");
    let releasePrompt;
    roleWait = new Promise((resolve) => { releasePrompt = resolve; });
    let returned = false;
    output = "";
    const prompt = Promise.resolve(pendingPrompt.raw("ui_prompt_start", { title: "Review?" }))
      .then(() => { returned = true; });
    assert.equal(output, "\x07", "a slow display query never delays native BEL");
    await flushNotifications();
    assert.equal(returned, true, "prompt handler finishes while location lookup is pending");
    assert.equal(state(pendingPrompt), "waiting", "waiting is published before lookup resolves");
    if (guard === "mode") pendingPrompt.context.mode = "rpc";
    if (guard === "tty") Object.defineProperty(process.stdout, "isTTY", { value: false, configurable: true });
    if (guard === "failure") failTeam = true;
    if (guard === "shutdown") await pendingPrompt.fire("session_shutdown", { reason: "quit" });
    if (guard === "reload") await pendingPrompt.fire("session_start", { reason: "reload" });
    const beforeResolution = pendingPrompt.diagnostics.length;
    releasePrompt();
    await prompt;
    await flushNotifications();
    assert.equal(output, guard === "none" ? wrapped(`⚠ ${locationText} — Review?`)
      : guard === "failure" ? wrapped("⚠ Pi (example) — Review?") : "\x07");
    if (guard === "shutdown" || guard === "reload") {
      assert.equal(pendingPrompt.diagnostics.length, beforeResolution, "obsolete notification work produces no late diagnostic");
    }
    roleWait = undefined;
    failTeam = false;
    Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });
    checks++;
  }
}
