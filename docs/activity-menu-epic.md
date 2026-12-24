# Epic: Workmux activity, notifications, and the macOS menu

**Status: Implementation integrated. Apple SDK and desktop checks pending.**
See the [verification record](#integrated-verification). The [design review](activity-redesign.md)
explains the architecture. This epic defines the work and acceptance criteria.
[Version 1 results](#version-1-archive) are historical, not evidence for this redesign.

**Goal:** I can glance at the menu bar to see what's happening on my tmux servers,
then open the menu to find the pane that needs me. I set up each source once.
After that, Workmux should run quietly, including when my laptop wakes up or
the network changes.

**An outstanding questionnaire is a live condition, not an alert.** While Pi
waits for input during a run, both displays show ▲ even in the selected window.
Clearing a tmux alert neither answers the question nor sends another notification.

**Replace, don't migrate.** This is a personal development tool. Change the
host, Pi extension, and app directly. Keep one current format and one code path
per interface. Remove superseded readers, writers, and tests. No migrations,
compatibility shims, dual publishing, version negotiation, or transitional flags.
A clear instruction to update, reinstall, reload, or restart is sufficient.

## Everyday experience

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

## Approved behavior

The host decides which rows are visible. The Mac combines the visible categories
across live sources, not the raw window flags or the single winning window status.
The following examples describe one location unless noted otherwise.

| Facts | Expected result |
| --- | --- |
| Working, with or without a native alert | ♥. A masked native alert does not also add ▲. |
| Active run opens a blocking extension prompt | ▲ replaces that agent's ♥, with or without an alert. |
| A prompt is answered or cancelled | Show the current phase, normally ♥. Never restore an obsolete run. |
| Idle user opens an extension selector | No waiting agent. Evaluate the bell and desktop policy separately. |
| Completed run with a pending alert | Green sidebar triangle, ✓ on the Mac. No additional amber triangle. |
| Error or interruption with a pending alert | Red sidebar triangle, ▲ on the Mac. |
| Alert cleared after settlement | Hide the passive row or return a verified team member to idle. |
| Unclassified window alert, including alongside idle team members | Amber sidebar triangle, ▲ on the Mac. No extra agent. |
| Working, waiting, and visible finished agents in one window | All three rows; `♥ ▲ ✓` on the Mac. Window status still selects one winner. |
| Active publisher expires while the watcher stays healthy | Remove its live contribution and explain the stale report. Keep verified team identity. Do not add an unavailable source. |
| Watcher fails or expires | Remove only that source's contributions and include it in `? N`. |

Retain the last settlement until the next run, explicit reset, or publisher exit.
A later unrelated alert can expose it again. This does not establish which pane
rang the bell and must not generate another agent event. Final reply text is not
a blocking prompt. Never change tmux's native monitoring or clearing behavior.

## Delivery and dependencies

Use separate worktrees from the same M0 revision for parallel Workmux teams.
The integration lead owns the shared examples, contract changes, and combined
verification. Each team owns its tests. No team needs a temporary compatibility
path to develop against another team's unfinished work.

| Team | After M0 | Next | Final handoff |
| --- | --- | --- | --- |
| Host | M1 projection | M2 ownership → M4 producer | Cross-review Pi races and test installed producer |
| Pi | M3 with fake publisher | Finish M3 against M2 | Cross-review host expiry and ownership |
| Mac activity | M5 with shared fixtures | M7 after M5 and M6 | Verify M5 against M4; exercise closed menu |
| Mac runtime | M6 supervision | M8 settings diff → M9 setup | Cross-review UI actions and cleanup |
| Integration lead | Coordinate contracts and baseline | Integrate tested changes | M10 after M1–M9 |

M3 and M5 can start before their real counterparts exist. Their integration
checks still have to pass. The Mac activity team owns the shared menu view;
the runtime team owns settings and supplies the actions and editor. Agree on the
boundary in M0 rather than editing the same view concurrently.

## Milestones

### M0 — Freeze examples and establish a baseline

**Integration lead · No dependencies.**

- [x] Turn the behavior table into deterministic cases with input facts, visible
  rows, glyphs, counts, and independent notification decisions. Include linked
  locations, team context thresholds, stale publishers, and empty versus failed reads.
- [x] Specify the private publisher operations and the single version 2 snapshot
  schema. Agree on source-state and menu-action interfaces. Supply synthetic
  Python/Swift examples in `tests/fixtures/activity/`, including invalid frames.
- [x] Define a controlled producer and closed-menu test using isolated settings.
  Record the existing questionnaire and rendering failures as reproduced, not
  reproduced, or pending. Do not assume a common cause or block fixture work on
  access to a desktop.

[Frozen contracts, test index and controlled producer](../tests/fixtures/activity/README.md).
Baseline at `a82e032`, Linux, tmux 3.8, Node 24.22.2: **reproduced** the
visibility loss on a private detached server. The selected window had only
`*` in its flags. A working report gave one working agent; replacing it with
the attention report used by Pi's prompt handler gave an empty v1 list. The
existing Node fixture passed 212 checks. A follow-up with Pi 1.10.0 and an
offline virtual model reproduced this with a **real blocking extension
selector**. With the prompt still open, selecting the window cleared its bell
and removed both the v1 wire row and sidebar triangle. Answering restored
working. Pi made one OSC 9 write attempt and rang once before the answer.
**Pending:** the original missed desktop banner and reported closed-item
rendering failure on macOS. No common cause established. The synthetic
examples replace v1 directly; the old Swift consumer is not expected to pass
them before M5.

### M1 — Separate host facts from visible rows

**Host · Requires M0.** Test pure projection and private tmux snapshots.

- [x] Separate pane reports, native window alerts, and projected rows in
  `workmux/core.py` and the activity reader. Reuse the batched team checks.
  One projection passes every M0 visibility case for both consumers.
- [x] Preserve managed-session filtering, linked locations, stable ordering,
  verified idle teams, and independent context utilization. No per-pane tmux calls.
- [x] Round-trip the sidebar cache with the new types. Verify navigation targets,
  window-status priority, publisher election, and changed-only status writes.

### M2 — Guard publisher ownership and expire abandoned work

**Host · Requires M1.** Use a fake clock and private tmux race tests.

- [x] Bind a publisher to the server incarnation and content pane. Check the
  current owner and ordering in tmux at mutation time. Late claims, writes, and
  shutdowns cannot replace or clear a newer owner, even across reload or respawn.
- [x] Test dead or repurposed panes, stale PIDs, a replacement server at the same
  socket, and recovery without replay. Manual reports remain unleased and cannot
  silently replace or clear a live owned report.
- [x] Start with renewal every 15 seconds for working/waiting and expiry after
  45 seconds without a successful update. Drop a final update while the process
  lives: stale work must disappear even as watcher heartbeats continue. Measure
  subprocess and redraw costs. No periodic publication for idle agents.

**M2 cost check.** On Linux with tmux 3.8 at `1b7436e`, a disposable
120×40 xterm-256color PTY client, no sidebar, an idle content command and
`status-interval 0`, ten successive `waiting` publications took a median 53 ms
each from the checkout CLI. Each launches one Workmux process and two tmux
clients (read, conditional mutation). The attached test client received 308
bytes per update, the same as a single ordinary pane-option write; a read-only
control sent zero. This measures terminal traffic, not perceived flicker or a
desktop redraw. Renewals do not change the public frame or require a window
indicator update, but **do** cause tmux option redraw traffic. Idle publishers
don't renew.

### M3 — Bound Pi reporting and separate notification decisions

**Pi · Requires M0; finish against M2.** Use Node 24+ lifecycle fixtures and a
private tmux server, without model calls.

- [x] In `workmux/resources/pi-notify.ts`, use blocking prompt boundaries and
  final settlement, including retries, continuations, errors, and aborts. Closing
  a prompt cannot overwrite a later settlement. Keep reload readiness checks intact.
- [x] Under slow or failing publication, retain at most one in-flight update and
  the newest pending state. Check actual results, renew the current state, and
  stop timers and obsolete work on reload/shutdown. Pi remains responsive.
- [x] A short question between samples still gets a notification decision. Test
  all four notification modes, verified team membership, branch preferences, the
  ungated diagnostic, and synchronous bells independent of desktop policy.
- [x] Distinguish suppressed, attempted, and detectable failed OSC 9 writes without
  logging content or claiming a banner appeared. Noninteractive/RPC modes stay
  silent. Regression-test team registration, context, guidance, reload, and restart.

### M4 — Produce complete version 2 snapshots

**Host · Requires M1 and M2.** Test the CLI, private servers, and real pipes.

- [x] `agent list --json` and `agent watch --json` share one reader and encoder.
  Each frame identifies the protocol and opaque server incarnation. Include safe
  agent facts, health, projected visibility, and located native alerts with their
  own visibility. A server replacement cannot inherit the old identity.
- [x] Match M0 fixtures. Exclude ownership tokens, PIDs, directories, raw options,
  and terminal contents. Sanitize labels. Use one bounded read-only command queue
  with no server startup, attachment, sidebar cache, Git, or checkout work.
- [x] Preserve the 3-second/16 MiB tmux read limit, 4 MiB frame limit before LF,
  and 3-second write deadline. Failed samples never produce fabricated empty data.
- [x] Sample immediately and then about once per second. Send changes, including
  empty, plus a full 10-second heartbeat. Renewals alone do not change public
  frames. Test backpressure, closed readers, and bounded shutdown.

### M5 — Consume version 2 in Swift

**Mac activity · Requires M0; finish against M4.** Run Foundation XCTest cases
in `WorkmuxActivity` against both shared examples and real producer frames.

- [x] Reject unsupported versions explicitly, without a legacy decoder. Reject
  malformed, duplicate, incomplete, oversized, and invalid UTF-8 frames safely.
- [x] Replace each source atomically. Reset identity on replacement or reconnect.
  Keep every linked location but count each pane once per source, using the
  strongest visible state. Idle rows and native alerts never add agent counts.
- [x] Preserve host ordering and visibility without interpreting native flags.
  Test renamed labels, empty replacements, hidden reports, and stale publishers.

### M6 — Explain connection failures and recover independently

**Mac runtime · Requires M0.** Exercise `SourceSupervisor` with fake children,
SSH, clocks, and wake events.

- [x] Preserve typed termination reasons from `LocalActivityWatch`. Distinguish
  known launch, decoding, version, timeout, and exit failures. Never guess an SSH
  authentication failure or expose raw diagnostics.
- [x] After failure or 30 seconds without a valid frame, exclude just that
  source. Retry transient failures with capped backoff and jitter. Give a clear
  corrective action for incompatibility instead of repeatedly relaunching.
- [x] **Retry Now**, wake, late frames, and quit preserve one watcher per source,
  bounded latest-snapshot delivery, immediate invalidation, and reaping before
  replacement. Assert healthy watchers retain their connections and data.

### M7 — Verify the closed item and expanded menu

**Mac activity · Requires M5's fixture-tested consumer and M6.** Test pure
presentation values, then exercise the real app with the controlled producer.

- [x] Verify all eight presentation values, order, deduplication, transitions
  back to icon only, independent `? N`, and red and amber triangles alone and
  together.
- [ ] Verify those transitions in the closed status item without opening the
  menu. Fix rendering in SwiftUI if practical;
  use a thin AppKit status item only if needed to pass the desktop test.
- [x] Verify presentation values for source/session grouping, counts, window-only
  alerts, stale reports, **Finished** wording, dim idle rows and undimmed context
  warnings.
- [ ] Check VoiceOver, light/dark appearance, long literal labels, scrolling
  and reachable actions. Confirm opening the menu never switches panes or
  clears alerts. Record desktop results separately from XCTest results.

### M8 — Apply only changed settings

**Mac runtime · Requires M6.** Assert watcher identities, launch counts, and
cleanup order in `LocalMenuController` tests.

- [x] Validate the entire candidate configuration and save atomically. A failed
  validation or write leaves monitoring unchanged. Use one configuration diff.
- [x] Rename and reorder in place. Start only additions, invalidate removals
  immediately, and reap changed connections before restarting them.
- [x] Race edits, retry, removal, and quit. No stale callbacks, overlapping
  watchers, or orphaned children; unaffected sources stay live throughout.

### M9 — Configure sources from the menu

**Mac runtime · Requires M8.** Test the editor and resolver with isolated files
and fake SSH, then repeat setup from Finder.

- [x] Add Local defaults to `default`; Add SSH takes an existing alias. Generate
  IDs and labels. Resolve tools only on the chosen machine with bounded, fixed
  operations. Keep path and socket overrides under Advanced.
- [x] An SSH-only setup needs no local Workmux or tmux. Keep noninteractive
  authentication, host-key verification, and separately quoted arguments. No
  host enumeration, arbitrary command templates, or extra trust prompts.
- [x] Exercise field errors, saving and retrying an unreachable source,
  immediate application, removal and Undo without touching tmux in isolated
  editor and controller tests.
- [ ] Verify the form and source actions from Finder. Quit and relaunch must
  resume saved monitoring without editing JSON.

### M10 — Verify the integrated revision

**Integration lead · Requires M1–M9, including both interoperability checks.**

- [x] Exercise an actual blocking extension questionnaire without a model call.
  Compare the facts, native flags, sidebar, wire frame, Swift presentation
  values and OSC 9 decision while selected, backgrounded, cleared and answered.
- [ ] Repeat with the closed menu on a Mac. Record any actual banner separately.
- [x] Repeat across shared windows, linked sessions, publisher replacement,
  missed updates, server restart, and protocol mismatch. Use private sockets,
  temporary Pi directories, and isolated app settings only.
- [x] Follow [development validation](../AGENTS.md): `scripts/check.sh`,
  `scripts/check-install.sh`, Node 24+ coverage, relevant Nix checks, and
  `git diff --check`. Record skips. Update CLI help, user guides, agent contracts,
  and the [desktop checklist](../macos/ACCEPTANCE.md) with the changed behavior.
- [ ] With explicit push approval, verify Swift build, tests, and the extracted
  release archive on hosted macOS for the exact revision. Record commit, run URL,
  conclusion, runner, architecture, Swift, and Xcode. Otherwise mark CI **PENDING**.
- [ ] Separately record Finder launch, real SSH to Lima, local/mixed sources,
  closed redraw, accessibility, settings edits, sleep/wake, network loss and
  recovery, and quit with cleanup. Record OS and architecture. Untested desktop
  checks, including macOS 13, remain **PENDING** regardless of CI results.

## Integrated verification

Four teams started from `7dea51d` after the examples were frozen. Host and Pi
reviewed each other's ownership and shutdown handling. The two Mac teams
cross-checked discovery, child cleanup, settings changes and menu actions.
The following results are from Linux aarch64, not an Apple SDK build.

### Source and installation

At `3780608` with Python 3.14.10, Node 24.22.2, Pi 1.10.0 and tmux 3.8:

| Check | Result |
| --- | --- |
| `nix develop --command scripts/check.sh` | 560 passed, no skips |
| `nix develop --command scripts/check-install.sh` | 560 passed outside the checkout with the temporary pipx install, no skips |
| `nix build --no-link` and `nix flake check -L` | Passed on `aarch64-linux`; 545 passed, 15 skipped (13 require Pi and two require `less`) |
| CLI help, Swift frontend parse, isolated menu callbacks, `git diff --check` | Passed |

The two full runs included Node notification, bounded publication and
installed extension → real host tests. An earlier run exposed a private test
server exiting between restart scenarios. `fb98034` keeps just that test's
server alive between cases. Both full suites passed after the fix. Production
sources are unchanged since `b8d545f`.

### Blocking questions and publisher health

At `b8d545f`, an isolated pipx install ran Pi 1.10.0 offline on a private tmux
3.8 server. A real blocking extension selector opened during a run, before
dispatch to any physical model. We compared the pane report, native flags,
rendered sidebar, `agent list --json` and the Swift presentation derived
from those bytes:

| Observation | Question pane | Swift suffix and unique counts |
| --- | --- | --- |
| Selected, then backgrounded with a bell | Waiting, red ▲ | ▲ · 1 attention |
| Selected to clear the bell, then backgrounded again | Still waiting, red ▲ | ♥ ▲ · 1 working, 1 attention |
| Answered with no bell | Working, ♥ | ♥ · 2 working |

The second working pane forced a new sidebar sample after clearing. A separate
capture with terminal attributes confirmed red (SGR 31) in all four waiting
conditions. Pi made one OSC 9 attempt before the answer; clearing the bell
and changing windows caused none. Settlement made its own decision. This
does **not** verify a desktop banner. [The regression test](../tests/test_pi_questionnaire_real.py)
repeats the Pi, tmux, sidebar and wire checks without Swift.

In a separate real-clock run the installed watcher emitted the initial
waiting frame and four unchanged heartbeats. With no final update, the live
publisher's report became stale at 45 seconds. The source stayed healthy,
the triangle disappeared and the next publication restored working. We also
checked a rejected late exit, byte-identical renewal, two panes linked into
two sessions (four locations, two agents), a missing server and a fresh
identity at the same socket.

### Swift checks on Linux

An isolated Swift 6.4 Foundation build substituted Glibc for Darwin in a
temporary copy only. **151 filtered XCTest methods passed**: 99 runtime,
19 presentation and 33 decoder/framer/reducer. This includes fake SSH,
fake wake events and settings changes. Feeding the controlled watcher into the
Swift decoder and presentation model produced all eight glyph combinations,
cleared back to icon only and rejected the old version as incompatible. Four
additional interoperability tests passed on nine exact frames captured from
the installed `b8d545f` producer, including a live server with zero sessions.
Swift frontend parsing included the app and views; it does not type-check
SwiftUI or exercise the closed status item.

**The unfiltered Linux run did not pass.** It reported an executable URL
validation difference and the activity test runner exited on signal 11 during
an EOF test. A separate run of the 25 command/transport tests completed:
23 passed, with failures for URL validation and signal versus EOF. The
`a82e032` baseline also failed those assertions and showed intermittent
pipe-drain timeouts. The signal 11 was not established as a baseline failure.
The macOS tests remain unchanged for these cases.

### Outstanding verification

**Initial bundle: failed desktop acceptance.** [Run 51636768179](https://github.com/micha/workmux/actions/runs/51636768179)
passed all 176 tests for `a714a17d9c8cb338a75bce02b0f1926ba80294d1` on
`macos-15` (macOS 15.8.3, arm64, Swift 6.1.2, Xcode 16.4). The archive checks
covered the executable and plist but missed the bundle signature. Finder
reported damage on Apple silicon. The executable hash matched the artifact,
but `codesign` reported missing resources. Verify the entire ad-hoc signed
app after extraction, independently of launch.

**Replacement build and desktop: PENDING until verified for that revision.**
Follow the [isolated acceptance checklist](../macos/ACCEPTANCE.md)
for Finder, real SSH/Lima and mixed setup, closed rendering, accessibility,
settings, wake, network recovery, cleanup and macOS 13. Native process
verification on Darwin has not been exercised.

## Deferred: native macOS notifications

This is not a dependency of M0–M10. Keep OSC 9 as the only desktop route for now.
Do not build a daemon, database, outbox, or event replay into activity monitoring.
If notifications without an attached terminal become a requirement:

1. **N1 — Decide semantics.** Choose a single delivery owner across terminals and
   Macs. Specify allowed content, missed events, closed prompts, expiry, and
   retention. Test the decisions against reconnect scenarios.
2. **N2 — Deliver events (requires N1).** Verify bounded retention, deduplication,
   and gap handling. Never derive events from snapshot differences or initial state.
3. **N3 — Submit natively (requires N2).** Test opt-in authorization, denial,
   suppression, submission failures, and a direct diagnostic. No duplicate OSC 9
   requests and no claim that submission proves the user saw a banner.

## Version 1 archive

<details>
<summary>Previous behavior and verification, not requirements for the redesign</summary>

### Decisions for v1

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

### V1 delivery and verification

[PR #2](https://github.com/micha/workmux/pull/2) merged `ci/menu/activity`
into `master` at `256e0f5`. The merged tree matches the tested revision
`9b575ca`. These results and milestone numbers apply only to v1.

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

</details>
