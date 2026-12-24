/**
 * Pi sidebar state and OSC 9 desktop notifications, including over SSH and tmux.
 * Installed by `workmux pi install`; removed by `workmux pi uninstall`.
 * Desktop notifications require `allow-passthrough on` (or `all`) in tmux.
 * Reload with /reload. Run /workmux-notify-test and switch away from your terminal.
 */
import { createHash, randomBytes } from "node:crypto";
import { accessSync, constants, lstatSync, statSync } from "node:fs";
import { basename, delimiter, isAbsolute, join, resolve } from "node:path";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";

// Never allow titles/paths supplied by tools to inject terminal controls.
function clean(text: string): string {
  return text.replace(/[\x00-\x1f\x7f-\x9f]/g, " ").replace(/\s+/g, " ").trim().slice(0, 240);
}

type Diagnostic = (component: "publisher" | "notification",
  result: "accepted" | "suppressed" | "attempted" | "failed", reason: string) => void;
const interactive = (ctx: ExtensionContext) => ctx.mode === "tui" && ctx.hasUI && process.stdout.isTTY;

function emitDesktop(ctx: ExtensionContext, message: string, diagnose: Diagnostic,
                     current: () => boolean, diagnostic: boolean): void {
  // A lookup may finish after shutdown, runtime replacement or loss of the TUI.
  if (!current()) return;
  if (!interactive(ctx)) {
    diagnose("notification", "suppressed", "inactive");
    return;
  }
  const status = (result: "attempted" | "failed") => {
    diagnose("notification", result, "write");
    if (diagnostic && current() && interactive(ctx)) {
      try {
        ctx.ui.notify(result === "attempted" ? "Desktop notification: attempted; display unconfirmed"
          : "Desktop notification: failed", result === "attempted" ? "info" : "warning");
      } catch { /* Diagnostic UI must not interrupt lifecycle publication. */ }
    }
  };
  const osc = `\x1b]9;${clean(message)}\x07`;
  status("attempted");
  try {
    process.stdout.write(process.env.TMUX
      ? `\x1bPtmux;${osc.replace(/\x1b/g, "\x1b\x1b")}\x1b\\`
      : osc, (error) => { if (error && current()) status("failed"); });
  } catch { status("failed"); }
}

type TmuxTarget = { pane: string; socket: string; serverPid: string };
function interactiveTmuxTarget(ctx: ExtensionContext): TmuxTarget | undefined {
  if (ctx.mode !== "tui" || !ctx.hasUI || !process.stdout.isTTY) return;
  const tmux = process.env.TMUX ?? "";
  const pane = process.env.TMUX_PANE;
  const match = /^(\/.+),([1-9][0-9]*),[0-9]+$/.exec(tmux);
  if (!match || match[0] !== tmux || !pane || /^%[0-9]+$/.exec(pane)?.[0] !== pane) return;
  return { pane, socket: match[1], serverPid: match[2] };
}

type PublishValue = "idle" | "working" | "waiting" | "completed" | "error" | "interrupted" | "exit";
type Publication = { value: PublishValue; sequence: string };
type Publisher = {
  target: TmuxTarget;
  ctx: ExtensionContext;
  instance: string;
  epoch: string;
  sequence: bigint;
  value: PublishValue;
  pending?: Publication;
  running?: Promise<void>;
  abort?: AbortController;
  timer?: ReturnType<typeof setTimeout>;
  closing?: Promise<void>;
  stopped: boolean;
  expired?: boolean;
};

function setupPublisher(pi: ExtensionAPI, diagnose: Diagnostic) {
  let publisher: Publisher | undefined;

  function drain(owner: Publisher): void {
    if (owner.running || !owner.pending) return;
    owner.running = (async () => {
      while (owner.pending) {
        const { value, sequence } = owner.pending;
        owner.pending = undefined;
        const { socket, pane, serverPid } = owner.target;
        const abort = new AbortController();
        owner.abort = abort;
        try {
          const result = await pi.exec("workmux", ["--socket", socket, "agent", "publish", value,
            "--pane", pane, "--server-pid", serverPid, "--pid", String(process.pid),
            "--instance", owner.instance, "--epoch", owner.epoch, "--seq", sequence],
          { timeout: 2000, maxBuffer: 4096, signal: abort.signal });
          const reason = result.killed ? "killed" : result.truncated ? "truncated"
            : result.code !== 0 ? "exit-code" : result.stdout !== "accepted\n" ? "acknowledgment" : undefined;
          if (!owner.stopped || value === "exit" && !owner.expired) {
            diagnose("publisher", reason ? "failed" : "accepted", reason ?? "acknowledged");
          }
        } catch {
          if (!owner.stopped || value === "exit" && !owner.expired) diagnose("publisher", "failed", "execution");
        } finally { owner.abort = undefined; }
      }
    })().finally(() => {
      owner.running = undefined;
      // A boundary can enqueue after the loop ends but before this continuation.
      if (owner.pending) drain(owner);
    });
  }

  function enqueue(owner: Publisher, value: PublishValue): void {
    owner.pending = { value, sequence: String(++owner.sequence) };
    drain(owner);
  }

  function cancelTimer(owner: Publisher): void {
    if (owner.timer !== undefined) clearTimeout(owner.timer);
    owner.timer = undefined;
  }

  function renew(owner: Publisher): void {
    cancelTimer(owner);
    if (owner.stopped || owner.value !== "working" && owner.value !== "waiting" || !interactive(owner.ctx)) return;
    owner.timer = setTimeout(() => {
      owner.timer = undefined;
      if (owner.stopped || !interactive(owner.ctx)) return;
      enqueue(owner, owner.value);
      renew(owner);
    }, 15_000);
    owner.timer.unref?.();
  }

  function stopOwner(owner: Publisher, release: boolean): Promise<void> {
    if (owner.closing) return owner.closing;
    owner.stopped = true;
    cancelTimer(owner);
    owner.pending = undefined;
    owner.abort?.abort();
    if (release) enqueue(owner, "exit");
    // Pi's exec may spend five seconds reaping a SIGTERM-ignoring child after
    // its request timeout. Never hold reload/shutdown for that cleanup grace.
    let deadline: ReturnType<typeof setTimeout>;
    const cleanup = async () => { while (owner.running) await owner.running; };
    const timeout = new Promise<void>((resolve) => {
      deadline = setTimeout(() => {
        owner.expired = true;
        owner.pending = undefined;
        owner.abort?.abort();
        resolve();
      }, 2000);
    });
    owner.closing = Promise.race([cleanup(), timeout]).finally(() => clearTimeout(deadline));
    return owner.closing;
  }

  return {
    start(ctx: ExtensionContext): void {
      const target = interactiveTmuxTarget(ctx);
      // Capture the ordering token before registration, reload or any other
      // asynchronous startup work. Never re-stamp a delayed claim.
      const next: Publisher | undefined = target ? { target, ctx, instance: randomBytes(16).toString("hex"),
        epoch: String(process.hrtime.bigint()), sequence: 0n, value: "idle", stopped: false } : undefined;
      const previous = publisher;
      publisher = next;
      if (previous) void stopOwner(previous, interactive(previous.ctx));
    },
    report(ctx: ExtensionContext, value: Exclude<PublishValue, "exit">): void {
      const owner = publisher;
      if (!owner || owner.stopped || !interactive(ctx)) return;
      owner.ctx = ctx;
      owner.value = value;
      enqueue(owner, value);
      renew(owner);
    },
    stop(ctx: ExtensionContext): Promise<void> {
      return publisher ? stopOwner(publisher, interactive(ctx)) : Promise.resolve();
    },
  };
}

const equals = (option: string, expected: string) => `#{==:#{${option}},${expected}}`;
const expectedLaunchOption = "@workmux_team_expected_launch";
const teamRegistrationOption = "@workmux_team_registration";
const teamContextOption = "@workmux_team_context";
const teamRoles = ["lead", "teammate 1", "teammate 2"] as const;
type TeamRole = typeof teamRoles[number];
// `workmux pi install` embeds the reviewed Markdown here before checksumming.
const teamPrompts: Partial<Record<TeamRole | "shared", string>> = /* workmux:team-prompts */ {};

function teamLaunchId(): string | undefined {
  const launch = process.env.WORKMUX_TEAM_LAUNCH_ID;
  if (launch && /^[0-9a-f]{32}$/.exec(launch)?.[0] === launch) return launch;
}

type TeamClaim = { role: TeamRole; launch: string };

function teamClaim(): TeamClaim | undefined {
  const role = teamRoles.find((candidate) => candidate === process.env.WORKMUX_TEAM_ROLE);
  const launch = teamLaunchId();
  if (role && launch) return { role, launch };
}

const paneBorderVisible = "#{?#{m:*-floating,#{pane-border-status}},#{pane_floating_flag},#{!=:#{pane-border-status},off}}";
// Real tab/CR/LF characters in every free-text substitution protect the row's
// field boundaries. T expands the border in pane context without running #() jobs.
const locationFields = ["#{s/[\t\r\n]/ /:session_name}", "#{window_index}", "#{pane_index}",
  "#{s/[\t\r\n]/ /:pane_title}", `#{?${paneBorderVisible},#{s/[\t\r\n]/ /;T:pane-border-format},}`,
  "#{s/[\t\r\n]/ /:window_name}"];

function paneLabel(index: string, title: string, border: string, window: string): string {
  // Match core._agent_title(): the stock border repeats the pane index/title
  // and may append mouse controls. Doubled hashes escape literal style markers.
  const stock = `${index}#[default] "${title}"`;
  const base = border.trim().replace(/^#\[reverse\]/, "");
  const plain = base === stock || base.startsWith(`${stock}#[align=right]#[range=control|`)
    ? title : border.replace(/##|#\[[^\]]*\]/g, (match) => match === "##" ? "#" : "");
  return clean(plain) || clean(title) || clean(window);
}

async function paneSnapshot(pi: ExtensionAPI, target: { pane: string; socket: string },
                            location: boolean, claim?: TeamClaim): Promise<{ location?: string; role?: TeamRole }> {
  const { socket, pane } = target;
  const fields = location ? [...locationFields] : [];
  if (claim) fields.push("#{pane_dead}", `#{${expectedLaunchOption}}`, `#{${teamRegistrationOption}}`,
    `#{m:*${claim.launch}*,#{pane_start_command}}`, "#{@workmux-team}");
  const snapshot: { location?: string; role?: TeamRole } = {};
  try {
    const result = await pi.exec("tmux", ["-S", socket, "display-message", "-p", "-t", pane, fields.join("\t")],
      { timeout: 1000, maxBuffer: 4096 });
    if (result.code !== 0 || result.killed || result.truncated) return snapshot;
    const row = result.stdout.replace(/\n$/, "");
    const values = row.split("\t");
    if (values.length !== fields.length || /[\r\n]/.test(row)) return snapshot;
    if (location) {
      const [session, windowIndex, paneIndex, title, border, window] = values.splice(0, locationFields.length);
      if (!/^[0-9]+$/.test(windowIndex) || !/^[0-9]+$/.test(paneIndex)) return snapshot;
      const label = paneLabel(paneIndex, title, border, window);
      const name = clean(session);
      snapshot.location = `${name ? `${name} ✦ ` : ""}${windowIndex}.${paneIndex}${label ? `:${label}` : ""}`;
    }
    if (claim) {
      // Recheck live pane IDs and registration: startup environment alone is
      // invalid after team clear, a pane move, or a manual respawn.
      const [dead, expected, registration, marker, metadata] = values;
      if (dead !== "0" || expected !== claim.launch || registration !== `${claim.launch}:${process.pid}` || marker !== "1") return snapshot;
      const ids = JSON.parse(metadata)?.panes;
      if (Array.isArray(ids) && ids.length === teamRoles.length && new Set(ids).size === ids.length &&
          ids.every((id) => typeof id === "string" && /^%[0-9]+$/.exec(id)?.[0] === id) &&
          ids[teamRoles.indexOf(claim.role)] === pane) snapshot.role = claim.role;
    }
  } catch {
    // Missing server, timeout, moved/closed pane or invalid metadata: use fallback.
  }
  return snapshot;
}

async function activeTeamRole(pi: ExtensionAPI, ctx: ExtensionContext): Promise<TeamRole | undefined> {
  const claim = teamClaim();
  const target = interactiveTmuxTarget(ctx);
  if (claim && target) return (await paneSnapshot(pi, target, false, claim)).role;
}

async function registerTeamWorker(pi: ExtensionAPI, ctx: ExtensionContext, reason: string): Promise<void> {
  if (reason !== "startup") return;
  const launch = teamLaunchId();
  if (!launch) return;
  const target = interactiveTmuxTarget(ctx);
  if (!target) return;
  // Check and write in the same command queue. Workmux can invalidate the
  // launch, and the first registration wins even with overlapping Pi starts.
  const { socket, pane } = target;
  const guard = `#{&&:${equals(expectedLaunchOption, launch)},${equals(teamRegistrationOption, "")}}`;
  try {
    await pi.exec("tmux", ["-S", socket, "if-shell", "-F", "-t", pane, guard,
      `set-option -p -t ${pane} ${teamRegistrationOption} ${launch}:${process.pid}`],
    { timeout: 1000, maxBuffer: 4096 });
  } catch {
    // Registration is optional for Pi. Workmux handles startup timeouts.
  }
}

const restartOption = "@workmux-pi-restart-token";
const restartEnvironment = "WORKMUX_PI_RESTART";
const tokenOption = "@workmux-pi-reload-token";
const requestOption = "@workmux-pi-reload-request";
const resultOption = "@workmux-pi-reload-result";
const reloadCommand = "workmux-internal-reload";
const reloadDescription = "Internal command for workmux's tmux reload request";

type PiAction = "reload" | "restart";
type ReloadRequest = { value: string; token: string; id: string; expires: number; action: PiAction };
type ReloadListener = {
  socket: string;
  pane: string;
  token: string;
  abort: AbortController;
  registration?: Promise<boolean>;
  pending?: ReloadRequest;
  running?: boolean;
};

function parseRequest(value: string): ReloadRequest | undefined {
  const match = /^([0-9a-f]{32}):([0-9a-f]{32}):([0-9]{1,16})(:restart)?$/.exec(value);
  if (!match || match[0] !== value) return;
  const [, token, id, deadline, restart] = match;
  const expires = Number(deadline);
  if (Number.isSafeInteger(expires) && expires > Date.now() && expires <= Date.now() + 60_000) {
    return { value, token, id, expires, action: restart ? "restart" : "reload" };
  }
}

// This is a deliberately closed copy of Pi's documented program-resume policy,
// not its private parser. Never discard an unknown restriction or replay input.
export function restartArguments(argv: readonly string[], fresh = false): string[] | undefined {
  if (argv.length < 2 || !isAbsolute(argv[0]) || !/^(node|nodejs)(\.exe)?$/.test(basename(argv[0])) ||
      !isAbsolute(argv[1]) || basename(argv[1]) !== "cli.js") return;
  // Pi preprocesses --agent-dir separately, even where its parser would see an
  // option value. Its effective absolute directory is already in the environment.
  const source: string[] = [];
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === "--") { source.push(...argv.slice(i)); break; }
    if (argv[i] === "--agent-dir") { if (!argv[++i]) return; }
    else source.push(argv[i]);
  }
  const values = new Set(["--tools", "-t", "--exclude-tools", "-xt", "--extension", "-e", "--skill",
    "--prompt-template", "--theme", "--use-theme", "--system-prompt", "--append-system-prompt", "--models",
    "--tui-mode", "--mode"]);
  const flags = new Set(["--no-tools", "-nt", "--no-builtin-tools", "-nbt", "--no-extensions", "-ne",
    "--no-mcp", "--no-skills", "-ns", "--no-prompt-templates", "-np", "--no-themes", "--no-context-files",
    "-nc", "--approve", "-a", "--no-approve", "-na", "--offline", "--verbose"]);
  const discardValues = new Set(["--session", "--session-id", "--fork", "--session-dir", "--provider",
    "--model", "--thinking", "--name", "-n"]);
  const discardFlags = new Set(["--continue", "-c", "--resume", "-r", "--no-session"]);
  const args: string[] = [];
  for (let i = 0; i < source.length; i++) {
    const arg = source[i];
    if (arg === "--") break;
    if (values.has(arg) || discardValues.has(arg)) {
      const value = source[++i];
      if (value === undefined || value.includes("\0")) return;
      if (fresh && ["--session", "--session-id", "--fork"].includes(arg)) return;
      if (arg === "--mode" && value !== "text" || arg === "--tui-mode" && !["fullscreen", "regular"].includes(value)) return;
      if (values.has(arg)) args.push(arg, value);
    } else if (flags.has(arg)) args.push(arg);
    else if (discardFlags.has(arg)) { if (fresh) return; }
    else if (arg.startsWith("-") || arg.includes("\0")) return;
    // Positional prompts and @files are one-shot inputs, never resume settings.
  }
  return args;
}

export function restartExecutable(path: string | undefined): string | undefined {
  if (!path) return;
  for (const directory of path.split(delimiter)) {
    // Refuse a relative/empty entry before selecting any later executable.
    if (!isAbsolute(directory)) return;
    const candidate = join(directory, "pi");
    try {
      if (statSync(candidate).isFile()) {
        accessSync(candidate, constants.X_OK);
        return candidate;
      }
    } catch { /* Continue searching absolute PATH entries. */ }
  }
}

type SessionIdentity = { file: string; id: string; leaf: string | null; cwd: string };
const identityDigest = (identity: SessionIdentity) => createHash("sha256")
  .update(JSON.stringify([identity.file, identity.id, identity.leaf, identity.cwd])).digest("hex");
function sessionIdentity(ctx: ExtensionContext): SessionIdentity | undefined {
  const file = ctx.sessionManager.getSessionFile();
  const id = ctx.sessionManager.getSessionId();
  const leaf = ctx.sessionManager.getLeafId();
  if (typeof file !== "string" || !isAbsolute(file) || typeof id !== "string" || !id ||
      leaf !== null && typeof leaf !== "string" || !isAbsolute(ctx.cwd)) return;
  return { file: resolve(file), id, leaf, cwd: resolve(ctx.cwd) };
}

// lstat distinguishes a genuinely absent planned file from a dangling symlink,
// permission failure or other unsafe path. Never create a file to qualify.
function missingSessionFile(file: string): boolean {
  try { lstatSync(file); return false; }
  catch (error) { return (error as NodeJS.ErrnoException).code === "ENOENT"; }
}

type FreshOrigin = Pick<SessionIdentity, "file" | "id" | "cwd">;
// Our own process-local provenance survives extension /reload, not execve. Keep
// one current identity only; never inspect or mutate Pi's private manager state.
const persistenceKey = Symbol.for("workmux.pi.restart.persistence");
type PersistenceObservation = { version: 1; identity: string; observedSaved: boolean };
function observePersistence(identity: SessionIdentity, ambiguous = false): boolean {
  const shared = globalThis as unknown as Record<symbol, unknown>;
  const previous = shared[persistenceKey] as PersistenceObservation | undefined;
  // Unknown registry state must not relax eligibility after an extension update.
  if (previous !== undefined && (!previous || typeof previous !== "object" || previous.version !== 1 ||
      typeof previous.identity !== "string" || typeof previous.observedSaved !== "boolean")) return false;
  const key = JSON.stringify([identity.file, identity.id, identity.cwd]);
  const absent = missingSessionFile(identity.file);
  const observedSaved = ambiguous || !absent || (previous?.identity === key && previous.observedSaved);
  shared[persistenceKey] = { version: 1, identity: key, observedSaved };
  return absent && !observedSaved;
}

type FreshSettings = { cwd: string; directory: string; name: string | null;
  model: { provider: string; id: string } | null; thinking: string };
const thinkingLevels = ["off", "minimal", "low", "medium", "high", "xhigh", "max"];
const freshDigest = (settings: FreshSettings) => createHash("sha256").update(JSON.stringify(settings)).digest("hex");
const sessionIdDigest = (id: string) => createHash("sha256").update(id).digest("hex");
function freshSettings(pi: ExtensionAPI, ctx: ExtensionContext, identity: SessionIdentity): FreshSettings | undefined {
  const header = ctx.sessionManager.getHeader();
  const directory = ctx.sessionManager.getSessionDir();
  const name = ctx.sessionManager.getSessionName();
  const thinking = pi.getThinkingLevel();
  if (header?.id !== identity.id || header.parentSession !== undefined ||
      typeof header.cwd !== "string" || !isAbsolute(header.cwd) || resolve(header.cwd) !== identity.cwd ||
      typeof directory !== "string" || !isAbsolute(directory) ||
      name !== undefined && (typeof name !== "string" || !name || name.includes("\0")) ||
      !thinkingLevels.includes(thinking)) return;
  let parent: string | null = null;
  const ids = new Set<string>();
  // Only these replaceable setup values can safely be reconstructed. Even a
  // system/custom message, bookmark, usage record or abandoned branch is state.
  for (const entry of ctx.sessionManager.getEntries()) {
    const fields = entry.type === "model_change" ? ["provider", "modelId"]
      : entry.type === "thinking_level_change" ? ["thinkingLevel"]
      : entry.type === "session_info" ? ["name"] : undefined;
    if (!fields || !entry.id || ids.has(entry.id) || entry.parentId !== parent ||
        Object.keys(entry).some((key) => !["type", "id", "parentId", "timestamp", ...fields].includes(key))) return;
    if (entry.type === "model_change" && (!entry.provider || !entry.modelId ||
        typeof entry.provider !== "string" || typeof entry.modelId !== "string") ||
        entry.type === "thinking_level_change" && !thinkingLevels.includes(entry.thinkingLevel) ||
        entry.type === "session_info" && entry.name !== undefined && typeof entry.name !== "string") return;
    ids.add(entry.id);
    parent = entry.id;
  }
  if (parent !== identity.leaf) return;
  const model = ctx.model;
  if (!model || typeof model.provider !== "string" || !model.provider || model.provider.includes("\0") ||
      typeof model.id !== "string" || !model.id || model.id.includes("\0")) return;
  // Pi's offline no-model sentinel is not a selectable CLI provider/model.
  const selected = model.provider === "unknown" && model.id === "unknown" ? null : { provider: model.provider, id: model.id };
  return { cwd: identity.cwd, directory: resolve(directory), name: name ?? null, model: selected, thinking };
}

type RestartPlan = { executable: string; args: string[]; identity: SessionIdentity; env: NodeJS.ProcessEnv;
  cwd: string; mode: "saved" | "fresh"; digest: string };
type RestartFailure = "session" | "branch" | "launch" | "executable" | "preflight";
function prepareRestart(pi: ExtensionAPI, ctx: ExtensionContext, origin?: FreshOrigin): RestartPlan | RestartFailure {
  const identity = sessionIdentity(ctx);
  if (!identity) return "session";
  const fresh = observePersistence(identity);
  let mode: RestartPlan["mode"] = "saved";
  let settings: FreshSettings | undefined;
  try {
    if (!statSync(identity.file).isFile()) return "session";
    accessSync(identity.file, constants.R_OK);
  } catch {
    if (!fresh || !origin || origin.file !== identity.file || origin.id !== identity.id || origin.cwd !== identity.cwd ||
        !missingSessionFile(identity.file)) return "session";
    settings = freshSettings(pi, ctx, identity);
    if (!settings) return "session";
    mode = "fresh";
  }
  const entries = ctx.sessionManager.getEntries();
  if ((entries.at(-1)?.id ?? null) !== identity.leaf) return "branch";
  // Pi keeps the process cwd while /resume can select another project. Relative
  // resources and trust overrides must never be reapplied to a different project.
  // "Continue here" for a missing stored cwd does not rewrite the header: an
  // ordinary reopen could target its original project if it reappears.
  const header = ctx.sessionManager.getHeader();
  if (identity.cwd !== process.cwd() || typeof header?.cwd !== "string" ||
      !isAbsolute(header.cwd) || resolve(header.cwd) !== identity.cwd) return "launch";
  // Node flags are not in process.argv. Dropping --permission, loaders or
  // imports could broaden access or bypass a wrapper; a fresh Pi lookup cannot
  // safely reconstruct these. NODE_OPTIONS remains in the inherited environment.
  if (process.execArgv.length !== 0) return "launch";
  const args = restartArguments(process.argv, mode === "fresh");
  const sessionDir = ctx.sessionManager.getSessionDir();
  if (!args || typeof sessionDir !== "string" || !isAbsolute(sessionDir)) return "launch";
  const executable = restartExecutable(process.env.PATH);
  if (!executable) return "executable";
  const selection = settings
    ? [...(settings.name === null ? [] : ["--name", settings.name]),
      ...(settings.model ? ["--provider", settings.model.provider, "--model", settings.model.id] : []),
      "--thinking", settings.thinking]
    : ["--session", identity.file];
  return { executable, args: [executable, ...args, "--session-dir", sessionDir, ...selection],
    identity, env: { ...process.env }, cwd: process.cwd(), mode,
    digest: settings ? freshDigest(settings) : identityDigest(identity) };
}

type RestartReceipt = { request: ReloadRequest; pane: string; pid: number; mode: RestartPlan["mode"];
  source: string; digest: string };
function consumeRestartReceipt(): RestartReceipt | undefined {
  const value = process.env[restartEnvironment];
  delete process.env[restartEnvironment];
  if (!value || value.length > 1024 || /[^0-9a-f:%]/.test(value)) return;
  try {
    const fields = value.split(":");
    if (fields.length !== 9 || fields[0] !== "2" || !/^%[0-9]+$/.test(fields[1]) ||
        !/^[1-9][0-9]{0,15}$/.test(fields[2]) || !["0", "1"].includes(fields[6]) ||
        !/^[0-9a-f]{64}$/.test(fields[7]) || !/^[0-9a-f]{64}$/.test(fields[8])) return;
    const pid = Number(fields[2]);
    const request = parseRequest(`${fields[3]}:${fields[4]}:${fields[5]}:restart`);
    if (request && Number.isSafeInteger(pid)) return { request, pane: fields[1], pid,
      mode: fields[6] === "1" ? "fresh" : "saved", source: fields[7], digest: fields[8] };
  } catch { /* Malformed one-use environment is discarded even outside the TUI. */ }
}

function setupReload(pi: ExtensionAPI, promptOpen: () => boolean) {
  let listener: ReloadListener | undefined;
  let freshOrigin: FreshOrigin | undefined;
  let receipt = consumeRestartReceipt();
  let handoff: { cleanup: boolean; ready: boolean; cancel: () => void; beginCleanup: () => void } | undefined;
  const restartSupported = () => typeof process.execve === "function" && process.platform !== "win32";
  function cancelRestart(): void { handoff?.cancel(); }

  function armRestart(target: ReloadListener, request: ReloadRequest, plan: RestartPlan,
                      ctx: ExtensionContext): void {
    cancelRestart();
    const marker = `2:${target.pane}:${process.pid}:${request.token}:${request.id}:${request.expires}:${plan.mode === "fresh" ? "1" : "0"}:${sessionIdDigest(plan.identity.id)}:${plan.digest}`;
    const environment = { ...plan.env, [restartEnvironment]: marker };
    const executable = plan.executable;
    const args = [...plan.args];
    const cwd = plan.cwd;
    const signals: [NodeJS.Signals, () => void][] = [];
    let unsubscribe: (() => void) | undefined;
    const releaseInput = () => {
      const release = unsubscribe;
      unsubscribe = undefined;
      try { release?.(); } catch { /* Cancellation must not prevent Pi cleanup. */ }
    };
    const state = { cleanup: false, ready: false, beginCleanup: () => {
      state.cleanup = true;
      // Drop UI cleanup while the context is still live, never from the exit hook.
      releaseInput();
    }, cancel: () => {
      process.off("exit", exit);
      for (const [signal, handler] of signals) process.off(signal, handler);
      releaseInput();
      if (handoff === state) handoff = undefined;
    } };
    const exit = (code: number) => {
      const ready = state.ready;
      state.cancel();
      if (code !== 0 || !ready || process.cwd() !== cwd) return;
      try { process.execve!(executable, args, environment); }
      catch { try { process.stderr.write("workmux: Pi restart exec failed.\n"); } catch { /* Terminal gone. */ } }
    };
    handoff = state;
    process.once("exit", exit);
    // Pi handles these signals as clean quits too. They must never turn a
    // concurrent terminal close or explicit termination into a restart.
    for (const signal of ["SIGTERM", "SIGHUP", "SIGINT"] as NodeJS.Signals[]) {
      if (process.listenerCount(signal) > 0) {
        const handler = () => state.cancel();
        signals.push([signal, handler]);
        process.prependListener(signal, handler);
      }
    }
    unsubscribe = ctx.ui.onTerminalInput?.(() => {
      if (!state.cleanup) state.cancel();
      return undefined;
    });
  }

  async function tmux(target: ReloadListener, args: string[], wait = false): Promise<string | undefined> {
    try {
      const result = await pi.exec("tmux", ["-S", target.socket, ...args], {
        maxBuffer: 4096,
        ...(wait ? { signal: target.abort.signal } : { timeout: 1000 }),
      });
      if (result.code === 0) return result.stdout.replace(/\n$/, "");
    } catch {
      // The server or executable may have disappeared. Reload transport is optional.
    }
  }

  const owned = (target: ReloadListener, action: PiAction = "reload") => action === "restart"
    ? `#{&&:${equals(tokenOption, target.token)},${equals(restartOption, target.token)}}`
    : equals(tokenOption, target.token);

  async function writeResult(target: ReloadListener, request: ReloadRequest, status: string,
                             previous = "", requireOwner = true): Promise<boolean> {
    const mailbox = `#{&&:${equals(requestOption, request.value)},${equals(resultOption, previous)}}`;
    const guard = requireOwner ? `#{&&:${owned(target, request.action)},${mailbox}}` : mailbox;
    const output = await tmux(target, ["if-shell", "-F", "-t", target.pane, guard,
      `set-option -p -t ${target.pane} ${resultOption} ${request.id}:${status} ; display-message -p accepted`]);
    return output === "accepted";
  }

  function blocked(ctx: ExtensionContext): "prompt" | "busy" | "draft" | undefined {
    if (promptOpen()) return "prompt";
    if (!ctx.isIdle() || ctx.hasPendingMessages()) return "busy";
    // Whitespace is a draft too; do not reset or replace the user's editor.
    if (ctx.ui.getEditorText() !== "") return "draft";
  }

  const hasReloadCommand = () => pi.getCommands().some((command) =>
    command.source === "extension" && command.name === reloadCommand && command.description === reloadDescription);

  // Pi's command dispatch precedes input hooks. If a dispatch stops resolving to
  // our command, consume the fixed internal command rather than send a model turn.
  const internalInput = `/${reloadCommand}`;
  pi.on("input", (event) => {
    if (event.source === "extension" && event.text === internalInput) return { action: "handled" };
  });

  pi.registerCommand(reloadCommand, {
    description: reloadDescription,
    handler: async (args, ctx) => {
      const target = listener;
      const request = target?.pending;
      if (!target || !request || args || ctx.mode !== "tui") return;
      target.pending = undefined;
      if (target.running || request.expires <= Date.now()) return;
      target.running = true;
      const progress = `${request.action === "restart" ? "restarting" : "reloading"}:${process.pid}`;
      const claim = `${request.id}:${progress}`;
      let committed = false;
      try {
        const refused = blocked(ctx);
        if (refused) { await writeResult(target, request, refused); return; }
        let plan: RestartPlan | undefined;
        if (request.action === "restart") {
          if (!restartSupported()) { await writeResult(target, request, "launch"); return; }
          try {
            const prepared = prepareRestart(pi, ctx, freshOrigin);
            if (typeof prepared === "string") { await writeResult(target, request, prepared); return; }
            plan = prepared;
          } catch { await writeResult(target, request, "preflight"); return; }
        }
        if (!await writeResult(target, request, progress)) return;
        const recheck = () => {
          if (target.abort.signal.aborted || listener !== target || request.expires <= Date.now()) return "cancelled";
          const refused = blocked(ctx);
          if (refused) return refused;
          if (plan) {
            try {
              const current = prepareRestart(pi, ctx, freshOrigin);
              if (typeof current === "string" || current.mode !== plan.mode || current.digest !== plan.digest ||
                  identityDigest(current.identity) !== identityDigest(plan.identity) ||
                  current.executable !== plan.executable || JSON.stringify(current.args) !== JSON.stringify(plan.args) ||
                  current.cwd !== plan.cwd) return "preflight";
            } catch { return "preflight"; }
          }
        };
        let changed = recheck();
        if (changed) { if (changed !== "cancelled") await writeResult(target, request, changed, claim); return; }
        if (request.action === "restart" && plan) {
          // Last async boundary: do not commit a cancelled claim, newer owner,
          // edited draft or changed conversation after preparing the resume plan.
          const guard = `#{&&:${owned(target, "restart")},#{&&:${equals(requestOption, request.value)},${equals(resultOption, claim)}}}`;
          if (await tmux(target, ["if-shell", "-F", "-t", target.pane, guard, "display-message -p accepted"]) !== "accepted") return;
          changed = recheck();
          if (changed) { if (changed !== "cancelled") await writeResult(target, request, changed, claim); return; }
          // No await between the final readiness check and graceful shutdown.
          // isIdle + the synchronous command guard prevent a deferred shutdown.
          try {
            armRestart(target, request, plan, ctx);
            ctx.shutdown();
            committed = true;
          } catch { cancelRestart(); await writeResult(target, request, "failed", claim); }
          return;
        }
        try { await ctx.reload(); } catch { /* Still live if replacement failed. */ }
        // Only a replacement runtime can acknowledge either operation.
        if (!target.abort.signal.aborted) await writeResult(target, request, "failed", claim);
      } finally {
        if (!committed) target.running = false;
      }
    },
  });

  async function waitForRequests(target: ReloadListener, ctx: ExtensionContext): Promise<void> {
    const { signal } = target.abort;
    let seen = "";
    try {
      while (!signal.aborted) {
        if (await tmux(target, ["wait-for", `workmux-pi-reload-${target.token}`], true) === undefined) break;
        if (signal.aborted) break;
        const value = await tmux(target, ["display-message", "-p", "-t", target.pane, `#{${requestOption}}`]);
        const request = value && parseRequest(value);
        if (signal.aborted || !request || request.token !== target.token || request.id === seen) continue;
        seen = request.id;
        const refused = target.running ? "busy" : blocked(ctx);
        if (refused || !hasReloadCommand()) {
          await writeResult(target, request, refused ?? "failed");
          continue;
        }
        // A normal Pi dispatch enters the command handler inline. Pi can
        // defer dispatch during settlement even though isIdle() is true;
        // revoke the request if it wasn't consumed synchronously.
        target.pending = request;
        pi.sendUserMessage(internalInput, { expandPromptTemplates: true });
        if (target.pending === request) {
          target.pending = undefined;
          await writeResult(target, request, "busy");
        }
      }
    } finally {
      if (!signal.aborted) await stop();
    }
  }

  async function start(ctx: ExtensionContext, reason: string): Promise<void> {
    const startupReceipt = receipt;
    receipt = undefined;
    if (listener) return;
    const paneTarget = interactiveTmuxTarget(ctx);
    if (!paneTarget || !hasReloadCommand()) return;
    // Record absence for this generation before any async registration. A file
    // observed on session_start must never become fresh if deleted. An absent
    // resume/fork source is ambiguous, not evidence of intentional new creation.
    freshOrigin = undefined;
    try {
      const initial = sessionIdentity(ctx);
      if (initial && observePersistence(initial, !["startup", "new", "reload"].includes(reason))) {
        freshOrigin = { file: initial.file, id: initial.id, cwd: initial.cwd };
      }
    } catch { /* Unknown session state must not disable the reload transport. */ }
    const { pane } = paneTarget;
    const target: ReloadListener = { ...paneTarget, token: randomBytes(16).toString("hex"), abort: new AbortController() };
    listener = target;
    target.registration = (async () => {
      if (reason === "reload") {
        const value = await tmux(target, ["display-message", "-p", "-t", pane, `#{${requestOption}}`]);
        const request = value && parseRequest(value);
        if (request?.action === "reload" && !target.abort.signal.aborted) {
          await writeResult(target, request, "applied", `${request.id}:reloading:${process.pid}`, false);
        }
      }
      if (target.abort.signal.aborted) return false;
      const registration = `set-option -p -t ${pane} ${tokenOption} ${target.token} ; ` +
        (restartSupported() ? `set-option -p -t ${pane} ${restartOption} ${target.token}`
          : `set-option -pqu -t ${pane} ${restartOption}`);
      if (await tmux(target, ["if-shell", "-F", "-t", pane, "1", registration]) === undefined) return false;
      if (reason === "startup" && startupReceipt && startupReceipt.pane === pane && startupReceipt.pid === process.pid &&
          startupReceipt.request.expires > Date.now() && !target.abort.signal.aborted) {
        const identity = sessionIdentity(ctx);
        let matches = false;
        if (identity && startupReceipt.mode === "saved") {
          const branch = ctx.sessionManager.getBranch();
          matches = identityDigest(identity) === startupReceipt.digest || branch.some((entry) =>
            identityDigest({ ...identity, leaf: entry.id }) === startupReceipt.digest);
        } else if (identity && freshOrigin && missingSessionFile(identity.file) &&
            sessionIdDigest(identity.id) !== startupReceipt.source && restartArguments(process.argv, true)) {
          const settings = freshSettings(pi, ctx, identity);
          matches = !!settings && identity.cwd === process.cwd() && freshDigest(settings) === startupReceipt.digest;
        }
        const request = startupReceipt.request;
        await writeResult(target, request, matches ? "restarted" : "mismatch", `${request.id}:restarting:${process.pid}`);
      }
      return true;
    })();
    if (await target.registration && !target.abort.signal.aborted) void waitForRequests(target, ctx).catch(() => {});
  }

  async function stop(reason?: string): Promise<void> {
    if (handoff) {
      if (reason !== "quit") cancelRestart();
      else handoff.beginCleanup();
    }
    const target = listener;
    if (!target) return;
    listener = undefined;
    target.abort.abort();
    // Do not wait for the request handler: ctx.reload() calls this shutdown
    // handler itself. Only wait for any short registration already underway.
    await target.registration;
    await tmux(target, ["if-shell", "-F", "-t", target.pane, owned(target),
      `set-option -pqu -t ${target.pane} ${tokenOption} ; set-option -pqu -t ${target.pane} ${restartOption}`]);
  }

  return { start, stop, cancelRestart, cleaned: () => { if (handoff?.cleanup) handoff.ready = true; } };
}

const notificationModes = ["never", "blocked", "always", "auto"] as const;
type NotificationMode = typeof notificationModes[number];
const notificationEntry = "workmux-notifications";
const isNotificationMode = (value: unknown): value is NotificationMode =>
  notificationModes.some((mode) => mode === value);

export default function (pi: ExtensionAPI) {
  let notificationMode: NotificationMode = "auto";
  let outcome: "completed" | "aborted" | "error" = "completed";
  let active = false;
  let promptOpen = false;
  let notificationGeneration = 0;
  let stopped = false;
  let contextReports = Promise.resolve();
  let lastContextReport: string | undefined;
  const diagnose: Diagnostic = (component, result, reason) => {
    // Fixed categories only: never include prompts, locations, identities,
    // command output or exception messages in diagnostic events.
    try { pi.events.emit("workmux:diagnostic", { component, result, reason }); } catch { /* Best effort. */ }
  };
  const publisher = setupPublisher(pi, diagnose);
  const reload = setupReload(pi, () => promptOpen);

  function restoreNotifications(ctx: ExtensionContext): void {
    notificationMode = "auto";
    for (const entry of ctx.sessionManager.getBranch()) {
      if (entry.type !== "custom" || entry.customType !== notificationEntry) continue;
      const mode = (entry.data as { mode?: unknown } | undefined)?.mode;
      if (isNotificationMode(mode)) notificationMode = mode;
    }
  }

  function notify(ctx: ExtensionContext, kind: "prompt" | "diagnostic" | typeof outcome,
                  title?: string): void | Promise<void> {
    // Never corrupt JSON/RPC/print output or ring from headless subagents.
    if (!interactive(ctx) || stopped) return;
    const generation = notificationGeneration;
    const current = () => !stopped && generation === notificationGeneration;
    // BEL sets tmux's native window alert; BEL inside OSC only terminates it.
    // Ring synchronously, before any policy/location lookup or state reporting.
    try { process.stdout.write("\x07"); } catch { /* Bell failure must not block publication or OSC. */ }
    const settled = kind === "completed" || kind === "aborted";
    if (kind !== "diagnostic" && (notificationMode === "never" || notificationMode === "blocked" && settled)) {
      diagnose("notification", "suppressed", "policy");
      return;
    }
    const fallback = `Pi (${basename(ctx.cwd) || ctx.cwd})`;
    const message = (location: string) => kind === "completed" ? `✓ ${location}`
      : kind === "diagnostic" ? `${location} — Notification test`
      : `⚠ ${location} — ${kind === "error" ? "Error" : kind === "aborted" ? "Interrupted" : clean(title ?? "") || "Input needed"}`;
    const target = interactiveTmuxTarget(ctx);
    if (!target) return emitDesktop(ctx, message(fallback), diagnose, current, kind === "diagnostic");
    // Auto completion/interruption needs live membership and the location, so
    // obtain both in one bounded display-message, never two separate queries.
    const claim = notificationMode === "auto" && settled ? teamClaim() : undefined;
    return paneSnapshot(pi, target, true, claim).then((snapshot) => {
      if (!current()) return;
      if (snapshot.role) diagnose("notification", "suppressed", "team");
      else emitDesktop(ctx, message(snapshot.location ?? fallback), diagnose, current, kind === "diagnostic");
    });
  }

  pi.registerCommand("workmux-notifications", {
    description: "Show or set desktop notifications: never, blocked, always, auto",
    getArgumentCompletions: (prefix) => {
      const items = notificationModes.filter((mode) => mode.startsWith(prefix))
        .map((mode) => ({ value: mode, label: mode }));
      return items.length ? items : null;
    },
    handler: async (args, ctx) => {
      const mode = args.trim();
      if (mode) {
        if (!isNotificationMode(mode)) {
          ctx.ui.notify("Usage: /workmux-notifications [never|blocked|always|auto]", "warning");
          return;
        }
        pi.appendEntry(notificationEntry, { mode });
        notificationMode = mode;
      }
      const configured = notificationMode;
      const effective = configured === "auto"
        ? await activeTeamRole(pi, ctx) ? "blocked" : "always"
        : configured;
      ctx.ui.notify(`Desktop notifications: ${effective} (${configured === "auto" ? "auto" : "session override"})`, "info");
    },
  });

  function reportTeamContext(ctx: ExtensionContext, clear = false,
                             registration?: Promise<void>): Promise<void> {
    const target = interactiveTmuxTarget(ctx);
    const claim = teamClaim();
    if (!target || !claim) return Promise.resolve();
    // Capture the boundary's utilization before any asynchronous work. Pi owns
    // token estimation and model-window accounting; unknown usage removes it.
    let percent: number | null | undefined;
    try { percent = clear ? undefined : ctx.getContextUsage()?.percent; } catch { /* Unknown usage. */ }
    const value = typeof percent === "number" && Number.isFinite(percent) && percent >= 0
      ? JSON.stringify({ launch: claim.launch, pid: process.pid, percent }) : "";
    const { pane, socket } = target;
    const key = JSON.stringify([socket, pane, claim.launch, value]);
    const guard = `#{&&:${equals(expectedLaunchOption, claim.launch)},${equals(teamRegistrationOption, `${claim.launch}:${process.pid}`)}}`;
    // JSON contains only a validated hex token and numbers, so single quotes
    // protect it as one tmux argument without introducing shell interpolation.
    const command = value ? `set-option -p -t ${pane} ${teamContextOption} '${value}'`
      : `set-option -pqu -t ${pane} ${teamContextOption}`;
    contextReports = contextReports.then(async () => {
      await registration;
      if (!clear && lastContextReport === key) return;
      // A failed command may still have applied its write before losing the
      // acknowledgment. Do not reuse an older successful value after that.
      lastContextReport = undefined;
      const result = await pi.exec("tmux", ["-S", socket, "if-shell", "-F", "-t", pane, guard,
        `${command} ; display-message -p accepted`], { timeout: 1000, maxBuffer: 4096 });
      // A successful tmux exit alone does not mean its ownership guard matched.
      if (result.code === 0 && !result.killed && !result.truncated && result.stdout.replace(/\n$/, "") === "accepted") {
        lastContextReport = clear ? undefined : key;
      }
    }).catch(() => {});
    return contextReports;
  }

  pi.on("session_start", async (event, ctx) => {
    publisher.start(ctx);
    notificationGeneration++;
    stopped = false;
    promptOpen = false;
    restoreNotifications(ctx);
    active = !ctx.isIdle();
    publisher.report(ctx, active ? "working" : "idle");
    const registration = registerTeamWorker(pi, ctx, event.reason);
    void reportTeamContext(ctx, false, registration);
    await Promise.all([
      reload.start(ctx, event.reason).catch(() => {}),
      registration,
    ]);
  });

  pi.on("session_tree", (_event, ctx) => {
    reload.cancelRestart();
    restoreNotifications(ctx);
    void reportTeamContext(ctx);
  });

  // Context publication never delays a turn or an interactive lifecycle event.
  pi.on("turn_end", (_event, ctx) => { void reportTeamContext(ctx); });
  pi.on("session_compact", (_event, ctx) => { void reportTeamContext(ctx); });
  pi.on("model_select", (_event, ctx) => { void reportTeamContext(ctx); });

  pi.on("session_shutdown", async (event, ctx) => {
    stopped = true;
    notificationGeneration++;
    active = false;
    promptOpen = false;
    await Promise.all([reload.stop(event.reason), publisher.stop(ctx), reportTeamContext(ctx, true)]);
    reload.cleaned();
  });

  pi.on("before_agent_start", async (event, ctx) => {
    reload.cancelRestart();
    const sections = event.systemPromptOptions?.sections;
    if (!sections || !teamPrompts.shared) return;
    const role = await activeTeamRole(pi, ctx);
    const guidance = role && teamPrompts[role];
    if (guidance) sections.workmux_team = `${teamPrompts.shared}\n\n${guidance}`;
    else delete sections.workmux_team;
  });

  pi.on("agent_start", (_event, ctx) => {
    reload.cancelRestart();
    outcome = "completed";
    active = true;
    publisher.report(ctx, promptOpen ? "waiting" : "working");
  });

  pi.on("agent_before_settle", (event) => {
    outcome = event.outcome;
  });

  pi.on("ui_prompt_start", (event, ctx) => {
    reload.cancelRestart();
    promptOpen = true;
    // Prompt lifecycle handlers must not wait for a slow location lookup.
    void notify(ctx, "prompt", event.title);
    // Pi is already busy during compaction/before_agent_start, before its
    // first low-level agent_start event. Idle extension selectors stay idle.
    if (active || !ctx.isIdle()) {
      active = true;
      publisher.report(ctx, "waiting");
    }
  });

  pi.on("ui_prompt_end", (_event, ctx) => {
    promptOpen = false;
    if (active) publisher.report(ctx, "working");
  });

  // A text question in the final reply also lands here. Don't guess completion
  // from punctuation: a settled run means Pi is ready for the user's next turn.
  pi.on("agent_settled", (event, ctx) => {
    // Aborted runs can skip agent_before_settle. Capture the final outcome
    // before asynchronous notification work; a late prompt close cannot revive it.
    const settledOutcome = event.aborted ? "aborted" : outcome;
    active = false;
    const notification = notify(ctx, settledOutcome);
    publisher.report(ctx, settledOutcome === "aborted" ? "interrupted" : settledOutcome);
    void reportTeamContext(ctx);
    return notification;
  });

  pi.registerCommand("workmux-notify-test", {
    description: "Send a desktop notification and tmux bell after 3 seconds",
    handler: async (_args, ctx) => {
      if (!interactive(ctx) || stopped) return;
      const generation = notificationGeneration;
      try { ctx.ui.notify("Switch away from your terminal; notification in 3 seconds", "info"); }
      catch { /* The diagnostic still works if its informational UI fails. */ }
      await new Promise((resolve) => setTimeout(resolve, 3000));
      if (generation === notificationGeneration) await notify(ctx, "diagnostic");
    },
  });
}
