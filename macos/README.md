# Workmux menu for macOS

An optional, menu-bar-only app for macOS 13+. It reads local Workmux activity
without attaching a terminal or changing tmux alerts. Workmux and tmux must be
installed on the monitored Mac; neither is bundled. SSH sources are not supported
in this version.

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
- `kind: "local"` and an absolute `executable` path to the installed `workmux`.
  `~`, environment variables and shell expressions are not expanded.
- Exactly one `server` name or absolute `socket` path. To monitor the ordinary
  tmux server use `server: "default"`; the separate Workmux isolated server is
  usually `server: "workmux"`.
- Optional absolute `tmuxDirectory`, the directory containing `tmux`. GUI launches
  do not load shell profiles. The child PATH is this directory followed by
  `/usr/bin:/bin:/usr/sbin:/sbin`; without it only that baseline is used. A directory
  cannot contain `:`. Other launch environment values are preserved except
  `TMUX` and `TMUX_PANE`; the selector is always explicit.

For a socket source, replace the example's `server` field with, for example,
`"socket": "/absolute/path/to/tmux.sock"`. Do not include both. Unknown fields,
null values, duplicate IDs/labels, files over 1 MiB and more than 64 sources are
rejected. Configure one source per distinct server; aliases are not deduplicated.
Keep snapshots and settings out of diagnostic logs: names, titles and paths may
be sensitive.

## Operation and current limits

One child per source runs only the fixed `agent watch --json` operation using
argv, never a shell. Each valid full snapshot updates the menu, including while
closed. Linked locations remain visible but a pane counts once per source.
Empty means a successful empty snapshot, not a failed connection. Idle team
members are visible without contributing to activity totals.

A failed child or invalid stream marks only that source **Offline** and removes
its counts; healthy sources continue. Choose **Reload** to reconnect manually.
Reload stops and reaps the old children before replacements start. **Quit
Workmux**, including normal macOS application termination, cancels and reaps
owned children before exit.

This version has no retries, freshness deadlines or sleep/wake recovery. A silent
or hung child can leave its last snapshot displayed as live until reload. These
recovery features precede SSH support. Activity mirrors Workmux's live alert
semantics, not a durable inbox; finished does not imply success.

Hosted builds verify compilation, tests and archive structure, not Finder launch,
menu visuals, VoiceOver, closed-menu redraws, macOS 13 runtime behavior or
sleep/wake. Those desktop checks remain pending until tested on a Mac.
