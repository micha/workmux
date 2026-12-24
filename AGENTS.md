# Agent development instructions

## Scope and documentation

- Workmux is experimental and unreleased. Change its interfaces and metadata
  directly when needed; do not add compatibility modes or migrations.
- Keep workmux independent of neighboring repositories, machine-specific paths,
  existing user configuration, and any particular terminal or package manager.
- `README.md` is for people using workmux: installation, workflows, examples,
  troubleshooting, and user-visible limitations. Keep examples portable and label
  any environment-specific requirements. Do not add workstation procedures,
  agent instructions, or implementation checklists there.
- `AGENTS.md` owns agent development instructions, code organization, validation,
  and optional local tooling. Argparse help owns command syntax.
- Runtime dependencies are tmux, Python's standard library, Tree-sitter, and its
  tmux grammar. Python 3.10 uses `tomli` for project profile TOML. Bubblewrap is
  optional and required only for its built-in launcher. Nix is optional
  build/development tooling, never an application requirement.
- `pyproject.toml` owns package metadata, Python dependencies, package data, and
  the console entrypoint.

## Code organization

- `workmux/bindings.py`: parse evaluated bindings with Tree-sitter and its
  [tmux grammar](https://github.com/Freed-Wu/tree-sitter-tmux), validate supported
  operations, and construct guarded wrappers. Parse tmux's normalized `list-keys`
  output, not source configuration files.
- `workmux/integration.py`: live activation, binding ownership/reconciliation,
  and dispatch. Preserve native fallback behavior in non-enabled sessions.
- `workmux/core.py`: tmux operations, sidebar/layout helpers, and internal defaults
  for the optional isolated-server workflow.
- `workmux/activity_model.py`: pane facts, verified team membership, native
  window alerts and a shared projection. Preserve hidden reports, masked
  alerts and the distinction between a visible row and a window status.
- `workmux/activity_publish.py`: private publisher ownership, process
  verification, leases and guarded manual reports. Check the server, pane and
  expected owner at mutation. Reject delayed writes, claims and shutdown.
- `workmux/activity.py`: read-only v2 snapshots. Join reports and alerts to
  managed sessions explicitly. Export only the versioned fields, never private
  bindings, process IDs or lease timestamps. Bound the read and frame; failed
  queries aren't empty snapshots.
- `workmux/activity_watch.py`: monotonic sampling and full-snapshot heartbeats using
  the exact public reader/encoder. Keep one bounded frame, no queue, and direct
  deadline-bounded fd writes; restore fd state and stop quietly on closed readers.
- `workmux/session_prompt.py`: interactive session creation and directory completion.
- `workmux/layouts.py`: pure geometry and portable tmux layout serialization.
- `workmux/sidebar.py`: terminal rendering and session navigation. Keep cursor
  movement, scrolling, and the working heart's pulse local; refresh pane
  geometry/focus on a separate cadence and validate current tmux targets when
  activating a row.
- `workmux/sidebar_state.py`: share server-wide session, checkout, Git status,
  and activity snapshots across sidebars on the same tmux server. Background
  cache staleness must not prevent local geometry repair or empty-window cleanup.
- `workmux/status.py`: shared activity symbols and plain window-status
  publication. Elect one live owned sidebar from the activity snapshot; batch
  changed window options without changing status formats or refresh intervals.
  Keep symbols steady because tmux option writes redraw clients and can
  interrupt terminal cursor blinking.
- `workmux/checkouts.py`: bounded, read-only background discovery of Git checkouts
  and linked worktrees beneath saved session directories, including plain
  containers and nested checkouts. Walk directory names within the configured
  depth and existing scan budgets; never follow discovered directory symlinks,
  descend into `.git`, or read checkout file contents.
- `workmux/git_status.py`: optional, local-only Git probes and nonblocking sidebar
  cache. Use saved session directories, preserve filenames as opaque porcelain
  records, and never fetch or take optional index locks.
- `workmux/plugins.py`: explicit, safe installation/removal and read-only status
  reporting for the checksum-verified Pi extension.
- `workmux/teams.py`: launch a three-pane Pi team in a new window after the caller,
  resolve project launch profiles, and manage optional Linux worker replacement.
  Store role assignments as window metadata keyed by stable pane IDs; clearing
  assignments must not stop any process. `workmux/team_worker.py` records the
  pane leader's process incarnation and execs its launch command.
  `workmux/team_launch.py` implements the optional Bubblewrap filesystem
  guardrail, not a security boundary. Preserve host filesystem access and Pi
  state except for explicit mount rules; never fall back to plain Pi on failure.
- `workmux/pi_reload.py`: shared one-shot fixed reload/restart transport for
  registered Pi runtimes using one pane-scoped mailbox and a `wait-for` wakeup,
  never terminal input. Keep executable/argv/session planning inside Pi.
- `workmux/resources/`: bundled Pi lifecycle extension. Use native events and
  root-session identity, not transcripts or guesses from tool output. The
  reviewable Pi team guidance lives under
  `workmux/resources/prompts/pi/team/` and is embedded at plugin install time.
- `workmux/cli.py`: argument parsing, socket inference, and error reporting.
- `workmux/completion.py`: opt-in Bash completion from the argparse parser.
  Use bounded, read-only queries on the same server as the command; never start
  tmux or run a workmux action from a completion callback.
- `macos/Sources/WorkmuxActivity/`: v2 decoder, bounded stream framing,
  reduction and fixed watcher transport. Use source, connection and server
  identity. Preserve linked locations; count panes once per source.
- `macos/Sources/WorkmuxMenuRuntime/`: whole-file settings validation, atomic
  persistence, controller diff and one independent supervisor per source.
  Keep failures payload-free. Invalidate callbacks before awaiting cleanup;
  reap before replacement. Renaming or reordering must not restart a watcher.
- `macos/Sources/WorkmuxMenuPresentation/` and `WorkmuxMenuUI/`: pure
  presentation and shared menu views. Use host visibility; keep source health
  separate from the icon and binary ♥ ▲ ✓ categories. `WorkmuxMenu/` wires
  app lifecycle and settings. `macos/README.md` owns app setup;
  `scripts/build-macos-app.sh` owns reproducible release bundle assembly.

## Behavioral contracts

- Activate existing servers through `enable`; do not reintroduce user-facing
  config generation/reload commands or overwrite user preferences. Startup hooks
  and activation bindings are user opt-ins, not installed by workmux.
- Snapshot only owned bindings in tmux's memory. Recognize wrappers on re-enable
  and do not overwrite later user/plugin edits or recreate removed bindings.
- Use tmux terminology: sessions contain windows and windows contain panes.
  Session names come from tmux; do not maintain a separate display-label option.
  Workmux-owned pane/session/window options use the `@workmux` namespace.
- Target sessions, windows, and panes by stable IDs, not mutable names or indexes.
- Sidebar focus restoration uses owned, indexed runtime `pane-focus-in` and
  `window-pane-changed` hooks. Preserve inherited and local user hooks, do not
  duplicate entries on re-enable or recreate edited/removed entries, and leave
  `focus-events` unchanged. Return focus natively only from an active owned
  sidebar with other panes; preserve mouse click delivery and prefer the most
  recent remaining content pane. Recover after the active content pane is
  removed even with `focus-events` off, without overriding deliberate sidebar focus.
- Sidebar reload respawns only owned panes in managed sessions, in place, using
  the invoking installation. Recheck ownership in tmux before respawning; preserve
  content, pane IDs, layout, focus, and zoom. Do not recreate missing sidebars.
- Close windows when only their owned sidebar remains; closing the final window ends
  the session. Recheck ownership and pane count in tmux before destruction,
  preserve live content, and honor native lifecycle settings.
- Legacy tmux layouts assign panes by list order, not serialized IDs. Cover
  mirrored layouts and pane identity in integration tests.
- Quote shell and tmux configuration arguments separately. Test paths containing
  spaces and shell metacharacters.
- Exported bindings call `workmux` on tmux's PATH. Reserve explicit Python
  environment bootstrapping for internal sidebar startup, not user-facing config.
- Helpers and bundled resources must work from installed packages; do not depend
  on `bin/workmux` or the source checkout. Include agent resources in both Python
  package data and any optional build tooling's source filters.
- Plugin commands manage only their owned files. Preserve edited files, symlinks,
  unrelated extensions, and user settings. Status listing must be read-only.
- Agent state is explicit pane-local metadata, not inferred from command names.
  Aggregate reports and native alerts in a batched snapshot; never resolve every
  pane with separate subprocesses on each sidebar refresh. Ignore stale process
  IDs and dead panes. Follow the [activity contracts](tests/fixtures/activity/README.md).
  Working and a live blocking question (attention) are independent of alerts.
  Only settlements classify pending native alerts; clearing hides those passive
  rows or restores verified team idle. Preserve masked window alerts separately.
  Keep live registered team members visible when idle, ordered lead/teammate 1/
  teammate 2 and styled dim without a status symbol; non-team idle agents stay
  hidden. Verify membership against window assignments, launch and registration
  metadata, and the live pane process session in the same batched snapshot.
  Idle team rows must not mask unrelated native alerts or create window-status
  activity. Team context utilization uses separate launch/PID-guarded pane metadata,
  read in the same activity batch and cleared on reset, clear, and shutdown. Only
  verified live team agent rows show an undimmed second-gutter `!`: amber at
  50–<65%, red at >=65%, blank for lower or unknown usage. Compaction clears
  unknown utilization; context pressure must not change activity or native alerts.
  Preserve tmux's native alert monitoring/clearing behavior.
- Checkout rows use stable session IDs and checkout paths; associated windows use
  explicit window metadata, never shell cwd or branch names. Open windows lazily,
  revalidate containment before opening, and never destroy content on checkout removal.
  Render checkouts and agent panes as direct session children, independent of
  reported roots. Checkout labels show only the directory basename; preserve full
  paths in row identities and click targets, including duplicate basenames.
  Keep window-status priority aggregation separate.
- Tree rows and click targets use stable session/window IDs, not rendered indexes
  or names. Prefer attention over working over finished when agents share a window.
- Pi state reports must be bounded (one in flight plus newest) so a missing command
  or closed pane does not block the agent. Renew working/waiting every 15 seconds
  and mark active reports stale at 45 seconds. Idle and settled publishers do
  not poll. Use blocking prompt and final settlement events, not low-level
  run-end events. Sanitize terminal payloads. Neither report state nor emit
  escapes in non-interactive/RPC modes. Desktop notification policy gates
  OSC 9 only, never native bells or state publication. Keep `workmux:diagnostic`
  events payload-free: component, result and fixed reason only. Never infer
  banner delivery from a write attempt.
  Resolve automatic team policy from verified live membership, not launch
  environment alone; restore session preferences from the active branch on
  session start and tree navigation. Keep the diagnostic notification ungated.
- Pi reload/restart are separate fixed, opt-in operations sharing one mailbox.
  Recheck observable readiness in Pi, discard expired requests, and preserve
  operation-specific acknowledgments: reload requires its replacement extension
  runtime; restart requires fresh process-image startup with matching
  pane/PID/request. Saved conversations require the intended session/branch
  identity; a fresh persistent session requires verified setup-only empty state,
  a new session identity, and the intended cwd/storage/name/model/thinking settings.
  Never treat a missing/unreadable saved file or unsaved conversation/custom state
  as fresh. Preserve observed persistence across extension reload; never create
  session files to make a launch eligible. Ephemeral sessions remain unsupported.
  Never kill processes, respawn panes, inject terminal input, or fall back between
  operations. Resolve executable/argv/environment/session details inside Pi,
  preserve restrictions, and refuse unsafe/unknown launches before shutdown.
  Restart uses normal graceful cleanup before one synchronous exit-time execve;
  there is no rollback after shutdown. Pi 1.10.0 cannot reliably expose active
  standalone !/!! jobs or built-in selectors through public readiness APIs.
  Restart remains enabled with that explicit user-visible limitation: warn users
  to inspect ALL target panes, and retain every available run/queue/draft/extension
  prompt check. Do not infer activity from output, claim all active work is
  protected, intercept other extensions' shell backends, or introduce a force flag.
- Insert team windows after the caller without switching windows or modifying the
  caller's focus, panes, or layout. Let tmux handle insertion and renumbering.
  On setup failure, roll back the new window only if its remaining panes are
  still owned. Plain-origin panes close on exit after successful launch;
  profile-origin worker panes remain available for reset. `team kill` invokes one native `kill-window`
  with the current pane ID or an explicit stable window ID. Require a window
  ID when selecting a server explicitly or running outside tmux. Do not check
  team/session metadata or signal processes separately. `team clear` must not
  stop processes.
- Require a nonempty task name for a new team (window name and default fresh
  lead Pi session name), and a nonempty phase name for a reset. Default
  teammate Pi session names to `NAME-teammate1` and `NAME-teammate2` using
  the task name for new plain teams and the phase name for reset. Leave the
  window name and lead unchanged on reset. Forward caller-supplied new
  arguments only to the lead and reset arguments only to both workers.
  Respect an explicit Pi name and do not inject a default when Pi arguments
  can reopen a Pi session. Treat Pi's `--` as the end of its options.
- Every new team records its saved project directory and pane/process ownership.
  Keep plain team creation and initial status portable; Linux `/proc` and pidfd
  support is required only for reset and explicit profiles. Omitted `--profile`
  on reset always launches plain Pi from the caller's PATH, regardless of team
  origin or previous worker launch. Do not load profile configuration or reuse
  earlier Pi arguments for a plain reset. Preserve origin-specific lifecycle:
  successful resets restore closing-on-exit for plain-origin workers; profile-origin
  workers retain their slots even after plain reset. After replacement begins,
  failed or interrupted resets must leave owned worker panes retryable without
  forgetting teardown obligations.
- An explicit project profile runs trusted `.workmux/config.toml` shell code
  in the saved project directory. Profile creation launches only the lead;
  the first reset starts the reserved workers. Do not read project profiles
  for ordinary status or plain team creation/reset. Resolve a new launch and
  validate the saved directory before stopping any workers; launch errors must
  leave panes retryable. Profile commands must forward their arguments for naming
  and per-run Pi options.
- After setup, wait a bounded time for the matching interactive lead
  registration and emit one JSON object with `window_id`, `lead_pane_id`,
  and `lead_pid`. On registration failure, leave the window alone, emit a null
  `lead_pid`, and exit nonzero with diagnostics on stderr. This registration
  does not validate message readiness or delivery. Keep status read-only:
  allow a stable window ID, and keep status JSON limited to the teammate pair
  or null.
- Publish a worker PID pair only for two live registered workers in their
  assigned panes. Reset checks pane and process ownership before replacing
  workers and publishes only pairs from the same committed generation,
  including plain resets. Clear stale profile and mount metadata on plain launch.
  Never act on a missing or repurposed pane. Pi registers a matching launch
  only at interactive process startup, independently of activity and reload.
  Append only the shared and current-role guidance after verifying live
  interactive team membership. Role guidance must not replace existing
  prompts or impose a messaging restriction.

## Development and validation

Use Python 3.10+ with `curses`, tmux 3.8+, and the declared Python dependencies.
A standard virtual environment is sufficient; Nix is not required:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e .
./bin/workmux --help
./scripts/check.sh
```

- `scripts/check.sh` runs unittest discovery and puts the checkout launcher on
  PATH so private test servers execute source code rather than an older install.
- Integration tests must use private temporary sockets and clean up servers.
  Tests must not alter running user servers, configuration, or profiles.
- Run `scripts/check-install.sh` with pipx available to validate packaging. It
  builds an isolated pipx installation, runs from outside the checkout, and tests
  plugin installation with temporary agent directories. Do not replace this with
  testing only from the source tree.
- The TypeScript notification tests use Node 24+ for native TypeScript loading.
  Without a suitable Node version they are skipped; check for skips when changing
  the extension. Node is not a workmux runtime dependency.
- Pi extension tests cover event payloads and publishing to a private tmux
  host with installed extension resources. With Pi available,
  `tests/test_pi_questionnaire_real.py` runs an offline blocking selector
  using a virtual model that cannot route to a provider. Keep its agent
  directory, settings and server disposable. No physical model calls or
  real desktop notification delivery are required or asserted.
- Integration coverage has been exercised with tmux 3.8 on Linux; the pinned
  flake has been built and tested on `aarch64-linux`. Do not imply other
  tmux versions, platforms, or terminal notification implementations have been
  validated without testing them.
- Check `git diff --check` before finishing. Update human-facing documentation
  when workflows or limitations change.

### macOS CI from Linux or Lima

- Keep Pi, Workmux teams, Python tests and private tmux tests in Linux. Use
  `.github/workflows/macos.yml` on GitHub-hosted `macos-15` for Apple SDK checks;
  do not use a shared checkout, host build helper, self-hosted runner or remote
  login to a developer's Mac. GitHub Actions is optional development tooling.
- The workflow uses the installed Swift/Xcode toolchain to run
  `swift build --package-path macos` and `swift test --package-path macos`.
  The package targets macOS 13+ and includes the Foundation activity and menu
  presentation/runtime libraries, their tests, and the native SwiftUI `WorkmuxMenu`
  executable. Missing/empty settings show setup guidance with no monitoring;
  sample activity is confined to previews. CI builds a release menu-only `.app`,
  ad-hoc signs the assembled bundle after all plist edits, then strictly verifies
  its signature, plist, executable and architecture after zip extraction. The
  `WorkmuxMenu-FULL_COMMIT-ARCH` artifact is retained for seven days. CI does
  not launch the menu or start tmux and needs no secrets or signing identity.
  `scripts/build-macos-app.sh [OUTPUT_DIRECTORY]` reproduces this archive on a
  Mac from a clean app/build revision; it never installs anything.
- Get explicit approval for the branch and push scope before publishing. An
  approved push to `ci/menu/**` triggers CI without changing the default branch;
  newer runs cancel superseded runs on the same branch. Manual dispatch requires
  this workflow on the default branch first; after approval, use the Actions UI
  or `gh workflow run macos.yml --ref BRANCH`. Do not create a PR or merge as part
  of verification.
- In the pushed checkout, find the `macOS` run for the exact revision with
  `gh run list --branch BRANCH --commit "$(git rev-parse HEAD)"`. Omit
  `--workflow macos.yml`: GitHub looks up filenames on the default branch and
  returns 404 if the workflow exists only on the opt-in branch.
  Inspect failures with `gh run view RUN_ID --log-failed` or the Actions UI; use
  `gh run view RUN_ID --log` for full metadata and compiler output. Fix locally
  and publish compiler fixes only within the approved push scope.
- In the handoff, record the tested commit, run URL, runner label and observed
  architecture, Swift version and Xcode version from the job summary/logs, plus
  the run conclusion. A successful run for another revision is not verification.
  If pushing is not authorized or no successful matching run exists, mark hosted
  CI **PENDING**. Local YAML/shell checks cannot verify Swift compilation or
  package tests; tests on a recent runner do not verify runtime behavior on macOS 13
  or desktop behavior such as menu bar presentation, Finder launch or sleep/wake.

### README screenshot

- `scripts/demo.py` stages disposable Git repositories and simulated agent/test
  output, then captures the real sidebar and panes with VHS. It makes no model
  calls, uses a private temporary tmux socket and HOME, and cleans up its server.
- Recreate `docs/demo.png` with
  `nix develop .#demo --command python scripts/demo.py`. Use `--output PATH` for
  previews. Outside Nix, supply the Python dependencies, tmux, Git, Bash, VHS,
  ttyd, FFmpeg, Chromium, and DejaVu Sans Mono; configure VHS's browser/font paths
  as needed. These tools are optional development dependencies, not runtime ones.
- The Nix demo shell disables Chromium's sandbox only for VHS's local renderer
  because the Nix sandbox helper is not configured on every host. Do not use that
  setting for untrusted pages. Review the PNG before updating the README.

### Optional Nix tooling

- `flake.nix` exposes the application, development shell, and checks for
  `x86_64-linux` and `aarch64-linux`; `flake.lock` pins Nixpkgs. Validate with
  `nix build`, `nix flake check`, `nix develop --command scripts/check.sh`, and
  `nix develop --command scripts/check-install.sh`. Keep the lock file tracked;
  update it deliberately with `nix flake update nixpkgs` and rerun validation.
- `shell.nix` shares the development shell with the flake: Python dependencies,
  tmux, pipx, Git, Node 24+ for notification tests, and Bubblewrap for launcher
  tests (actual mounts also require Linux user namespaces). The legacy
  `nix-shell --run scripts/check.sh` and `nix-shell --run scripts/check-install.sh`
  remain available, but use the machine's `<nixpkgs>` rather than the lock file.
- `nix/workmux.nix` defines the optional application build, includes bundled agent
  resources, and smoke-tests install/uninstall in a temporary agent directory.
  Pin private executables without changing the caller's PATH; keep Python module
  bootstrapping process-local. `nix/check-environment.py` checks the installed
  launcher, sidebars, and content-shell environments using a private tmux socket.
  `nix/python-deps.nix` defines the grammar dependency. `nix/checks.nix` runs the
  suite against the installed Nix package outside the checkout, without network
  downloads. Keep the separate pipx check: it validates the non-Nix installation.
- Validate profile installation only with an explicit temporary `--profile`;
  never run `nix profile add .` against the user's real profile during development.
  Local Git flakes see only tracked files, so add new source files to the index
  before validating the flake.
- Some workstations have a gitignored `reinstall-local.sh` convenience script.
  Do not assume it exists in a fresh clone or add it to distribution docs. When
  present, it delegates to `nix/workmux.nix`; test changes with `--build-only` or a
  temporary `--profile`, never the actual user profile.

## Safety

Do not install globally, modify user tmux/Pi configuration, or replace a user
profile as part of development. Profile installation and real plugin installation
require an explicit user action; validation must use isolated temporary targets.
