# Workmux activity and notifications: architectural review and redesign

**Status: proposal only.** This review covers `4046637`, after the revert of
`3f33126` (binary macOS menu symbols). It describes a possible replacement for
the activity and notification subsystem, not shipped behavior. It does not
propose rewriting tmux integration, layouts, navigation, or team management.

## Overview

Workmux needs to answer four different questions:

1. What is each agent doing right now?
2. What does tmux consider an outstanding alert?
3. Which indicators should the sidebar and menu bar display?
4. Which events warrant a desktop notification, and what happened to the request?

Today, the menu answers the first question using the answer to the third. Desktop
notifications take a separate route through the terminal, with no confirmation
that a banner appeared. A missing triangle and a missing notification can occur
together without having the same cause.

**Recommendation:** keep agent facts and native alerts separate on the tmux
host. Derive sidebar activity once for all displays. Deliver notification events
independently of that display projection. Give the Mac explicit source health
and a small, independently testable status item.

The reported failures included a questionnaire with no desktop notification and
a malfunctioning menu app. The review established the behaviors below by reading
the source, comparing the reverted change, and checking two cases in memory. It
did **not** reproduce the failures on a Mac or establish a single root cause.

## Architectural findings

### 1. Sidebar visibility loses information about the agent

A working pane is visible independently. Attention and finished reports only
appear when the window has a pending native alert. Clearing the alert hides those
rows or returns verified team members to idle. The public feed exports the
resulting agent rows, not the underlying reports or unrelated native alerts.[^visibility]

An in-memory check held one pane's attention report constant and changed only
its window flags:

| Native window state | Visible agent state |
| --- | --- |
| Alert pending | Attention |
| Alert cleared | No row |
| Another alert pending | Attention again |

The agent did not change state. A questionnaire in a selected tmux window can
therefore go uncounted even when the terminal application is in the background.
Several agents can share one window alert, and an unrelated later alert can make
an old report visible again. The flag does not identify which pane caused it.

This is documented sidebar behavior. The architectural problem is discarding
the underlying facts before other consumers can distinguish **waiting for
input** from **visible because an alert is pending**.

### 2. An ordinary report does not establish ownership or freshness

An ordinary report can include a PID. The reader checks whether it exists, not
whether it still identifies the same publisher in that pane. An in-memory check
also confirmed that reporting idle with a PID issues an unconditional unset of
`@workmux-agent` for the pane.[^ownership]

A delayed shutdown could clear a replacement agent's report. PID reuse could make
stale data look live. A lost final update could leave an apparently working agent
while its Pi process remains alive. A watcher can faithfully repeat that stale
value every heartbeat. **A fresh connection is not a fresh publisher.**

### 3. Current state and significant events need different delivery rules

The Pi extension serializes state reports through a promise chain. Each update
can launch another subprocess. Errors are swallowed and nonzero results are not
checked by the state reporter. A slow publisher can build up obsolete work.[^publisher]

Consider `working → waiting for input → working → finished`. Replaying every
intermediate value late misrepresents current state. Keeping only the newest
value can lose the question entirely. The watcher samples about once a second,
and the Mac also coalesces snapshots. Neither is an event log.[^sampling]

### 4. The menu app does not send desktop notifications

The extension rings a native bell, applies a desktop notification policy, and
can emit OSC 9 through the terminal. It reports pane state separately. Bell,
report, and desktop notification are not one atomic operation.[^notifications]

OSC 9 depends on an attached terminal, tmux passthrough, terminal support,
permissions, and presentation policy. Writing the escape sequence does not prove
a banner appeared. A healthy menu connection does not test this route. The
reverted menu change did not change the Pi notification extension.

### 5. Different source failures look the same

The Swift process reader produces typed termination reasons, including launch,
decode, read, and child-exit failures. The supervisor's adapter discards the
result. The user generally sees an offline source that retries.[^failures]

In `3f33126`, the Swift decoder required a new `has_native_alerts` Boolean while
the protocol still identified itself as version 1. That app would reject frames
from the earlier producer. A protocol mismatch could look like an outage even
with a working SSH connection. This is a concrete incompatibility, not evidence
that mismatched builds were installed when the failures occurred.

### 6. Responsibilities cross module boundaries

- The Python `Window` type represents both a window aggregate and its child
  agent rows. Activity parsing reaches into private team-management helpers.
- The Pi notification extension also manages reload/restart, team registration,
  role guidance, context utilization, and activity reporting.
- Swift supervision publishes presentation-layer types. A valid settings reload
  invalidates and restarts every source, even for a label-only edit.[^boundaries]

These are maintenance risks, not proof of a specific runtime failure. They make
it harder to change one policy without disturbing an unrelated lifecycle.

### 7. Automated checks stop short of the desktop

Parsing, process cleanup, retries, and presentation values have tests. They do
not establish what the closed menu-bar item renders, whether a real questionnaire
is visible, or whether macOS presents a notification. The macOS workflow does
not automatically run on `master`. The reverted change was published without a
matching hosted macOS build or desktop verification.[^verification]

## Proposed design

```text
Pi lifecycle events ──► owned agent reports ─┐
                                              ├─► host activity model
Native tmux facts ────────────────────────────┘           │
                                             shared visibility rules
                                                  │             │
                                               sidebar    activity snapshots
                                                                │
                                                          local or SSH
                                                                │
                                                      per-source state machine
                                                                │
                                                        presentation model
                                                        ┌───────┴───────┐
                                                   status item     expanded menu

Pi lifecycle events ──► notification policy ──► chosen delivery route
                                               ├─ terminal OSC 9
                                               └─ identified events to Mac ─► native notifications
```

These are ownership boundaries, not a requirement for a new daemon, network
listener, database, or separate process per box.

### Host: record facts before deriving visibility

| Fact | Meaning |
| --- | --- |
| Agent instance | The publisher currently bound to a pane on this server incarnation |
| Execution phase | Idle, working, or waiting for input |
| Settlement | Which run completed, errored, or was interrupted |
| Publisher health | Whether the current owner is still reporting |
| Native alert | A pending tmux alert at a session/window location, without inferred pane attribution |
| Context utilization | A separate measurement for a verified team member, not activity |
| Notification event | An identified occurrence eligible for policy evaluation and delivery |

Use distinct types for pane reports, window alerts, and projected rows. Keep
identity separate from names and indexes. Preserve linked locations, verified
team membership, stable ordering, and the distinction between a visible location
and a unique agent. Never infer state from terminal contents, titles, or glyphs.

Bind each publisher to a server incarnation, pane, and agent-instance identity.
Order its reports by sequence and identify runs and prompts. Guard updates and
clears against the current owner at the point of mutation. Reject obsolete
updates, including shutdown from a previous owner. Keep internal ownership
metadata private.

Track publisher freshness independently of snapshot receipt. A stopped
publisher should be explainable as stale or unavailable, not silently converted
to working or idle. Keep publication best-effort and bounded: one update in
flight and one newest pending state, with failures observable without blocking
Pi. Keep significant events separate from replaceable state.

### Shared projection: one rule for sidebar and menu activity

The host derives visible categories from the facts. The sidebar renders those
categories; the Mac consumes them without reimplementing tmux filtering or
reading colors. The same sample should explain both displays. Independent
sampling means they need not redraw at the same instant.

| Sidebar activity | Closed menu-bar indicator |
| --- | --- |
| Working heart | One filled heart `♥` |
| Red attention triangle or amber/yellow native-alert triangle | One filled triangle `▲` |
| Green finished triangle | One checkmark `✓` |

Always show the existing app icon first. Append each present category once, in
`♥ ▲ ✓` order, without activity counts. One working agent and twenty working
agents look the same. A healthy source with no activity contributes no glyph.
Finished does not assert task success. Native alerts are not agents. Keep source
health distinct from activity, and retain useful counts and accessible
descriptions in the expanded experience.

Keep window-status priority separate: a single winning state for a tmux window
must not suppress other visible categories in the menu.

**Product decision:** exact sidebar parity and always showing every outstanding
question are different requirements. Start from the requested sidebar parity.
If outstanding prompts should remain visible after native alert clearing, make
that a deliberate shared visibility-policy change. Do not simulate it by keeping
stale rows on the Mac or changing tmux's native alert-clearing behavior.

### Protocol: identify the contract and explain failures

Begin each watch connection with a bounded handshake identifying the protocol
version, producer build, server incarnation, and supported capabilities. Use a
new protocol version for breaking changes. Reject an incompatible producer with
an actionable mismatch message, without compatibility modes or migrations.

Continue to send bounded, complete replacement snapshots and heartbeats. Convey
located native alerts separately from agents, not just a source-wide Boolean.
Include enough safe information to explain the projection and report publisher
health. Do not export raw pane options, PIDs, directories, or terminal contents.
Do not log payloads, labels, paths, or raw subprocess diagnostics.

Preserve the batched, bounded, read-only tmux query and explicit managed-session
join. Keep failed reads distinct from successful empty snapshots. No per-pane
subprocess polling, sidebar-cache dependency, or terminal attachment is needed.

### Mac runtime: one independent state machine per source

```text
stopped → connecting → live
              │         │
              ├─────────┴─► retrying → connecting
              └───────────► incompatible / needs intervention
```

Transport reports typed events. A source reducer owns connection generation,
last valid receipt, failure category, and retry deadline. Presentation turns
those values into user-facing descriptions. Preserve known reasons; do not
claim to distinguish authentication from other SSH failures without evidence.

- Exclude failed or stale sources from live totals and show them as unknown,
  never empty. Keep healthy sources contributing independently.
- Retry transient failures with capped backoff and jitter. Surface persistent
  mismatches with a corrective action rather than a generic rapid retry loop.
- Retain bounded framing, monotonic freshness, wake rechecks, rejection of late
  callbacks, and child cleanup before replacement. Keep fixed local and trusted
  SSH commands, not arbitrary command templates.
- Validate settings as a whole, then apply a diff. Keep unchanged connections,
  update labels in place, and replace only affected watchers. A failed reload
  preserves the working configuration.

### Mac UI: make the closed status item independently testable

Use a thin AppKit `NSStatusItem` owner with one composed template image for the
app icon and activity glyphs. Update the button directly from a pure presentation
value even while the menu is closed. Keep SwiftUI for expanded content. Derive
accessibility text, source health, and the image from the same presentation
value.[^apple]

This is a proposed ownership boundary, not a finding that SwiftUI caused the
reported failure. Once the protocol carries the necessary categories, changing
counts to glyphs should be a presentation-only change.

### Notifications: choose one delivery owner

Evaluate policy from explicit lifecycle events, session preferences, and verified
team membership. Keep native bells and activity reports independent of desktop
policy. Keep terminal OSC 9 as a best-effort route. Offer native macOS delivery
as an explicit opt-in, not a second route silently enabled alongside OSC 9.

For native delivery, send identified events independently of snapshot changes.
Use bounded retention, deduplication across reconnects, and explicit handling of
missed events. Define expiry and what happens when a prompt closes before
delivery. Never generate banners by diffing snapshots or replaying an initial
snapshot as new activity.

Expose authorization state, policy suppression, submission errors, and a direct
test action. Distinguish **suppressed**, **attempted**, **submitted**, and
**failed**. Do not label a successful submission as a banner seen by the user.
Keep diagnostics payload-free and avoid exposing sensitive prompt text by default.

## Suggested sequence

1. **Define the behavior first.** Record deterministic examples of agent facts,
   native alerts, projected rows, glyphs, and notification decisions. Resolve
   prompt visibility and publisher expiry semantics before changing either UI.
2. **Establish host ownership.** Separate the domain types, guard publications,
   bound pending state, and extract shared projection rules. Keep team lifecycle
   and unrelated tmux operations outside the activity model.
3. **Define the new wire contract.** Share fixtures between Python and Swift,
   including incompatible versions, native-alert-only activity, and failed reads.
4. **Separate runtime and rendering.** Preserve typed failures, apply settings
   diffs, and exercise a real closed status item against a deterministic source.
5. **Evaluate native notification delivery separately.** Decide route selection,
   retention, expiry, and reconnect policy before introducing an event outbox.
   Do not make reliable menu rendering depend on a new notification service.

## Verification plan

Use deterministic fixtures, a private tmux server, and isolated app settings.
Drive the real app from a controlled producer without model calls. Compare the
agent facts, projected rows, received frames, connection health, rendered status
item, and notification decision separately so a failure can be localized.

| Scenario | Evidence required |
| --- | --- |
| Questionnaire in a selected window with the terminal backgrounded | Waiting state, native flags, projected visibility, and notification decision are independently observable. |
| Clear an alert while the question remains open | The underlying prompt stays open; both displays follow the chosen visibility rule. |
| Several agents share a window; an unrelated alert arrives later | Clearing and re-alerting do not invent a new agent event or falsely identify the bell's originating pane. |
| Replace an agent, then deliver its predecessor's shutdown | The new owner and its state survive. |
| Lose the final report while the process remains alive | Publisher staleness is distinguishable from a healthy stream. |
| Connect mismatched producer and app builds | The app reports incompatibility rather than empty activity or a generic outage. |
| Reload one source while another stays healthy | The unaffected watcher and its live data survive; invalid settings preserve both. |
| Exercise all eight glyph combinations with the menu closed | Verify the real icon, order, deduplication, clearing, redraw, and accessibility; check unknown sources separately. |
| Deny, suppress, submit, and fail notifications; reconnect after a gap | Verify the selected route and diagnostics, no duplicate requests, and no claim of confirmed display. |
| Publish a candidate revision | Build, test, and verify the archive for that exact commit on hosted macOS; record desktop checks separately. |

A passing Linux suite cannot verify Swift compilation. A hosted build cannot
verify Finder launch, closed-menu redraws, VoiceOver, the user's SSH connection,
notification presentation, sleep/wake, or behavior on macOS 13. Keep those
checks explicit in desktop acceptance rather than inferring them from unit tests.

## References

[^visibility]: [Activity filtering](../workmux/core.py) (`_attention_windows`), [sidebar rows](../workmux/sidebar.py) (`sidebar_rows`), [public snapshot](../workmux/activity.py) (`agent_snapshot`), and [documented activity semantics](../README.md#machine-readable-activity-snapshots).
[^ownership]: [Report validation and writes](../workmux/core.py) (`_agent_state`, `Tmux.report_agent_state`); compare [team registration](../workmux/teams.py) (`_Slot.pid`).
[^publisher]: [Pi extension](../workmux/resources/pi-notify.ts) (`report`, `ui_prompt_start`, `ui_prompt_end`, `agent_settled`).
[^sampling]: [Watcher sampling](../workmux/activity_watch.py) (`watch_agent`) and [latest-snapshot delivery](../macos/Sources/WorkmuxMenuRuntime/SourceSupervisor.swift) (`LatestSnapshotDelivery`).
[^notifications]: [Pi extension](../workmux/resources/pi-notify.ts) (`notify`, `emitDesktop`) and [terminal setup](../README.md#terminal-setup).
[^failures]: [Process termination reasons](../macos/Sources/WorkmuxActivity/LocalActivityWatch.swift), [supervisor adapter](../macos/Sources/WorkmuxMenuRuntime/SourceSupervisor.swift), and [snapshot contract](../macos/Sources/WorkmuxActivity/ActivitySnapshot.swift). Compare the decoder and producer in `3f33126` with `4046637`.
[^boundaries]: [Core activity types](../workmux/core.py), [Pi extension](../workmux/resources/pi-notify.ts), [source supervisor](../macos/Sources/WorkmuxMenuRuntime/SourceSupervisor.swift), and [settings reload](../macos/Sources/WorkmuxMenuRuntime/LocalMenuController.swift).
[^verification]: [macOS workflow](../.github/workflows/macos.yml), [Swift package targets](../macos/Package.swift), and [desktop acceptance checklist](../macos/ACCEPTANCE.md).
[^apple]: Apple documentation: [NSStatusItem](https://developer.apple.com/documentation/appkit/nsstatusitem) and [UNUserNotificationCenter](https://developer.apple.com/documentation/usernotifications/unusernotificationcenter).
