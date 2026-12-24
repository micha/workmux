# Epic: Workmux activity stream and macOS menu bar

**Goal:** I can glance at the menu bar to see what's happening on my tmux servers,
then open the menu to find the pane that needs me. I set up each source once.
After that, Workmux should run quietly, including when my laptop wakes up or
the network changes.

**Today:** [Version 1](../macos/README.md) uses counts and a JSON settings
file. Its automated checks passed; [desktop acceptance](../macos/ACCEPTANCE.md)
is still open. The [architecture review](activity-redesign.md) describes the
changes behind the proposed menu.

## Proposed everyday experience

This is a trusted personal app. Choosing a source is the decision to monitor
it. Don't ask me to approve the same choice again. If Workmux can recover on its
own, let it. If it needs something from me, show the action where the problem is.

### Connect once

- With no sources, show **Add Local** and **Add SSH** in the menu instead of
  a setup wizard. With saved sources, start monitoring immediately on launch
  without opening the menu or taking focus.
- For **Local**, offer the ordinary tmux server (`default`) first, with
  `workmux` and custom servers or sockets available. For **SSH**, let me enter
  an existing host alias, for example `devbox`. A remote-only setup needs
  neither Workmux nor tmux installed on the Mac.
- Generate the source ID, suggest a label from the host, and resolve the
  installed tools on the selected machine. Put path and socket overrides under
  **Advanced**. The common case shouldn't require editing JSON, copying paths,
  or running a terminal preflight.
- Use the Mac's existing SSH configuration, agent and known hosts. Connect to
  the chosen host when I add it, not every host in my SSH config. If SSH needs
  attention, show that in the source row rather than repeatedly asking for
  credentials or adding a second Workmux trust prompt.

### Read the menu at a glance

Keep the app icon visible. Show each activity glyph at most once, in this order:

| Sidebar activity across live sources | Menu-bar glyph |
| --- | --- |
| Working heart | ♥ |
| Red attention triangle or amber/yellow native alert | ▲ |
| Green finished triangle | ✓ |

One working agent and twenty working agents both show `[icon] ♥`. With all
three categories present, show `[icon] ♥ ▲ ✓`. With all sources healthy and no
activity, show just the icon. Keep the existing `? N` for unavailable
sources separate from activity. For example, `[icon] ♥ ? 1` means a live source
has work in progress and one other source is unavailable.

Open the menu for counts, agent names, and locations grouped by source and
session. For example:

```text
[icon] ♥ ▲ ✓
┌────────────────────────────────────────────┐
│ 2 working · 1 needs attention · 1 finished │
│ Mac · workmux                              │
│   ♥  2.1  sidebar                          │
│   ✓  3.0  docs                             │
│ devbox · backend                           │
│   ▲  1.0  review                           │
│   ♥  1.1  teammate 1                  !    │
├────────────────────────────────────────────┤
│ Settings…                           Quit   │
└────────────────────────────────────────────┘
```

A native alert points to a window, not an extra agent. Show it separately in
the details. The `!` next to a teammate shows context use (amber at 50–<65%,
red at 65% or higher), independent of activity. For ✓, say **Finished** in the
menu and in VoiceOver, with no repeated caveat. Opening the menu doesn't switch
panes or clear alerts.

### Make routine actions immediate

| Situation | Expected behavior |
| --- | --- |
| I rename a source | Update the label in place without reconnecting. |
| I edit a connection | Apply it on save. Restart only that watcher. No confirmation or manual reload. |
| A setting is invalid | Mark the field and keep the last working configuration. Let me fix it in place. |
| I remove a source | Stop monitoring it immediately and offer **Undo**. Leave its tmux sessions and agents alone. |
| Wi-Fi drops or the laptop sleeps | Keep healthy sources live. Recheck on wake, reconnect as needed, and clear the status on recovery. |
| A source is unavailable | Show `devbox · Reconnecting…` with **Retry Now** in the menu. Don't interrupt other apps. |
| A problem needs my help | Give the specific reason when known and one next step, e.g. `Workmux not found · Edit Path…`. |
| I quit | Close the watchers and exit. No confirmation dialog. |

Keep success silent. No recurring warnings, connection banners, or notification
permission requests for a read-only menu. Pi's existing desktop notifications
are separate from monitoring.

### Usability checks for the proposed experience

- Add an ordinary local server or an already configured SSH host without a
  terminal, then quit and relaunch. The same sources resume with no interaction.
- Leave the menu closed. Verify all eight activity combinations update without
  a click. Red and amber triangles, separately or together, produce one ▲.
- Take one host offline, sleep and wake the Mac, then restore connectivity.
  Verify automatic recovery without a dialog or loss of healthy sources.
- Rename a source, correct an invalid path, and undo a removal without
  restarting the app or disturbing an unrelated connection.

## Decisions for v1

Workmux on the tmux host owns activity semantics. The Mac owns connections,
freshness and presentation. They exchange complete JSON snapshots over a local
pipe or SSH, without a daemon, inbound port, or attached terminal client.

### What v1 actually shows

- The feed mirrors visible **agent rows** in enabled sessions. A window can
  contain several agents. The host uses explicit reports, dead-pane and stale-PID
  checks, verified idle team membership, context percentages and sidebar order.
- Working is visible independently. Attention and finished require a pending
  native tmux alert. Clearing it hides the row or returns a team member to idle.
  A question in the selected window can therefore go uncounted even when the
  terminal is in the background. Finished means the run ended, not that the
  task succeeded.
- The closed v1 menu shows counts. It cannot represent a native-alert-only
  triangle because v1 omits those window alerts. The proposed glyphs need the
  host's [shared visibility rules](activity-redesign.md#shared-projection-one-rule-for-sidebar-and-menu-activity),
  not a guess based on agent counts.

### Producer contract

Examples for inspecting the feed, not setup steps:

```sh
workmux --server workmux agent list --json
workmux --socket /path/to/tmux.sock agent watch --json
ssh -T devbox workmux --server workmux agent watch --json
```

Both commands require `--json` and work without a source pane. `list` writes
one UTF-8 JSON object followed by LF. `watch` uses the same format, flushing
each compact line. A frame larger than 4 MiB before LF fails rather than
silently dropping agents. Example, expanded here:

```json
{
  "version": 1,
  "agents": [
    {
      "session_id": "$1", "session_name": "backend",
      "window_id": "@4", "window_index": 2, "window_name": "review",
      "pane_id": "%7", "pane_index": 0, "title": "review",
      "state": "working", "team_context": 53.5
    }
  ]
}
```

- One row per visible `(session_id, window_id, pane_id)` location. Preserve
  linked locations and deterministic sidebar order. `pane_index`, `title` and
  `team_context` can be null. Context is a percentage, not a fraction. States:
  `attention`, `working`, `finished`, `idle`. Names and indexes are labels only.
- Only public activity fields cross the wire. Render labels literally with
  controls removed. Keep snapshot contents out of diagnostic logs.
- One bounded, read-only tmux command queue per sample. No server startup,
  per-pane subprocess probes, sidebar-cache ownership, Git or checkout scans.
  A reachable server with no visible agents returns `{"version":1,"agents":[]}`.
  Missing server, timeout or failed query is an error, **not** an empty result:
  diagnostic on stderr, nonzero exit, no fabricated snapshot.
- `watch` samples immediately and then about once a second. Send only changes,
  including transitions to empty, plus a full unchanged snapshot every 10 seconds
  as a heartbeat. Use a monotonic clock. No event replay, deltas, growing queue
  or producer-side reconnect. End quietly on a closed pipe; bound shutdown.

### Mac contract

- The separate Swift package in `macos/` targets macOS 13+ with a Foundation
  core and SwiftUI `MenuBarExtra`. It adds no Swift dependency to Workmux.
- In v1, **Open Settings…** opens or creates
  `~/Library/Application Support/WorkmuxMenu/sources.json`. **Reload** validates
  the whole file before replacing watchers. Invalid settings leave monitoring
  unchanged. A valid reload currently restarts all watchers.
- Each source specifies an ID, label, local or SSH kind, absolute Workmux path
  and a server name or socket path. SSH uses an existing host alias and local
  sources can specify the tmux directory. Aliases aren't deduplicated. See the
  [settings example](../macos/sources.example.json).
- Replace a source's entire snapshot atomically. Count each `(source ID, pane ID)`
  once, resolving linked views by attention > working > finished > idle. Show
  locations under their sessions. Idle team rows don't contribute to totals.
  Scope IDs to the current connection; don't persist activity across restarts.
- Each source has one long-running watcher. Local launches use argv directly.
  System SSH runs the same fixed operation remotely with noninteractive
  authentication, host-key verification and separately quoted remote arguments.
- On EOF, invalid data, launch failure or 30 seconds without a valid frame,
  exclude that source from live counts and retry independently with backoff.
  Use local receipt time, recheck freshness on wake, reject late output and
  reap the previous child before replacing it.

## V1 delivery and verification

[PR #2](https://github.com/micha/workmux/pull/2) merged `ci/menu/activity`
into `master` at `256e0f5`. The merged tree matches the tested revision
`9b575ca`. These results apply to v1, not the proposed experience above.

- [x] M0–M8: CI, snapshot, stream, Swift decoder, menu, process management,
  local setup, recovery and SSH monitoring.
- [x] M9 automated checks: build, tests and extracted app bundle.
- [ ] M9 desktop checks: use the [acceptance checklist](../macos/ACCEPTANCE.md)
  to verify Finder launch, real SSH to Lima, closed-menu redraws, accessibility,
  local and mixed sources, sleep/wake, recovery, reload and quit. Record the
  revision and tested OS, including macOS 13 if available.

The isolated test account and private tmux fixtures belong to desktop testing,
not everyday setup. [Development instructions](../AGENTS.md) cover the Linux
and macOS test environments and publication workflow.

<details>
<summary>Original build and test results by wave</summary>

### Wave 1 handoff

Two independent teams cross-reviewed their changes in separate worktrees based
on `a4c3a04`. All 24 focused activity tests passed again after local integration.
Only the M0 workflow and CI instructions were pushed to `ci/menu/m0`. M1 and
its fixtures are in `7a6232b`, the base for both wave 2 teams.

- **M0 — verified on GitHub Actions.** [Run 49460111572](https://github.com/micha/workmux/actions/runs/49460111572)
  passed on `32d7b71df2da620553662d87748a44814651bd35`. The `macos-15` runner
  used arm64, macOS 15.8.3, Apple Swift 6.1.2 and Xcode 16.4 (16F6). SwiftUI
  `MenuBarExtra` type-checked for `arm64-apple-macosx13.0`; this was not a
  macOS 13 runtime or desktop test.
- **M1 — verified on Linux.** `nix develop --command scripts/check.sh` and
  `nix develop --command scripts/check-install.sh` each passed all 493 tests
  without skips (Python 3.14.10, tmux 3.8, Node 24). The latter exercised the
  installed wheel outside the checkout. An initial Pi startup race did not recur
  in either final run. `git diff --check` passed. The list and watch commands
  share a reader, encoder and [activity fixtures](../tests/fixtures/activity/).

### Wave 2 handoff

- **M2 — verified on Linux.** Both `nix develop --command scripts/check.sh`
  and `nix develop --command scripts/check-install.sh` passed all 527 tests
  without skips, including real pipe and private tmux tests. The watch command
  reuses M1 frames and has a three-second write deadline. The combined revision
  `050212f2909710aa99b4275179fcd1aec3268c24` also passed all 23 Swift tests
  in [run 49462668908](https://github.com/micha/workmux/actions/runs/49462668908).
- **M3 — verified.** [Run 49461867265](https://github.com/micha/workmux/actions/runs/49461867265)
  built the Foundation package and passed all 23 XCTest cases at
  `ca52b0d33e4563fe6f44b802add5cf3b5cf7322c`. Use a new `SnapshotFramer` and
  `SourceConnectionID` for each child. `ActivityReducer` replaces complete
  snapshots; the caller owns freshness, failure removal and late output rejection.

Hosted results from wave 2 onward use `macos-15` arm64, macOS 15.8.3,
Swift 6.1.2 and Xcode 16.4 (16F6) unless noted. No run verifies the macOS 13
desktop.

### Wave 3 handoff

- **M4 — verified.** [Run 49463033200](https://github.com/micha/workmux/actions/runs/49463033200)
  built the native menu executable and passed 38 tests at
  `29e5e68a772f13021fb8aabc8be2739bd7088b0b`. M6 supplies the configured
  sources to `MenuModel.presentation` and injects `MenuActions`. Desktop
  updates, VoiceOver, scrolling, readability and long labels remain for M9.
- **M5 — verified with M4.** [Run 49464407304](https://github.com/micha/workmux/actions/runs/49464407304)
  passed all 59 tests on `8d3168b8aa214fc225236fa8a2843b3c6004b321` after a
  Foundation argument-label correction in the fake child harness. One
  `LocalActivityWatch` owns one child; await `cancelAndReap()` before replacement.
  Guard in-flight callbacks with the source connection ID.

### Wave 4 handoff

- **M6 — verified in CI.** [Run 49466206613](https://github.com/micha/workmux/actions/runs/49466206613)
  passed 79 tests at `f01511ad6831f056f7ddbd9edfc5bd4dac42c621`. The release
  build verified the extracted app's executable, arm64 architecture, revision
  and menu-only plist and uploaded artifact `16844432780` for seven days.
  An initial `lipo` argument ordering error was fixed before this run.
  The full settings file is validated before replacing any active source.

### Wave 5 handoff

- **M7 — verified in CI.** [Run 49468051610](https://github.com/micha/workmux/actions/runs/49468051610)
  passed 96 tests at `1093e5fe19fdaa97aaaf2cfca7b34f16eaaf195b` and uploaded
  the verified app archive as artifact `16845951276`. Simulated wake, timeout,
  independent recovery and late-callback tests passed. System sleep/wake on a
  desktop remains unverified. SSH uses the same `SourceSupervisor`.

### Wave 6 handoff

- **M8 — verified with fake SSH.** [Run 49469858716](https://github.com/micha/workmux/actions/runs/49469858716)
  passed 107 tests on `a2b15f7cd4465666391626fbc19f0cf142b43452` and uploaded
  artifact `16847160702`. SSH sources use an existing trusted `host` alias and an
  absolute remote `executable` plus `server` or `socket`. The tests made no real
  connections; verification from the Mac to Lima is still required.

### Wave 7 handoff

- [x] **Final hosted revision.** [Run 49471365672](https://github.com/micha/workmux/actions/runs/49471365672)
  succeeded at `9b575ca8651a0efd4584475b0bf096382de86875` on `macos-15`
  (arm64, macOS 15.8.3, Swift 6.1.2, Xcode 16.4 build 16F6). All 107 tests
  passed. The release job built the menu-only app and checked the executable,
  architecture, revision and plist after unzipping it.
- [x] **Development archive.** [WorkmuxMenu-9b575ca8651a0efd4584475b0bf096382de86875-arm64](https://github.com/micha/workmux/actions/runs/49471365672/artifacts/16846702752)
  had a seven-day retention period ending 2026-12-22 at 05:30 UTC. The
  [build guide](../macos/README.md) describes how to build the same revision
  locally.
- [x] **Linux.** On the final revision, `nix develop --command scripts/check.sh`
  and `nix develop --command scripts/check-install.sh` each passed 527 tests
  with no skips (Python 3.14.10, tmux 3.8, Node 24.22.2). The latter used a
  temporary pipx install outside the checkout. `git diff --check` passed. The
  M9 team exercised the guide's isolated tmux fixture from source, including
  report, bell, alert clearing, empty, heartbeat and cleanup. Separately, at
  `a2b15f7` before the M9 documentation changes, `nix build --no-link` and
  `nix flake check` passed on aarch64-linux (14 sandbox skips for Pi/less).
- **Desktop handoff:** the host installation at the time lacked the watcher.
  The remaining checks need an installed producer with `agent watch` and a
  working SSH alias to Lima.

</details>
