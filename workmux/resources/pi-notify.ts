/**
 * Pi sidebar state and OSC 9 desktop notifications, including over SSH and tmux.
 * Installed by `workmux pi install`; removed by `workmux pi uninstall`.
 * Desktop notifications require `allow-passthrough on` (or `all`) in tmux.
 * Reload with /reload. Run /workmux-notify-test and switch away from your terminal.
 */
import { randomBytes } from "node:crypto";
import { basename } from "node:path";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";

// Never allow titles/paths supplied by tools to inject terminal controls.
function clean(text: string): string {
  return text.replace(/[\x00-\x1f\x7f-\x9f]/g, " ").replace(/\s+/g, " ").trim().slice(0, 240);
}

function emitDesktop(ctx: ExtensionContext, message: string): void {
  // A lookup may finish after Pi has left the TUI or lost its terminal.
  if (ctx.mode !== "tui" || !process.stdout.isTTY) return;
  const osc = `\x1b]9;${clean(message)}\x07`;
  process.stdout.write(process.env.TMUX
    ? `\x1bPtmux;${osc.replace(/\x1b/g, "\x1b\x1b")}\x1b\\`
    : osc);
}

function interactiveTmuxTarget(ctx: ExtensionContext): { pane: string; socket: string } | undefined {
  if (ctx.mode !== "tui" || !ctx.hasUI || !process.stdout.isTTY) return;
  const tmux = process.env.TMUX ?? "";
  const pane = process.env.TMUX_PANE;
  const match = /^(\/.+),[0-9]+,[0-9]+$/.exec(tmux);
  if (!match || match[0] !== tmux || !pane || /^%[0-9]+$/.exec(pane)?.[0] !== pane) return;
  return { pane, socket: match[1] };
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

const tokenOption = "@workmux-pi-reload-token";
const requestOption = "@workmux-pi-reload-request";
const resultOption = "@workmux-pi-reload-result";
const reloadCommand = "workmux-internal-reload";
const reloadDescription = "Internal command for workmux's tmux reload request";

type ReloadRequest = { value: string; token: string; id: string; expires: number };
type ReloadListener = {
  socket: string;
  pane: string;
  token: string;
  abort: AbortController;
  registration?: Promise<boolean>;
  pending?: ReloadRequest;
};

function parseRequest(value: string): ReloadRequest | undefined {
  const match = /^([0-9a-f]{32}):([0-9a-f]{32}):([0-9]{1,16})$/.exec(value);
  if (!match || match[0] !== value) return;
  const [, token, id, deadline] = match;
  const expires = Number(deadline);
  if (Number.isSafeInteger(expires) && expires > Date.now()) return { value, token, id, expires };
}

function setupReload(pi: ExtensionAPI, promptOpen: () => boolean) {
  let listener: ReloadListener | undefined;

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

  const owned = (target: ReloadListener) => equals(tokenOption, target.token);

  async function writeResult(target: ReloadListener, request: ReloadRequest, status: string,
                             previous = "", requireOwner = true): Promise<boolean> {
    const mailbox = `#{&&:${equals(requestOption, request.value)},${equals(resultOption, previous)}}`;
    const guard = requireOwner ? `#{&&:${owned(target)},${mailbox}}` : mailbox;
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
      if (request.expires <= Date.now()) return;
      const refused = blocked(ctx);
      if (refused) {
        await writeResult(target, request, refused);
        return;
      }
      const handoff = `${request.id}:reloading:${process.pid}`;
      if (!await writeResult(target, request, `reloading:${process.pid}`)) return;
      // The editor or run may have changed while tmux was marking the request.
      if (target.abort.signal.aborted || request.expires <= Date.now()) return;
      const recheck = blocked(ctx);
      if (recheck) {
        await writeResult(target, request, recheck, handoff);
        return;
      }
      try {
        await ctx.reload();
      } catch {
        // Failures before runtime replacement still have a live listener below.
      }
      // After session_shutdown the old context is invalid. The replacement
      // session_start alone acknowledges an applied reload.
      if (!target.abort.signal.aborted) await writeResult(target, request, "failed", handoff);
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
        const refused = blocked(ctx);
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
    if (listener) return;
    const paneTarget = interactiveTmuxTarget(ctx);
    if (!paneTarget || !hasReloadCommand()) return;
    const { pane } = paneTarget;
    const target: ReloadListener = { ...paneTarget, token: randomBytes(16).toString("hex"), abort: new AbortController() };
    listener = target;
    target.registration = (async () => {
      if (reason === "reload") {
        const value = await tmux(target, ["display-message", "-p", "-t", pane, `#{${requestOption}}`]);
        const request = value && parseRequest(value);
        if (request && !target.abort.signal.aborted) {
          await writeResult(target, request, "applied", `${request.id}:reloading:${process.pid}`, false);
        }
      }
      if (target.abort.signal.aborted) return false;
      return await tmux(target, ["set-option", "-p", "-t", pane, tokenOption, target.token]) !== undefined;
    })();
    if (await target.registration && !target.abort.signal.aborted) void waitForRequests(target, ctx).catch(() => {});
  }

  async function stop(): Promise<void> {
    const target = listener;
    if (!target) return;
    listener = undefined;
    target.abort.abort();
    // Do not wait for the request handler: ctx.reload() calls this shutdown
    // handler itself. Only wait for any short registration already underway.
    await target.registration;
    await tmux(target, ["if-shell", "-F", "-t", target.pane, owned(target),
      `set-option -pqu -t ${target.pane} ${tokenOption}`]);
  }

  return { start, stop };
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
  let reports = Promise.resolve();
  let contextReports = Promise.resolve();
  let lastContextReport: string | undefined;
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
    if (ctx.mode !== "tui" || !process.stdout.isTTY) return;
    // BEL sets tmux's native window alert; BEL inside OSC only terminates it.
    // Ring synchronously, before any policy/location lookup or state reporting.
    process.stdout.write("\x07");
    const settled = kind === "completed" || kind === "aborted";
    if (kind !== "diagnostic" && (notificationMode === "never" || notificationMode === "blocked" && settled)) return;
    const fallback = `Pi (${basename(ctx.cwd) || ctx.cwd})`;
    const message = (location: string) => kind === "completed" ? `✓ ${location}`
      : kind === "diagnostic" ? `${location} — Notification test`
      : `⚠ ${location} — ${kind === "error" ? "Error" : kind === "aborted" ? "Interrupted" : clean(title ?? "") || "Input needed"}`;
    const target = interactiveTmuxTarget(ctx);
    if (!target) return emitDesktop(ctx, message(fallback));
    // Auto completion/interruption needs live membership and the location, so
    // obtain both in one bounded display-message, never two separate queries.
    const claim = notificationMode === "auto" && settled ? teamClaim() : undefined;
    return paneSnapshot(pi, target, true, claim).then((snapshot) => {
      if (!snapshot.role) emitDesktop(ctx, message(snapshot.location ?? fallback));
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

  function report(ctx: ExtensionContext, state: "idle" | "working" | "attention" | "finished"): Promise<void> {
    const pane = process.env.TMUX_PANE;
    if (ctx.mode !== "tui" || !process.stdout.isTTY || !process.env.TMUX || !pane) return Promise.resolve();
    // Serialize reports: blocking UI events can overlap with other lifecycle events.
    // Reporting is best-effort; missing workmux, a closed pane, or a timeout must
    // never prevent the agent from answering or displaying a question.
    const args = ["agent", "state", state, "--pane", pane, "--pid", String(process.pid), "--root", ctx.cwd];
    reports = reports.then(async () => {
      await pi.exec("workmux", args, { timeout: 2000 });
    }).catch(() => {});
    return reports;
  }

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
    restoreNotifications(ctx);
    active = !ctx.isIdle();
    const registration = registerTeamWorker(pi, ctx, event.reason);
    void reportTeamContext(ctx, false, registration);
    await Promise.all([
      reload.start(ctx, event.reason).catch(() => {}),
      report(ctx, active ? "working" : "idle"),
      registration,
    ]);
  });

  pi.on("session_tree", (_event, ctx) => {
    restoreNotifications(ctx);
    void reportTeamContext(ctx);
  });

  // Context publication never delays a turn or an interactive lifecycle event.
  pi.on("turn_end", (_event, ctx) => { void reportTeamContext(ctx); });
  pi.on("session_compact", (_event, ctx) => { void reportTeamContext(ctx); });
  pi.on("model_select", (_event, ctx) => { void reportTeamContext(ctx); });

  pi.on("session_shutdown", async (_event, ctx) => {
    await Promise.all([reload.stop(), report(ctx, "idle"), reportTeamContext(ctx, true)]);
  });

  pi.on("before_agent_start", async (event, ctx) => {
    const sections = event.systemPromptOptions?.sections;
    if (!sections || !teamPrompts.shared) return;
    const role = await activeTeamRole(pi, ctx);
    const guidance = role && teamPrompts[role];
    if (guidance) sections.workmux_team = `${teamPrompts.shared}\n\n${guidance}`;
    else delete sections.workmux_team;
  });

  pi.on("agent_start", (_event, ctx) => {
    outcome = "completed";
    active = true;
    return report(ctx, "working");
  });

  pi.on("agent_before_settle", (event) => {
    outcome = event.outcome;
  });

  pi.on("ui_prompt_start", (event, ctx) => {
    promptOpen = true;
    // Prompt lifecycle handlers must not wait for a slow location lookup.
    void notify(ctx, "prompt", event.title);
    if (active) return report(ctx, "attention");
  });

  pi.on("ui_prompt_end", (_event, ctx) => {
    promptOpen = false;
    if (active) return report(ctx, "working");
  });

  // A text question in the final reply also lands here. Don't guess completion
  // from punctuation: a settled run means Pi is ready for the user's next turn.
  pi.on("agent_settled", (event, ctx) => {
    // Aborted runs can skip agent_before_settle. Capture this run's outcome
    // and enqueue its unchanged state report before awaiting any lookup.
    const settledOutcome = event.aborted ? "aborted" : outcome;
    active = false;
    const notification = notify(ctx, settledOutcome);
    const state = report(ctx, settledOutcome === "completed" ? "finished" : "attention");
    void reportTeamContext(ctx);
    return notification ? Promise.all([notification, state]).then(() => {}) : state;
  });

  pi.registerCommand("workmux-notify-test", {
    description: "Send a desktop notification and tmux bell after 3 seconds",
    handler: async (_args, ctx) => {
      if (ctx.mode !== "tui" || !process.stdout.isTTY) return;
      ctx.ui.notify("Switch away from your terminal; notification in 3 seconds", "info");
      await new Promise((resolve) => setTimeout(resolve, 3000));
      await notify(ctx, "diagnostic");
    },
  });
}
