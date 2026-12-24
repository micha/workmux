# Workmux menu for macOS

An optional, menu-bar-only app for macOS 13+. It reads Workmux activity from
local tmux servers, trusted hosts over SSH, or both, without attaching a terminal
or changing tmux alerts. Workmux and tmux must be installed on each monitored
host; neither is bundled. SSH-only monitoring needs neither on the Mac.

## Build or obtain a reviewed app

On a Mac with the Swift/Xcode command-line tools, from a clean checkout of the
reviewed revision:

```sh
swift test --package-path macos
scripts/build-macos-app.sh
```

The script builds a release executable for the current architecture and writes
`macos/dist/WorkmuxMenu-<full-commit>-<architecture>.zip`. An optional output
directory is its only argument. It signs the assembled app ad hoc, then checks
the signature, executable and menu-only plist after extraction. It does not
install or launch anything.

Approved `ci/menu/**` builds provide the same zip inside a
`WorkmuxMenu-<full-commit>-<architecture>` Actions artifact, retained for seven
days. Match the reviewed commit and your Mac's architecture. Extract the
download and its inner zip into separate, empty directories. In the directory
containing the app, check the bundle before opening it in Finder:

```sh
/usr/bin/codesign --verify --deep --strict --verbose=2 WorkmuxMenu.app
```

If verification fails, don't launch that copy. An ad-hoc signature checks
bundle integrity, not publisher identity. This development build has no
Developer ID signature or notarization. If macOS blocks it, build the reviewed
revision locally or leave launch verification pending; don't weaken system
protections.

Use the [desktop acceptance checklist](ACCEPTANCE.md) for exact-revision build
checks, an isolated remote-only Lima fixture, optional local/mixed sources,
visuals, recovery and cleanup. Desktop results remain pending until recorded.

## Add a source

Open the app from Finder. With no sources, it shows the menu icon and starts
nothing. Choose **Add Local** or **Add SSH**. If you already have a source,
open **Settings…** and choose either button at the top of the **Sources**
sidebar. Save once; monitoring starts immediately and resumes silently on the
next launch. A valid but unreachable source can be saved. You don't need to
edit JSON or run a connection test first.

Install current Workmux and tmux on each **monitored host** and enable the
sessions you want to see. Both the app and producer must speak protocol 2.
Update the app and the monitored host if versions differ; exact build IDs
needn't match. See [updating the Pi integration](../README.md#optional-macos-menu-bar).

### Local sources

Choose **Add Local** for tmux on this Mac. The ordinary server name is
`default`; enter `workmux` for the separate Workmux server, or another
server name. Use **Advanced** for an absolute socket path or tool overrides.
The app runs the watcher directly, without a shell or an attached client.

### SSH sources

Choose **Add SSH** and enter an existing trusted host alias such as `devbox`.
Use ASCII letters, digits, dots, underscores and hyphens, starting with a
letter or digit. Set the username, port, identity and any proxy commands in
your existing SSH configuration, not in the alias field. Leave **Label** blank
to use the alias. Choose the tmux server on that host.

The app contacts only sources you choose. It runs system `/usr/bin/ssh` without
a terminal, uses your SSH configuration, agent and known hosts, and requires
noninteractive authentication and strict host-key verification. It doesn't
store credentials, accept new host keys or enumerate hosts. Configure trust
and unlock any required key outside the app. Don't disable host verification.
A failed SSH connection alone can't establish an authentication failure.

### Tool lookup and Advanced

The app looks for `workmux` and `tmux` **on the selected machine** when
connecting, including on retry. It runs a fixed login-shell lookup. Trust the
shell startup files and SSH configuration; startup scripts should not prompt or
print banners to stdout. The lookup allows 10 seconds and 16 KiB of output.
After lookup, one watcher uses that login PATH and streams the fixed
`agent watch --json` operation. SSH arguments are individually quoted; there
are no editable command templates.

If a tool isn't found, open **Settings…** and use **Advanced**. Specify the
absolute Workmux executable on that machine to skip automatic lookup. If tmux
isn't on the watcher's PATH, specify the directory containing `tmux`, not
the file itself. On a Mac launched from Finder, don't assume your interactive
shell's PATH is available. Paths are literal; don't use `~` or shell variables.

## Read the menu

The [Lucide Bot](https://lucide.dev/icons/bot) icon is always first. Each
activity category appears **once**, in this order:

| Glyph | Meaning |
| --- | --- |
| ♥ | At least one working agent |
| ▲ | An agent needs attention or there's a visible native window alert |
| ✓ | Finished |

For example, `♥ ▲ ✓` can come from three agents in one window. A question
during a run replaces that agent's heart with a triangle until answered or
cancelled, even if tmux clears the window's bell. A settled run shows only
while a native alert is pending. An alert masked by an agent doesn't add
another triangle. With no activity and all sources healthy, only the icon
remains. `? 1` means one source is unavailable or connecting; it's not an
agent count.

Open the menu for totals and locations grouped by source and session. Linked
panes keep all their locations but count once per source. A window-only
alert doesn't count as an agent. Idle teammates are dim and don't contribute
to totals. A teammate's `!` indicates context use: amber at 50–<65%, red at
65% or above. A stale publisher has stopped renewing active reports for
45 seconds; its activity is excluded even if the source is healthy.

The menu is read-only. It doesn't focus a pane, clear an alert, request
notification permission or replay events. [Pi desktop notifications](../README.md#terminal-setup)
travel separately through the terminal.

## Settings and recovery

- In **Settings…**, edit a label or choose **Move Up** or **Move Down** without
  reconnecting. Editing a connection replaces only its watcher. Removing a
  source stops monitoring, not tmux; use **Undo Removal** to restore the last
  source removed during this launch. Invalid settings or a failed write leave
  working monitoring in place.
- On connection failure or 30 seconds without a valid frame, the app removes
  just that source from live results. It measures receipt time locally and
  rechecks on wake. Transient failures retry with randomized backoff capped
  at 30 seconds. Use **Retry Now** rather than restarting the app. A protocol
  mismatch needs an update before retrying.
- The previous child is reaped before replacement. **Quit** cancels pending
  lookups, watchers and retries and waits for cleanup.

The app stores settings atomically in
`~/Library/Application Support/WorkmuxMenu/sources.json`.
The [example](sources.example.json) shows the file shape. Each source has
a generated `id`, unique `label`, `kind` (`local` or `ssh`), exactly one
`server` or absolute `socket`, and a `host` for SSH only. Omit `executable`
for automatic lookup. Optional `tmuxDirectory` is an absolute directory
without `:` on the monitored machine. Nulls, unknown keys, duplicate IDs or
labels, files over 1 MiB and more than 64 sources are rejected. Use one source
per distinct server; aliases aren't deduplicated. Keep settings and activity
payloads out of logs; labels and paths can be sensitive.
