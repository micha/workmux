"""Command-line entrypoint for workspace creation and tmux keybindings."""

import argparse
import json
import os
import re
import subprocess
import sys

from . import completion
from .core import AGENT_STATES, TMUX_EXECUTABLE, Tmux, WorkmuxError, tmux_socket
from .layouts import LAYOUTS
from .plugins import HARNESSES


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
        description="Workspace sidebar and sidebar-aware tiling for tmux. A workspace is a managed tmux session; "
                    "a tab is a tmux window. Stable IDs such as $3 (session), @12 (window), and %42 (pane) "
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

    for action, summary, description in (
        ("install", "List or install/update agent integrations",
         "Without a harness, list integration paths and status without writing files. With a harness, install or "
         "update the integration in its personal configuration directory. Refuses to overwrite edited or unowned "
         "integrations and symlinks. Follow the printed reload or restart instructions."),
        ("uninstall", "Remove an intact Workmux agent integration",
         "Remove only the files or hook entries owned by the selected Workmux integration. Refuses to remove edited "
         "integrations and symlinks. Follow the printed reload or restart instructions."),
    ):
        plugin = commands.add_parser(action, help=summary, description=description)
        plugin.add_argument("plugin", choices=HARNESSES, nargs="?" if action == "install" else None,
                            help="Harness to manage" + (" (omit to list status)" if action == "install" else ""))
        plugin.add_argument(
            "--agent-dir", help="Override the harness's personal configuration directory",
        ).completer = completion.directories

    workspace = commands.add_parser("workspace", help="Create and list workspaces")
    actions = workspace.add_subparsers(dest="action", required=True)
    new = actions.add_parser(
        "new", help="Create a workspace with one tab and sidebar",
        usage="%(prog)s [-h] [--dir DIR] [--attach] (--interactive | NAME)",
        description="Create a managed tmux session and print its session ID. Named creation requires an existing "
                    "directory and does not switch or attach a client unless --attach is used.",
    )
    creation = new.add_mutually_exclusive_group(required=True)
    creation.add_argument("name", nargs="?", metavar="NAME", help="Workspace name")
    creation.add_argument("--interactive", action="store_true",
                          help="Prompt to open or create a workspace; can create its directory and switch "
                               "the attached client when run inside tmux")
    new.add_argument(
        "--dir", default=".", help="Workspace directory (default: current directory; prompt default in interactive mode)",
    ).completer = completion.directories
    new.add_argument("--attach", action="store_true", help="Attach after creating the workspace (outside tmux only)")
    listing = actions.add_parser(
        "list", help="List managed workspaces in sidebar order",
        description="List workspaces on the selected server in sidebar order, one tab-separated session ID, "
                    "display label, and directory per line. Use IDs with workspace select or attach.",
    )
    listing.add_argument("--json", action="store_true",
                         help="Print an array of objects with id, name, label, directory, and checkout_max_depth")
    select = actions.add_parser(
        "select", help="Select a workspace for an attached client",
        usage="%(prog)s [-h] [--client CLIENT] [--pane PANE] (--index INDEX | TARGET)",
        description="Switch an attached client between managed workspaces on the selected server. "
                    "Find stable session IDs with workmux workspace list.",
    )
    selection = select.add_mutually_exclusive_group(required=True)
    selection.add_argument(
        "target", nargs="?", metavar="TARGET", help="Workspace ID, session name, or display label",
    ).completer = completion.workspaces
    selection.add_argument(
        "--index", type=int, help="1-based workspace index shown in the sidebar",
    ).completer = completion.workspace_indexes
    select.add_argument(
        "--client", help="Attached client to switch; if omitted, the source workspace must have exactly one",
    ).completer = completion.clients
    add_pane(select)

    attach = commands.add_parser(
        "attach", help="Attach to an existing workspace from outside tmux",
        description="Attach from a terminal outside tmux. Inside tmux, use workmux workspace select instead.",
    )
    attach.add_argument(
        "target", nargs="?", help="Session ID, session name, or display label (default: first in workmux workspace list)",
    ).completer = completion.workspaces

    tab = commands.add_parser("tab", help="Create a tab with a sidebar")
    tabs = tab.add_subparsers(dest="action", required=True)
    new_tab = tabs.add_parser(
        "new", help="Create and select a tab with a sidebar",
        description="Open and select a new tab in the source pane's workspace and its saved directory. "
                    "Print the new content pane ID.",
    )
    new_tab.add_argument("name", nargs="?", default="terminal", help="Tab title (default: terminal)")
    add_pane(new_tab)

    team = commands.add_parser(
        "team", help="Launch and manage a three-pane Pi team",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Launch and hand off a task:\n"
            "  1. In a Workmux workspace pane with the Workmux Pi extension installed,\n"
            "     prepare a brief (objective, constraints, done criteria) and run:\n"
            "       workmux team new 'Review parser'\n"
            "     Save the JSON handle (set WINDOW_ID to its window_id, e.g. @42) and\n"
            "     save the launching server's socket path as SOCKET. From that pane:\n"
            "       SOCKET=$(tmux display-message -p '#{socket_path}')\n"
            "  2. Workmux does not send the brief. Use your messaging tool (e.g. Peloton\n"
            "     peer_send) with the numeric lead_pid, or open lead_pane_id in the\n"
            "     team tab and give the brief directly. Ask for an acknowledgment;\n"
            "     registration is not delivery.\n"
            "  3. If registration or delivery times out, don't guess a PID, launch a\n"
            "     duplicate, or close the tab. Inspect the team with text status:\n"
            "       workmux --socket \"$SOCKET\" team status --window \"$WINDOW_ID\"\n"
            "\n"
            "Manual cleanup:\n"
            "  workmux team kill closes the window containing the calling pane.\n"
            "  To target the launched tab by ID, use the same tmux server:\n"
            "    workmux --socket \"$SOCKET\" team kill --window \"$WINDOW_ID\"\n"
            "  This closes all panes and removes the window from all linked sessions.\n"
            "  team clear forgets assignments; it does not close or stop anything.\n"
            "  In a plain team, Pi panes exit independently; a sidebar-only tab closes."
        ),
    )
    teams = team.add_subparsers(dest="action", required=True)
    new_team = teams.add_parser(
        "new", help="Start a team in a background tab after the calling tab",
        usage="%(prog)s [-h] [--profile PROFILE] NAME [-- PI_ARG ...]",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Run from a pane in a Workmux workspace on its current server; omit\n"
            "--server and --socket. Start a background tab after the calling tab\n"
            "without changing its focus or layout. Plain teams start lead and both\n"
            "teammates immediately (pi on PATH). They share files, not chat history.\n"
            "PID registration requires the Workmux Pi extension and tmux on PATH\n"
            "at interactive Pi startup. Use workmux install to check plugin status;\n"
            "workmux install pi writes to Pi's personal config (if authorized).\n"
            "\n"
            "On success, stdout contains one JSON object, for example:\n"
            '  {"window_id":"@42","lead_pane_id":"%76","lead_pid":174}\n'
            "The lead_pid is a Pi process ID, not a pane ID or a delivery receipt.\n"
            "Success does not require the teammates to have registered yet.\n"
            "If registration fails after setup, the tab stays open; stdout contains\n"
            "the handle with lead_pid null, stderr has a diagnostic, and exit is\n"
            "nonzero. Earlier errors may produce no handle. Save any handle and use\n"
            "text status to inspect the existing tab before retrying.\n"
            "See workmux team --help for handoff and cleanup."
        ),
        epilog=(
            "Put Workmux options before NAME and Pi arguments after --, e.g.:\n"
            "  workmux team new 'Review parser' -- --name 'Parser review lead'\n"
            "An explicit Pi name or a resume option bypasses default naming for the\n"
            "lead. Fresh plain teammate sessions use NAME-teammate1 and NAME-teammate2.\n"
            "Profile example in the current directory's .workmux/config.toml:\n"
            "  [team.profiles.lead]\n"
            "  command = 'exec pi \"$@\"'\n"
            "A profile runs trusted shell code in the saved directory; forward \"$@\"\n"
            "to pass Pi args. This mode requires Linux with /proc and pidfd support.\n"
            "  workmux team new --profile lead 'Review parser'\n"
            "From the lead, use team reset to start the reserved teammates."
        ),
    )
    new_team.add_argument(
        "--profile", metavar="PROFILE",
        help="Run a trusted lead profile from .workmux/config.toml here and reserve two teammate panes",
    )
    new_team.add_argument("team_args", nargs=argparse.REMAINDER, action=_TeamArguments, metavar="NAME [-- PI_ARG ...]",
                          help="Nonempty task name: tab title and default fresh Pi session name; Pi args go to lead only")
    reset_team = teams.add_parser(
        "reset", help="Start or replace both managed teammates from their lead pane",
        usage="%(prog)s [-h] --profile PROFILE NAME [-- PI_ARG ...]",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Run from the original lead pane of a team created with team new --profile\n"
            "on its current server; omit --server and --socket. Requires Linux with\n"
            "/proc and pidfd support. The first reset starts both reserved teammates;\n"
            "later resets stop and replace both. The lead and tab title stay unchanged.\n"
            "Workers need the Workmux Pi extension and tmux on PATH at Pi startup.\n"
            "\n"
            "On success, stdout contains the new registered teammate PID pair as JSON:\n"
            '  {"teammate 1":172,"teammate 2":173}\n'
            "Failure is nonzero with a diagnostic on stderr and no partial pair. It\n"
            "can occur after workers have been stopped or replaced. Inspect worker\n"
            "panes and fix the cause before retrying; missing or repurposed panes\n"
            "are not replaced. Use team status to inspect the current assignments."
        ),
        epilog=(
            "Use only trusted profiles: the shell command runs in the project directory\n"
            "saved by team new. Put --profile before the phase NAME and Pi args after --:\n"
            "  workmux team reset --profile design 'Design checks' -- --name 'Design review'\n"
            "Fresh teammate sessions default to NAME-teammate1 and NAME-teammate2.\n"
            "Profiles must forward \"$@\" to pass Pi args. Explicit naming or resume\n"
            "options bypass default naming."
        ),
    )
    reset_team.add_argument(
        "--profile", required=True, metavar="PROFILE",
        help="Run this teammate profile from the saved project's .workmux/config.toml",
    )
    reset_team.add_argument("team_args", nargs=argparse.REMAINDER, action=_TeamArguments,
                            metavar="NAME [-- PI_ARG ...]",
                            help="Nonempty phase name: base name for fresh teammate sessions; Pi args go to both teammates")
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
            "Run Pi here with the current directory as a read-only project by default.\n"
            "Requires pi and Bubblewrap 0.11+ on PATH and working Linux user namespaces.\n"
            "This is a filesystem guardrail, not security isolation: it retains network\n"
            "access and can retain tmux and messaging access. There is no unrestricted\n"
            "fallback. Omit --server and --socket."
        ),
        epilog=(
            "Example (notes/ must already exist):\n"
            "  workmux team launch bwrap --read-write=notes/ -- --name 'Design review'"
        ),
    )
    bwrap.add_argument("--read-only", action="append", default=[], metavar="PATH",
                       help="Expose an existing host path read-only (repeatable)").completer = completion.directories
    bwrap.add_argument("--read-write", action="append", default=[], metavar="PATH",
                       help="Allow writes to an existing host path (repeatable)").completer = completion.directories
    bwrap.add_argument("pi_options", nargs=argparse.REMAINDER, metavar="-- PI_ARG ...",
                       help="Arguments to pass to interactive Pi after --")
    team_status = teams.add_parser(
        "status", help="Show team roles and registered Pi PIDs",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Read-only. Text shows assigned roles and pane IDs, including the lead's\n"
            "Pi PID when registered. It does not list unassigned panes. PID discovery\n"
            "requires the Workmux Pi extension at startup. An invalid, missing, or\n"
            "non-team target is an error (nonzero, not JSON null)."
        ),
        epilog=(
            "On the same server, query from outside the team with:\n"
            "  workmux team status --window @42\n"
            "--json prints only the complete live registered teammate pair, e.g.:\n"
            '  {"teammate 1":172,"teammate 2":173}\n'
            "JSON null means there is no such pair, not that no workers run."
        ),
    )
    team_status.add_argument(
        "--json", action="store_true",
        help="Print only the teammate PID pair or null; no lead PID",
    )
    team_target = team_status.add_mutually_exclusive_group()
    add_pane(team_target)
    team_target.add_argument("--window", metavar="ID", help="Stable window ID on this server (e.g. @12); no pane needed")
    team_kill = teams.add_parser(
        "kill", help="Close a tmux window and all its panes",
        description="Run tmux kill-window on the selected window, removing it from all linked sessions. "
                    "No team metadata is required and there is no confirmation. Without --window, close the window "
                    "containing $TMUX_PANE on the current server.",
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
                    "For manual teardown, see workmux team --help.",
    ))

    split = commands.add_parser(
        "split", help="Split content without splitting the sidebar",
        description="Split a content pane in a Workmux workspace. If the source is the sidebar, split content instead. "
                    "Print the new pane ID.",
    )
    split.add_argument("direction", choices=("right", "down"), help="Where to place the new pane")
    add_pane(split)

    layout = commands.add_parser(
        "layout", help="Retile content while keeping the sidebar on the left",
        description="Arrange the source pane's window while preserving running content. "
                    "Requires a Workmux workspace with one sidebar in the window.",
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

    pi = commands.add_parser("pi", help="Manage registered interactive Pi instances")
    pi_actions = pi.add_subparsers(dest="action", required=True)
    reload_pi = pi_actions.add_parser(
        "reload", help="Request /reload in ready Pi panes on the selected tmux server",
        description="Request /reload server-wide on the selected tmux server, including non-Workmux sessions. "
                    "There is no pane selector. Targets interactive foreground Pi with the Workmux Pi extension loaded; "
                    "busy panes, drafts, and blocking prompts are skipped. Load a newly installed extension with "
                    "a manual /reload in Pi first.",
        epilog="A per-pane table goes to stdout by default. Exit 0 does not mean all panes reloaded: "
               "Applied means Pi acknowledged reload; No response means it was not confirmed.",
    )
    reload_pi.add_argument(
        "--popup", metavar="CLIENT", help="Show the same results in an attached client's popup (requires less "
                                         "with --mouse); changes output only, not which panes are reloaded",
    ).completer = completion.clients

    agent = commands.add_parser("agent", help="Report an agent's state for sidebar tab indicators")
    agents = agent.add_subparsers(dest="action", required=True)
    state = agents.add_parser(
        "state", help="Set or clear the agent state of a content pane",
        description="Report activity metadata for the source content pane. Does not control the agent process. "
                    "idle clears the report; finished is not a claim of success.",
    )
    state.add_argument("state", choices=AGENT_STATES)
    state.add_argument("--pid", type=int, help="Agent process ID; ignore stale reports after it exits")
    state.add_argument(
        "--root", action="append", help="Absolute harness root directory metadata (repeatable; does not affect "
                                       "sidebar placement)",
    ).completer = completion.directories
    add_pane(state)
    hook = agents.add_parser(
        "hook", help="Internal best-effort Codex/Claude command hook",
        description="Internal hook run by the installed Codex/Claude integration, not a manual reporting command.",
    )
    hook.add_argument("harness", choices=("codex", "claude"))
    hook.add_argument("--pid", required=True, type=int, help="Harness process ID supplied by its hook shell")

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


def resolve_workspace(tmux: Tmux, target: str | None, *, index: int | None = None) -> str:
    workspaces = tmux.workspaces()
    if not workspaces:
        raise WorkmuxError("No workspaces. Create one with: workmux workspace new NAME --dir DIRECTORY")
    if index is not None:
        if not 1 <= index <= len(workspaces):
            raise WorkmuxError(f"Workspace index out of range: {index} (expected 1-{len(workspaces)})")
        return workspaces[index - 1].id
    if target is None:
        return workspaces[0].id
    matches = [workspace.id for workspace in workspaces if target in (
        workspace.id, workspace.name, workspace.label,
    )]
    if len(matches) != 1:
        raise WorkmuxError(f"Unknown or ambiguous workspace: {target}")
    return matches[0]


def workspace_creation_client(tmux: Tmux, session_number: str) -> str:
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
        raise WorkmuxError("Interactive workspace creation requires exactly one attached client in this session.")
    return clients[0]


def attach(tmux: Tmux, session: str) -> int:
    if os.environ.get("TMUX"):
        raise WorkmuxError("Already inside tmux. Use workspace select, or attach from a terminal outside tmux.")
    return subprocess.call([TMUX_EXECUTABLE, *tmux.selector, "attach-session", "-t", session])


def main(argv: list[str] | None = None) -> int:
    arguments = parser()
    try:
        if argv is None and os.environ.get("_ARGCOMPLETE"):
            completion.autocomplete(arguments)
        args = arguments.parse_args(argv)
        if args.command == "completion":
            print(completion.bash_script())
            return 0
        if args.command in ("install", "uninstall"):
            from .plugins import install_plugin, plugin_status, uninstall_plugin
            if args.command == "install" and args.plugin is None:
                entries = [(harness, *plugin_status(harness, args.agent_dir)) for harness in HARNESSES]
                name_width = max(len(harness) for harness, _, _ in entries)
                status_width = max(len(status) for _, status, _ in entries)
                print("Supported harnesses:")
                for harness, status, path in entries:
                    print(f"  {harness:<{name_width}}  {status:<{status_width}}  {path}")
                return 0
            operation = install_plugin if args.command == "install" else uninstall_plugin
            print(operation(args.plugin, args.agent_dir))
            return 0
        if args.command == "agent" and args.action == "hook":
            from .agent_hooks import run_hook
            run_hook(args.harness, args.pid)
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
            from .pi_reload import reload_popup, reload_table
            if args.popup is None:
                print(reload_table(tmux))
            else:
                reload_popup(tmux, args.popup)
        elif args.command == "dispatch":
            tmux.dispatch(args.binding, require_pane(args))
        elif args.command == "workspace":
            if args.action == "new":
                if args.attach and current_socket:
                    raise WorkmuxError("Use --attach only from outside tmux.")
                name, directory = args.name, args.dir
                client = None
                if args.interactive:
                    from .workspace_prompt import prompt_workspace
                    selection = prompt_workspace(directory, tmux.workspace_name_taken)
                    if selection is None:
                        return 0
                    name, directory = selection
                    if socket and socket == current_socket:
                        session_number = current_tmux[2] if len(current_tmux) == 3 else ""
                        client = workspace_creation_client(tmux, session_number)
                session = tmux.new_workspace(name, directory, create_directory=args.interactive,
                                             reuse_existing=args.interactive)
                print(session, flush=True)
                if client is not None:
                    tmux.run("switch-client", "-c", client, "-t", session)
                if args.attach:
                    return attach(tmux, session)
            elif args.action == "list":
                workspaces = tmux.workspaces()
                if args.json:
                    print(json.dumps([vars(workspace) for workspace in workspaces]))
                else:
                    for workspace in workspaces:
                        print(f"{workspace.id}\t{workspace.label}\t{workspace.directory}")
            else:
                tmux.select_workspace(resolve_workspace(tmux, args.target, index=args.index),
                                      require_pane(args), args.client)
        elif args.command == "attach":
            return attach(tmux, resolve_workspace(tmux, args.target))
        elif args.command == "tab":
            print(tmux.new_tab(require_pane(args), args.name))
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
