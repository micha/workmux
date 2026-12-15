# Activity snapshot fixtures

These are shared version 1 producer/consumer examples, not recorded user data.
Each `.json` file is one compact UTF-8 frame followed by exactly one LF, with
required `version`, `has_native_alerts`, and `agents` fields. The boolean tracks
visible unclassified native-window alert triangles separately from agent rows.

- `empty.json`: a reachable server with no visible agents or native-window alert
  triangles. A missing server must fail instead of emitting this frame.
- `native-alert-only.json`: no visible agents, but at least one amber/yellow
  native-window alert triangle. Agent counts remain zero.
- `multiple-linked.json`: all four states, verified team context percentages at
  50%, 64.99%, and 65%, literal Unicode/markup-like labels, and linked locations.
  The same pane may appear under multiple sessions with different labels or
  passive states because native alerts are session-specific. Count panes once
  per source, but preserve every location for presentation.
- `renamed-nullable.json`: the same `$1` / `@4` / `%7` location as the first row of
  `multiple-linked.json`, renamed and reindexed, with nullable pane index, title,
  and context. Names and indexes are labels, not identity.

Public row fields are selected explicitly; process IDs, roots, directories,
sockets, raw options, terminal contents, and Git data are not part of the schema.
An output frame is limited to 4 MiB before LF. No polling or transport framing
beyond this single-snapshot format is implemented by the M1 producer.
