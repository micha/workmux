# Workmux menu for macOS

An optional, menu-bar-only app for macOS 13+. It reads Workmux activity from
local tmux servers, trusted hosts over SSH, or both, without attaching a terminal
or changing tmux alerts. Workmux and tmux must be installed on each monitored
host; neither is bundled. SSH-only monitoring needs neither on the Mac. Use the
same reviewed revision of the producer and app: snapshots require the separate
`has_native_alerts` field for native-window alerts.

## Build or obtain a reviewed app

On a Mac with the Swift/Xcode command-line tools, from a clean checkout of the
reviewed revision:

```sh
swift test --package-path macos
scripts/build-macos-app.sh
```

The script builds a release executable for the current architecture and writes
`macos/dist/WorkmuxMenu-<full-commit>-<architecture>.zip`. An optional output
directory is its only argument. It verifies the executable and menu-only plist
again after extraction; it does not install or launch anything.

Approved `ci/menu/**` builds provide the same zip inside a
`WorkmuxMenu-<full-commit>-<architecture>` Actions artifact, retained for seven
days. Match the reviewed commit and your Mac's architecture. Extract the app
archive and open `WorkmuxMenu.app`. This is an unsigned, unnotarized development
build, not a public release. If macOS blocks it, build the reviewed revision
locally or leave launch verification pending; do not weaken system protections.

Use the [desktop acceptance checklist](ACCEPTANCE.md) for exact-revision build
checks, an isolated remote-only Lima fixture, optional local/mixed sources,
visuals, recovery and cleanup. Desktop results remain pending until recorded.

## Opt in to monitoring

First launch with no settings shows setup guidance and starts no watcher. Choose
**Open Settings…** to create or open:

```text
~/Library/Application Support/WorkmuxMenu/sources.json
```

The app creates only `{"sources": []}`; it never discovers servers. Adapt
[sources.example.json](sources.example.json), save, then choose **Reload**.
Reload validates the entire file before stopping any working watcher. An invalid
file leaves the active configuration and counts unchanged and displays a
payload-free error. **Open Settings…** never overwrites an existing file.

Each source requires:

- A unique, nonblank `id` and unique, nonblank `label` (no surrounding whitespace
  or control characters).
- `kind: "local"` or `kind: "ssh"`, and an absolute `executable` path to the
  installed `workmux` on the monitored host. `~`, environment variables and shell
  expressions are not expanded.
- Exactly one `server` name or absolute `socket` path, resolved on that host.
  To monitor the ordinary tmux server use `server: "default"`; the separate
  Workmux isolated server is usually `server: "workmux"`.

For a socket source, replace the example's `server` field with, for example,
`"socket": "/absolute/path/to/tmux.sock"`. Do not include both. Unknown fields,
null values, duplicate IDs/labels, files over 1 MiB and more than 64 sources are
rejected. Configure one source per distinct server; aliases are not deduplicated.
Keep snapshots and settings out of diagnostic logs: names, titles and paths may
be sensitive.

### Local sources

A local source may set an absolute `tmuxDirectory`, the directory containing
`tmux`. GUI launches do not load shell profiles. The child PATH is this directory
followed by `/usr/bin:/bin:/usr/sbin:/sbin`; without it only that baseline is used.
A directory cannot contain `:`. Other launch environment values are preserved
except `TMUX` and `TMUX_PANE`; the selector is always explicit. Local sources
must not set `host`.

### SSH sources

An SSH source adds `"host": "devbox"`, naming an existing, trusted SSH config
alias. Use an alias made from ASCII letters, digits, dots, underscores and
hyphens, beginning with a letter or digit; do not include a username, port,
address expression or SSH options. Configure connection details in your existing
SSH configuration, not in `sources.json`. `tmuxDirectory` is local-only and is
rejected for SSH sources.

Before adding a source:

1. Install Workmux and tmux on the target and enable the intended tmux server.
   Use the remote absolute Workmux path in `executable`; use `server: "default"`
   for a normal shell's tmux server, not automatically `server: "workmux"`.
2. Verify the host's identity and configure its known-host entry outside the app.
   Authentication must already work noninteractively, for example through a
   configured key and an available, unlocked SSH agent. The app does not prompt,
   accept unknown host keys, store passwords or edit SSH settings.
3. Check the alias and read-only producer from a terminal, substituting your
   alias, remote executable and selector:

   ```sh
   /usr/bin/ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes \
     -o UpdateHostKeys=no -o VerifyHostKeyDNS=no devbox \
     "'/absolute/path/to/workmux' '--server=default' 'agent' 'list' '--json'"
   ```

   This passes one remote-command string, with each remote argument single-quoted.
   For customized manual commands, quoting for the local and remote shells is
   separate: protect the outer string from local expansion and encode embedded
   remote single quotes as `'\''`. Local argv boundaries alone do not preserve
   remote arguments. The app handles both levels automatically, keeping paths
   and selectors containing spaces or shell metacharacters literal.

   The remote noninteractive environment must find `tmux` on PATH and print only
   the JSON result on stdout. Fix shell startup banners or missing remote tools
   before using the app.

The app starts the system `/usr/bin/ssh` without a PTY, with noninteractive
authentication and strict host-key checking. One SSH child streams the fixed
`agent watch --json` operation per source; it does not reconnect every refresh.
No arbitrary command templates, embedded SSH client, discovery, or forwarding
service is provided. Use only SSH configurations you trust, including any
proxy commands they contain.

## Operation and current limits

One child per source runs only the fixed `agent watch --json` operation. Local
children use argv directly, never a shell. SSH uses local argv and one remote
shell command with each argument quoted separately. Each valid full snapshot
updates the menu, including while closed. Linked locations remain visible but
a pane counts once per source; identical pane IDs on different sources count
independently. Empty means a successful empty snapshot, not a failed connection.
Idle team members are visible without contributing to activity totals.

The closed menu-bar label always keeps the Workmux app icon. After it, native
monochrome symbols appear in a fixed order: filled heart for working agents,
filled triangle for attention agents or unclassified native-window alerts,
then checkmark for finished agents. This maps sidebar hearts to hearts, green
triangles to checkmarks, and red or amber/yellow triangles to triangles. Each
symbol appears at most once, and categories are independent: simultaneous
working, attention/native alerts and finished activity shows all three.
Finished does not imply success. With no activity, native-window alerts or
unavailable sources, only the app icon remains. Numeric agent counts remain in
the expanded menu and VoiceOver labels; native-window alerts are described
separately and never counted as agents. The separate `? N` unavailable-source
indicator is unchanged.

A failed child, invalid stream or freshness timeout marks only that source
**Offline**, removes its rows and counts, and retries automatically; healthy
sources continue. A source must deliver its first valid frame within 30 seconds
of launch and another within 30 seconds of each valid frame. Receipt time is
measured locally with a monotonic clock that includes sleep, not a remote clock.
On wake, the app rechecks freshness immediately; it does not restart sources
that are still fresh. Unavailable sources have unknown counts, never zero.

Retries use independent capped exponential backoff with random jitter: the first
wait is 0.5–1 second, then 1–2, 2–4, 4–8 and 8–16 seconds, capped at 15–30 seconds.
Any valid frame, including an empty snapshot, resets the backoff. The previous
child is stopped and reaped before any replacement starts; cleanup can extend
the wait. Choose **Reload** to reconnect manually after validating the settings.
Reload, source removal and **Quit Workmux** invalidate old callbacks and cancel
pending retries. Normal macOS application termination waits for owned children
to be cancelled and reaped before exit.

Activity mirrors Workmux's live alert semantics, not a durable inbox; finished
does not imply success. Missing remote Workmux, authentication or host-key
failures, unexpected stdout and connection loss all make that source unavailable;
none are a successful empty result. The app drains but does not retain stderr.
Use the terminal check above for diagnosis; do not disable host verification.

Offline fake-SSH tests cover command arguments and connection failures without
accounts or network access. Hosted builds verify compilation, tests and archive
structure, not real SSH connectivity, Finder launch, menu visuals, VoiceOver,
closed-menu redraws, macOS 13 runtime behavior or sleep/wake. Those checks remain
pending until tested on a Mac.
