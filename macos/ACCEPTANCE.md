# Mac desktop acceptance

Use this checklist for one reviewed revision. These are operator-run checks, not
an installer or an automated desktop test. **Hosted CI and desktop checks for
the final revision are PENDING until their evidence is recorded.** A successful
older build, fake-SSH test or preview does not pass a live desktop check.

## 1. Match the reviewed build

Record the full reviewed commit, Actions run URL/conclusion, artifact name,
runner label/architecture, and Swift/Xcode versions. The artifact must be
`WorkmuxMenu-FULL_COMMIT-ARCHITECTURE` from that exact commit; retention is seven
days. Match the Mac's architecture (`uname -m`). Extract the artifact download,
then its enclosed app zip, into a temporary directory.

If the artifact expired or macOS blocks this unsigned, unnotarized app, build
locally instead; do not remove quarantine or weaken system protections. Use a
separate clean checkout on the Mac, not a shared Lima checkout. In its root:

```sh
reviewed=REPLACE_WITH_FULL_REVIEWED_COMMIT
test "$(git rev-parse HEAD)" = "$reviewed" &&
test -z "$(git status --porcelain --untracked-files=normal)" &&
swift build --package-path macos &&
swift test --package-path macos &&
scripts/build-macos-app.sh
```

Record `swift --version`, `xcodebuild -version`, architecture and test results.
Earlier hosted checks used `macos-15` arm64, Swift 6.1.2 and Xcode 16.4; those are
not evidence for the final revision or a different local toolchain.
The script verifies the extracted executable, revision, architecture and
menu-only plist and writes `macos/dist/WorkmuxMenu-FULL_COMMIT-ARCHITECTURE.zip`;
it neither installs nor launches the app. This reproduces the build procedure
and revision, not necessarily byte-identical archives across SDKs/toolchains.
The plist inside `WorkmuxMenu.app/Contents/Info.plist` must contain the expected
`WorkmuxRevision`, `WorkmuxArchitecture`, `LSUIElement: true` and minimum macOS
version `13.0`.

## 2. Isolate settings and prepare remote-only monitoring

Use a disposable macOS test account with no existing WorkmuxMenu settings and
an **already configured, trusted SSH alias to Lima**. The app always uses that
account's `~/Library/Application Support/WorkmuxMenu/sources.json`; it has no
settings-path override. Do not overwrite real settings, change SSH configuration
for this test, or assume a shell `HOME` override isolates a Finder launch. If
these prerequisites are unavailable, leave the affected checks **PENDING**.

Follow the [SSH prerequisites](README.md#ssh-sources): establish host identity
outside the app, provision known hosts and noninteractive authentication, and
verify that the remote noninteractive PATH finds tmux. Never bypass host-key
checking. Remote-only monitoring requires neither Workmux nor tmux on the Mac.
The reviewed Workmux producer and tmux 3.8+ must already be installed in Lima.
Confirm the installed producer's provenance and `agent watch --help` support,
including its required `has_native_alerts` field. Use the matching reviewed
producer/app revision; older snapshots without this field are rejected, not
silently treated as having no native alerts. Do not substitute a
checkout launcher for installed-producer acceptance; leave that gate **PENDING**.

In a Lima terminal, start a Bash shell and create the disposable fixture below.
Replace only the absolute Workmux executable. Keep this shell open so its
variables/functions remain available. Every mutation targets the fresh private
socket, never a normal/default tmux server or a real agent pane.

```sh
WORKMUX=/absolute/installed/path/to/workmux
"$WORKMUX" agent watch --help >/dev/null || exit 1
FIXTURE=$(mktemp -d /tmp/workmux-menu.XXXXXX)
SOCKET="$FIXTURE/tmux.sock"
mkdir "$FIXTURE/home"
mkfifo "$FIXTURE/events"
fx_env() {
  env -u TMUX -u TMUX_PANE HOME="$FIXTURE/home" \
    XDG_CONFIG_HOME="$FIXTURE/home/.config" ENV=/dev/null BASH_ENV=/dev/null "$@"
}
fx_tmux() { fx_env tmux -S "$SOCKET" "$@"; }
fx_workmux() { fx_env "$WORKMUX" --socket "$SOCKET" "$@"; }
trap 'fx_tmux kill-server 2>/dev/null || true' EXIT
CONTROL_PANE=$(fx_tmux -f /dev/null new-session -d -x 140 -y 40 \
  -s menu-acceptance -n control -c "$FIXTURE" -P -F '#{pane_id}' sleep 86400)
SESSION=$(fx_tmux display-message -p -t "$CONTROL_PANE" '#{session_id}')
CONTROL=$(fx_tmux display-message -p -t "$CONTROL_PANE" '#{window_id}')
PANE=$(fx_tmux new-window -d -P -F '#{pane_id}' \
  -t "$SESSION:" -n agent -c "$FIXTURE" \
  sh -c 'exec 3<>"$1"; exec cat <&3' sh "$FIXTURE/events")
PID=$(fx_tmux display-message -p -t "$PANE" '#{pane_pid}')
fx_tmux set-option -g monitor-bell on
fx_workmux enable --pane "$PANE"
fx_workmux agent state working --pane "$PANE" --pid "$PID"
```

This enables sidebars only in the fixture. `PID` is the fixture pane's live
`cat` process, not the Mac terminal's `$$`; reports expire when that process
exits. Pane/window targets are stable tmux IDs. Keep the control window selected
and do not attach a client: native alerts in a selected window may be cleared.
Use a terminal-only watcher probe if desired; print counts, not snapshot payloads:

```sh
fx_workmux agent watch --json | python3 -u -c '
import json, sys
for line in sys.stdin:
    print("agents:", len(json.loads(line)["agents"]), flush=True)
'
```

The initial count is one, with an unchanged heartbeat about every ten seconds.
Stop this probe with Ctrl-C before testing the app; it is separate from the
app-owned watcher.

On the Mac, launch the extracted app **from Finder**. Check setup guidance and no
watcher before configuring a source. Choose **Open Settings…**, replace the empty
sources array with the following, substitute the alias, remote executable and
actual value of `SOCKET` from Lima, save, and choose **Reload**:

```json
{
  "sources": [{
    "id": "lima-acceptance",
    "label": "Lima acceptance",
    "kind": "ssh",
    "host": "YOUR_TRUSTED_LIMA_ALIAS",
    "executable": "/absolute/installed/path/to/workmux",
    "socket": "/tmp/workmux-menu.REPLACE/tmux.sock"
  }]
}
```

- [ ] Finder launch creates a menu-bar item without a Dock icon or ordinary app
  window.
- [ ] The source becomes live, grouped under its tmux session, with one working
  row and expanded-menu totals `⚠ 0  ♥ 1  ✓ 0`, without any attached tmux client.
  The closed menu-bar label retains the Workmux app icon followed by one native
  filled heart, with no numeric activity counts.
- [ ] In a process viewer, identify the app-owned SSH child and remote watcher;
  record PID-only identities for later lifecycle checks, not command arguments
  or stream contents. There is one watcher connection for this source, not a new
  SSH connection per sample.

## 3. Exercise reports, alerts and closed-menu updates

Run each command in the fixture shell and allow a few seconds per sample.
Writing to the FIFO makes the fixture's `cat` emit an actual bell; it does not
inject terminal input or forge alerts.

1. Close the menu, then report attention in the unselected agent window:

   ```sh
   fx_workmux agent state attention --pane "$PANE" --pid "$PID"
   ```

   Without an alert, the row disappears and counts are zero; the closed label
   shows only the Workmux app icon. Observe that before ringing the bell:

   ```sh
   printf '\a' > "$FIXTURE/events"
   ```

   Check the **closed** menu-bar label retains the app icon followed by one
   native filled triangle, with no heart or numeric activity counts. Open it
   and check the attention row and totals `⚠ 1  ♥ 0  ✓ 0`.
2. Report finished; the still-pending bell keeps it visible:

   ```sh
   fx_workmux agent state finished --pane "$PANE" --pid "$PID"
   ```

   Check the closed label shows the app icon followed by one native checkmark;
   the expanded menu still shows totals `⚠ 0  ♥ 0  ✓ 1`. The checkmark means
   finished, not successful. Repeated reads/opening the menu must not clear
   the alert.
3. Clear the native alert by selecting its window, then return to control:

   ```sh
   WINDOW=$(fx_tmux display-message -p -t "$PANE" '#{window_id}')
   fx_tmux select-window -t "$WINDOW"
   fx_tmux select-window -t "$CONTROL"
   ```

   Check the row disappears and live counts become zero, not Offline; the
   closed label returns to the app icon alone. The finished report still
   exists, demonstrating report versus native-alert state.
4. Report working, check it reappears without a new bell, then clear the report:

   ```sh
   fx_workmux agent state working --pane "$PANE" --pid "$PID"
   ```

   Observe the working row and app icon followed by a filled heart before
   clearing it:

   ```sh
   fx_workmux agent state idle --pane "$PANE"
   ```

   Check live **No visible agents** and zero expanded-menu totals; the closed
   label shows only the app icon. Ordinary non-team idle reports clear activity;
   they do not create idle team rows. This is a live sidebar mirror, not a durable
   inbox: a prompt in a selected tmux window can go uncounted even with Terminal
   in background.

5. With the ordinary agent report still cleared, ring a native alert:

   ```sh
   printf '\a' > "$FIXTURE/events"
   ```

   The sidebar's amber/yellow native-alert triangle maps to one native filled
   triangle after the app icon in the closed menu. The expanded menu and
   VoiceOver must describe native-window alerts separately, with zero agent
   counts and no fabricated agent row. Clear it by selecting `"$WINDOW"`, then
   return to `"$CONTROL"` as in step 3; the closed label returns to icon-only.

## 4. Visual and accessibility checks

- [ ] Check open and closed-menu updates, readable light/dark appearance, and
  VoiceOver's count, state, location and unavailable-source descriptions. Symbols
  must use native monochrome images, not emoji/text replacements; the existing
  Workmux app icon stays present in every state.
- [ ] Using three disposable fixtures with distinct sockets and source IDs/labels,
  keep one working, one attention and one finished. Preserve pending bells for
  attention/finished. The closed label must show app icon, filled heart, filled
  triangle, checkmark in that order. Toggle reports and clear/recreate native
  alerts as needed to check all eight category combinations. Selecting the agent
  window, then returning to control, clears its alert; emit another bell when
  restoring attention/finished or a native-only alert. Clearing a report alone
  leaves a pending bell as an amber/yellow native alert, so icon-only zero needs
  both all reports and all native alerts cleared. Repeat with a native-only
  amber/yellow alert in place of the attention report. More than one
  agent in a category, multiple native alerts, or simultaneous red attention
  and amber/yellow native alerts must not repeat a symbol. Numeric agent totals
  remain available in the expanded menu and VoiceOver; native alerts remain
  separate. Check these updates while the menu is closed.
- [ ] Set a long literal Unicode title in the private fixture, report working,
  and check truncation, wrapping and hover text rather than Markdown rendering:

  ```sh
  fx_tmux select-pane -t "$PANE" -T 'Review 調査 🧑🏽‍💻 [literal] *title* — a deliberately long acceptance label repeated repeated repeated'
  fx_workmux agent state working --pane "$PANE" --pid "$PID"
  ```

- [ ] Check scrolling with enough fixture rows to exceed the popover; **Open
  Settings…**, **Reload** and **Quit Workmux** stay reachable outside the list.
  Additional detached dummy windows can run `sleep 86400` using the same
  `new-window`, `enable` and `agent state working` pattern, each with its own
  returned pane ID and live pane PID.
- [ ] In Xcode, open `macos/Package.swift` and inspect the existing
  `WorkmuxMenuUI/WorkmuxMenuPreviews.swift` previews: idle rows are dim without
  an activity symbol/count; context `!` stays undimmed, amber at 50–<65%, red at
  ≥65%, and absent below 50%/unknown. Inspect no-sources, empty, connecting,
  offline, partially unavailable, long-label and many-row states.

Record preview checks as **preview-only**, not live producer/SSH verification.
Do not forge team registration/context metadata or launch model-backed teams
for this fixture. Unavailable preview/VoiceOver/scrolling checks stay **PENDING**.

## 5. Recovery, local/mixed sources and lifecycle

- [ ] While working is visible, destroy **only the private fixture server** with
  `fx_tmux kill-server`. The source becomes Offline with unknown counts (`? 1`),
  not a successful zero-agent snapshot, and stale rows disappear. With only this
  source configured, the closed label keeps the app icon and `? 1`, not a stale
  heart.
- [ ] Recreate the fixture at the same socket using section 2's commands from
  `CONTROL_PANE=` onward (refresh every saved ID/PID), then report working.
  Automatic retry restores it without Reload; backoff is capped at 15–30 seconds,
  plus bounded cleanup/startup time.
- [ ] For independent recovery, create a second private fixture in a second
  Lima shell (fresh `FIXTURE`/`SOCKET`, distinct source ID/label). Keep reporting
  on that source while restarting the first; its counts and rows stay live.
- [ ] If Workmux/tmux are already available on the Mac, repeat the fixture there
  for local-only, then local-plus-SSH settings. Use `kind: "local"`, an absolute
  local `executable`, its separate local `socket`, and `tmuxDirectory` when tmux
  is outside the GUI PATH. Omit `host`. Use the
  [local source schema](README.md#local-sources). Otherwise mark these **PENDING**;
  do not install tools solely to imply remote-only requires them.
- [ ] Sleep the Mac for over 30 seconds with a working row, then wake. Expired
  counts must become unknown until a fresh snapshot arrives; live data recovers
  automatically. A fresh frame may arrive before you can open the menu, so an
  observed recovery alone does not prove the transient stale-state check.
- [ ] With a working source, make the temporary settings invalid and Reload.
  Check a payload-free error and unchanged active connection/counts. Restore
  valid settings; repeatedly Reload and check no overlapping watchers.
- [ ] Remove a source and Reload: its rows disappear and its old local child and
  remote watcher exit. Restore it and check a fresh connection. Quit during a
  retry, then relaunch and Quit while live; app-owned children and corresponding
  remote watchers must exit, with no later retry or orphan. Check the recorded
  PIDs in the process viewer; do not kill unrelated processes.

## Troubleshooting and cleanup

| Symptom | Check |
| --- | --- |
| App will not launch | Match architecture/revision; build the clean reviewed revision locally or leave launch PENDING. Do not bypass macOS protections. |
| Source never becomes live | Run the strict noninteractive SSH terminal check in the [app guide](README.md#ssh-sources), using this fixture's socket. Check trusted alias, unlocked credentials, remote absolute executable, tmux PATH and unexpected shell stdout. Never disable host verification. |
| Live source has no attention/finished row | Confirm the fixture session is enabled, its report exists and its unselected window has a native bell alert. A selected window's alert may already be clear. Working needs no alert. |
| Offline instead of empty | Missing server, EOF, invalid data and no valid frame within 30 seconds are failures. Recreate the private server; allow independent retry or choose Reload. |
| Terminal works but local Finder launch fails | Supply the absolute local executable and `tmuxDirectory`; GUI processes do not read shell profiles. |
| Reload is rejected | Validate the whole file against the [settings schema](README.md#opt-in-to-monitoring); the old configuration intentionally remains active. |

Quit the app first and verify its children exit. Stop any terminal watcher probe.
For **each** fixture shell, run `fx_tmux kill-server` if still alive, then
`rm -rf -- "$FIXTURE"` only after confirming it is the temporary directory this
check created. Then disable the now-unneeded exit trap with `trap - EXIT`.
Remove only the disposable account's temporary settings and
extracted/build artifacts you created. Preserve real SSH, tmux, Pi settings and
profiles; no plugin install or global installation is needed.

## Acceptance record

Record PASS / FAIL / PENDING per section, date, reviewed full commit, exact run
URL/conclusion/artifact, runner architecture and toolchain, desktop macOS version
and architecture, and local build results if used. Distinguish live SSH/local,
preview-only and automated evidence. Record counts/outcomes and PID-only cleanup
results, **not** settings, snapshot payloads, names, titles, paths, credentials or
SSH logs. An automated pass does not clear an untested desktop or macOS 13 gate.
