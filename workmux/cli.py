"""Command-line entrypoint for session creation and tmux keybindings."""

import argparse
import json
import os
import re
import signal
import subprocess
import sys

from . import completion
from .core import TMUX_EXECUTABLE, Tmux, WorkmuxError, tmux_socket
from .layouts import LAYOUTS


def add_pane(parser: argparse.ArgumentParser | argparse._MutuallyExclusiveGroup) -> None:
    parser.add_argument(
        "--pane", default=os.environ.get("TMUX_PANE"),
        help="Source pane ID (e.g. %%42) on the selected server; defaults to $TMUX_PANE",
    ).completer = completion.panes


class _TeamArguments(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        # Keep NAME and the remainder together so argparse doesn't strip the
        # separator between NAME and the literal Pi argv.
        if values and values[0] == "--":
            values = values[1:]  # Also accept -- before a dash-prefixed NAME.
        if not values or not values[0].strip():
            parser.error("a nonempty team task NAME is required")
        name, *pi_options = values
        if pi_options and pi_options[0] != "--":
            parser.error(f"unrecognized arguments: {' '.join(pi_options)} (put Pi arguments after --)")
        namespace.name = name
        namespace.pi_args = tuple(pi_options[1:])


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="Session sidebar and sidebar-aware tiling for tmux. "
                    "Stable IDs such as $3 (session), @12 (window), and %42 (pane) "
                    "identify targets only on the same running server. Quote literal session IDs (e.g. '$3').",
        epilog="Put --server or --socket before the command. If a command takes --pane and you select another "
               "server, pass a pane ID from that server instead of inheriting $TMUX_PANE. "
               "Run workmux COMMAND --help for details, or workmux team --help for the launch and handoff guide.",
    )
    selector = result.add_mutually_exclusive_group()
    selector.add_argument(
        "--server", help="tmux server name (tmux -L); without a selector, use the current server inside tmux, "
                         "otherwise the server named workmux",
    ).completer = completion.servers
    selector.add_argument("--socket", help="Explicit tmux socket path (tmux -S)").completer = completion.sockets
    commands = result.add_subparsers(dest="command", required=True)

    shell_completion = commands.add_parser(
        "completion", help="Print a shell completion script",
        description="Print an opt-in Bash completion script to stdout. Requires the optional workmux[completion] extra.",
    )
    shell_completion.add_argument("shell", choices=("bash",))

    session = commands.add_parser("session", help="Create and list sessions")
    actions = session.add_subparsers(dest="action", required=True)
    new = actions.add_parser(
        "new", help="Create a session with one window and sidebar",
        usage="%(prog)s [-h] [--dir DIR] [--attach] (--interactive | NAME)",
        description="Create a managed tmux session and print its session ID. Named creation requires an existing "
                    "directory and does not switch or attach a client unless --attach is used.",
    )
    creation = new.add_mutually_exclusive_group(required=True)
    creation.add_argument("name", nargs="?", metavar="NAME", help="Session name")
    creation.add_argument("--interactive", action="store_true",
                          help="Prompt to open or create a session; can create its directory and switch "
                               "the attached client when run inside tmux")
    new.add_argument(
        "--dir", default=".", help="Session directory (default: current directory; prompt default in interactive mode)",
    ).completer = completion.directories
    new.add_argument("--attach", action="store_true", help="Attach after creating the session (outside tmux only)")
    listing = actions.add_parser(
        "list", help="List managed sessions in sidebar order",
        description="List sessions on the selected server in sidebar order, one tab-separated session ID, "
                    "name, and directory per line. Use IDs with workmux session select.",
    )
    listing.add_argument("--json", action="store_true",
                         help="Print an array of objects with id, name, directory, and checkout_max_depth")
    select = actions.add_parser(
        "select", help="Select a session for an attached client",
        usage="%(prog)s [-h] [--client CLIENT] [--pane PANE] (--index INDEX | TARGET)",
        description="Switch an attached client between managed sessions on the selected server. "
                    "Find stable session IDs with workmux session list.",
    )
    selection = select.add_mutually_exclusive_group(required=True)
    selection.add_argument(
        "target", nargs="?", metavar="TARGET", help="Session ID or session name",
    ).completer = completion.sessions
    selection.add_argument(
        "--index", type=int, help="1-based session index shown in the sidebar",
    ).completer = completion.session_indexes
    select.add_argument(
        "--client", help="Attached client to switch; if omitted, the source session must have exactly one",
    ).completer = completion.clients
    add_pane(select)

    window = commands.add_parser("window", help="Create a window with a sidebar")
    windows = window.add_subparsers(dest="action", required=True)
    new_window = windows.add_parser(
        "new", help="Create and select a window with a sidebar",
        description="Open and select a new window in the source pane's session and its saved directory. "
                    "Print the new content pane ID.",
    )
    new_window.add_argument("name", nargs="?", default="terminal", help="Window name (default: terminal)")
    add_pane(new_window)

    team = commands.add_parser(
        "team", help="Launch and manage a three-pane Pi team",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Quick start (from a Workmux session pane):\n"
            "  1. Launch: workmux team new 'Review parser'\n"
            "     Save the JSON handle's window_id as WINDOW_ID for status and cleanup.\n"
            "     It is valid only on the launching tmux server. Save its socket path:\n"
            "       SOCKET=$(tmux display-message -p '#{socket_path}')\n"
            "  2. Send a brief (objective, constraints, done criteria) to lead_pid with\n"
            "     your messaging tool (e.g. peer_send), or give it in lead_pane_id.\n"
            "     Ask once for acknowledgment; registration is not delivery.\n"
            "  3. Inspect: workmux --socket \"$SOCKET\" team status --window \"$WINDOW_ID\"\n"
            "     If registration or delivery times out, inspect the window before relaunching.\n"
            "  4. Close when done:\n"
            "       workmux --socket \"$SOCKET\" team kill --window \"$WINDOW_ID\"\n"
            "     Closes all panes and removes the window from all linked sessions.\n"
            "     team clear forgets assignments; it does not close or stop anything."
        ),
    )
    teams = team.add_subparsers(dest="action", required=True)
    new_team = teams.add_parser(
        "new", help="Start a team in a background window after the calling window",
        usage="%(prog)s [-h] [--profile PROFILE] NAME [-- PI_ARG ...]",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "From a pane in a Workmux session, create a background window after the\n"
            "calling window without switching. Omit --server and --socket.\n"
            "\n"
            "Output: one JSON handle on stdout after setup, for example:\n"
            '  {"window_id":"@42","lead_pane_id":"%76","lead_pid":174}\n'
            "lead_pid is the lead's Pi process ID. Success does not imply message\n"
            "delivery or teammate registration. See workmux team --help for handoff.\n"
            "\n"
            "If lead registration fails, the window stays open. The handle has lead_pid\n"
            "set to null, stderr has a diagnostic, and exit is nonzero. Inspect the\n"
            "saved window_id with team status before retrying. Earlier errors may\n"
            "produce no handle.\n"
            "\n"
            "Plain teams start all three Pi panes (pi on PATH). Registration requires\n"
            "the Workmux Pi extension and tmux on PATH at interactive Pi startup."
        ),
        epilog=(
            "Examples (Workmux options before NAME, Pi arguments after --):\n"
            "  workmux team new 'Review parser' -- --name 'Parser review lead'\n"
            "  workmux team new --profile lead 'Review parser'\n"
            "\n"
            "Fresh plain teammates use NAME-teammate1 and NAME-teammate2. An explicit\n"
            "Pi name or resume option bypasses default lead naming.\n"
            "Profiles require Linux with /proc and pidfd. The profile command must\n"
            "forward \"$@\" to pass Pi arguments. See the README for profile setup.\n"
            "From the lead, use team reset to start the reserved teammates."
        ),
    )
    new_team.add_argument(
        "--profile", metavar="PROFILE",
        help="Run a trusted lead profile from .workmux/config.toml here and reserve two teammate panes",
    )
    new_team.add_argument("team_args", nargs=argparse.REMAINDER, action=_TeamArguments, metavar="NAME [-- PI_ARG ...]",
                          help="Nonempty task name: window name and default fresh Pi session name; Pi args go to lead only")
    reset_team = teams.add_parser(
        "reset", help="Start or replace both teammates from their original lead pane",
        usage="%(prog)s [-h] [--profile PROFILE] NAME [-- PI_ARG ...]",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "From the original lead pane of any team, start reserved teammates or\n"
            "stop and replace both existing ones. The lead and window name stay\n"
            "unchanged. Omit --server and --socket.\n"
            "\n"
            "Without --profile, start plain Pi (pi on PATH), regardless of how the\n"
            "team was created. No profile config is read or previous profile reused.\n"
            "\n"
            "Output on success: the new registered teammate PID pair as JSON on stdout.\n"
            '  {"teammate 1":172,"teammate 2":173}\n'
            "On failure, exit nonzero with a diagnostic on stderr and no partial pair.\n"
            "Workers may already have been stopped or replaced. Inspect worker panes\n"
            "and team status before retrying. Missing or repurposed panes are not\n"
            "replaced.\n"
            "\n"
            "Requires Linux with /proc and pidfd. Workers need the Workmux Pi extension\n"
            "and tmux on PATH at Pi startup."
        ),
        epilog=(
            "Launches use the saved project directory from team new. An explicit\n"
            "--profile runs trusted shell code there. Put it before the phase NAME\n"
            "and Pi args after --:\n"
            "  workmux team reset 'Review parser'\n"
            "  workmux team reset --profile design 'Design checks' -- --name 'Design review'\n"
            "Fresh teammate Pi sessions default to NAME-teammate1 and NAME-teammate2.\n"
            "Profiles must forward \"$@\" to pass Pi args. Explicit naming or resume\n"
            "options bypass default naming."
        ),
    )
    reset_team.add_argument(
        "--profile", metavar="PROFILE",
        help="Explicitly run this trusted profile from the saved project's .workmux/config.toml instead of plain Pi",
    )
    reset_team.add_argument("team_args", nargs=argparse.REMAINDER, action=_TeamArguments,
                            metavar="NAME [-- PI_ARG ...]",
                            help="Nonempty phase name: base name for fresh teammate Pi sessions; Pi args go to both teammates")
    launch_team = teams.add_parser(
        "launch", help="Run a built-in Pi launcher in the current terminal",
        description="Run a launcher in this terminal rather than targeting tmux. Omit --server and --socket.",
    )
    launchers = launch_team.add_subparsers(dest="backend", required=True)
    bwrap = launchers.add_parser(
        "bwrap", help="Launch Pi with Bubblewrap filesystem write guardrails on Linux",
        usage="%(prog)s [-h] [--read-only PATH] [--read-write PATH] [-- PI_ARG ...]",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Run Pi here with no filesystem restrictions by default.\n"
            "Requires pi and bwrap on PATH and working Linux user namespaces.\n"
            "Mount flags are filesystem guardrails, not security isolation. A failure\n"
            "does not fall back to plain Pi. Omit --server and --socket."
        ),
        epilog=(
            "Example (notes/ must already exist):\n"
            "  workmux team launch bwrap --read-only=. --read-write=notes/ -- --name 'Design review'"
        ),
    )
    bwrap.add_argument("--read-only", action="append", default=[], metavar="PATH",
                       help="Make an existing path read-only (repeatable)").completer = completion.directories
    bwrap.add_argument("--read-write", action="append", default=[], metavar="PATH",
                       help="Keep an existing path writable within a read-only mount (repeatable)").completer = completion.directories
    bwrap.add_argument("pi_options", nargs=argparse.REMAINDER, metavar="-- PI_ARG ...",
                       help="Arguments to pass to interactive Pi after --")
    team_status = teams.add_parser(
        "status", help="Show team roles and registered Pi PIDs",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Read-only. Text lists assigned panes, their roles, and any registered Pi\n"
            "PIDs, including the lead's. Registration needs the Workmux Pi extension.\n"
            "\n"
            "--json prints only the complete live registered teammate PID pair,\n"
            "never the lead PID:\n"
            '  {"teammate 1":172,"teammate 2":173}\n'
            "null means no such pair is available, not that no workers are running.\n"
            "An invalid, missing, or non-team target exits nonzero, not with JSON null."
        ),
        epilog="From another window on the same server: workmux team status --window @42",
    )
    team_status.add_argument(
        "--json", action="store_true",
        help="Print JSON instead of text",
    )
    team_target = team_status.add_mutually_exclusive_group()
    add_pane(team_target)
    team_target.add_argument("--window", metavar="ID", help="Stable window ID on this server (e.g. @12); no pane needed")
    team_kill = teams.add_parser(
        "kill", help="Close a tmux window and all its panes",
        description="Run tmux kill-window on the selected window, removing it from all linked sessions. "
                    "Without --window, close the window containing $TMUX_PANE on the current server. "
                    "No team metadata is required. Success is silent.",
    )
    team_kill.add_argument(
        "--window", metavar="ID",
        help="Stable tmux window ID (e.g. @12); required outside tmux or with --server or --socket",
    )
    add_pane(teams.add_parser(
        "refresh", help="Republish tmux format variables for an existing team",
        description="Republish role labels for the source pane's team window. Does not restart or re-register Pi.",
    ))
    add_pane(teams.add_parser(
        "clear", help="Forget a team without stopping it",
        description="Remove team assignments and management metadata for the source pane's window. "
                    "This does not close any pane or stop any process, and the team can no longer be queried or reset. "
                    "Use workmux team kill to close the window.",
    ))

    split = commands.add_parser(
        "split", help="Split content without splitting the sidebar",
        description="Split a content pane in a Workmux session. If the source is the sidebar, split content instead. "
                    "Print the new pane ID.",
    )
    split.add_argument("direction", choices=("right", "down"), help="Where to place the new pane")
    add_pane(split)

    layout = commands.add_parser(
        "layout", help="Retile content while keeping the sidebar on the left",
        description="Arrange the source pane's window while preserving running content. "
                    "Requires a Workmux session with one sidebar in the window.",
    )
    layout.add_argument("preset", choices=(*LAYOUTS, "next", "previous", "balance"),
                        help="Choose a preset, cycle presets with next/previous, or resize content with balance")
    add_pane(layout)

    sidebar = commands.add_parser("sidebar", help="Run, focus, or reload sidebars")
    sidebars = sidebar.add_subparsers(dest="action", required=True)
    add_pane(sidebars.add_parser(
        "run", help="Internal sidebar process", description="Run the sidebar UI in an owned pane (internal).",
    ))
    add_pane(sidebars.add_parser(
        "toggle-focus", help="Switch focus between sidebar and content",
        description="Switch between the sidebar and the most recent available content pane in the source pane's window.",
    ))
    sidebars.add_parser(
        "reload", help="Restart all owned sidebar panes on the selected tmux server",
        description="Restart owned sidebar panes in place on the selected server, preserving pane IDs, layout, focus, "
                    "and running content. Does not recreate missing sidebars, reload tmux configuration, or reload Pi.",
    )

    pi = commands.add_parser("pi", help="Manage the Pi extension and registered interactive Pi instances")
    pi_actions = pi.add_subparsers(dest="action", required=True)
    for action, summary, description in (
        ("install", "Install or update the Workmux Pi extension",
         "Install or update the extension in Pi's personal agent directory. Refuses to overwrite edited or "
         "unowned files and symlinks. Run /reload in Pi afterward."),
        ("uninstall", "Remove an intact Workmux Pi extension",
         "Remove only the owned Pi extension, preserving unrelated files and settings. Refuses to remove edited "
         "or unowned files and symlinks. Run /reload in Pi afterward."),
        ("status", "Show the Pi extension's installation path and status",
         "Read-only: report the extension's installation path, conflicts, and available updates without writing "
         "files. Does not check whether Pi is installed or a running instance has loaded the extension."),
    ):
        plugin = pi_actions.add_parser(action, help=summary, description=description)
        plugin.add_argument(
            "--agent-dir", help="Override Pi's personal agent directory (default: $PI_CODING_AGENT_DIR or ~/.pi/agent)",
        ).completer = completion.directories
    for action, summary, description, receipt in (
        ("reload", "Request /reload in ready Pi panes on the selected tmux server",
         "Request /reload without replacing the Pi executable; unsaved sessions are supported.",
         "Pi acknowledged reload"),
        ("restart", "Restart Pi panes on saved conversations or fresh persistent sessions",
         "Restart Pi with a fresh executable lookup on each target's inherited PATH, resuming its exact saved conversation "
         "or replacing a fresh persistent session with only name/model/thinking setup state. Fresh sessions get a new "
         "empty identity while retaining their current settings. Skips --no-session, missing or unreadable saved files, unsafe "
         "unsaved state, unsafe branches, and unsupported launches. Fresh launches with session selectors are refused. No rollback after "
         "shutdown: a launch failure can return to the shell or close a directly launched pane. "
         "WARNING: active !/!! shell jobs and built-in dialogs such as /settings cannot be detected reliably "
         "and may be interrupted. Inspect ALL target Pi panes before restarting.",
         "the replacement Pi confirmed the intended saved conversation or verified fresh empty session, not TUI or peer-message readiness"),
    ):
        operation = pi_actions.add_parser(
            action, help=summary,
            description=description + " Targets interactive foreground Pi server-wide on the selected tmux server, "
                        "including non-Workmux sessions. There is no pane selector. Requires the Workmux Pi extension; "
                        "observable busy panes, drafts, and blocking extension prompts are skipped. "
                        "Install or update with workmux pi install, then load it with a manual /reload in Pi first.",
            epilog=f"A per-pane table goes to stdout by default. Exit 0 does not mean all panes {action}ed: "
                   f"Applied means {receipt}; No response means unconfirmed, not necessarily failed. "
                   "There is no automatic retry or fallback to the other operation.",
        )
        operation.add_argument(
            "--popup", metavar="CLIENT", help="Show the same results in an attached client's popup (requires less "
                                             "with --mouse); changes output only, not which panes are targeted",
        ).completer = completion.clients

    agent = commands.add_parser("agent", help="Report, list, or watch agent activity")
    agents = agent.add_subparsers(dest="action", required=True)
    activity_description = (
        "Read-only snapshot of agent rows in enabled sessions on the selected tmux server. "
        "No source pane, sidebar, or attached client is required; never starts a server. "
        "Working is visible independently; attention and finished require a pending native tmux alert. "
        "Clearing an alert hides a passive row or returns a verified team member to idle. "
        "This is a live sidebar mirror, not a persistent inbox; finished does not mean success."
    )
    for action, summary, framing in (
        ("list", "Print one read-only JSON snapshot of visible agents", "Writes one compact"),
        ("watch", "Stream read-only JSON snapshots of visible agents", "Writes each compact"),
    ):
        stream = agents.add_parser(
            action, help=summary, description=activity_description,
            epilog=f"{framing} UTF-8 JSON object followed by LF (version 1, agents array), at most 4 MiB "
                   "before LF. A reachable server with no visible agents returns an empty array. "
                   "Missing server, timeout, or failed query exits nonzero with a diagnostic on stderr and no "
                   "snapshot for the failed sample. " + (
                       "Samples immediately and about once a second, emitting only changes (including empty) "
                       "plus a full heartbeat every 10 seconds. Each line is flushed immediately. "
                       "A frame write times out after three seconds; a closed pipe ends quietly. "
                       "No reconnect or event replay. Stop with Ctrl-C (exit 130) or SIGTERM (exit 143)."
                       if action == "watch" else ""
                   ),
        )
        stream.add_argument("--json", action="store_true", required=True,
                            help="Required: print machine-readable snapshots")
    state = agents.add_parser(
        "state", help="Set or clear the agent state of a content pane",
        description="Report activity metadata for the source content pane. Does not control the agent process. "
                    "idle clears the report. completed is not a claim of success. "
                    "Manual reports are unleased and cannot replace or clear a live publisher.",
    )
    from .activity_publish import VALUES
    state.add_argument("state", choices=VALUES)
    state.add_argument("--pid", type=int, help="Agent process ID; ignore stale reports after it exits")
    state.add_argument(
        "--root", action="append", help="Absolute harness root directory metadata (repeatable; does not affect "
                                       "sidebar placement)",
    ).completer = completion.directories
    add_pane(state)
    publish = agents.add_parser(
        "publish", help="Internal leased publisher operation",
        description="Publish one complete pane-local value with guarded ownership (internal).",
    )
    publish.add_argument("value", choices=(*VALUES, "exit"))
    publish.add_argument("--pane", required=True, help="Stable content pane ID")
    publish.add_argument("--server-pid", required=True, type=int)
    publish.add_argument("--pid", required=True, type=int)
    publish.add_argument("--instance", required=True)
    publish.add_argument("--epoch", required=True, type=int)
    publish.add_argument("--seq", required=True, type=int)

    enable = commands.add_parser(
        "enable", help="Enable or reconcile Workmux in an existing tmux session",
        description="Enable the source pane's session: add missing sidebars and runtime focus hooks. "
                    "Adapt supported live bindings in server memory; other sessions retain native behavior. "
                    "Does not write or reload tmux configuration files. Re-run after config or plugin changes.",
    )
    enable.add_argument(
        "--client", help="Invoking client; validates the source session when supplied",
    ).completer = completion.clients
    add_pane(enable)
    dispatch = commands.add_parser(
        "dispatch", help="Internal dispatcher for adapted keybindings",
        description="Internal entry point for adapted tmux keybindings, not a manual layout or navigation command.",
    )
    dispatch.add_argument("--binding", required=True, help="Binding identity supplied by the Workmux wrapper")
    add_pane(dispatch)
    return result


def require_pane(args) -> str:
    if not args.pane:
        raise WorkmuxError("Pass --pane PANE_ID, or run this command inside a workmux pane.")
    return args.pane


def resolve_session(tmux: Tmux, target: str | None, *, index: int | None = None) -> str:
    sessions = tmux.sessions()
    if not sessions:
        raise WorkmuxError("No sessions. Create one with: workmux session new NAME --dir DIRECTORY")
    if index is not None:
        if not 1 <= index <= len(sessions):
            raise WorkmuxError(f"Session index out of range: {index} (expected 1-{len(sessions)})")
        return sessions[index - 1].id
    matches = [session.id for session in sessions if target in (
        session.id, session.name,
    )]
    if len(matches) != 1:
        raise WorkmuxError(f"Unknown or ambiguous session: {target}")
    return matches[0]


def session_creation_client(tmux: Tmux, session_number: str) -> str:
    # A pane may have moved since TMUX was set. Popups have a separate tty and
    # can inherit a stale TMUX_PANE; for them use the session ID in TMUX instead.
    tty = os.ttyname(sys.stdin.fileno())
    panes = tmux.run("list-panes", "-a", "-F", "#{pane_tty}\t#{session_id}").splitlines()
    sessions = {line.partition("\t")[2] for line in panes if line.startswith(tty + "\t")}
    source = "$" + session_number if session_number.isascii() and session_number.isdecimal() else ""
    if len(sessions) == 1:
        source, = sessions
    if not source or (sessions and source not in sessions):
        raise WorkmuxError("Cannot identify the current tmux session.")
    clients = tmux.run("list-clients", "-t", source, "-F", "#{client_name}").splitlines()
    if len(clients) != 1:
        raise WorkmuxError("Interactive session creation requires exactly one attached client in this session.")
    return clients[0]


def attach(tmux: Tmux, session: str) -> int:
    if os.environ.get("TMUX"):
        raise WorkmuxError("Already inside tmux. Use session select, or attach from a terminal outside tmux.")
    return subprocess.call([TMUX_EXECUTABLE, *tmux.selector, "attach-session", "-t", session])


class _WatchStopped(Exception):
    def __init__(self, signum: int):
        self.signum = signum


def _watch_agents(tmux: Tmux) -> int:
    from .activity_watch import ActivityWriter, watch_agent

    def stop(signum, _frame):
        raise _WatchStopped(signum)

    previous = signal.signal(signal.SIGTERM, stop)
    try:
        with ActivityWriter(sys.stdout.fileno()) as writer:
            watch_agent(tmux, writer)
    except BrokenPipeError:
        # Direct fd writes leave no buffered stdout for interpreter shutdown.
        return 0
    except _WatchStopped as error:
        return 128 + error.signum
    finally:
        signal.signal(signal.SIGTERM, previous)
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = parser()
    try:
        if argv is None and os.environ.get("_ARGCOMPLETE"):
            completion.autocomplete(arguments)
        args = arguments.parse_args(argv)
        if args.command == "completion":
            print(completion.bash_script())
            return 0
        if args.command == "pi" and args.action in ("install", "uninstall", "status"):
            from .plugins import install_pi, pi_status, uninstall_pi
            if args.action == "status":
                status, path = pi_status(args.agent_dir)
                print(f"{status}: {path}")
            else:
                operation = install_pi if args.action == "install" else uninstall_pi
                print(operation(args.agent_dir))
            return 0
        if args.command == "team" and args.action == "launch":
            if args.server or args.socket is not None:
                raise WorkmuxError("Team launch runs in the current terminal. Omit --server and --socket.")
            if args.pi_options and args.pi_options[0] != "--":
                raise WorkmuxError("Separate Pi arguments from launcher options with --.")
            from .team_launch import launch_bwrap
            launch_bwrap(args.read_only, args.read_write, args.pi_options[1:])
            return 0
        current_tmux = os.environ.get("TMUX", "").rsplit(",", 2)
        current_socket = current_tmux[0]
        socket = tmux_socket(args.server, args.socket)
        if args.command == "agent" and args.action == "publish":
            from .activity_publish import publish
            tmux = Tmux(server=args.server or "workmux", socket=socket, start_server=False)
            publish(tmux, args.pane, args.value, server_pid=args.server_pid, pid=args.pid,
                    instance=args.instance, epoch=args.epoch, seq=args.seq)
            print("accepted", flush=True)
            return 0
        if args.command == "agent" and args.action in ("list", "watch"):
            tmux = Tmux(server=args.server or "workmux", socket=socket, start_server=False)
            if args.action == "watch":
                return _watch_agents(tmux)
            from .activity import agent_snapshot, encode_snapshot
            sys.stdout.buffer.write(encode_snapshot(agent_snapshot(tmux)))
            return 0
        if args.command == "team" and args.action == "kill":
            from .teams import kill_team
            if args.server == "" or args.socket == "":
                raise WorkmuxError("Pass a nonempty --server or --socket value.")
            if args.window is None and (args.server is not None or args.socket is not None
                                        or len(current_tmux) != 3 or not os.path.isabs(current_socket)):
                raise WorkmuxError("Pass --window ID when selecting a server or running outside tmux.")
            tmux = Tmux(server=args.server or "workmux", socket=socket, start_server=False)
            kill_team(tmux, os.environ.get("TMUX_PANE"), window=args.window)
            return 0
        if args.command == "team" and args.action in ("new", "reset"):
            origin = "the lead pane" if args.action == "reset" else "a workmux pane"
            source = os.environ.get("TMUX_PANE", "")
            if (len(current_tmux) != 3 or not os.path.isabs(current_socket) or
                    not all(re.fullmatch(r"[0-9]+", field) for field in current_tmux[1:]) or
                    not re.fullmatch(r"%[0-9]+", source)):
                raise WorkmuxError(f"Run team {args.action} from {origin} with TMUX and TMUX_PANE set.")
            if args.server or (args.socket is not None and
                               os.path.realpath(args.socket) != os.path.realpath(current_socket)):
                raise WorkmuxError(f"Team {args.action} uses {origin}'s tmux server. Omit --server and --socket.")
            tmux = Tmux(socket=current_socket, start_server=False)
            if tmux.run("display-message", "-p", "-t", source, "#{pid}") != current_tmux[1]:
                raise WorkmuxError(f"The tmux server for {origin} has changed. Run team {args.action} from {origin}.")
        else:
            tmux = Tmux(server=args.server or "workmux", socket=socket)
        if args.command == "enable":
            result = tmux.enable(require_pane(args), args.client)
            if args.client:
                message = (f"workmux: {result.sidebars_added} sidebars added, "
                           f"{result.bindings_adapted} bindings adapted"
                           f", {len(result.warnings)} adaptation warnings")
                tmux.run("display-message", "-c", args.client, message)
            else:
                for warning in result.warnings:
                    print(f"workmux: {warning}", file=sys.stderr)
        elif args.command == "agent":
            roots = args.root[0] if args.root and len(args.root) == 1 else args.root
            tmux.report_agent_state(require_pane(args), args.state, args.pid, roots)
        elif args.command == "pi":
            from .pi_reload import request_popup, request_table
            if args.popup is None:
                print(request_table(tmux, args.action))
            else:
                request_popup(tmux, args.popup, args.action)
        elif args.command == "dispatch":
            tmux.dispatch(args.binding, require_pane(args))
        elif args.command == "session":
            if args.action == "new":
                if args.attach and current_socket:
                    raise WorkmuxError("Use --attach only from outside tmux.")
                name, directory = args.name, args.dir
                client = None
                if args.interactive:
                    from .session_prompt import prompt_session
                    selection = prompt_session(directory, tmux.session_name_taken)
                    if selection is None:
                        return 0
                    name, directory = selection
                    if socket and socket == current_socket:
                        session_number = current_tmux[2] if len(current_tmux) == 3 else ""
                        client = session_creation_client(tmux, session_number)
                session = tmux.new_session(name, directory, create_directory=args.interactive,
                                             reuse_existing=args.interactive)
                print(session, flush=True)
                if client is not None:
                    tmux.run("switch-client", "-c", client, "-t", session)
                if args.attach:
                    return attach(tmux, session)
            elif args.action == "list":
                sessions = tmux.sessions()
                if args.json:
                    print(json.dumps([vars(session) for session in sessions]))
                else:
                    for session in sessions:
                        print(f"{session.id}\t{session.name}\t{session.directory}")
            else:
                tmux.select_session(resolve_session(tmux, args.target, index=args.index),
                                      require_pane(args), args.client)
        elif args.command == "window":
            print(tmux.new_window(require_pane(args), args.name))
        elif args.command == "team":
            from .teams import TeamRegistrationError, clear_team, new_team, refresh_team, reset_team, team_status
            if args.action == "new":
                try:
                    handle = new_team(tmux, source, args.name, profile=args.profile, pi_args=args.pi_args)
                except TeamRegistrationError as error:
                    print(json.dumps(vars(error.handle)), flush=True)
                    raise
                print(json.dumps(vars(handle)))
            elif args.action == "reset":
                print(reset_team(tmux, source, args.profile, args.name, pi_args=args.pi_args))
            elif args.action == "status":
                pane = require_pane(args) if args.window is None else None
                print(team_status(tmux, pane, window=args.window, as_json=args.json))
            elif args.action == "refresh":
                refresh_team(tmux, require_pane(args))
            else:
                clear_team(tmux, require_pane(args))
        elif args.command == "split":
            print(tmux.split(require_pane(args), args.direction))
        elif args.command == "layout":
            tmux.retile(require_pane(args), args.preset)
        elif args.command == "sidebar":
            if args.action == "reload":
                print(f"Reloaded {tmux.reload_sidebars()} sidebar panes.")
            elif args.action == "toggle-focus":
                tmux.toggle_sidebar(require_pane(args))
            else:
                from .sidebar import run_sidebar
                run_sidebar(tmux, require_pane(args))
    except ModuleNotFoundError as error:
        if error.name not in ("tree_sitter", "tree_sitter_tmux"):
            raise
        print("workmux: Install the updated package and its dependencies, or use nix-shell for checkout usage.",
              file=sys.stderr)
        return 1
    except (WorkmuxError, OSError) as error:
        print(f"workmux: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
