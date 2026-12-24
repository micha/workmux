// Explicit M2/M3 integration gate: node THIS_FILE INSTALLED_EXTENSION HOST_WORKMUX.
// Uses a private tmux server and a Node publisher in its real pane process session.
import assert from "node:assert/strict";
import { execFile, execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const script = fileURLToPath(import.meta.url);
const childMode = process.argv[2] === "--child";
const resource = resolve(process.argv[childMode ? 3 : 2]);
const launcher = process.argv[childMode ? 4 : 3];
assert.ok(launcher && isAbsolute(launcher), "pass the approved absolute M2 host workmux launcher");
const quote = (text) => `'${text.replace(/'/g, `'\\''`)}'`;
const pause = () => new Promise((resolve) => setTimeout(resolve, 10));

if (!childMode) {
  const directory = mkdtempSync(join(tmpdir(), "wmux-pi-publish-"));
  const socket = join(directory, "publisher ,;$ socket");
  const result = join(directory, "result.json");
  const environment = { ...process.env, HOME: directory, XDG_CONFIG_HOME: directory,
    XDG_RUNTIME_DIR: directory, ENV: "/dev/null", BASH_ENV: "/dev/null" };
  delete environment.TMUX;
  delete environment.TMUX_PANE;
  delete environment.WORKMUX_TEAM_ROLE;
  delete environment.WORKMUX_TEAM_LAUNCH_ID;
  const tmux = (...args) => execFileSync("tmux", ["-S", socket, ...args],
    { encoding: "utf8", timeout: 2500, env: environment, stdio: ["ignore", "pipe", "pipe"] });
  try {
    tmux("-f", "/dev/null", "new-session", "-dP", "-s", "publisher", "-F", "#{pane_id}",
      `exec ${[process.execPath, script, "--child", resource, launcher, result].map(quote).join(" ")}`);
    const deadline = Date.now() + 12_000;
    while (!existsSync(result)) {
      assert.ok(Date.now() < deadline, "private pane integration timed out");
      await pause();
    }
    const report = JSON.parse(readFileSync(result, "utf8"));
    assert.equal(report.error, undefined, report.error);
    assert.ok(report.checks >= 8);
    console.log(`PASS: ${report.checks} real publisher checks`);
  } finally {
    try { tmux("kill-server"); } catch { /* The final pane may already have exited. */ }
    rmSync(directory, { recursive: true, force: true });
  }
} else {
  const result = process.argv[5];
  function finish(value) {
    writeFileSync(result + ".tmp", JSON.stringify(value));
    renameSync(result + ".tmp", result);
  }
  const { default: extension } = await import(pathToFileURL(resource).href);
  const [socket] = process.env.TMUX.split(/,(?=[0-9]+,[0-9]+$)/);
  const pane = process.env.TMUX_PANE;
  const tmux = (...args) => execFileSync("tmux", ["-S", socket, ...args],
    { encoding: "utf8", timeout: 1500, stdio: ["ignore", "pipe", "pipe"] }).replace(/\n$/, "");
  const option = (name) => tmux("show-option", "-pqv", "-t", pane, name);
  const report = () => JSON.parse(option("@workmux-agent"));
  const owner = () => option("@workmux_agent_owner").split(":");
  const originalWrite = process.stdout.write;
  const originalTimeout = globalThis.setTimeout;
  const originalClearTimeout = globalThis.clearTimeout;
  const renewalTimers = new Set();
  const pending = new Set();
  const context = {
    mode: "tui", hasUI: true, cwd: dirname(result), isIdle: () => true,
    sessionManager: { getBranch: () => [{ type: "custom", customType: "workmux-notifications", data: { mode: "never" } }] },
    ui: { notify() {} },
  };
  let checks = 0;
  function runtime() {
    const handlers = new Map();
    const calls = [];
    const diagnostics = [];
    extension({
      on: (name, handler) => handlers.set(name, handler),
      registerCommand() {}, getCommands: () => [],
      events: { emit: (name, diagnostic) => {
        assert.equal(name, "workmux:diagnostic");
        diagnostics.push(diagnostic);
      } },
      exec(command, args, options) {
        calls.push({ command, args, options });
        const promise = new Promise((resolve) => {
          execFile(command === "workmux" ? launcher : command, args,
            { ...options, encoding: "utf8" }, (error, stdout, stderr) => resolve({
              code: typeof error?.code === "number" ? error.code : error ? 1 : 0,
              stdout, stderr, killed: error?.killed ?? false,
              truncated: error?.code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER",
            }));
        });
        pending.add(promise);
        void promise.finally(() => pending.delete(promise));
        return promise;
      },
    });
    return { calls, diagnostics,
      async fire(name, event = {}) {
        await handlers.get(name)(event, context);
        // Publication hooks intentionally return before their bounded subprocess.
        do {
          await Promise.all([...pending]);
          await new Promise((resolve) => setImmediate(resolve));
        } while (pending.size);
      },
    };
  }
  try {
    assert.equal(process.stdout.isTTY, true, "the actual publisher must run in a tmux PTY");
    process.stdout.write = () => true;
    globalThis.setTimeout = (callback, milliseconds, ...args) => {
      if (milliseconds !== 15_000) return originalTimeout(callback, milliseconds, ...args);
      const timer = { callback: () => callback(...args), unref() { return this; } };
      renewalTimers.add(timer);
      return timer;
    };
    globalThis.clearTimeout = (timer) => {
      if (!renewalTimers.delete(timer)) originalClearTimeout(timer);
    };
    const first = runtime();
    await first.fire("session_start", { reason: "startup" });
    assert.deepEqual([report().phase, report().settlement], ["idle", null]);
    assert.deepEqual(first.diagnostics.at(-1), { component: "publisher", result: "accepted", reason: "acknowledged" });
    checks++;
    await first.fire("agent_start");
    assert.equal(report().phase, "working");
    const sequence = BigInt(owner()[2]);
    assert.equal(renewalTimers.size, 1);
    const timer = [...renewalTimers][0];
    renewalTimers.delete(timer);
    timer.callback();
    await first.fire("turn_end");
    assert.ok(BigInt(owner()[2]) > sequence, "real host accepts a complete repeated-state renewal");
    assert.equal(report().phase, "working");
    checks++;
    await first.fire("ui_prompt_start", { title: "Private approval" });
    assert.equal(report().phase, "waiting");
    await first.fire("ui_prompt_end");
    assert.equal(report().phase, "working");
    checks++;
    await first.fire("agent_before_settle", { outcome: "error" });
    await first.fire("agent_settled");
    assert.deepEqual([report().phase, report().settlement], ["idle", "error"]);
    assert.equal(renewalTimers.size, 0);
    await first.fire("ui_prompt_end");
    assert.equal(report().settlement, "error");
    checks++;
    await first.fire("agent_start");
    await first.fire("agent_settled", { aborted: true });
    assert.deepEqual([report().phase, report().settlement], ["idle", "interrupted"]);
    checks++;
    const priorOwner = owner();
    const replacement = runtime();
    await replacement.fire("session_start", { reason: "reload" });
    await replacement.fire("agent_start");
    const replacementOwner = owner();
    assert.notEqual(replacementOwner[1], priorOwner[1]);
    assert.ok(BigInt(replacementOwner[0]) > BigInt(priorOwner[0]));
    await first.fire("session_shutdown", { reason: "reload" });
    assert.equal(report().phase, "working", "late predecessor shutdown cannot clear a newer owner");
    assert.deepEqual(owner(), replacementOwner);
    assert.deepEqual(first.diagnostics.at(-1), { component: "publisher", result: "failed", reason: "exit-code" });
    checks++;
    const settledReplacement = runtime();
    await settledReplacement.fire("session_start", { reason: "reload" });
    await settledReplacement.fire("agent_start");
    await settledReplacement.fire("agent_before_settle", { outcome: "completed" });
    await settledReplacement.fire("agent_settled");
    assert.deepEqual([report().phase, report().settlement], ["idle", "completed"]);
    const settledOwner = owner();
    // The predecessor may still renew until shutdown; its old token cannot mutate this owner.
    await replacement.fire("session_shutdown", { reason: "reload" });
    assert.deepEqual([report().phase, report().settlement], ["idle", "completed"],
      "late predecessor shutdown also preserves a newer settlement");
    assert.deepEqual(owner(), settledOwner);
    assert.deepEqual(replacement.diagnostics.at(-1), { component: "publisher", result: "failed", reason: "exit-code" });
    assert.equal(renewalTimers.size, 0);
    checks++;
    await settledReplacement.fire("session_shutdown", { reason: "quit" });
    assert.equal(option("@workmux-agent"), "");
    assert.equal(owner().at(-1), "1", "release preserves the host high-water mark");
    assert.ok([...first.calls, ...replacement.calls, ...settledReplacement.calls].filter((call) => call.command === "workmux")
      .every((call) => call.args.slice(2, 4).join(" ") === "agent publish"));
    checks++;
    finish({ checks });
  } catch (error) {
    finish({ error: error.stack ?? String(error) });
  } finally {
    process.stdout.write = originalWrite;
    globalThis.setTimeout = originalTimeout;
    globalThis.clearTimeout = originalClearTimeout;
  }
}
