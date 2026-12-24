"""Offline real-Pi restart tests. Every process and configuration is disposable."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from workmux.core import Tmux, WorkmuxError
from workmux.pi_reload import request_panes
from workmux.plugins import install_pi
from workmux.teams import clear_team, new_team, reset_team, team_status


PI = shutil.which("pi")


def eventually(read, label="condition", timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = read()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {label}")


@unittest.skipUnless(PI and shutil.which("tmux"), "Pi and tmux are needed for offline restart tests")
class RealPiRestartTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="workmux-restart-real-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.agent = self.root / "agent"
        self.first, self.second = self.root / "first", self.root / "second"
        self.first.mkdir(); self.second.mkdir()
        self.env = {"PATH": os.pathsep.join((str(self.first), str(self.second), os.environ["PATH"])),
                    "HOME": str(self.root / "home"), "LANG": "C.UTF-8", "TERM": "tmux-256color",
                    "SHELL": shutil.which("bash"), "ENV": "/dev/null", "BASH_ENV": "/dev/null",
                    "PI_CODING_AGENT_DIR": str(self.agent), "WORKMUX_RESTART_TEST": str(self.root)}
        for key in ("CONFIG", "CACHE", "DATA", "STATE"):
            self.env[f"XDG_{key}_HOME"] = str(self.root / key.lower())
        self.env["XDG_RUNTIME_DIR"] = str(self.root / "runtime")
        for key, value in self.env.items():
            if key in ("HOME", "XDG_RUNTIME_DIR") or key.startswith("XDG_"):
                Path(value).mkdir(mode=0o700)
        self.environment = patch.dict(os.environ, self.env, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.socket = str(self.root / "socket ' ; $literal")
        self.tmux = Tmux(socket=self.socket)
        self.addCleanup(self.stop)
        install_pi(str(self.agent))
        (self.agent / "settings.json").write_text('{"defaultProjectTrust":"always","quietStartup":true}')
        (self.agent / "extensions" / "restart-probe.ts").write_text('''
import {appendFileSync} from "node:fs";
import {join} from "node:path";
export default function(pi) {
  const log=(event,ctx)=>appendFileSync(join(process.env.WORKMUX_RESTART_TEST,"events.jsonl"),JSON.stringify({
    event,pid:process.pid,pane:process.env.TMUX_PANE,node:process.version,argv:process.argv,
    file:ctx.sessionManager.getSessionFile(),id:ctx.sessionManager.getSessionId(),leaf:ctx.sessionManager.getLeafId(),
    sessionDir:ctx.sessionManager.getSessionDir(),name:ctx.sessionManager.getSessionName(),
    userMessages:ctx.sessionManager.getEntries().filter(e=>e.type==="message"&&e.message.role==="user").length,
    context:ctx.getContextUsage(),cwd:ctx.cwd,branch:ctx.sessionManager.getBranch().map(e=>e.id),
    entries:ctx.sessionManager.getEntries(),model:ctx.model&&{provider:ctx.model.provider,id:ctx.model.id},thinking:pi.getThinkingLevel()
  })+"\\n");
  pi.registerFlag("restart-test-unknown",{type:"boolean",description:"Test an unsupported extension restriction"});
  pi.on("session_start",(event,ctx)=>log(event.reason,ctx));
  pi.on("session_info_changed",(_event,ctx)=>log("name",ctx));
  pi.on("session_shutdown",async(event,ctx)=>{log("shutdown:"+event.reason,ctx);
    if(process.env.WORKMUX_RESTART_SHUTDOWN_DELAY)await new Promise(r=>setTimeout(r,Number(process.env.WORKMUX_RESTART_SHUTDOWN_DELAY)));
  });
  pi.registerCommand("restart-test-tree",{handler:async(args,ctx)=>{
    await ctx.navigateTree(args,{summarize:false}); log("tree",ctx);
  }});
  pi.registerCommand("restart-test-switch",{handler:async(args,ctx)=>{await ctx.switchSession(args);}});
  pi.registerCommand("restart-test-custom",{handler:async(_args,ctx)=>{pi.appendEntry("unsaved-state",{value:1});log("custom",ctx);}});
  pi.registerCommand("restart-test-model",{handler:async(args,ctx)=>{
    if(!await pi.setModel(ctx.modelRegistry.find("restart-offline",args)))throw Error("offline model unavailable");
    pi.setThinkingLevel("high");log("model",ctx);
  }});
}
''')
        self.launcher(self.second / "pi", "original")

    def stop(self):
        pids = set()
        failure = None
        try:
            try:
                pids.update(int(pid) for pid in self.tmux.run("list-panes", "-a", "-F", "#{pane_pid}", missing_ok=True).splitlines() if pid.isdecimal())
            except WorkmuxError as error:
                # The last session can disappear between tmux accepting this
                # read-only query and finding a current target. Still collect
                # known Pi PIDs and finish teardown; do not skip the exit waits.
                if str(error) not in ("no current target", "server exited unexpectedly"):
                    failure = error
            try:
                pids.update(row["pid"] for row in self.events())
            except (OSError, ValueError, KeyError):
                pass
        finally:
            try:
                self.tmux.run("kill-server", missing_ok=True)
            except WorkmuxError as error:
                if str(error) not in ("no current target", "server exited unexpectedly"):
                    failure = error
        for pid in pids:
            def ended():
                try: os.kill(pid, 0); return False
                except ProcessLookupError: return True
            eventually(ended, "fixture process cleanup", timeout=5)
        if failure:
            raise failure

    def events(self):
        path = self.root / "events.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def latest(self, pane, event="startup"):
        return next((row for row in reversed(self.events()) if row["pane"] == pane and row["event"] == event), None)

    def fixture(self, name="saved $ ; ' conversation.jsonl", *, cwd=None):
        path = self.root / name
        path.write_text("\n".join(map(json.dumps, [
            {"type": "session", "version": 3, "id": str(uuid4()), "timestamp": "2026-01-01T00:00:00.000Z", "cwd": str(cwd or self.root)},
            {"type": "custom", "id": "00000000", "parentId": None, "timestamp": "2026-01-01T00:00:00.500Z", "customType": "fixture", "data": {}},
            {"type": "message", "id": "a1b2c3d4", "parentId": "00000000", "timestamp": "2026-01-01T00:00:01.000Z",
             "message": {"role": "user", "content": "Synthetic offline saved conversation", "timestamp": 1767225601000}},
        ])) + "\n")
        return path

    def launcher(self, path, marker, *, failing=False, team=False):
        prefix = ""
        if team:
            prefix = '--session "$WORKMUX_RESTART_TEST/$WORKMUX_TEAM_ROLE.jsonl" '
        body = "exit 78" if failing else f"exec {shlex.quote(PI)} --offline {prefix}\"$@\""
        path.write_text(f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(marker)} >> {shlex.quote(str(self.root / 'launches'))}\n{body}\n")
        path.chmod(0o755)

    def start(self, name="real", *, file=None, direct=False, args=(), continue_missing=False):
        baseline = len(self.events())
        argv = ["pi", "--offline", *(["--session", str(file)] if file else []), *args]
        command = shlex.join(argv)
        if not direct:
            command = shlex.join([shutil.which("bash"), "--noprofile", "--norc", "-i", "-c",
                                  command + "; printf 'RETURNED_TO_SHELL\\n'; exec " + shlex.quote(shutil.which("bash")) + " --noprofile --norc -i"])
        pane = self.tmux.run("new-session", "-d", "-s", name, "-P", "-F", "#{pane_id}", "-x", "120", "-y", "40", "-c", str(self.root), command)
        if continue_missing:
            eventually(lambda: "Continue in" in self.tmux.run("capture-pane", "-p", "-t", pane), "missing stored cwd selector")
            self.tmux.run("send-keys", "-t", pane, "Enter")
        eventually(lambda: self.tmux.run("show-options", "-pqv", "-t", pane, "@workmux-pi-restart-token"), "restart registration")
        eventually(lambda: any(row["pane"] == pane and row["event"] == "startup" for row in self.events()[baseline:]), "probe startup")
        return pane

    def command(self, pane, text):
        self.tmux.run("send-keys", "-l", "-t", pane, text)
        self.tmux.run("send-keys", "-t", pane, "Enter")

    def test_reexec_fresh_path_preserves_identity_and_repeat_reload_and_exit(self):
        for direct in (False, True):
            with self.subTest(direct=direct):
                # Each variant has its own server, but shares the disposable home.
                pane = self.start("direct" if direct else "shell", file=self.fixture("direct.jsonl" if direct else "shell $ ; '.jsonl"), direct=direct,
                                  args=("--tools", "read", "--no-skills", "--tui-mode", "regular",
                                        "--append-system-prompt", "literal $ ; $(not-a-command) '",
                                        "--append-system-prompt", "second restriction", "--name", "initial",
                                        "--session-dir", str(self.root / "custom storage ; $")))
                names_before = len([e for e in self.events() if e["pane"] == pane and e["event"] == "name"])
                self.command(pane, "/name changed after startup")
                before = eventually(lambda: self.latest(pane, "name") if len([e for e in self.events() if e["pane"] == pane and e["event"] == "name"]) > names_before else None, "current session name")
                geometry = self.tmux.run("display-message", "-p", "-t", pane, "#{pane_id}:#{pane_pid}:#{window_layout}:#{pane_active}")
                self.launcher(self.first / "pi", "fresh")
                initial_launches = len((self.root / "launches").read_text().splitlines())
                initial_starts = len([e for e in self.events() if e["pane"] == pane and e["pid"] == before["pid"] and e["event"] == "startup"])
                for iteration in range(2):
                    if iteration == 0:
                        result = subprocess.run(["workmux", "--socket", self.socket, "pi", "restart"],
                                                capture_output=True, text=True, timeout=20)
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertIn("Pane ID", result.stdout)
                        self.assertIn(pane, result.stdout)
                        self.assertEqual(result.stdout.count("Applied"), 1, result.stdout)
                        self.assertEqual(result.stderr, "")
                    else:
                        self.assertEqual(request_panes(self.tmux, "restart"), [("direct" if direct else "shell", "0.0", pane, "Applied")])
                    after = eventually(lambda: self.latest(pane) if len([e for e in self.events() if e["pane"] == pane and e["pid"] == before["pid"] and e["event"] == "startup"]) >= initial_starts + iteration + 1 else None)
                    self.assertEqual(len((self.root / "launches").read_text().splitlines()), initial_launches + iteration + 1)
                    for field in ("pid", "pane", "file", "id", "leaf", "cwd", "userMessages", "name", "sessionDir"):
                        self.assertEqual(before[field], after[field], field)
                    self.assertEqual(after["argv"][2:], ["--offline"] * (iteration + 3) + [
                        "--tools", "read", "--no-skills", "--tui-mode", "regular",
                        "--append-system-prompt", "literal $ ; $(not-a-command) '",
                        "--append-system-prompt", "second restriction", "--session-dir", before["sessionDir"], "--session", before["file"]])
                    self.assertEqual(self.tmux.run("display-message", "-p", "-t", pane, "#{pane_id}:#{pane_pid}:#{window_layout}:#{pane_active}"), geometry)
                self.assertIn("--tools", after["argv"])
                self.assertIn("--no-skills", after["argv"])
                self.assertEqual(request_panes(self.tmux), [("direct" if direct else "shell", "0.0", pane, "Applied")])
                eventually(lambda: "Reloaded keybindings" in self.tmux.run("capture-pane", "-p", "-t", pane), "reload drawing")
                self.tmux.run("send-keys", "-t", pane, "C-d")
                if direct:
                    eventually(lambda: subprocess.run(["tmux", "-S", self.socket, "has-session"], capture_output=True).returncode != 0, "direct pane exit")
                else:
                    eventually(lambda: "RETURNED_TO_SHELL" in self.tmux.run("capture-pane", "-p", "-t", pane), "normal shell return")
                    self.tmux.run("kill-session", "-t", "shell")
                (self.first / "pi").unlink()
        self.assertEqual((self.root / "launches").read_text().splitlines(), ["original", "fresh", "fresh"] * 2)

    def test_fresh_persistent_sessions_restart_without_creating_history(self):
        storage = self.root / "fresh storage ' $ ;"
        restrictions = ("--tools", "read", "--no-skills", "--tui-mode", "regular",
                        "--append-system-prompt", "literal $ ; $(not-a-command) '")
        for direct in (False, True):
            with self.subTest(direct=direct):
                name = "direct-fresh" if direct else "shell-fresh"
                pane = self.start(name, direct=direct, args=(*restrictions, "--session-dir", str(storage), "--name", "old name"))
                startup_pid = self.latest(pane)["pid"]
                self.command(pane, "/name current fresh name")
                before = eventually(lambda: row if (row := self.latest(pane, "name")) and row["pid"] == startup_pid and row["name"] == "current fresh name" else None, "fresh session rename")
                self.assertFalse(Path(before["file"]).exists())
                geometry = self.tmux.run("display-message", "-p", "-t", pane, "#{pane_id}:#{pane_pid}:#{window_layout}:#{pane_active}")
                initial = len([row for row in self.events() if row["pane"] == pane and row["event"] == "startup"])
                self.launcher(self.first / "pi", "fresh-persistent")
                launches = len((self.root / "launches").read_text().splitlines())
                previous = before
                for iteration in range(2):
                    self.assertEqual(request_panes(self.tmux, "restart"), [(name, "0.0", pane, "Applied")])
                    after = eventually(lambda: self.latest(pane) if len([row for row in self.events() if row["pane"] == pane and row["event"] == "startup"]) == initial + iteration + 1 else None, "fresh replacement startup")
                    for field in ("pid", "pane", "cwd", "sessionDir", "name", "model", "thinking", "userMessages"):
                        self.assertEqual(before[field], after[field], field)
                    self.assertNotEqual(previous["id"], after["id"])
                    self.assertNotEqual(previous["file"], after["file"])
                    self.assertFalse(Path(previous["file"]).exists())
                    self.assertFalse(Path(after["file"]).exists())
                    self.assertEqual(after["userMessages"], 0)
                    self.assertTrue(all(entry["type"] in ("model_change", "thinking_level_change", "session_info") for entry in after["entries"]))
                    args = after["argv"][2:]
                    self.assertEqual(args.count("--name"), 1)
                    self.assertEqual(args[args.index("--name") + 1], "current fresh name")
                    self.assertEqual(args[args.index("--session-dir") + 1], str(storage))
                    for selector in ("--session", "--session-id", "--resume", "--continue", "--fork", "--no-session"):
                        self.assertNotIn(selector, args)
                    for flag in ("--tools", "--tui-mode", "--append-system-prompt"):
                        index = restrictions.index(flag)
                        self.assertEqual(args[args.index(flag) + 1], restrictions[index + 1])
                    self.assertIn("--no-skills", args)
                    self.assertEqual(len((self.root / "launches").read_text().splitlines()), launches + iteration + 1)
                    self.assertEqual(self.tmux.run("display-message", "-p", "-t", pane, "#{pane_id}:#{pane_pid}:#{window_layout}:#{pane_active}"), geometry)
                    previous = after
                self.assertEqual(request_panes(self.tmux), [(name, "0.0", pane, "Applied")])
                eventually(lambda: "Reloaded keybindings" in self.tmux.run("capture-pane", "-p", "-t", pane), "fresh reload drawing")
                self.assertFalse(list(storage.glob("*.jsonl")), "restart or reload fabricated a saved conversation")
                self.tmux.run("send-keys", "-t", pane, "C-d")
                if direct:
                    eventually(lambda: subprocess.run(["tmux", "-S", self.socket, "has-session"], capture_output=True).returncode != 0, "fresh direct exit")
                else:
                    eventually(lambda: "RETURNED_TO_SHELL" in self.tmux.run("capture-pane", "-p", "-t", pane), "fresh shell return")
                    self.tmux.run("kill-session", "-t", name)
                (self.first / "pi").unlink()

    def test_fresh_restart_preserves_current_offline_model_and_thinking(self):
        (self.agent / "extensions" / "offline-model.ts").write_text('''
export default function(pi) {
  pi.registerProvider("restart-offline",{
    baseUrl:"http://127.0.0.1:1",apiKey:"offline-test-fixture",api:"openai-completions",
    models:["first","current"].map(id=>({id,name:id,reasoning:true,input:["text"],
      cost:{input:0,output:0,cacheRead:0,cacheWrite:0},contextWindow:100000,maxTokens:1000}))
  });
}
''')
        pane = self.start(args=("--provider", "restart-offline", "--model", "first", "--thinking", "low"))
        original = self.latest(pane)
        self.assertEqual(original["model"], {"provider": "restart-offline", "id": "first"})
        self.command(pane, "/restart-test-model current")
        current = eventually(lambda: self.latest(pane, "model"), "current offline model")
        self.assertEqual(current["model"], {"provider": "restart-offline", "id": "current"})
        self.assertEqual(current["thinking"], "high")
        self.assertFalse(Path(current["file"]).exists())
        baseline = len(self.events())
        self.assertEqual(request_panes(self.tmux, "restart"), [("real", "0.0", pane, "Applied")])
        after = eventually(lambda: next((row for row in self.events()[baseline:] if row["event"] == "startup"), None), "selected-model fresh startup")
        self.assertEqual(after["model"], current["model"])
        self.assertEqual(after["thinking"], current["thinking"])
        self.assertEqual(after["pid"], current["pid"])
        self.assertNotEqual(after["id"], current["id"])
        self.assertEqual(after["userMessages"], 0)
        self.assertFalse(Path(after["file"]).exists())
        for flag, expected in (("--provider", "restart-offline"), ("--model", "current"), ("--thinking", "high")):
            self.assertEqual(after["argv"].count(flag), 1)
            self.assertEqual(after["argv"][after["argv"].index(flag) + 1], expected)

    def test_fresh_drafts_custom_state_and_deleted_saved_sessions_do_not_restart(self):
        pane = self.start("fresh-draft")
        self.tmux.run("send-keys", "-l", "-t", pane, "unsent fresh draft")
        eventually(lambda: "unsent fresh draft" in self.tmux.run("capture-pane", "-p", "-t", pane))
        self.assertEqual(request_panes(self.tmux, "restart"), [("fresh-draft", "0.0", pane, "Skipped: draft")])
        self.tmux.run("kill-session", "-t", "fresh-draft")
        pane = self.start("fresh-custom")
        self.command(pane, "/restart-test-custom")
        custom = eventually(lambda: self.latest(pane, "custom"), "unsaved custom entry")
        self.assertFalse(Path(custom["file"]).exists())
        baseline = len(self.events())
        self.assertEqual(request_panes(self.tmux, "restart"), [("fresh-custom", "0.0", pane, "Skipped: no saved session")])
        self.assertFalse(any(row["pane"] == pane and row["event"] == "shutdown:quit" for row in self.events()[baseline:]))
        self.tmux.run("kill-session", "-t", "fresh-custom")
        for state in ("missing", "header-only", "unreadable"):
            with self.subTest(state=state):
                file = self.fixture("saved.jsonl")
                if state == "header-only":
                    file.write_text(file.read_text().splitlines()[0] + "\n")
                pane = self.start("saved", file=file)
                self.assertTrue(file.is_file())
                original_bytes = file.read_bytes()
                if state == "unreadable":
                    file.chmod(0)
                else:
                    file.unlink()
                baseline = len(self.events())
                try:
                    self.assertEqual(request_panes(self.tmux, "restart"), [("saved", "0.0", pane, "Skipped: no saved session")])
                    self.assertEqual(file.exists(), state == "unreadable", "restart must not recreate missing history")
                    self.assertFalse(any(row["pane"] == pane and row["event"] == "shutdown:quit" for row in self.events()[baseline:]))
                finally:
                    if file.exists():
                        file.chmod(0o600)
                if state == "unreadable":
                    self.assertEqual(file.read_bytes(), original_bytes)
                self.tmux.run("kill-session", "-t", "saved")

    def test_no_session_unknown_launch_and_draft_do_not_restart(self):
        # Reuse this private server. Otherwise each new-session can connect to
        # the previous case's server while it exits after its last kill-session.
        self.tmux.run("start-server", ";", "set-option", "-s", "exit-empty", "off")
        for name, args, expected in (("ephemeral", ("--no-session",), "Skipped: no saved session"),
                                     ("explicit-missing", ("--session", str(self.root / "never existed.jsonl")), "Skipped: unsupported launch"),
                                     ("session-id", ("--session-id", "fresh-selector"), "Skipped: unsupported launch"),
                                     ("unknown", ("--restart-test-unknown",), "Skipped: unsupported launch"),
                                     ("moved", ("--approve",), "Skipped: unsupported launch")):
            with self.subTest(name=name):
                missing = self.root / "original missing project"
                file = self.fixture(name + ".jsonl", cwd=missing if name == "moved" else None) if name in ("unknown", "moved") else None
                pane = self.start(name, file=file, args=args, continue_missing=name == "moved")
                if name == "moved":
                    # The old header would now reopen another project and apply
                    # startup --approve there. Refuse before any shutdown.
                    missing.mkdir()
                    self.assertEqual(self.latest(pane)["cwd"], str(self.root))
                self.assertEqual(request_panes(self.tmux, "restart"), [(name, "0.0", pane, expected)])
                self.assertEqual(request_panes(self.tmux), [(name, "0.0", pane, "Applied")])
                eventually(lambda: "Reloaded keybindings" in self.tmux.run("capture-pane", "-p", "-t", pane))
                self.tmux.run("send-keys", "-l", "-t", pane, "unsent draft")
                eventually(lambda: "unsent draft" in self.tmux.run("capture-pane", "-p", "-t", pane))
                self.assertEqual(request_panes(self.tmux, "restart"), [(name, "0.0", pane, "Skipped: draft")])
                self.assertIn("unsent draft", self.tmux.run("capture-pane", "-p", "-t", pane))
                self.tmux.run("kill-session", "-t", name)

    def test_active_branch_and_switched_conversation_and_two_panes(self):
        first, second = self.fixture("first.jsonl"), self.fixture("second.jsonl")
        pane = self.start("first", file=first)
        original = self.latest(pane)
        self.command(pane, "/restart-test-tree 00000000")
        eventually(lambda: self.latest(pane, "tree"), "tree navigation")
        self.assertEqual(request_panes(self.tmux, "restart"), [("first", "0.0", pane, "Skipped: unsafe branch")])
        self.command(pane, "/restart-test-switch " + str(second))
        eventually(lambda: self.latest(pane, "resume"), "session switch")
        other = self.start("other", file=first)
        expected = [("first", "0.0", pane, "Applied"), ("other", "0.0", other, "Applied")]
        self.assertEqual(request_panes(self.tmux, "restart"), expected)
        self.assertEqual(self.latest(pane)["file"], str(second))
        self.assertEqual(self.latest(other)["id"], original["id"])
        self.assertNotEqual(self.latest(pane)["id"], self.latest(other)["id"])

    def test_mixed_saved_fresh_and_ephemeral_batch_preserves_each_mode(self):
        saved = self.start("mixed-saved", file=self.fixture())
        fresh = self.start("mixed-fresh", args=("--name", "Mixed fresh"))
        ephemeral = self.start("mixed-ephemeral", args=("--no-session",))
        before = {pane: self.latest(pane) for pane in (saved, fresh, ephemeral)}
        baseline = len(self.events())
        rows = request_panes(self.tmux, "restart")
        self.assertEqual(len(rows), 3)
        self.assertEqual({row[2]: row[3] for row in rows},
                         {saved: "Applied", fresh: "Applied", ephemeral: "Skipped: no saved session"})
        for pane in (saved, fresh):
            after = eventually(lambda pane=pane: next((row for row in reversed(self.events()[baseline:]) if row["pane"] == pane and row["event"] == "startup"), None), "mixed replacement")
            self.assertEqual(after["pid"], before[pane]["pid"])
            self.assertEqual(after["userMessages"], before[pane]["userMessages"])
            self.assertEqual(after["id"] == before[pane]["id"], pane == saved)
            self.assertEqual(Path(after["file"]).exists(), pane == saved)
        self.assertFalse(any(row["pane"] == ephemeral and row["event"] == "shutdown:quit" for row in self.events()[baseline:]))

    def test_failed_fresh_launcher_never_reports_applied(self):
        for fresh in (False, True):
            with self.subTest(fresh=fresh):
                name = "fresh-failed" if fresh else "saved-failed"
                pane = self.start(name, file=None if fresh else self.fixture())
                self.launcher(self.first / "pi", "broken", failing=True)
                result = request_panes(self.tmux, "restart", timeout=3)
                self.assertEqual(result, [(name, "0.0", pane, "No response")])
                eventually(lambda: "RETURNED_TO_SHELL" in self.tmux.run("capture-pane", "-p", "-t", pane), "failed launcher shell return")
                (self.first / "pi").unlink()
        self.assertEqual((self.root / "launches").read_text().splitlines(), ["original", "broken"] * 2)

    def close_team_session(self, session):
        server_pid = int(self.tmux.run("display-message", "-p", "-t", session, "#{pid}"))
        self.tmux.run("kill-session", "-t", session)
        # tmux keeps its socket inode after exit. Wait for the known private
        # server process instead of racing its shutdown with the next startup.
        def exited():
            try:
                os.kill(server_pid, 0)
                return False
            except ProcessLookupError:
                return True
        eventually(exited, "private team server exit")

    def start_team(self, profile=False, *, fresh=False):
        if not fresh:
            for role in ("lead", "teammate 1", "teammate 2"):
                self.fixture(role + ".jsonl")
        self.launcher(self.second / "pi", "team", team=not fresh)
        if profile:
            (self.root / ".workmux").mkdir(exist_ok=True)
            (self.root / ".workmux/config.toml").write_text(
                '[team.profiles.test]\ncommand = \'printf x >> profile-runs; exec pi "$@"\'\n')
        session = self.tmux.new_session("team", str(self.root))
        caller = next(p for p in self.tmux.panes(session + ":") if not p.sidebar)
        handle = new_team(self.tmux, caller.id, "Restart test", profile="test" if profile else None, pi_args=("--offline",))
        if profile:
            reset_team(self.tmux, handle.lead_pane_id, "test", "Initial workers", pi_args=("--offline",))
        pair = eventually(lambda: json.loads(team_status(self.tmux, handle.lead_pane_id, as_json=True)), "team registration")
        return session, handle, pair

    @unittest.skipUnless(sys.platform.startswith("linux") and hasattr(os, "pidfd_open"), "team replacement needs Linux pidfd")
    def test_plain_and_profile_team_restart_keep_ownership_context_and_reset(self):
        old_cwd = os.getcwd()
        try:
            os.chdir(self.root)
            for profile in (False, True):
                with self.subTest(profile=profile):
                    session, handle, pair = self.start_team(profile)
                    lead = handle.lead_pane_id
                    before = self.tmux.run("show-options", "-wqv", "-t", handle.window_id, "@workmux-team")
                    panes = json.loads(before)["panes"]
                    for pane in panes:
                        launch, pid = self.tmux.run("show-options", "-pqv", "-t", pane, "@workmux_team_registration").split(":")
                        self.tmux.run("set-option", "-p", "-t", pane, "@workmux_team_context", json.dumps({"launch": launch, "pid": int(pid), "percent": 77}))
                    profile_runs = (self.root / "profile-runs").read_text() if profile else None
                    rows = request_panes(self.tmux, "restart")
                    self.assertEqual(len(rows), 3)
                    self.assertTrue(all(row[3] == "Applied" for row in rows), rows)
                    self.assertEqual(json.loads(team_status(self.tmux, lead, as_json=True)), pair)
                    self.assertEqual(self.tmux.run("show-options", "-wqv", "-t", handle.window_id, "@workmux-team"), before)
                    # Unknown offline context must remove stale pre-restart utilization.
                    eventually(lambda: all(self.tmux.run("show-options", "-pqv", "-t", pane, "@workmux_team_context") == "" for pane in panes), "context cleanup")
                    if profile:
                        self.assertEqual((self.root / "profile-runs").read_text(), profile_runs, "restart reran a project profile")
                    replacement = json.loads(reset_team(self.tmux, lead, None, "Next generation", pi_args=("--offline",)))
                    self.assertNotEqual(replacement, pair)
                    self.assertEqual(json.loads(team_status(self.tmux, lead, as_json=True)), replacement)
                    self.assertTrue(all(row[3] == "Applied" for row in request_panes(self.tmux, "restart")))
                    self.assertEqual(json.loads(team_status(self.tmux, lead, as_json=True)), replacement)
                    # A failed replacement executable must not leave a live
                    # registered pair or claim Applied, for either origin.
                    live_pids = {self.latest(pane)["pid"] for pane in panes}
                    self.launcher(self.first / "pi", "failed-team", failing=True)
                    failed = request_panes(self.tmux, "restart", timeout=3)
                    self.assertEqual(len(failed), 3)
                    self.assertFalse(any(row[3] == "Applied" for row in failed), failed)
                    for pid in live_pids:
                        def ended():
                            try: os.kill(pid, 0); return False
                            except ProcessLookupError: return True
                        eventually(ended, "failed team replacement exit")
                    if profile:
                        self.assertIsNone(json.loads(team_status(self.tmux, window=handle.window_id, as_json=True)))
                    (self.first / "pi").unlink()
                    self.close_team_session(session)
        finally:
            os.chdir(old_cwd)

    @unittest.skipUnless(sys.platform.startswith("linux") and hasattr(os, "pidfd_open"), "team replacement needs Linux pidfd")
    def test_fresh_plain_and_profile_teammates_restart_and_remain_resettable(self):
        old_cwd = os.getcwd()
        try:
            os.chdir(self.root)
            for profile in (False, True):
                with self.subTest(profile=profile):
                    session, handle, pair = self.start_team(profile, fresh=True)
                    metadata = self.tmux.run("show-options", "-wqv", "-t", handle.window_id, "@workmux-team")
                    panes = json.loads(metadata)["panes"]
                    before = {}
                    for pane in panes:
                        pid = int(self.tmux.run("show-options", "-pqv", "-t", pane, "@workmux_team_registration").split(":")[1])
                        before[pane] = eventually(lambda pane=pane, pid=pid: row if (row := self.latest(pane)) and row["pid"] == pid else None, "fresh teammate startup")
                    base_name = "Initial workers" if profile else "Restart test"
                    expected_names = ["Restart test", base_name + "-teammate1", base_name + "-teammate2"]
                    self.assertEqual([before[pane]["name"] for pane in panes], expected_names)
                    self.assertTrue(all(not Path(row["file"]).exists() for row in before.values()))
                    profile_runs = (self.root / "profile-runs").read_text() if profile else None
                    rows = request_panes(self.tmux, "restart")
                    self.assertEqual(len(rows), 3)
                    self.assertTrue(all(row[3] == "Applied" for row in rows), rows)
                    self.assertEqual(json.loads(team_status(self.tmux, handle.lead_pane_id, as_json=True)), pair)
                    self.assertEqual(self.tmux.run("show-options", "-wqv", "-t", handle.window_id, "@workmux-team"), metadata)
                    for pane, original in before.items():
                        after = eventually(lambda pane=pane, original=original: self.latest(pane) if self.latest(pane)["id"] != original["id"] else None, "fresh teammate replacement")
                        for field in ("pid", "pane", "cwd", "sessionDir", "name", "userMessages"):
                            self.assertEqual(after[field], original[field], (pane, field))
                        self.assertFalse(Path(after["file"]).exists())
                        self.assertEqual(after["userMessages"], 0)
                    if profile:
                        self.assertEqual((self.root / "profile-runs").read_text(), profile_runs, "fresh restart reran project profile")
                    replacement = json.loads(reset_team(self.tmux, handle.lead_pane_id, None, "Fresh replacement", pi_args=("--offline",)))
                    self.assertNotEqual(replacement, pair)
                    rows = request_panes(self.tmux, "restart")
                    self.assertTrue(all(row[3] == "Applied" for row in rows), rows)
                    self.assertEqual(json.loads(team_status(self.tmux, handle.lead_pane_id, as_json=True)), replacement)
                    for pane, expected_name in zip(panes, ["Restart test", "Fresh replacement-teammate1", "Fresh replacement-teammate2"]):
                        pid = int(self.tmux.run("show-options", "-pqv", "-t", pane, "@workmux_team_registration").split(":")[1])
                        after = eventually(lambda pane=pane, pid=pid: row if (row := self.latest(pane)) and row["pid"] == pid and row["name"] == expected_name else None, "reset fresh teammate name")
                        self.assertEqual(after["name"], expected_name)
                        self.assertFalse(Path(after["file"]).exists())
                    self.close_team_session(session)
        finally:
            os.chdir(old_cwd)

    @unittest.skipUnless(sys.platform.startswith("linux") and hasattr(os, "pidfd_open"), "team replacement needs Linux pidfd")
    def test_restart_concurrent_team_clear_and_reset_never_resurrect_old_workers(self):
        old_cwd = os.getcwd()
        try:
            os.chdir(self.root)
            for clear in (True, False):
                with self.subTest(clear=clear):
                    os.environ["WORKMUX_RESTART_SHUTDOWN_DELAY"] = "1000"
                    session, handle, pair = self.start_team()
                    old_pids = set(pair.values())
                    baseline = len(self.events())
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        future = pool.submit(request_panes, self.tmux, "restart", timeout=4)
                        eventually(lambda: len([e for e in self.events()[baseline:] if e["event"] == "shutdown:quit"]) >= 3, "all committed cleanups")
                        if clear:
                            clear_team(self.tmux, handle.lead_pane_id)
                        else:
                            replacement = json.loads(reset_team(self.tmux, handle.lead_pane_id, None, "Concurrent reset", pi_args=("--offline",)))
                            self.assertTrue(old_pids.isdisjoint(replacement.values()))
                        rows = future.result(timeout=15)
                    if clear:
                        with self.assertRaisesRegex(WorkmuxError, "no team"):
                            team_status(self.tmux, handle.lead_pane_id, as_json=True)
                        self.assertTrue(all(row[3] == "Applied" for row in rows), rows)
                        self.assertEqual(self.tmux.run("show-options", "-wqv", "-t", handle.window_id, "@workmux-team"), "")
                    else:
                        self.assertEqual(json.loads(team_status(self.tmux, handle.lead_pane_id, as_json=True)), replacement)
                        for pid in old_pids:
                            self.assertFalse(any(e["event"] == "startup" and e["pid"] == pid for e in self.events()[baseline:]), "terminated worker resurrected")
                    self.close_team_session(session)
        finally:
            os.chdir(old_cwd)
