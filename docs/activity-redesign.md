# Workmux activity and notifications: architectural review and redesign

**Status: Design approved. Implementation tracked in the epic.** The findings describe `4046637`,
after the revert of `3f33126` (binary macOS menu symbols). The [implementation
epic](activity-menu-epic.md) defines the approved behavior, milestones, and
acceptance criteria. Tmux integration, layouts, navigation, and team management
are outside the redesign.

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

## Approved design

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

Pi lifecycle events ──┬─► native bell
                      └─► desktop policy ──► terminal OSC 9
```

Keep the existing processes. There is no daemon, network listener, database, or
activity history. Replace the affected interfaces directly: one current schema,
no migration, legacy reader, parallel writer, or compatibility switch.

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
Order its reports by sequence. Guard claims, updates, and clears at the point
of mutation. Reject obsolete updates, including shutdown from a previous owner.
Keep ownership metadata private. Manual reports do not require renewal and
cannot silently overwrite a live owned report.

Renew the current working or waiting state, initially every 15 seconds. After
45 seconds without a successful update, exclude that activity and explain the
stale publisher, even if the watcher is healthy. Preserve independently verified
team membership. Do not poll idle publishers. Keep one update in flight and one
newest pending state. Check results without blocking Pi. A short-lived prompt
still receives a notification decision even if no snapshot catches it.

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

**Waiting for input is a live condition.** A blocking extension prompt during
an active run replaces working with attention on both displays. Selecting the
window or clearing its alert does not clear the question. When the prompt closes,
show the current phase. Do not infer a prompt from an idle selector or final
reply text. Do not change tmux's native monitoring or clearing behavior.

In contrast, settlement still classifies a pending alert: completion produces
finished; errors and interruptions produce attention. Preserve a native alert
as a window fact even if an agent masks its amber row. A finished row with a
pending bell contributes ✓, not `▲ ✓`. See the [behavior table](activity-menu-epic.md#approved-behavior)
for overlapping cases.

### Protocol: identify the contract and explain failures

Use the same self-identifying version 2 snapshot for `agent list --json` and
every frame of `agent watch --json`. Include an opaque server incarnation so a
restart at the same socket cannot inherit the old identity. No extra handshake
or capability negotiation. Reject a different protocol version with an actionable
update instruction; matching build IDs are not required.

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

Extend the existing `SourceSupervisor` rather than adding a second state
machine. Preserve the transport's typed termination reason alongside connection
generation, last valid receipt, and retry deadline. Presentation turns those
values into a description and next action. Do not claim to distinguish
authentication from other SSH failures without evidence.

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

Use one pure presentation value for the icon, glyphs, source health, expanded
counts, and accessibility text. Test the existing SwiftUI `MenuBarExtra` with a
controlled producer and the menu closed. If it cannot update reliably, use a
thin AppKit `NSStatusItem` owner for the button and keep SwiftUI for expanded
content.[^apple] The reported failure does not establish a SwiftUI defect.

### Notifications: choose one delivery owner

Evaluate policy from explicit lifecycle events, session preferences, and verified
team membership. Keep native bells and activity reports independent of desktop
policy. Keep terminal OSC 9 as the only desktop route. Distinguish suppression,
an attempted write, and a detectable failure. Keep the diagnostic ungated.
The read-only Mac app requests no notification authorization.

### Deferred: native macOS delivery

For native delivery, send identified events independently of snapshot changes.
Use bounded retention, deduplication across reconnects, and explicit handling of
missed events. Define expiry and what happens when a prompt closes before
delivery. Never generate banners by diffing snapshots or replaying an initial
snapshot as new activity.

Expose authorization state, policy suppression, submission errors, and a direct
test action. Distinguish **suppressed**, **attempted**, **submitted**, and
**failed**. Do not label a successful submission as a banner seen by the user.
Keep diagnostics payload-free and avoid exposing sensitive prompt text by default.

## Verification plan

The [milestones and dependencies](activity-menu-epic.md#delivery-and-dependencies)
separate host, Pi, Mac activity, and Mac runtime work. Native delivery is not a
release requirement.

Use deterministic fixtures, a private tmux server, and isolated app settings.
Drive the real app from a controlled producer without model calls. Compare the
agent facts, projected rows, received frames, connection health, rendered status
item, and notification decision separately so a failure can be localized.

| Scenario | Evidence required |
| --- | --- |
| Questionnaire in a selected window with the terminal backgrounded | Waiting state, native flags, projected visibility, and notification decision are independently observable. |
| Clear an alert while the question remains open | The prompt stays open and both displays retain ▲ without another notification. |
| Several agents share a window; an unrelated alert arrives later | Clearing and re-alerting do not invent a new agent event or falsely identify the bell's originating pane. |
| Replace an agent, then deliver its predecessor's shutdown | The new owner and its state survive. |
| Lose the final report while the process remains alive | Publisher staleness is distinguishable from a healthy stream. |
| Connect incompatible protocol versions | The app reports incompatibility rather than empty activity or a generic outage. |
| Reload one source while another stays healthy | The unaffected watcher and its live data survive; invalid settings preserve both. |
| Exercise all eight glyph combinations with the menu closed | Verify the real icon, order, deduplication, clearing, redraw, and accessibility; check unknown sources separately. |
| Suppress, attempt, and fail OSC 9 writes | Verify the bell and state publication independently. Never claim confirmed display. |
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
