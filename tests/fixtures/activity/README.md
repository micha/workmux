# Activity contracts (M0)

[`cases.json`](cases.json) is the cross-language test index, **not** a frame.
Each non-null `frame` names a synthetic, compact UTF-8 snapshot here. Use its
location, phase, settlement, health, role and context fields and the **presence**
of each alert as input facts. `agents[].state` and `alerts[].visible` are expected
projection results, not inputs. Check the resulting visible rows in order, then
`counts`, `glyphs` (excluding icon and health) and `unknown` (the `? N` count).
For example, `question → question-bell → question-cleared → answered` has one
persistent question across three samples. The first two cases illustrate
**alternative** opening events; never notify again just because a flag changed.
`failed-read` means no bytes, not `empty.json`. No actual user data is recorded.

## Public protocol

`agent list --json` emits one frame; every `agent watch --json` line uses the
same encoding. End a complete frame with one LF (4 MiB maximum before LF).
Replace the entire source on receipt. Never append, diff for events, or retain
identity across new connections or a change of `server_id`. The producer emits
only the fields below; all keys are required, even when nullable. Check version
before decoding the body. Reject a different version with update guidance, not
a fallback. Reject malformed, incomplete and duplicate locations. `invalid/`
contains negative examples; generate truncation, invalid UTF-8 and oversize
bytes in tests rather than storing binary/large files here.

- `version`: integer `2`. `server_id`: opaque nonempty string stable for one
  tmux server incarnation, **not** a PID, path or publisher token. `agents`
  and `alerts` are arrays, possibly empty. No timestamps or lease counters.
- Every record has `session_id` (`$` and decimal digits), `session_name`,
  `window_id` (`@` and digits), `window_index` (nonnegative integer) and
  `window_name`. Names and titles are literal strings; replace C0, DEL and C1
  controls with spaces. No raw metadata, roots or terminal contents.
- `alerts`: one entry per pending managed `(session_id, window_id)` location,
  with `visible` (Boolean: show an amber row). Never attribute the alert to a
  pane. A masked alert stays in the array with `visible: false`.
- `agents`: one record per managed `(session_id, window_id, pane_id)` with a
  report or verified team membership. Include hidden settlements and stale
  reports. Omit an ordinary empty/cleared claim. Additional fields:

  | Key | Values |
  | --- | --- |
  | `pane_id`, `pane_index`, `title` | `%` and digits; nonnegative integer or null; string or null |
  | `phase` | `working`, `waiting`, `idle` (last reported, even if stale) |
  | `settlement` | `completed`, `error`, `interrupted` or null; only idle can have a settlement |
  | `health` | `current` (owned), `stale` (expired active report), `manual` (unleased), null (team only, no report) |
  | `role` | `lead`, `teammate1`, `teammate2` or null; only verified members |
  | `team_context` | finite nonnegative percentage or null; null without a role |
  | `state` | projected `attention`, `working`, `finished`, `idle` or null (no sidebar row) |

Use sidebar order: managed sessions by name, windows by index, team members by
role, then ordinary panes by descending projected priority, preserving input
order for ties; hidden last among ordinary panes. For an amber row alongside
idle agents, show the agents first. Keep all linked locations; count each pane
once per live source using attention > working > finished > idle > hidden.
Neither idle nor hidden nor a window alert counts as an active agent. Show stale
reports as diagnostics, not unavailable sources or work. Do not redo the host's
filtering in Swift. See the [projection table](../../../docs/activity-menu-epic.md#approved-behavior).

`notification` is a separate lifecycle example, **never sent**. Null means no
event or bell; otherwise `event`, `mode` and `team` (verified membership) are
inputs, `bell` and `desktop` are outcomes. The `failed` case injects a failed
OSC 9 write. Attempted does not mean delivered. Neither a snapshot nor a change
of visibility invokes this policy. Test short prompts, branches, diagnostics
and headless modes directly against Pi, not a watcher.

## Private Pi → host operation

Invoke directly with argv, not a shell. The extension captures the target from
`TMUX` and `TMUX_PANE` at interactive start. No source discovery or startup.

```text
workmux --socket PATH agent publish VALUE --pane %N --server-pid N --pid N --instance HEX --epoch NS --seq N
```

- `VALUE`: `idle` (reset), `working`, `waiting`, `completed`, `error`,
  `interrupted`, or `exit` (release). A settlement sets phase idle and replaces
  the previous outcome. A new run/reset clears it. No prior state is required:
  every non-exit call claims or updates with a complete value, including renewal.
- Server PID comes from `TMUX`; publisher PID from Pi. `--instance` is 16 random
  bytes in lowercase hex, `--epoch` a positive decimal `process.hrtime.bigint()`
  captured synchronously **once per publisher**, before asynchronous work.
  A new publisher, including reload, gets a fresh pair. `--seq` is a strictly
  increasing positive decimal per publisher; gaps are fine. Never re-stamp a
  delayed claim. Repeated active state with a higher sequence renews its lease.
- Validate server, live content pane and process membership. Order distinct
  owners by epoch, not arrival time. Only a newer owner can replace one; only
  a matching, newer sequence can update/release it. Guard observed ownership,
  ordering and target **at mutation in tmux**. Keep a high-water mark after
  release to reject late claims. An exit must not clear someone else's state.
  Do not treat reused PIDs or a respawned pane as the same publisher.
- Exit code 0 and exactly `accepted` plus LF acknowledge application. Reject
  stale/invalid commands with nonzero exit and no success marker. The extension
  checks code, timeout/kill, truncation and marker. Use a 2-second Pi execution
  timeout (process cleanup may take longer). Keep one in flight and only the
  newest pending value. No unbounded retries.
  Renew working/waiting every 15 s; stale at age **>= 45 s** by host clock.
  No idle or settlement timer. A fresh update can recover without replay.
- Manual `agent state` uses the same values except `exit`; `idle` clears. No
  renewal. Never silently take or clear live publisher ownership. It is not a
  path for Pi fallback. No ownership field appears on the public wire.

## Mac team boundary

- Runtime owns `WorkmuxMenuRuntime`, `WorkmuxMenu` (app delegate and settings
  editor), `ActivityWatchCommand`, process transport and related tests. Put
  shared `SourceState` and `SourceFailure` in a new `WorkmuxActivity` file.
  `SourceSupervisor` emits domain state, **not** presentation: `.connecting`,
  `.live(SourceActivity)`, `.retrying(SourceFailure, retryAt: Duration)`,
  `.intervention(SourceFailure)`. Only live carries data. Preserve the typed
  termination reason or timeout, connection generation and last receipt in
  supervision. Failure has a payload-free reason and an appropriate recovery
  action. `LocalMenuController` supplies `MenuSource(id:label:state:)` in
  configuration order. Coordinate the exact failure cases before M7.
- Activity owns the remaining `WorkmuxActivity` decoder, framer and reducer,
  `WorkmuxMenuPresentation`, `WorkmuxMenuUI` and related tests. Keep
  `SourceActivity(id:snapshot:)`, `MenuPresentation(sources:notice:)`,
  `MenuModel.presentation` and `WorkmuxMenuView(model:actions:)` as boundaries.
  Change `MenuSource.state` to `SourceState` in M7 after integrating M6. The
  runtime team does not edit this view or presentation. The activity team owns
  `MenuActions` in UI; its public main-actor initializer takes **required**
  callbacks in order: `addLocal: () -> Void`, `addSSH: () -> Void`,
  `settings: () -> Void`, `edit: (String) -> Void`, `retry: (String) -> Void`,
  `quit: () -> Void`. Strings are source IDs. Runtime supplies these closures;
  settings owns removal and Undo. Do not add a second state machine.
- M5 and M6 are parallel components, not standalone app releases. Exchange
  commits at the boundary before M7, then build/test the combined revision.
  No temporary adapters. The integration lead owns these fixtures and guides.

## Controlled closed-menu run

Use a disposable Mac test account with empty app settings, a clean checkout,
Xcode's Python 3 and the reviewed app. No shell `HOME` override for Finder.
Create a control file with `control=$(mktemp)` and `echo empty > "$control"`.
Add a Local source with Advanced executable set to the absolute path of
[`watch.py`](watch.py) and socket set to the absolute **control file** path.
This fake watcher accepts only the fixed watch argv, never connects to tmux,
and emits one full frame per second. Close the menu. Set each value with
`echo NAME > "$control"`, waiting for redraw before proceeding:

```text
empty working question finished working-question working-finished native-finished all
many native red-amber question-bell question settled-cleared stale empty
```

Check the existing icon followed only by `glyphs` from the index; verify all
eight combinations without opening the menu. Add a second control/source set
to `working`. Set the first to `exit` (unknown, retry), `empty` (recovered),
`silent` (>30 s timeout), then `mismatch` (update guidance, no rapid retry).
Verify `♥ ? 1` independently of the other source; set `empty` and Retry Now.
Check VoiceOver, open details and cleanup separately. Quit, verify child exit,
and remove only the test files/settings. Record results in the
[desktop checklist](../../../macos/ACCEPTANCE.md); fixture tests alone do not
establish closed-item rendering or verify the real producer.
