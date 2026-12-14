# `workmux pi restart` implementation plan

**Status: implemented and verified.** The original feasibility investigation
at `315b45c` has been reproduced through the production mailbox and guarded
command dispatch on private, offline Pi instances, for both shell-child and
direct-pane launches. No personal Pi settings or running user panes are used.
The public-readiness limitation below is explicitly accepted for this
implementation; every available check remains required.

## Goal and proposed behavior

Give `workmux pi restart` the same scope, readiness checks, table and optional
popup as `workmux pi reload`, but start a fresh Pi runtime on the **current saved
Pi conversation in each pane**, or replace a fresh persistent session before it
has written conversation history. A primary use case is picking up a new Pi
executable without reopening every conversation by hand.

```sh
workmux pi restart
workmux --socket /path/to/tmux.sock pi restart --popup CLIENT
```

- Target foreground `pi` panes on the selected tmux server, including sessions
  without a Workmux sidebar. Deduplicate linked windows by stable pane ID and
  show every location. No new pane selector, force mode, retry loop, automatic
  restart on crash, or free-form command execution.
- Only an opted-in interactive Pi extension can restart itself. Never kill a PID
  from Python, replace a tmux pane, inject terminal input, or restart a parent
  shell. A hung Pi that cannot answer is **not** recoverable by this command.
- Keep `/reload` a separate, fixed operation. It must still work for unsaved
  sessions, including `pi --no-session`, and on runtimes without restart support.
  Neither operation falls back to the other.
- Print `Session`, `Index`, `Pane ID`, `Result` to stdout by default. As with
  reload, `--popup CLIENT` changes presentation only; validate the client and
  pager before sending requests. Use the title `Pi restart`. Exit 0 means the
  batch ran, not that every pane restarted. Keep normal CLI errors nonzero.
- Report `Applied` only after the replacement extension confirms startup on the
  intended saved conversation or verifies fresh empty state with the intended
  settings. This does not promise the TUI finished drawing, the
  executable version changed, or peer messaging is ready. A timeout means
  **unconfirmed**, not necessarily failed. Never repeat the restart automatically.

## Implementation and verification

The shared Python transport now exposes the fixed `reload`/`restart` operations
through the CLI, plain table, and optional popup. The single checksum-managed Pi
extension owns executable lookup, conservative argv/session/cwd preflight,
graceful process-image replacement, and replacement-only acknowledgment.
Direct Node runtime flags and saved-header/active-cwd disagreement are refused;
unknown restrictions are not silently discarded.

The initial saved-session implementation's required validation passed in the
development environment and through an isolated pipx installation outside the
checkout: **463 tests in each run, with
no skips**. Both runs include all five installed TypeScript fixtures and six
real offline Pi tests. The real tests exercise the finished CLI, shell-child and
direct-pane launches, repeated restart, literal/repeated arguments, custom
session storage, renamed sessions, branch/session switches, failed standalone
and team startup, plain/profile-origin teams, context cleanup, reset generations,
and concurrent team clear/reset. The profile counter verifies profiles are not
run again. Cross-review found and fixed stale exit-hook, shutdown single-flight,
Node-flag, cwd/trust, and fixture-incarnation/teardown issues before agreement.
The shared integration fixture now waits for known private pane leaders after
`kill-server` so late sidebar cache writes cannot race temporary-home removal.

Optional Nix verification also passed on `aarch64-linux`: `nix build --no-link`
(including installed-environment/plugin smoke checks) and `nix flake check`
(**463 tests, nine skips**). The sandbox lacked Pi for seven Pi-dependent tests
(the existing real reload test and six new restart tests) and lacked `less` for
two popup tests. All nine ran without skips in both required source/pipx runs.
The incompatible `x86_64-linux` checks were omitted, not validated.

The accepted activity limitation below remains. External writes to the saved
conversation cannot be made atomic; the README tells users not to write the
same conversation concurrently. No model-backed turns or credentials were used.
Arbitrary Pi builds, launchers, other platforms, and Bubblewrap-namespace-specific
restart have not been validated; the existing Bubblewrap launcher tests still
pass. No personal tmux/Pi configuration or user profile was modified.

## Fresh persistent session follow-up

Pi 1.10.0 assigns a session ID, header and planned absolute filename before
creating JSONL storage. Name/model/thinking setup entries remain only in memory
until a user or assistant message is recorded. A missing file therefore does not
by itself prove an ephemeral session or lost conversation.

Restart now distinguishes two plans explicitly:

- **Saved:** keep the existing exact readable-file, active-leaf and resumed-branch
  checks. Missing or unreadable previously saved data must never become a fresh
  session. Observe file persistence before asynchronous startup work and retain
  that provenance across extension reload in Workmux-owned process-local state.
- **Fresh persistent:** require a genuinely missing planned file, a valid matching
  header without a parent conversation, a linear tree containing only known
  name/model/thinking setup entries, and matching cwd/storage. Reject messages
  of every role, custom state, compaction, usage, labels, abandoned branches,
  unknown fields and uncertain launches. Missing files observed during
  `session_start` with reason `resume`, `fork` or unknown remain ineligible even
  after `/reload`. Reject `--no-session` and original
  session selectors such as `--session` and `--session-id`. Never create JSONL
  data, append marker entries or replay initial input to make a session eligible.

A fresh plan launches a genuinely new empty identity without a session selector,
retaining the current name, model, thinking level, session directory, cwd,
environment and supported restrictions. Pi's offline `unknown/unknown` model
sentinel is not passed as a selectable provider/model. Plain and profile-origin
fresh teammates retain their names and ownership; restart never reruns profiles.
Recompute the entire plan after claiming the request and immediately before
shutdown so file, history, settings, executable and argument changes fail closed.

The versioned one-use receipt records saved/fresh mode separately. Only matching
interactive process startup may acknowledge a fresh request, and only with a
new session ID, still-missing planned file, verified setup-only state and the
intended settings digest. The same request/pane/PID/new-listener guards and
replacement-only acknowledgment remain required. In-progress claims, reloads,
wrong modes or settings, failed startup and absent markers are not success.

Focused tests cover both shell-child and direct-pane fresh launches, repeated
restart/reload, current names and selectable offline model/thinking changes,
missing/unreadable saved files (including deleted setup-only storage), unsafe
unsaved state, fresh named plain/profile teammates and subsequent worker reset.
The installed TypeScript fixture independently tests eligibility, provenance
across `/reload`, pre-shutdown races and fresh receipt mismatches. All fixtures
use private sockets and temporary settings, without model calls or credentials.
Final follow-up validation passed with **468 tests and no skips in each run**:
`nix develop --command scripts/check.sh` and
`nix develop --command scripts/check-install.sh`. The latter builds an isolated
pipx installation and runs outside the checkout. Both include all five installed
TypeScript fixtures and eleven real offline restart tests, including mixed
saved/fresh/ephemeral batches and failed fresh execution. Cross-review verified
current teammate names and model/thinking selection, strengthened persistence
provenance across reload, and corrected fixture PID/server-exit races before
agreement. No personal configuration or user profile was changed.

The accepted readiness limitation and lack of rollback below are unchanged.

## Accepted readiness limitation

Independent private-server probes on Linux, tmux 3.8, Pi 1.10.0, and Pi's Node
22.23.2 runtime confirmed that the existing guarded command dispatch can enter
while a standalone `!` job is alive: public `ctx.isIdle()` is true,
`hasPendingMessages()` is false, and editor text is empty. Graceful shutdown
then kills that fixture job. A built-in `/settings` selector also leaves these
public checks ready and emits no extension `ui_prompt_start` event; reload can
dismiss it. The public API provides no reliable standalone-shell completion
observer or built-in-selector readiness guard. Intercepting `user_bash` would
change backend ownership and still misses earlier extension short-circuits.

The approved implementation keeps restart enabled despite this specific known
limitation. README and direct command help must prominently tell users to
inspect **ALL target Pi panes** before restarting; active `!`/`!!` jobs and
built-in dialogs may be interrupted. Do not remove any other readiness guard,
use private Pi state or output guesses, add a force mode, or claim that all active
work is protected. This accepted limitation does not relax session/branch,
argument, process ownership, cleanup, or acknowledgment requirements below.

## Why replace the process image

Use Pi's `ctx.shutdown()` for normal terminal and extension cleanup, then Node's
`process.execve()` in a one-shot synchronous exit handler. This starts a fresh
runtime **without changing the OS PID**. It is not a literal kill followed by a
second child process. The shell continues waiting for the same foreground job;
Pi launched directly as the pane leader does not exit in between. This is also
why this approach is preferable for Workmux's PID-based team ownership.

`execve` alone does not run cleanup handlers. Calling it directly from the
request listener or midway through `session_shutdown` would bypass cleanup.
Conversely, waiting until the old process is gone loses control of the terminal:
`respawn-pane -k` can destroy an unrelated shell, and a direct-launch pane may
already have closed. `team reset` starts new worker conversations and changes
ownership; it is not a restart mechanism.

### What the prototype actually established

Linux, tmux 3.8, Pi 1.10.0, **Node 22.23.2 inside Pi**. The `node` on the
investigating shell's `PATH` was 24.22.2; do not infer Pi's runtime from that.

1. Created a private tmux server, temporary home and agent directory, installed
   the checkout's Workmux extension there, and added a disposable probe extension.
   Started `pi --offline --session <absolute-file>` under interactive Bash with
   job control. The fixture was a synthetic v3 JSONL session with one user
   message. The path included spaces and `$`. No model or credentials were used.
2. On idle startup the probe captured the session file, registered a one-shot
   `process.once("exit", ...)` handler and called `ctx.shutdown()`. The hook saw
   exit code zero after `session_shutdown` with reason `quit`. It called
   `process.execve(executable, [executable, "--offline", "--session", file], env)`
   with a known absolute Pi launcher and a one-shot test marker to prevent loops.
3. The second `session_start` had reason `startup`, a new runtime marker, the
   same Pi PID, pane ID, session file, session ID and leaf ID, and rendered the
   fixture message. The existing `workmux pi reload` then returned `Applied` and
   rotated its listener token. Normal Ctrl+D returned to the original shell.
4. A noninteractive Bash wrapper without job control showed `bash`, not `pi`,
   to tmux even though re-exec worked. Keep reload's foreground filter; do not
   expand the target set to every pane advertising an old token.

**Not tested:** a restart request through Workmux, a different installed Pi
version, launch argument reconstruction, branch navigation, teams, concurrent
requests, startup errors, or live model-backed work. The prototype used a timer,
not the production command dispatch path. `process.execve` is experimental and
Pi's shutdown sequence can change. Feature-detect and test the installed build.

## Implementation sequence

### 1. Reproduce the critical path in an isolated test

- Read `AGENTS.md`, `workmux/pi_reload.py`, `setupReload()` and the lifecycle
  handlers in `workmux/resources/pi-notify.ts`. Start from
  `test_pi_reload_reloads_native_tui_and_preserves_a_draft` in
  `tests/test_integration.py`. Its `--no-session` launch is useful for a skip
  test, **not** for the successful restart case.
- Use a temporary agent directory, isolated HOME and XDG directories, private
  socket, `tmux -f /dev/null`, checkout launcher on `PATH`, offline Pi and a
  persisted synthetic fixture. No personal settings, real profiles, credentials,
  or model calls. Always tear down the server, even on assertion failure.
- Prepend two temporary directories to the pane's `PATH`. Put a `pi` launcher
  in the second directory that records its marker and **execs** the real Pi by
  absolute path. After startup, add a differently marked launcher in the first
  directory. Seeing that marker on restart proves a fresh lookup. A tiny test
  extension can record startup reason, PID, file, session ID and leaf. Count
  launcher executions: token rotation alone also happens on `/reload`.
- Confirm the installed Pi exposes usable `process.argv`, `ctx.shutdown()`,
  `ctx.sessionManager` and `process.execve`. Verify shutdown from the actual
  request path, not just the timer. Check the installed Pi docs and examples
  before changing the extension. If there is now a supported native restart API,
  evaluate it first. Do not depend on private Pi imports or bundled source paths.

### 2. Define the resume plan inside Pi

Keep executable selection, environment and session details in the extension.
Python should never collect Pi command lines or derive conversations from pane
labels, process titles, cwd, or the latest file in a directory.

**Session identity**

- At request time use the **active** `ctx.sessionManager.getSessionFile()`,
  `getSessionId()` and `getLeafId()`. Resolve the exact absolute filename and
  verify a saved session exists as a readable regular file. A new session may
  have a filename before there is a file; only the explicit fresh-plan rules
  above permit that case. Skip missing/unreadable saved data and ephemeral
  sessions before shutdown. Never create a file to make a session eligible.
- Resume with `--session <absolute-file>`. `--continue` may open another pane's
  conversation; `--resume` opens a picker. Do not reuse the original selector:
  the user may have used `/new`, `/resume` or `/fork` since startup.
- A file contains a tree. Pi 1.10.0 rebuilds the active leaf from the last entry
  on open. For v1, compare the active leaf to the last entry from the read-only
  session manager. If ordinary reopen cannot restore the current branch (for
  example, `/tree` to an older node without a subsequent write), **skip**. Do
  not append a marker, edit JSONL, or silently resume a different branch. Test
  whether startup appends metadata; if so, verify the previous leaf is on the
  resumed branch rather than requiring it to remain the last entry. Do not infer
  state by parsing transcripts. Concurrent external writes cannot be made atomic.

**Executable and arguments**

- Resolve `pi` afresh on the **target process's** `PATH` before shutdown. Require
  a usable executable, not a directory. Refuse ambiguous resolution through an
  empty or relative PATH entry rather than running a project-local `./pi` by
  accident. Use an absolute path and a literal argv array including `argv[0]`;
  no `sh -c`, shell interpolation or `eval`. Do not pin `process.execPath`
  plus the old JS bundle: that may relaunch the old build.
  The command sees the pane's inherited environment, not a newly sourced shell,
  an updated shell alias, or the invoking Workmux client's `PATH`.
- Build a small, testable argument classifier from Pi's documented CLI and
  program-resume policy. Check the actual runtime argv shape first; do not
  assume all launchers look like `node cli.js`. Keep environment and cwd, and
  preserve effective agent/session directories. Account for Pi's separate
  `--agent-dir` preprocessing and for option values that look like flags.
- Preserve known restrictions, resource selection and launch settings, including
  tool allow/exclude lists, disabled resources, explicit extensions, skills,
  prompts, themes, trust settings, scoped models, `--offline` and TUI mode.
  Preserve repeated options, value order and literal paths. Never silently drop
  restrictions or apply trust overrides to a different project. Skip ambiguous
  cwd/relative-path cases, unknown flags or unsupported wrappers rather than
  guessing. Verify the installed Pi's handling of session-stored model, thinking
  level and name; do not override a later user change with stale startup values.
- Remove all session selectors and one-shot inputs, including `--fork`, initial
  messages, `@file` inputs and everything after Pi's `--`. Do not replay prompts
  or create a second model turn. Treat explicit credentials such as `--api-key`
  as unsupported for v1 rather than copying them into diagnostics or metadata.
  Keep raw paths, arguments and secrets out of tmux options and the result table.
- Preflight can reduce, not eliminate, relaunch failures. An executable can
  disappear, a launcher can spawn instead of exec, or an upgrade can fail to
  load the extension. Once Pi has shut down there is **no rollback**. A failed
  exec may return to the shell or close a direct-launch pane. Document this.

### 3. Share the transport, never the action semantics

In `workmux/pi_reload.py`, factor the existing discovery, guarded advertisement,
wait loop, cleanup, table and popup into helpers parameterized by a closed
`reload`/`restart` choice. Keep one mailbox per pane, not independent reload
and restart queues. In `workmux/resources/pi-notify.ts`, keep one listener and
one in-flight operation per runtime. A concrete minimal protocol:

| Item | Proposed representation |
| --- | --- |
| Live listener | Existing `@workmux-pi-reload-token` and `wait-for` channel |
| Restart capability | `@workmux-pi-restart-token` equal to that listener's fresh token only when restart is supported |
| Request | Existing `@workmux-pi-reload-request`: `token:id:expires` for reload, `token:id:expires:restart` for restart |
| In progress | Existing result option: `id:reloading:pid` or `id:restarting:pid` |
| Confirmed | `id:applied` for reload, `id:restarted` for restart; both display `Applied` |

- Keep tokens/IDs random lowercase 32-hex values, deadlines bounded epoch
  milliseconds, and status codes fixed. Parse the entire value strictly on both
  sides. Never put executable text in a request. An extension that only knows
  reload cannot interpret a restart as `/reload`. No compatibility mode needed.
- Snapshot the capability and check it again in the guarded tmux command for
  restart. Reuse the live foreground check, exact listener and previous-request
  comparisons, and stale-request handling. An unexpired request of **either**
  kind blocks both. Register and clear capability with the owning listener only;
  never clear a newer runtime's token or another caller's request/result.
- Poll all pending panes in batches under a single monotonic timeout, not one
  timeout per pane. Keep reload's existing budget; choose a bounded restart
  budget based on cold-start tests (start with 10 seconds). Match request ID
  and operation-specific terminal results. In-progress, mismatched, stale and
  missing replies never count as success. Keep guarded cleanup in `finally`.
- Preserve `Skipped: busy`, `Skipped: draft`, `Skipped: prompt`,
  `Already requested`, `Pane closed` and `No response`. Add concise results for
  no saved session, unsafe branch, unsupported launch, missing executable,
  preflight failure and resume mismatch. Do not echo raw exception text or
  arguments. Report `No restart handler` for old or absent extensions; install
  or update with `workmux pi install` and load it with `/reload` in Pi.

### 4. Commit the restart and verify the replacement

1. Reuse the listener's interactive/TTY, expiry, duplicate, prompt, idle, queued
   message and editor checks (even whitespace is a draft). Keep the existing
   guarded synchronous command dispatch for reload. Restart can call
   `ctx.shutdown()` from an event context, but must not bypass protection against
   deferred dispatch during settlement. Prefer sharing that guard; no model input
   or user-invocable restart without a matching live request.
2. Prepare the resume plan before any destructive step. Claim `id:restarting:pid`
   only while the same pane, listener, capability, request and empty result still
   match in tmux. After awaits, recheck ownership, cancellation, deadline,
   readiness and the full saved/fresh plan, including active session/leaf,
   settings, file state and launch arguments. On refusal replace **only that claim**
   with the skip/failure status. No delayed restart when the pane becomes idle.
3. Commit once: arm a one-use handoff, call `ctx.shutdown()` synchronously after
   the last check and let normal `session_shutdown` run. Abort the listener and
   wait for normal Workmux cleanup, including team context, without waiting on
   the request handler itself. Require the intended `quit` shutdown and clean
   exit, not reload, session switch, failure or a later unrelated quit. Disarm
   on cancellation or thrown shutdown. Capture plain data, never stale Pi objects.
   Test deferred shutdown and signal races. Once shutdown is committed, a CLI
   timeout must not strand the pane by cancelling an otherwise valid re-exec.
4. In the synchronous exit hook call `process.execve` exactly once. Pass a
   one-use environment marker **only in the replacement environment**, containing
   the request identity, expected pane/PID and a digest of the expected session
   identity/branch or fresh-plan settings, with explicit saved/fresh mode and
   the source session ID digest. Do not modify the old runtime's environment to arm it. No
   asynchronous work at exit. If exec throws, emit a short sanitized diagnostic
   to the pane if possible; do not claim success or try a fallback command.
5. On the next interactive `session_start` with reason `startup`, consume and
   remove the marker immediately, including malformed or expired values. Verify
   the same pane, PID, exact request, claim and resumed identity, or the verified
   empty fresh state with a new session ID and intended settings. Register a new
   listener token. Guard the final receipt against the live request, old claim
   and new owner in tmux. Only this path writes `id:restarted`. A later ordinary
   startup, `/reload`, `/resume`, `/new` or `/fork` must not acknowledge it.
   If the caller timed out, continue normal startup without resurrecting options.
6. Keep team registration independent. Preserve `WORKMUX_TEAM_*`, process
   identity, role, launch ID, generation and any existing filesystem namespace.
   Do not run project profiles again or relax registration guards. Verify that
   `team status --json`, context reporting and a subsequent `team reset` still
   work. A preserved PID is **not** evidence of a completed restart; wrappers
   that fork a new Pi PID are outside the promised behavior.

### 5. Wire the CLI and document the limits

- `workmux/cli.py`: add the sibling parser and `--popup CLIENT` with
  `completion.clients`. Pass the action explicitly in the tmux dispatch branch;
  today every Pi action reaching it invokes reload. Leave install, uninstall and
  read-only status on their existing early-return path. Confirm completion stays
  read-only and never starts an action.
- `README.md`: extend “Reload Pi panes from tmux” with the contrast between
  reload and restart, one optional binding, upgrade instructions, scope, skips,
  timeout meaning and loss of in-memory state. Explain PATH and failure behavior.
  Do not install a binding or modify user configuration.
- `AGENTS.md`: update the reload-only module description and contract. Keep both
  actions fixed, opt-in, guarded, and acknowledged by the correct replacement.
  Prefer the existing checksum-managed single TypeScript resource; if splitting
  it, account for installation, package data, Nix filters and ownership tests.

## Verification checklist

- [x] `tests/test_cli_help.py`, `tests/test_completion.py`, `tests/test_pi_reload.py`:
  action list, help, client completion, empty output, popup title, preflight
  failure before any action, correct invoking client, dimensions and cleanup.
- [x] `tests/pi-reload.test.mjs` and `tests/pi-restart.test.mjs` registered
  in `tests/test_plugins.py`: use the installed extension on a private socket.
  Cover malformed requests, wrong capability, concurrent reload/restart, expiry,
  deferred dispatch, edits or session changes during claim, failed shutdown,
  stale exit hooks, duplicate wakes, mismatched PID/file/branch/marker, late
  startup, one replacement listener, and no side effects in RPC/print/JSON.
  Exercise actual exec only in disposable child processes, never the test runner.
- [x] Argument tests: paths with spaces, quotes, `$`, `;` and `$(...)`, repeated
  options, values resembling flags, `--`, `@file`, selectors, custom directories,
  unknown options, credentials and missing executable. No replay, privilege
  broadening, shell evaluation or leakage to tmux. Verify the exact argv received.
- [x] `tests/test_integration.py`: use the existing fake-Pi mailbox tests for a
  mixed server, linked windows, non-Workmux sessions, stale handlers, competition,
  cross-action receipts, timeouts, pane loss and guarded cleanup. Exercise both
  CLI output modes. One pane's failure must not block successes elsewhere.
- [x] Run the real offline Pi test from step 1 through the finished CLI. Test
  both shell-child and direct-pane launches, two conversations in the same cwd,
  a second restart, a subsequent reload, preserved drafts, `--no-session`, and a
  fresh not-yet-written session. Verify stable pane/layout/focus and conversation,
  fresh launch, no extra turn and normal exit. Check `/tree` and session switches.
- [x] Probe Pi's standalone `!` command and other interactive UI activity.
  Pi 1.10.0's `isIdle()` does not itself test `isBashRunning`. Check what the
  public API and command dispatch actually guard; do not promise protection for
  unobservable jobs. The actual request-path probes confirmed interruption and
  absent built-in-selector protection; this is the explicitly accepted limitation
  documented above, not a passed inactivity guarantee. Do not guess from pane output.
- [x] Verify plain and managed team behavior on private servers, including a
  reset generation, failed startup and a concurrent clear/reset. Do not weaken
  ownership checks to make a test pass. Document untested launchers/platforms.
- [x] Run `./scripts/check.sh`, `./scripts/check-install.sh` with pipx, and
  `git diff --check`. Inspect skips: Node 24+ runs the TypeScript fixtures;
  real Pi, `less --mouse` and platform-specific tests need their own prerequisites.
  Follow `AGENTS.md` for optional Nix validation. Never install into real profiles.

## References for the next session

- Workmux: `workmux/pi_reload.py`, `workmux/resources/pi-notify.ts`,
  `workmux/plugins.py`, `workmux/teams.py` (`_registered`, `_Slot.pid`, generation
  checks), `workmux/team_worker.py`, and the existing reload tests above.
- Pi (`/earendil-works/pi`): [extension lifecycle and shutdown](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md),
  [session flags](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/cli.md),
  [program resume](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/terminal-setup.md#program-resume).
  Check these against the installed version. In 1.10.0 inspect `getResumeArgs`,
  `getProgramResumeCommand` and `shutdown` in `dist/modes/interactive/interactive-mode.js`,
  `RESUME_FLAGS` in `dist/cli/args.js` and the leaf/file logic in
  `dist/core/session-manager.js` for behavior, not as runtime dependencies.
- Node (`/nodejs/node`): [`process.execve`](https://nodejs.org/docs/latest-v22.x/api/process.html#processexecvefile-args-env)
  and [synchronous exit handlers](https://nodejs.org/docs/latest-v22.x/api/process.html#event-exit).
