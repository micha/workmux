# Mac desktop acceptance

Test **one reviewed revision**. Hosted CI, Linux fixtures and previews aren't
substitutes for Finder launch, a real SSH connection or a closed status item.
Record untested checks as **PENDING**. Use a disposable macOS test account
with no WorkmuxMenu settings and an already trusted SSH alias to Lima. Never
change a real user's configuration, attach to their tmux server or bypass SSH
host-key checks. Changing shell `HOME` doesn't isolate a Finder launch.

## 1. Verify the build

Record the full commit, Actions run URL and conclusion, runner label and
architecture, Swift and Xcode versions, and artifact name
`WorkmuxMenu-FULL_COMMIT-ARCHITECTURE`. Match `uname -m`. Extract both zip
layers into fresh, separate directories. Run the [bundle signature check](README.md#build-or-obtain-a-reviewed-app)
on the extracted **app**, not just the executable. If verification fails,
record the error and stop. Passing verifies integrity, not Gatekeeper approval.

Artifacts expire after seven days. If unavailable or macOS blocks this ad-hoc
signed build, build locally from a clean, separate checkout on the Mac; never
weaken system protections or use a shared Lima checkout:

```sh
reviewed=REPLACE_WITH_FULL_REVIEWED_COMMIT
test "$(git rev-parse HEAD)" = "$reviewed" &&
test -z "$(git status --porcelain --untracked-files=normal)" &&
swift build --package-path macos &&
swift test --package-path macos &&
scripts/build-macos-app.sh
```

Record local tool versions and results separately. The extracted
`WorkmuxMenu.app/Contents/Info.plist` must match `WorkmuxRevision`,
`WorkmuxArchitecture`, `LSUIElement: true` and minimum macOS 13.0. A successful
build on a newer OS isn't a macOS 13 desktop test.

## 2. Connect from Finder

- [ ] Launch the extracted app from Finder. With no sources, expect the icon,
  **Add Local** and **Add SSH**, no Dock icon, no setup window, no watchers,
  no host enumeration and no request for notification permission.
- [ ] Test SSH-only first, without local Workmux or tmux. Use the
  [SSH prerequisites](README.md#ssh-sources). Confirm the *installed* Workmux
  in Lima is the reviewed revision, with tmux 3.8+ and `agent watch --json`.
  An older installation or checkout launcher isn't installed-producer evidence.

In a Bash shell in Lima, set `WORKMUX` to that executable. Keep the shell open.
Every command below targets a private socket. The FIFO emits an actual terminal
bell, not a fabricated tmux flag. Do not attach to this server.

```sh
WORKMUX=/absolute/installed/path/to/workmux
"$WORKMUX" agent watch --help >/dev/null || exit 1
FIXTURE=$(mktemp -d /tmp/workmux-menu.XXXXXX) || exit 1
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
start_fixture() {
  CONTROL_PANE=$(fx_tmux -f /dev/null new-session -d -x 140 -y 40 \
    -s menu-acceptance -n control -c "$FIXTURE" -P -F '#{pane_id}' sleep 86400)
  SESSION=$(fx_tmux display-message -p -t "$CONTROL_PANE" '#{session_id}')
  CONTROL=$(fx_tmux display-message -p -t "$CONTROL_PANE" '#{window_id}')
  PANE=$(fx_tmux new-window -d -P -F '#{pane_id}' -t "$SESSION:" -n agent -c "$FIXTURE" \
    sh -c 'exec 3<>"$1"; exec cat <&3' sh "$FIXTURE/events")
  WINDOW=$(fx_tmux display-message -p -t "$PANE" '#{window_id}')
  PID=$(fx_tmux display-message -p -t "$PANE" '#{pane_pid}')
  fx_tmux set-option -g monitor-bell on
  fx_workmux enable --pane "$PANE"
}
report() { fx_workmux agent state "$1" --pane "$PANE" --pid "$PID"; }
ring() { printf '\a' > "$FIXTURE/events"; }
clear_alert() { fx_tmux select-window -t "$WINDOW"; fx_tmux select-window -t "$CONTROL"; }
start_fixture && report working
```

- [ ] Choose **Add SSH**, enter the trusted alias, leave **Label** blank to use it,
  and set the remote `SOCKET` under **Advanced**. Check auto-resolution and
  separately verify the explicit executable override. Save once. No second
  confirmation, JSON editing, credential dialogue or manual reload. A live
  source shows the icon and `♥`, one working agent at the correct location,
  and one long-running SSH watcher after lookup completes.
- [ ] Quit and relaunch from Finder. Monitoring resumes silently without opening
  the menu or taking focus.
- [ ] With the SSH source saved, open **Settings…** without selecting a source.
  Check the entire window fits onscreen and **Add Local** and **Add SSH** are
  visible above the source list. Resize to the minimum, choose **Add Local**,
  and expand **Advanced**. Both add buttons and **Save** should stay visible
  without scrolling. Close without saving and check the SSH source is unchanged.
- [ ] In a separate isolated test with tools available locally, check
  **Add Local** defaults to `default`, then override with a
  second private fixture's socket before saving. Verify local-only and mixed
  operation. Only test default-server lookup on a disposable default server.

## 3. Verify the closed item

Wait a few seconds **after each command** with the menu closed. Verify the
robot itself remains visible both with activity and after the last glyph
disappears. A visible triangle alone does not pass. The table shows only the
suffix after the robot. Then repeat with the menu
open and compare locations, counts and colors. Opening it must not select a
tmux pane, change native alerts or send notifications.

| Fixture command | Expected suffix and detail |
| --- | --- |
| `report waiting` | ▲, attention without a bell |
| `ring` | ▲, same agent, no second triangle |
| `clear_alert` | ▲, same unanswered question even after selection |
| `report working` | ♥, no stale question |
| `report completed` | Icon only, passive report hidden |
| `ring` | ✓, **Finished**, no amber triangle |
| `report interrupted` | ▲, attention |
| `clear_alert` | Icon only, no active agents |
| `report idle` then `ring` | ▲, window alert, **zero** active agents |
| `clear_alert` | Icon only, healthy source |

- [ ] Independently exercise [all eight glyph combinations](../tests/fixtures/activity/README.md#controlled-closed-menu-run)
  with the controlled producer. Verify clearing, deduplication, order, literal
  labels, idle rows and undimmed `!` thresholds, stale publisher explanation,
  a mismatch with corrective action, and `? N` without touching live sources.
- [ ] Check VoiceOver for status, counts, locations, context and unknown
  sources, light/dark appearance, truncation and hover text. Try a long title:
  `fx_tmux select-pane -t "$PANE" -T 'Review 調査 🧑🏽‍💻 [literal] *title* — a deliberately long label'`.
  Check scrolling with the controlled `many` frame; keep settings and quit
  reachable. Record any preview-only observations separately.
- [ ] A manual `waiting` report tests projection, **not** Pi. Separately hold
  a real blocking extension question open in a disposable interactive Pi run
  with no physical model. Compare the host facts, actual native flags, sidebar,
  wire state, closed item and OSC 9 attempt in the selected and background
  windows, after clearing and after answering. A desktop banner is a separate
  observation, not an inference from a successful write. Record neither
  notification text nor terminal contents.

## 4. Check isolation, recovery and cleanup

- [ ] Rename and reorder a source: the label/order changes, but watcher
  identities and live activity persist. Invalid edits mark the field and leave
  working settings intact. Change a connection; only that source is reaped and
  restarted. Remove it during retry, then Undo. tmux itself is unaffected.
- [ ] Add a valid unreachable alias. Expect an unavailable source and an
  actionable reason, not empty activity, a credential prompt or an unsupported
  claim about authentication. Verify **Retry Now**, automatic retry after
  transient loss, and no rapid retry for incompatible protocol versions.
- [ ] With `report working`, run `fx_tmux kill-server` **only in the private
  fixture**. The affected source drops from live counts and adds `? 1`.
  Run `start_fixture && report waiting` at the same socket. Expect a fresh
  server identity and automatic recovery to ▲. A second healthy source stays
  live throughout and still updates. Test real network loss and return too.
- [ ] Sleep for over 30 seconds, then wake. Expired sources become unknown
  until refreshed; healthy sources aren't needlessly restarted. If recovery
  hides the transition, don't claim direct observation of expiry.
- [ ] Quit during retry, an active watch and a lookup. Check the app and owned
  children exit, no retries follow and no old watcher overlaps a replacement.
  Record only PID-level evidence, never command lines, frame data or SSH logs.

Quit the app. In each fixture shell, run `fx_tmux kill-server` if still live,
then `trap - EXIT`. Confirm `FIXTURE` is the temporary directory created above
before `rm -rf -- "$FIXTURE"`. Remove only disposable account settings and test
artifacts you created. Preserve SSH, Pi, tmux and installed profiles.

## Acceptance record

Record PASS / FAIL / PENDING, date, revision, desktop OS/architecture and
observations per check. Include section 1 build evidence separately. Do not
carry results forward from another revision.

| Gate | Result |
| --- | --- |
| Hosted build, tests, extracted release archive | PENDING |
| Finder launch and saved setup | PENDING |
| Real SSH to Lima, local-only and mixed sources | PENDING |
| Closed redraw, real question, VoiceOver and appearance | PENDING |
| Settings edits, removal and Undo | PENDING |
| Sleep/wake, network loss, recovery and quit cleanup | PENDING |
| macOS 13 runtime | PENDING |
