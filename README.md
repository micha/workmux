# workmux

Keep projects, Git checkouts, and agent activity visible in a tmux sidebar.
Enable it per tmux session; each window gets a left sidebar beside your
ordinary terminal panes.

Start tmux with your normal configuration, then enable workmux in the sessions
you choose. The optional Pi extension adds agent-state indicators and desktop
notifications.

![Workmux sidebar with sessions, Git checkout indicators, and split terminal panes](docs/demo.png)

*Isolated demo with simulated agent activity and terminal output.*

## Requirements

- Python 3.10 or newer, with `curses`.
- tmux 3.8 or newer.
- The installed `workmux` command must be on tmux's `PATH`.

The Python package installs its Tree-sitter dependencies automatically. Pi is
needed only for its optional extension; desktop notifications additionally
require a compatible terminal.

## Install

Choose either pipx or Nix; you do not need both.

### pipx

Install from a local clone with [pipx](https://pipx.pypa.io/). From the repository
root, run:

```sh
pipx install .
# To reinstall after updating the source:
pipx install --force .
```

This project is not published to PyPI; use the local repository path. pipx installs
the Python dependencies, but tmux must already be installed separately. Ensure
pipx's application bin directory is on your `PATH`.

### Nix

With Nix's `nix-command` and `flakes` features enabled, run from the repository root:

```sh
nix profile add .
# To update the profile entry after updating the source:
nix profile upgrade workmux
```

On older Nix versions, use `nix profile install .` instead of `nix profile add .`.
The flake supplies Python, its dependencies, and tmux, pinned by `flake.lock`.
Ensure your Nix profile's `bin` directory is on tmux's `PATH`. Nix outputs are
provided for `x86_64-linux` and `aarch64-linux`.

To build without changing your profile, use `nix build`; the command is then
available at `./result/bin/workmux`.

After updating either installation, see [Upgrading and troubleshooting](#upgrading-and-troubleshooting)
to restart existing sidebars.

## Optional tmux configuration

Want workmux enabled automatically? Add the activation hook below to your tmux
config (`~/.tmux.conf`, or your usual config path). The example also includes a
manual activation key and optional navigation, sidebar, and notification settings.
Copy the parts you want into your existing config; do not replace it wholesale.

<details>
<summary>Commented ~/.tmux.conf example</summary>

```tmux
# workmux must be on the tmux server's PATH.
# Put this after plugins that define your window/split/layout bindings.

# Automatically enable newly created sessions, including the first one.
# Choose another hook index if 90 is already in use.
set-hook -g after-new-session[90] 'run-shell -b "workmux --socket \"#{socket_path}\" enable --pane \"#{pane_id}\""'

# Prefix, Shift+w: enable this session, or re-enable after reloading config.
# Choose another key if W is already in use.
bind-key W run-shell -b 'workmux --socket "#{socket_path}" enable --pane "#{pane_id}" --client "#{client_name}"'

# Optional: click sidebar rows and scroll with the mouse wheel.
# set -g mouse on

# Optional: return focus immediately from the sidebar to content.
# Mouse navigation still works, but sidebar keyboard navigation is unavailable.
# Leave this off for Up/Down or j/k navigation inside the sidebar.
# set -g focus-events on

# Optional: preferred sidebar width and checkout discovery depth (defaults: 36, 6).
# set -g @workmux-sidebar-width 30
# set -g @workmux-checkout-max-depth 3

# Optional prefix bindings; these replace any existing bindings for these keys.
# Up/Down includes all tmux sessions, not only workmux sessions.
# bind-key Up switch-client -p
# bind-key Down switch-client -n
# bind-key Left previous-window
# bind-key Right next-window
# bind-key s run-shell -b 'workmux --socket "#{socket_path}" sidebar toggle-focus --pane "#{pane_id}"'

# Settled runs classify native alerts; live questions need no bell.
# set -g monitor-bell on

# Optional: desktop notifications from installed agent integrations.
# Requires OSC 9 support and notification permissions in your terminal/desktop.
# 'all' includes hidden panes; 'on' permits visible panes only.
# Passthrough allows arbitrary terminal controls: enable only for trusted workloads.
# set -g allow-passthrough all

# Optional: activity symbols beside window names. Uncomment both lines.
# These replace your window formats; adapt them if you already customize the bar.
# set -g window-status-format ' #{?#{&&:#{==:#{@workmux},1},#{@workmux-agent-indicator}},#{@workmux-agent-indicator} ,}#I:#W#F '
# set -g window-status-current-format ' #{?#{&&:#{==:#{@workmux},1},#{@workmux-agent-indicator}},#{@workmux-agent-indicator} ,}#I:#W#F '
```

</details>

Reload your config normally (for example, `tmux source-file ~/.tmux.conf` if that
is your config path), then run `workmux enable` or press prefix, Shift+w in each
existing session you want to enable. The hook enables new sessions only. If
plugins replace bindings asynchronously, re-enable after they finish.

## Enable in your existing tmux session

Start tmux normally. Inside a terminal pane, run:

```sh
workmux enable
```

Workmux adds a sidebar to each window in **only that session**, without restarting
content processes. It preserves your current window, active panes, zoom, session
names, prefix, status styling, mouse settings, and existing hooks.

It reads your running tmux configuration and adapts supported window-creation,
split, and layout bindings to leave room for the sidebar. The same bindings keep
their original behavior in other sessions. No config files are edited; startup
hooks and additional keybindings are opt-in.

Repeat `workmux enable` in other sessions to list them in the sidebar. After
reloading your tmux config, run it again to update binding adaptations and add
missing sidebars without duplicating existing ones.

**Current limitations:** one attached client per session is supported. Sessions
sharing windows with other sessions cannot be enabled. There is no disable/restore
command yet.

## Navigation and layouts

Your existing keys remain in effect. With stock tmux bindings:

| Key sequence | Action after enabling |
| --- | --- |
| prefix, c | Create a window with a sidebar |
| prefix, % / prefix, " | Split content right / down |
| prefix, Alt+1–5 | Apply a standard layout to content |
| prefix, Space | Cycle layouts |
| prefix, E | Balance adjacent content panes |

Newer tmux versions also bind Alt+6–7 to mirrored layouts. Workmux adapts the
bindings you have; it does not add missing keys. Use `workmux layout --help`
for all available layouts.

Click a session in the sidebar if tmux mouse support is enabled. The current
session is bold and marked with `›` next to the status gutter. When exactly one
client is attached to the current session, `-` marks the listed session that
`switch-client -l` would return to. Other sessions and their child rows are
dimmed, but the `-` and gutter symbols stay undimmed. Tree branches and
continuation guides are always dim, never bold. Selection restores the
destination session's selected window.

Sessions are ordered by session name and labeled `<index>:<session-name>`,
for example `1:workmux`. These 1-based positions can change when sessions are
added, removed, or renamed; they are not tmux session IDs.

A name such as `acme/api` appears beneath a dim `acme` group header, labeled
`<index>:api`. Only the first `/` splits the name: `acme/api/staging` keeps
`api/staging` as its label. Names without a slash, or with an empty group or
remainder (`/api` or `acme/`), stay flat. Grouping preserves session order and
numbering, repeating a header if its group appears again after other sessions.
A blank line separates each grouped tree from adjacent groups or flat sessions.
Headers have no index, status symbol, or navigation marker.

```text
  acme
 ›├ 1:api
↑ │ └ ⎇ backend
  └ 2:web
♥   └ ✦ 1.0:build

  3:notes
```

Headers and separator lines cannot be selected: keyboard navigation skips them
and clicking one does nothing. When there is room, scrolling to a group's first
session also keeps its header visible.

With `focus-events` off (tmux's default), focus the sidebar using ordinary pane
navigation, then use Up/Down or j/k and Enter. Escape/q returns to the previous
content pane. Keyboard navigation scrolls to keep the selection visible.

With `focus-events` on, focus returns immediately to the previous content pane
when the sidebar gains focus. Clicking and scrolling still work, but keyboard
navigation inside the sidebar is unavailable. Workmux leaves this option
unchanged; tmux may require detaching and reattaching after you change it.

When the active content pane closes, focus stays with the remaining content
regardless of the `focus-events` setting.

With tmux's `mouse` option enabled, the wheel over the sidebar scrolls three rows
at a time without changing focus or activating a row. Click a visible row to
select it; keyboard navigation resumes following the selection. Wheel support
also depends on your terminal and curses build.

### Layouts

Retiling affects only content; the sidebar stays full-height at the left edge.
It preserves pane processes and focus, exits zoom, and can repair a sidebar
misplaced by a raw tmux layout command. Mirrored layouts retain the same main
content pane. `main-pane-width` and `main-pane-height` are honored, with percentages
relative to the content area; other native layout tuning options are unsupported.

Balancing (`select-layout -E` or `workmux layout balance`) keeps the existing
split structure and focus rather than applying a preset. It does not change the
layout remembered for cycling or spread the sidebar with content. Pane border
status is honored, but balancing with pane scrollbars enabled is rejected; use
a named preset instead.

### Checkouts and worktrees

A session's saved directory can be a repository or contain several repositories
or worktrees. Discovered checkouts appear as `⎇` rows labeled with the directory
basename. Checkouts and agents are direct children of the session:

```text
 ›1:job
↑ ├ ⎇ backend
  ├ ⎇ frontend
⣷ ├ ✦ 1.0:coordinate
⣷ ├ ✦ 2.0:implement
▲ └ ✦ 3.0:review
```

Checkout labels may repeat when directories share a basename; each row still
targets its own full checkout path.

Select a checkout to open a window in that directory **within the parent session**.
Later selections focus the same window, even after renaming it or changing its shell
directory. Closing the window allows the next selection to open a fresh one.
Discovery itself creates no windows, repositories, branches, or worktrees.

Discovery runs in the background, normally every five seconds, up to six levels
below the saved session directory, including inside existing checkouts. It
recognizes repositories and linked worktrees without relying on naming conventions.
Worktrees outside the saved session directory and discovered directory symlinks are excluded;
file contents and `.git` contents are not scanned. Large trees may be only
partially listed. Paths containing tabs or newlines are unsupported.

<details>
<summary>Discovery scan limits</summary>

Each scan is limited to 2,000 directories, 16,000 directory entries, 128 Git
queries, 64 checkouts, and four seconds. Increasing the depth does not raise
these limits.

</details>

Set the maximum depth globally or override it for one session:

```sh
tmux set-option -g @workmux-checkout-max-depth 6
tmux set-option -t my-session @workmux-checkout-max-depth 3
```

Changes trigger a new background scan without restarting sidebars. Depth counts
directory levels below the saved session directory: `worktrees/team/backend`
is depth 3. A value of `0` disables discovery below the session root. Unset,
negative, or invalid values use the default of 6. Higher depths remain subject
to the other scan budgets.

Every checkout has its own Git status. The session's Git status still refers
only to its saved directory, not an aggregate of nested repositories.
Removing a checkout removes its discovered row, **not its live windows or content**.
Agent rows remain direct children of the session. Workmux does not manage
pushes, pull requests, or checkout cleanup.

### Git status

Session and checkout rows show the checked-out branch after a single space,
for example `1:workmux` *main* or `└ ⎇ api` *feat/login*. A detached HEAD shows
its seven-character commit ID instead. If the sidebar's terminal doesn't
advertise italic support, it puts the suffix in parentheses. Non-Git directories
show no suffix. In a narrow sidebar the suffix is shortened or hidden before the
name is truncated.

Rows also show at most one Git symbol in the undimmed left gutter, for example
`↑›1:workmux` for the current session. Session Git information uses the saved
directory (the content pane directory when first enabled), not the shell's current
directory. Checkout rows use their own checkout directory.

Color shows repository status: **red** for conflicts, otherwise **amber** for
local changes (including staged or untracked files), otherwise **blue** for clean.
The symbol shows how the branch compares to its upstream:

| Symbol | Upstream status |
| --- | --- |
| `~` | No divergence, or no configured upstream |
| `↑` | Commits to push |
| `↓` | Commits to pull |
| `↕` | Commits to push and pull |

For example, an amber `↑` means local changes and commits to push. A clean repo
with no divergence shows no symbol. Non-Git folders and unavailable or failed
checks also show no symbol. Git is optional and must be on the sidebar process's
`PATH`. Amber falls back to yellow on basic color terminals; terminals without
color support show plain symbols.

Checks run in the background, normally every two seconds, without fetching or
refreshing Git's index on disk. Sidebars on the same tmux server share checkout
discovery and Git status results. If the sidebar doing the checks closes, Git
indicators and checkout rows may briefly disappear while another sidebar
refreshes them. Ahead/behind compares against the locally known upstream, so it
may be stale until you fetch. Slow checks time out and do not block sidebar
navigation.

### Activity tree

Agent panes and windows with native tmux alerts appear beneath their session,
alongside checkouts:

```text
 ›1:project-a
♥ ├ ✦ 1.0:build
▲ └ ✦ 2.0:review
  2:project-b
▲ ├ ✦ 1.0:changes
▲ └ 2:logs
```

| Indicator | Color | State |
| --- | --- | --- |
| `♥` | Red | Agent working |
| `▲` | Red | Agent needs attention: a blocking input dialog, error, or interruption |
| `▲` | Green | Agent finished its run |
| `▲` | Amber | Other tmux alert: bell, monitored activity, or silence |

Agent status and native alert symbols occupy the left gutter and aren't dimmed
by inactive sessions. Amber falls back to yellow on basic color terminals.
Without color support the triangles look the same. On terminals that support
dim text, the red heart repeats a double beat every second: dim for 700 ms,
bright for 100 ms, dim for 100 ms, bright for 100 ms. The `✦` identifies an
agent row. Each active agent pane gets its own row, even when several share a
window. Live registered Pi team members also stay visible while idle, with dim
text and no activity symbol. Selecting an agent focuses that pane, including in
another session.

Live Pi team rows also show `!` in the second gutter column when reported context
usage reaches 50%: amber from 50% to below 65%, red at 65% or higher. The warning
stays undimmed, including on idle rows. Lower or unknown usage leaves that column
blank; after compaction it stays blank until Pi reports fresh usage. This marker
is separate from activity, native alerts, and window-status indicators, and does
not appear on non-team agents.

Labels use `window.pane:title`, for example `2.1:build`, using the pane's terminal
title or falling back to the window name. Rows follow window-index order beneath
checkouts. Team members stay in lead, teammate 1, teammate 2 order; other agent
rows show attention before working, then finished. Renaming or rearranging panes
does not break navigation. Idle non-team agents and ordinary windows without
alerts are hidden. Reserved or exited team panes are not shown as idle agents;
clearing team assignments removes their idle rows without stopping their processes.

**A blocking question stays visible until it closes.** During a run, the red
triangle replaces that pane's heart, even in the selected window. Selecting the
window, clearing an alert or opening the Mac menu doesn't answer the question.
An idle selector or a question in the final reply isn't a waiting agent.

A settled run is different. While a tmux alert is pending, a completed run
shows green and an error or interruption shows red. Clearing the alert hides
those rows or returns verified teammates to idle. The last outcome remains
until the next run, reset or publisher exit, so a later alert can reveal it
again. This doesn't identify which pane caused the alert. An otherwise
unclassified alert shows amber, even alongside idle teammates. Workmux doesn't
change tmux's alert monitoring or clearing behavior.

Install the [Pi extension](#optional-pi-integration) for automatic reports.
Activity comes from explicit reports, never from pane contents or command
names. Native tmux alerts need no integration.

### Closing windows and sessions

When the last content pane in a window closes, workmux closes the whole window,
including its sidebar. If the window is linked to other tmux sessions, it closes in
all of them. Other windows stay open. Closing a session's final window ends the
session; no shell is respawned.

This also applies when the last shell exits naturally or is closed with tmux's
pane-kill command. Cleanup happens on the sidebar's next refresh, normally within
400 ms. Your tmux settings still apply: `remain-on-exit` can retain a dead content
pane, `renumber-windows` controls whether the remaining windows are renumbered, and
`detach-on-destroy` controls whether a client detaches or switches to another
session when the session ends.

## CLI helpers

```sh
workmux session list
workmux session new project-b --dir /path/to/project-b
workmux session select project-b
workmux session select --index 3
workmux window new editor
workmux split right
workmux split down
workmux layout tiled
workmux layout next
workmux layout balance
workmux sidebar toggle-focus
```

Inside tmux, commands default to its server. Outside tmux, the default server is
named `workmux`. Explicit `--server NAME` or `--socket PATH` overrides inference
and must appear before the subcommand. Pane-oriented commands accept `--pane ID`.
`session list` prints tab-separated session ID, name, and saved directory.
With `--json`, each object has `id`, `name`, `directory`, and
`checkout_max_depth`. Names follow tmux renames; there is no separate display label.

`session select` requires an attached client. Its `--index N` refers to the
session's 1-based sidebar position, not a tmux ID or a checkout/agent row.
Prefer names or IDs in scripts, since positions can change. A positional numeric
target selects a session with that name.

From outside tmux, use tmux itself to attach to an existing session. For
example, if `workmux session list` reports `$3` on the default workmux server:

```sh
tmux -L workmux attach-session -t '$3'
```

Use `tmux -L NAME` for another named server or `tmux -S PATH` for an explicit
socket path.

Run `workmux --help` or a subcommand's help for full syntax and JSON output options.

### Bash tab completion

Nix builds include completion support. With pipx, install from the repository
root with `pipx install '.[completion]'` (add `--force` to update an existing
installation). Enable completion in Bash with:

```bash
source <(workmux completion bash)
```

Add that line to `~/.bashrc` to enable it in future shells. Tab completes
subcommands, flags, fixed choices, and paths. It also offers live session
names and indexes, pane IDs, and attached clients. It follows the command's
server selection: pass `--server` or `--socket` before the subcommand to query a
different server. Completion never starts a tmux server or runs a workmux action.

### Create a session interactively

Run `workmux session new --interactive` in a terminal with Python's `readline`
module. Tab completes directories, `~` expands, and spaces in paths don't need
quotes. The directory prompt starts with `.` (or the `--dir` value) already
filled in. Edit it or press Enter to accept it. The default session name uses the
resolved directory's final two components: `/home/alice/owner/project` becomes
`owner/project`. A top-level directory uses its basename; `/` or an invalid default
prompts for a name. Missing directories are created after the prompts. Ctrl-C cancels.

This is the native tmux session name, used by sidebar labels, sorting, and native
navigation. Explicit names and existing sessions are unchanged.

If the default name is in use, the name prompt starts with it filled in. Press
Enter to reopen the session when the name and directory match. If the name belongs
to a session in another directory or a session not enabled in workmux, edit it.

On the current tmux server, the interactive command switches the invoking
session's client to the selected session. It requires exactly one attached
client in the source session. Outside tmux, add `--attach` to open the session; otherwise the
command does not attach a client.

To open the prompts in a tmux popup, optionally add this alias to your tmux
config (choose another index if 100 is in use):

```tmux
set -s command-alias[100] 'wn=display-popup -EE -T "New session" -d "#{pane_current_path}" workmux session new --interactive'
```

Press prefix, then `:`, type `wn`, and press Enter. The popup starts in the
active pane's directory; directory completion works inside the popup, not at
tmux's `:` prompt.

### Start a Pi team in a new window

Install or update the Workmux Pi extension with `workmux pi install` for PID
registration and role guidance, and put `pi` on your `PATH`. From a shell or
Pi's `bash` tool in a workmux session, run:

```sh
workmux team new 'Review session startup'
```

Workmux inserts the new window after the calling window without switching to it or
changing the calling window's focus or layout. The team window has a sidebar and
three side-by-side Pi panes: lead, teammate 1 (the liaison), and teammate 2.
They use the tmux session environment with the caller's `PATH` and working
directory. They share files, not chat history. There is no automatic
assignment or edit isolation.

The required task name becomes the window name and the default name of a fresh
lead Pi session. In a plain team, the teammates start fresh Pi sessions named
`NAME-teammate1` and `NAME-teammate2`, where `NAME` is the task name. Put
per-run Pi arguments after `--`, for example
`workmux team new 'Review session startup' -- --name 'Startup review lead'`.
That explicit Pi name overrides only the lead's Pi session name. If you ask Pi to
resume an existing lead Pi session, for example with `--continue` or `--session`,
Workmux does not set a default name for it. Pass `--name` (or `-n`) only if you
want to rename it. `new` passes the arguments only to the lead and does not
save them for later commands.

On Linux with `/proc` and pidfd support, the original lead can replace both
teammates in place:

```sh
workmux team reset 'Review fixes'
```

The required phase name supplies fresh Pi session names
`NAME-teammate1` and `NAME-teammate2`. Put Pi arguments after `--`; reset passes
them to both teammates, not the lead. An explicit Pi name overrides both
defaults, and resumed Pi sessions are not renamed by default. Reset preserves
the lead, window name, pane IDs, layout, focus, and zoom, and starts the workers
in the project directory saved by `new`, not the reset caller's directory.
Without `--profile`, reset always starts plain `pi` from the caller's `PATH`,
even if the team or previous workers used a project profile. It does not read
project configuration or reuse earlier Pi arguments. Plain team creation and
status do not require Linux process-replacement support.

`new` waits briefly for the interactive lead to register with the Workmux
extension. A successful launch prints one JSON object to standard output:

```json
{"window_id": "@42", "lead_pane_id": "%76", "lead_pid": 174}
```

This is the Pi process ID, not the pane ID. If lead registration fails or
times out after setup, `new` returns the same object with `"lead_pid": null`,
writes a diagnostic to standard error, and exits nonzero. It does not undo
the launch. Plain Pi panes still close normally on exit. If a script used
`--wait-for-pid`, remove the flag, pass a task name, and read `lead_pid` from
the JSON instead of reading a bare PID.

Run `workmux team status` from the team window to see the role assignments and
registered PIDs. From the calling window, use `workmux team status --window @42`
with your window ID.
Assignments follow pane IDs, not positions or running processes. Closing a
role's pane or moving it out of the window marks it missing. Within the same
session, tmux's `move-window` and `swap-window` can reorder whole windows
without changing assignments. With `--json`, status still returns just the
registered teammate pair, for example `{"teammate 1": 172, "teammate 2": 173}`,
or `null` when no current pair is available. Both workers must register
before a pair is available.

#### Hand off a task and collect the result

1. Prepare a brief with the objective, constraints, and what counts as done.
   Use a short, recognizable task name when creating the team.
2. Keep the returned `window_id`. Use `lead_pid` to send the brief with your
   configured messaging tool (for example, `peer_send` from Peloton), or
   select the team window and give it to the lead directly. Ask once for an
   acknowledgment: Pi registration is not proof of message delivery or
   messaging readiness. Workmux supplies the role guidance, not the messaging
   tool, and does not enforce a communication route.
3. If registration or delivery times out, inspect the existing window with
   `workmux team status --window @42` (substitute your ID). Do not automatically
   launch a duplicate or close the window. The lead might still be starting,
   waiting for a Pi prompt to be resolved, or working on the brief.
4. The lead coordinates work through the liaison. The teammates work as equals
   and cross-check one another's work. The lead raises questions or blockers
   with the assigner and sends back the pair's consolidated result.
5. Close the launched window with `workmux team kill --window @42` on the same
   tmux server. To select that server explicitly, run
   `workmux --socket "$SOCKET" team kill --window @42`.

Without `--window`, `workmux team kill` closes the window containing the
calling pane. Pass a stable window ID when running outside tmux or using
`--server` or `--socket`. Like tmux `kill-window`, it closes all panes and
removes the window from all linked sessions. Success is silent.

A plain team window also closes automatically after its last Pi pane exits;
exiting the lead alone does not close the others. This remains true after a
successful reset, including a reset that explicitly selects a project profile.
If replacement fails or is interrupted after it begins, Workmux retains the
worker panes for diagnosis and retry. `workmux team clear` forgets role assignments and reset ownership
but does not close the window or stop any process.

For a short launcher guide, run `workmux team --help`.

#### Launch workers by project phase (Linux)

Manage worker profiles on Linux with `/proc` and pidfd support. Install or
update the Workmux Pi extension (`workmux pi install`) so the workers can
register. In a project, put the launch commands in `.workmux/config.toml`:

```toml
[team.profiles.lead]
command = 'exec pi "$@"'

[team.profiles.design]
command = 'exec workmux team launch bwrap --read-only=. --read-write=notes/ -- "$@"'

[team.profiles.build]
command = 'exec workmux team launch bwrap --read-only=. --read-write=src/ --read-write=tests/ -- "$@"'
```

For the built-in Bubblewrap launcher, you can also put the options in TOML
instead of writing them in the shell command:

```toml
[team.profiles.design]
command = "exec workmux team launch bwrap"
read_only = ["."]
read_write = ["notes/"]

[team.profiles.design.pi_args]
append_system_prompt = '''
Review the design and record your findings in notes/.
'''
```

With any of these structured fields, use the command shown above without extra
flags or `"$@"`. Mount paths are passed literally. Each `pi_args` entry becomes
`--key value`, with underscores converted to hyphens and the value passed as
one string argument (for example, `agent_dir = "/var/pi"` becomes
`--agent-dir /var/pi`). Workmux does not check which Pi flags are supported.
These arguments come before the per-run Pi arguments. Use a command-only
profile for flags that take no value or that you need to repeat.

From the project root, run `workmux team new --profile lead 'Startup checks'`.
This starts the lead and reserves two empty worker panes. From the lead, run
`workmux team reset --profile design 'Design startup checks'` to start both
workers. For the build phase, run
`workmux team reset --profile build 'Implement startup checks'` to replace
both workers without renaming the window or restarting the lead. These profiles
can also be selected when resetting a team created without a profile. To return
to plain Pi, omit `--profile`: `workmux team reset 'Review implementation'`.
Workmux never chooses a reset profile automatically from the team's origin or
its previous phase.
`workmux team status` shows the reserved panes or their profiles and any
explicit mount rules reported by the launcher. `status --json` returns `null` until
both workers register, then returns their Pi PID pair. Successful reset prints
the new pair in the same format.

The required phase name is the base for the fresh worker Pi session names:
`NAME-teammate1` and `NAME-teammate2`. An explicit Pi name overrides those
defaults for both workers, and a resumed Pi session is not renamed by default.
This naming behavior is the same with and without `--profile`. For example,
`workmux team reset --profile design 'Design startup checks' -- --name 'Design review'`
uses `Design review` for both workers. In a command-only profile, the command
receives Pi arguments as shell positional parameters. Use `"$@"` to forward
both the Pi session name and other Pi arguments without splitting them. The `--`
in the command separates Bubblewrap options from Pi arguments.

Selecting a profile runs project-controlled shell code, just like running a
project script. Workmux reads `.workmux/config.toml` from the directory saved
at creation and runs each chosen `command` there with non-login `sh -c`.
Environment expansion and quoting follow normal shell rules. There is no
user-wide config or fallback; `team new` and `team reset` without `--profile`,
and all `team status` calls, do not load profile files. A custom command should
start a fresh foreground interactive Pi by default and preserve the tmux and
Workmux environment. Pass
Pi naming and resume options through the team command. Only those per-run
options determine whether Workmux supplies a default `--name`. If a profile
always resumes a Pi session and forwards the default name, Pi can rename that
existing Pi session. Workers need `tmux` on their `PATH`, access to the tmux
socket and the installed Pi extension, and PIDs visible to Workmux. Workmux sets
`WORKMUX_TEAM_PROFILE` and
`WORKMUX_TEAM_ROLE` for the command, and a unique `WORKMUX_TEAM_LAUNCH_ID` for
each Pi launch.

**Bubblewrap filesystem guardrail.** `team launch bwrap` starts Pi in the
current pane and requires `pi` and `bwrap` on `PATH` and working Linux user
namespaces. By default it shares the host filesystem without making any path
read-only, and uses the normal Pi settings and session storage. Use the repeatable
`--read-only` and `--read-write` flags to override specific paths. Paths must
be existing files or directories other than `/`; relative paths are resolved
from the current directory, and symlinks are resolved to their targets.

A child mount can override its parent, so `--read-only=. --read-write=notes/`
protects the design worker's project except for `notes/`. Paths outside the
project retain normal host access. `--read-write` does not grant permissions
the user doesn't already have. Pass Pi arguments after `--`, for example
`-- --append-system-prompt 'Record design notes in notes/'`.

The guardrail is for accidental edits, **not security isolation**. Pi keeps
network, tmux, and Peloton access and host-visible PIDs. A launch failure
never falls back to running Pi without Bubblewrap.

A failed reset prints diagnostics without publishing a partial pair. Workmux
can check that the profile exists before stopping workers, but cannot predict
whether an arbitrary shell command will succeed. Review any failure output in
the worker panes and retry with a corrected profile. Workmux refuses to replace
missing, moved, or repurposed panes and verifies ownership again when replacing
them. Teams created with `team new --profile` retain their worker panes on exit,
even after a plain reset. Teams created without a profile close worker panes
normally after a successful reset; once a worker pane is gone, reset cannot
recreate it. Profile commands must not leave background jobs behind: Workmux
checks that pane leaders and registered Pi processes exit, not that every
descendant has stopped. Close the window (for example, with `workmux team kill`)
to end a team, or use `workmux team clear` to forget its assignments without stopping
any process.

#### Mark team windows in the status bar

To display `∴` instead of the window name when a team is assigned, add this to
`~/.tmux.conf`:

```tmux
set -g window-status-format ' #I:#{?@workmux-team,∴,#{window_name}}#F '
set -g window-status-current-format ' #I:#{?@workmux-team,∴,#{window_name}}#F '
```

The window index and native tmux flags stay visible: `2:∴*` is the current
window, and `2:∴-` is the previously selected window. This does not rename
windows. If you already customize the formats, replace just `#W` with
`#{?@workmux-team,∴,#{window_name}}` to keep your styles and activity indicators.

#### Show team roles on pane borders

To show `[lead]`, `[teammate 1]`, and `[teammate 2]` on team panes,
add this to `~/.tmux.conf`:

```tmux
set -g pane-border-status top
set -g pane-border-format '#{?#{E:@workmux-team-role},[#{E:@workmux-team-role}],#{pane_title}}'
```

`#{E:@workmux-team-role}` expands to the current pane's role, or is empty for a
non-member pane. The example falls back to the normal pane title for those panes.
With this format, the sidebar also labels agent rows with their roles, for
example `✦ 2.1:[lead]`. Workmux doesn't change your border settings. To update
the role labels of an older window, run `workmux team refresh` in that window.

### Optional isolated-server workflow

From outside tmux, create a session on a separate server:

```sh
workmux --server workmux-demo session new project-a --dir /path/to/project-a --attach
```

A new server skips your tmux config and uses workmux defaults: a top status bar, mouse
support, and prefix followed by Up/Down for sessions, Left/Right for windows, c for
a new window, s for sidebar focus, %/" for splits, and Alt+1–7/Space for layouts.
These defaults are not applied when enabling an existing server.

After detaching, remove only the demonstration server with:

```sh
tmux -L workmux-demo kill-server
```

## Optional Pi integration

Install the extension on the machine where Pi runs, with `workmux` on Pi's `PATH`:

```sh
workmux pi status       # Show installation path and status without writing files
workmux pi install      # Install or update the extension
workmux pi uninstall    # Remove it later
```

Workmux manages only `extensions/workmux-notify.ts` under `~/.pi/agent`.
`PI_CODING_AGENT_DIR` selects another personal agent directory; `--agent-dir PATH`
overrides it for any of these commands. Installation preserves Pi settings and
project configuration.

Status reports conflicts and available updates, not whether Pi is installed or a
running instance has loaded the extension. Pi is the only bundled agent integration.

Run `/reload` in Pi after installing or uninstalling. Test with
`/workmux-notify-test`, then switch away from your terminal within three seconds.
Some terminals suppress desktop notifications while focused.

Notifications identify the tmux session and `window.pane` location using the same
pane label as the sidebar. For example, `✓ dml ✦ 2.2:∴teammate 1`
marks completion; `⚠ dml ✦ 2.2:∴teammate 1 — Approve deployment?`
marks a blocking dialog. Errors and interruptions use `— Error` and
`— Interrupted`; an untitled dialog uses `— Input needed`. Visible custom
`pane-border-format` labels are expanded without running `#()` jobs, with styles
removed; otherwise labels fall back to the pane title, then the window name.
Outside tmux, or if its lookup fails, the location is `Pi (DIRECTORY)` using the
working directory's basename. Notification text is sanitized and limited to 240
characters. Location lookups never delay the native bell or blocking dialogs.

During a run Pi reports working, or waiting while a blocking extension dialog
is open. Closing the dialog shows the current phase. Pi reports the final
outcome only after retries and queued continuations settle. Each publisher
owns its report; a late shutdown cannot clear a replacement's activity.

Automatic publishing requires verifiable process identity (Linux with readable
`/proc`, or macOS with access to process information). A plain manual report
without `--pid` doesn't need that access.

Pi renews active reports about every 15 seconds. After 45 seconds without a
successful update Workmux stops counting that activity, even if Pi is still
running. Verified team membership is independent. A later successful update
restores the current state. Renewal writes can cause a tmux redraw even when
the visible state hasn't changed. Idle and settled reports need no renewal.
A short prompt can open and close between samples and still ring the bell
and trigger a desktop notification attempt.

Desktop notifications default to `auto`: ordinary Pi sessions notify for blocking
dialogs and every settled run; verified live Workmux team members (including the
lead) notify only for blocking dialogs and errors. Successful completion and
interruption are quiet in teams. Clearing team assignments or moving a pane out
of its team window restores ordinary notifications.

Use `/workmux-notifications` in Pi to show the effective policy, or set one:

| Command | Desktop notifications |
| --- | --- |
| `/workmux-notifications never` | None |
| `/workmux-notifications blocked` | Blocking dialogs and errors only |
| `/workmux-notifications always` | Blocking dialogs and every settled outcome, including interruptions |
| `/workmux-notifications auto` | Team-aware default described above |

The preference is saved in the current Pi session and follows its active branch
on reload, resume, fork, and `/tree` navigation; new sessions default to `auto`.
The policy controls only OSC 9 desktop notifications: native tmux bells and sidebar
activity reports remain unchanged. `/workmux-notify-test` bypasses the policy for
diagnostics. The test reports a write attempt or a detectable failure in Pi.
A successful write to the terminal doesn't confirm that a banner appeared.

Reporting and notifications are inactive in non-interactive/RPC mode. A failed
report doesn't stop the agent.

### Reload or restart Pi panes from tmux

`workmux pi reload` requests `/reload`: it refreshes Pi resources without
replacing the executable, including in unsaved and `pi --no-session` sessions.
`workmux pi restart` starts a fresh Pi runtime on each pane's **current saved
conversation**, or replaces a fresh persistent session that has not yet written
conversation history, for example after upgrading Pi. It preserves the OS PID
and pane, but loses in-memory extension and UI state. Neither command falls back
to the other.

> **Before restarting, inspect ALL target Pi panes on the selected server.**
> Pi 1.10.0's public readiness API does not reliably expose active standalone
> `!`/`!!` shell jobs or built-in dialogs such as `/settings`. Restart can kill
> those jobs or dismiss those dialogs even when Pi reports idle. Existing reload
> also does not protect those dialogs. There is no pane selector or force flag.
> Observable active runs, queued messages, drafts (including whitespace), and
> blocking extension prompts are still skipped; these checks are not a guarantee
> that every target is inactive.

Both commands target foreground `pi` panes on the current tmux server, including
sessions **without a Workmux sidebar**. Use `--socket` or `--server` before `pi`
to select another server. Pi needs `tmux` on its `PATH`. Install or update the
integration with `workmux pi install`, then run `/reload` manually in each
already-open Pi to load the new handler. `No restart handler` or `No reload
handler` means that operation was not advertised by the running extension.

```sh
workmux pi reload
workmux pi restart
workmux --socket /path/to/tmux.sock pi restart
```

Restart resolves `pi` afresh on **each target process's inherited `PATH`**, not
the invoking shell's PATH, aliases, or newly sourced shell settings. Ambiguous
resolution through empty or relative PATH entries, missing executables,
unsupported launch arguments (including direct Node runtime flags), and explicit
command-line credentials are refused rather than guessed. It resumes
the exact saved session file, not the most recent conversation in the directory,
and does not replay initial prompts or file inputs. Do not let another Pi or
process write that same saved conversation during restart: external writes
cannot be synchronized atomically and may be incorporated when Pi reopens it.
A fresh persistent session can restart before Pi creates its JSONL file, provided
it contains only ordinary name/model/thinking setup entries. Restart creates a
new empty session identity and planned filename, preserving its current name,
model, thinking level and storage directory; it does not manufacture a saved
conversation. This also supports fresh named teammates. `pi --no-session`,
missing or unreadable saved files, custom or conversation state without a saved
file, and branches that an ordinary reopen cannot restore are skipped. Fresh
sessions launched with session selectors such as `--session` or `--session-id`
are refused rather than risking a different saved conversation. Sessions continued in a
directory different from their saved header are also refused, to avoid
reapplying trust overrides or relative resources to another project. Cwd, launch
restrictions, and environment are retained; project profiles are not run again.
A hung Pi that cannot answer is not recoverable by this command.

**There is no rollback after Pi shuts down.** A launcher can disappear or fail,
or a replacement may not load the extension. Failed execution may return to the
parent shell or close a directly launched pane. An executable wrapper that forks
rather than execs Pi is outside the PID-preservation guarantee. This mechanism
uses Node's experimental `process.execve`; it has been tested with Linux,
tmux 3.8, Pi 1.10.0, and Pi's Node 22.23.2 runtime, not arbitrary Pi builds or
launchers.

By default, both commands print a `Session`, `Index`, `Pane ID`, `Result` table
to stdout without a pager or attached client. Linked panes appear once with all
locations. `Applied` for reload means Pi acknowledged `/reload`; for restart it
means the replacement extension confirmed startup on the intended saved
conversation or verified fresh empty session with the intended settings.
It does **not** promise a changed executable version, completed TUI rendering, or
peer-message readiness. `No response` means unconfirmed, not necessarily failed;
inspect the pane before trying again. Exit 0 means the batch ran, not that every
pane applied it. There is no automatic retry or simulated terminal input.
Workmux's Python command never signals a process or respawns a pane; only an
opted-in Pi can restart itself.

For a scrollable popup, add either optional binding to `~/.tmux.conf` yourself.
Both `workmux` and `less` (with `--mouse` support) must be on tmux's `PATH`.
The popup changes presentation only, not targeting or readiness checks.

```tmux
bind-key M-r run-shell -b 'workmux --socket #{q:socket_path} pi reload --popup #{q:client_name} 2>&1'
# Optional restart binding; inspect ALL target panes before using it.
bind-key M-R run-shell -b 'workmux --socket #{q:socket_path} pi restart --popup #{q:client_name} 2>&1'
```

Prefix followed by Alt+r reloads; Prefix followed by Alt+Shift+r restarts. When
the batch finishes, its popup appears in the invoking client, capped at 85% of
its width and 75% of its height. The table shows the `window.pane` index (such as
`1.2`) and stable pane ID (such as `%26`). Use arrows to scroll vertically or
horizontally, Page Up/Down or the mouse wheel to scroll vertically, and `q` to
close.

### Manual activity reporting

Report activity explicitly from a tmux content pane:

```sh
workmux agent state working
workmux agent state waiting      # Blocking question, even without a bell
workmux agent state working      # Answered; work continues
workmux agent state completed    # Or error / interrupted
workmux agent state idle         # Clear the manual report
```

Use `--pane PANE_ID` to target a content pane and `--pid PID` to tie a report
to a process's lifetime. Only enabled sessions display activity. Manual reports
need no renewal. They don't ring a bell or replace a live Pi publisher. An outcome
classifies a pending native alert; it doesn't create one. Each pane has one
report, while the window indicator shows only its highest-priority state.

### Machine-readable activity snapshots

Read activity on a tmux server without a source pane, running
sidebar, or attached client:

```sh
workmux agent list --json
workmux --server workmux agent list --json
workmux --socket /path/to/tmux.sock agent list --json
```

The same server-selection rules apply as for other commands: inside tmux the
current server is used by default; outside tmux the default is the server named
`workmux`. These read-only commands never start a server or change alerts,
focus, options, or sidebar caches.

For a continuous stream of complete snapshots in the same format:

```sh
workmux --socket /path/to/tmux.sock agent watch --json
```

`watch` samples immediately and then about once a second. It writes and flushes
one line when the snapshot changes, including when the last agent disappears,
plus a full heartbeat at the first sample at least 10 seconds after the last
successful write. It uses a monotonic clock and does not replay transitions
between samples. There is no
background service or automatic reconnect; the process owns the stream until
you stop it with Ctrl-C (exit 130) or SIGTERM (exit 143). A closed reader ends
quietly with exit 0. If a complete frame cannot be written within three seconds,
the watcher exits nonzero rather than queueing snapshots indefinitely; the final
line can be incomplete on an interrupted or failed write.

Every frame is a complete UTF-8 JSON object followed by LF. For example, a
reachable server with no reports, verified team members or alerts might send:

```json
{"version":2,"server_id":"1234567890abcdef1234567890abcdef","agents":[],"alerts":[]}
```

- Replace the entire snapshot. Scope IDs to the current connection and opaque
  `server_id`, which changes when tmux restarts. Only enabled sessions appear.
  Keep linked locations; count each pane once per source. Labels can change.
  On Unix systems other than Linux and macOS, tmux's server PID and start
  second identify the server. Reuse of that PID within the same second
  can't be distinguished there.
- `agents` contains pane facts (`phase`, `settlement`, `health`, `role`,
  `team_context`) and the host's projected `state`: `attention`, `working`,
  `finished`, `idle`, or null for no sidebar row. Use `state` for display, not
  array length or raw phase. A stale publisher isn't a failed connection.
- `alerts` contains pending session/window locations. Show an amber row only
  when `visible` is true. A working or waiting agent or a visible settlement
  can mask an alert without clearing it. A window alert is never another agent.

See the [field definitions and example frames](tests/fixtures/activity/README.md#public-protocol).
Names and titles have control characters replaced by spaces but can still be
sensitive. The protocol excludes process IDs, ownership metadata, directories
and terminal contents. It carries current state, not notification events.

A missing server, timeout, failed query or snapshot over 4 MiB before LF
causes a nonzero exit with a diagnostic on stderr and no frame for the failed
sample. `watch` stops on these errors rather than emitting an empty snapshot or
reconnecting. Queries are also bounded to three seconds and 16 MiB of raw tmux
output, so an unusually large or slow server can fail even when the public
snapshot would fit.

### Optional macOS menu bar

The [menu app](macos/README.md) shows the app icon, then each present
category once: `♥` working, `▲` attention or a visible native alert, `✓`
finished. `? N` counts unavailable sources separately. Open the menu for
counts and locations. It doesn't attach to tmux or send desktop notifications.

Choose **Add Local** or **Add SSH** to monitor a server. SSH-only monitoring
needs neither Workmux nor tmux on the Mac. Update the app and monitored
hosts together for protocol 2. On each host, update Workmux, run
`workmux pi install` if using Pi, `/reload` those Pi sessions, and run
`workmux sidebar reload` on each enabled server. Development builds are signed
ad hoc for bundle integrity, not Developer ID signed or notarized.

### Terminal setup

Sidebar reporting works without desktop notifications or passthrough. Desktop
notifications require a terminal supporting **OSC 9 notifications**, permission
in its settings and your desktop's notification settings, and an attached terminal.
The Pi extension sends a separate bell for tmux alerts, requiring `monitor-bell on`.
To silence tmux's client bell while retaining monitored window alerts, optionally
add this to your tmux configuration:

```tmux
set -g bell-action none
```

Notification policy does not disable that separate bell or sidebar state reports.

Enable `allow-passthrough` as shown in the
[config example](#optional-tmux-configuration): `on` allows visible panes only;
`all` also allows hidden panes. This permits arbitrary terminal controls, not only
notifications, so use it only with trusted workloads.

Over SSH, configure passthrough on the machine running tmux and notification
permissions on your local desktop. Notifications travel through the terminal
connection; no desktop forwarding is needed. Nested tmux is unsupported.

### Installation safety

Install and uninstall manage only the Workmux Pi extension, preserving unrelated
files and settings. Reinstalling updates intact older copies; edited workmux
content is a conflict and must be reconciled manually. Symlinked configuration
directories are supported, but the managed extension file cannot be a symlink.

Disable other notification integrations yourself if they would cause duplicates.

## Advanced tmux configuration

The [commented config example](#optional-tmux-configuration) collects the settings
below in one place.

### Activation keybinding

The example binds prefix, Shift+w to enable the current session. Explicit socket,
pane, and client arguments identify the invoking session. `--client` shows a short
status message; run `workmux enable` in a shell for detailed warnings.

### Automatic activation

The `after-new-session` hook covers each newly created session, including the
first when the server starts. It does not activate existing sessions. Choose an
unused hook index and ensure workmux is on the server's `PATH`.

### After reloading your tmux config

Run `workmux enable` again, or use your activation binding. It adapts changed
supported bindings while leaving unsupported replacements and removed keys alone.
Existing sidebars and focus hooks are not duplicated; edited or removed workmux
focus hooks are respected. If plugins change bindings or add focus hooks after
activation, re-enable once they finish. Workmux does not reload your config.

### Binding support

Only bindings containing a single direct command are adapted:

| Native command | Supported arguments |
| --- | --- |
| `new-window` / `neww` | `-d`, `-n`, `-c`, optional shell command |
| `split-window` / `splitw` | `-b`, `-d`, `-h`, `-v`, `-c`, `-l`, `-p`, optional shell command |
| `select-layout` / `selectl` | Named standard layout, no argument, `-E`, `-n`, or `-p` |
| `next-layout` / `nextl` | No arguments |
| `previous-layout` / `prevl` | No arguments |

Directory and name formats use the invoking content pane. Detached creation,
pane sizing, shell commands, key tables, repeat flags, and notes are preserved.

Explicit targets (`-t`), full-window splits (`-f`), zoom flags (`-Z`), custom or
abbreviated layouts, `select-layout -o`, and compound or quoted command bodies
are not adapted. Unsupported direct bindings produce warnings and stay unchanged.
Unparseable `list-keys` output is skipped.

Commands nested in menus, scripts, conditionals, and templates are not rewritten
or warned about. Plugin-created direct bindings are supported once loaded, but
commands invoked inside plugins are not intercepted. Raw tmux commands can move
the sidebar; apply a workmux layout to repair it, or re-enable to add missing
sidebars. Stock tmux bindings enable without adaptation warnings.

### Navigation bindings

The optional prefix bindings use Up/Down for sessions, Left/Right for windows, and
s for sidebar focus. Previous/next session navigation includes sessions not
enabled in workmux. Session order follows session names; there is no custom
reordering UI.

### Window status indicators

To show activity beside window names, uncomment both window formats in the config
example and adapt them to your styling. The guard leaves other sessions with the
usual index, name, and flags; `enable` does not install these formats.
Linked views of a window share one status option. Workmux picks the strongest
state across the enabled links; the sidebar and menu still show each location.
The `@workmux-agent-indicator` window option contains a plain activity symbol,
without colors or Git status, and is empty when idle. It uses distinct glyphs
(`⚠` for attention, `✓` for finished, `◆` for other alerts) so the states remain
readable without color. It follows the sidebar's priority and alert-clearing
rules without changing window names.

At least one sidebar must be running on the server. The status bar shows a steady
`♥` while an agent is working; only the sidebar pulses. This works without
changing `status-interval`, even when it is zero.

## Limits and customization

- The status bar is tmux's status line, spanning the terminal at your configured
  position. Sidebars refresh activity about every 400 ms.
- Layouts require at least two cells per pane dimension. Impossible layouts leave
  the previous layout unchanged.
- Detaching preserves state. Killing the server loses sessions and workmux state;
  restoring them from disk is not supported.

Agent rows use the expanded `pane-border-format` when the pane border status
is shown. The sidebar trims surrounding whitespace and ignores tmux styles.
If the border text is blank, disabled, or uses tmux's stock format, the row
uses the pane title, then the window name. Shell command substitutions (`#()`)
are not run for sidebar labels.

Sidebars default to 36 columns and shrink in narrow windows; use a terminal at
least 40 columns wide. Truncated sidebar lines use `…`. To change the preferred
width at runtime:

```sh
tmux set-option -g @workmux-sidebar-width 30
```

Or put `set-option -g @workmux-sidebar-width 30` in your tmux config. Sidebars
adopt changes automatically. Dragging the border does not set a new preference;
it snaps back on refresh. Workmux reserves at least 20 columns for content and
four for the sidebar.

## Upgrading and troubleshooting

Bindings find `workmux` through tmux's `PATH`, but running sidebars keep their old
code and Python environment. After upgrading, use the **updated installation**
to restart workmux sidebars on the current server:

```sh
workmux sidebar reload
# Outside tmux, select the server if it is not named workmux:
workmux --socket /path/to/tmux.sock sidebar reload
```

Reload preserves pane IDs, layout, focus, zoom, and content processes, but resets
sidebar selection and caches. It needs no attached client or source pane. Missing
sidebars are not recreated; use `workmux enable` for that. Reload does not reload
tmux config, reconcile bindings, or reload agent integrations.

Keep the old Python environment until its sidebars have been reloaded. Nix users
may also need fresh content shells if old store paths shadow the updated command.
If tmux cannot find the installed command, check its `PATH` from inside the session:

```sh
tmux show-environment -g PATH
tmux set-environment -g PATH "$PATH"
```

## References

See the [tmux manual](https://man.openbsd.org/tmux) and
[tmux hooks documentation](https://github.com/tmux/tmux/wiki/Events) for tmux
configuration details. Run `workmux --help` or a subcommand's help for command
syntax.
