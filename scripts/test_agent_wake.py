import io
"""Tests for agent-wake. No launchd, no Herdr, no network: fake commands on PATH.

Run: python3 -m unittest test_agent_wake.py   (from this directory)
"""

import importlib.machinery
import importlib.util
import json
import os
import socket
import stat
import tempfile
import threading
import unittest
from unittest.mock import patch
from pathlib import Path

_loader = importlib.machinery.SourceFileLoader("agent_wake", str(Path(__file__).with_name("agent-wake")))
_spec = importlib.util.spec_from_loader("agent_wake", _loader)
aw = importlib.util.module_from_spec(_spec)
_loader.exec_module(aw)

FAKE_HERDR = """#!/bin/sh
echo "$*" >> "$(dirname "$0")/herdr.log"
case "$3 $4" in
  "agent get") cat "$(dirname "$0")/agent.json" ;;
  "agent prompt") exit "$(cat "$(dirname "$0")/prompt_rc" 2>/dev/null || echo 0)" ;;
esac
"""


def tool(bin_dir, name, body):
    p = bin_dir / name
    p.write_text(body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        tool(self.bin, "herdr", FAKE_HERDR)
        self.agent("sess-1", "idle")
        self.env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.tmp)}

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp)

    def agent(self, session, status, pane="w1:p1"):
        (self.bin / "agent.json").write_text(json.dumps({"result": {"agent": {
            "pane_id": pane, "agent_status": status, "agent_session": {"value": session}}}}))

    def job(self, trigger, args=(), **kw):
        j = aw.make_job(trigger, list(args), pane="w1:p1", herdr_session="default",
                        agent_session="sess-1", env=self.env, now=1000.0, **kw)
        return j

    def herdr_calls(self):
        log = self.bin / "herdr.log"
        return log.read_text().splitlines() if log.exists() else []


class TriggerTests(Base):
    def test_cmd_trigger_fires_only_when_the_command_succeeds(self):
        flag = self.tmp / "flag"
        j = self.job("cmd", [f"test -f {flag}"])
        self.assertFalse(aw.check(j)[0])
        flag.touch()
        self.assertTrue(aw.check(j)[0])

    def test_disk_trigger_compares_free_gigabytes(self):
        self.assertTrue(aw.check(self.job("disk", ["0"]))[0])
        self.assertFalse(aw.check(self.job("disk", ["999999"]))[0])

    def test_unlock_runs_the_configured_check(self):
        tool(self.bin, "example-unlock-check", "#!/bin/sh\nexit 1\n")
        j = self.job("unlock")
        j["env"]["AGENT_WAKE_UNLOCK_CHECK"] = "example-unlock-check"
        self.assertFalse(aw.check(j)[0])
        tool(self.bin, "example-unlock-check", "#!/bin/sh\nexit 0\n")
        self.assertTrue(aw.check(j)[0])

    def test_gh_run_trigger_reports_the_conclusion(self):
        tool(self.bin, "gh", '#!/bin/sh\necho \'{"status":"in_progress","conclusion":""}\'\n')
        j = self.job("gh-run", ["owner/repo", "42"])
        self.assertFalse(aw.check(j)[0])
        tool(self.bin, "gh", '#!/bin/sh\necho \'{"status":"completed","conclusion":"failure"}\'\n')
        fired, detail = aw.check(j)
        self.assertTrue(fired)
        self.assertIn("failure", detail)

    def test_verdict_trigger_fires_on_done_and_stops_on_a_purged_review(self):
        tool(self.bin, "verdict", "#!/bin/sh\nexit 0\n")
        self.assertEqual(aw.check(self.job("verdict", ["abc"]))[0], True)
        tool(self.bin, "verdict", "#!/bin/sh\nexit 4\n")
        self.assertEqual(aw.check(self.job("verdict", ["abc"]))[0], "gone")

    def test_unknown_trigger_and_missing_args_are_rejected(self):
        with self.assertRaises(SystemExit):
            self.job("nope")
        with self.assertRaises(SystemExit):
            self.job("gh-run", ["owner/repo"])


class DeliveryTests(Base):
    def test_fired_job_types_and_sends_the_message_into_its_pane(self):
        j = self.job("cmd", ["true"], say="laptop is awake")
        self.assertEqual(aw.run(j, sleep=lambda s: None, clock=lambda: 1000.0), "delivered")
        prompts = [c for c in self.herdr_calls() if " agent prompt " in c]
        self.assertEqual(prompts, ["--session default agent prompt w1:p1 laptop is awake"])

    def test_waits_until_the_trigger_fires(self):
        flag = self.tmp / "flag"
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            flag.touch()

        j = self.job("cmd", [f"test -f {flag}"], every=7)
        self.assertEqual(aw.run(j, sleep=sleep, clock=lambda: 1000.0), "delivered")
        self.assertEqual(sleeps, [7])

    def test_never_types_into_a_pane_now_running_another_session(self):
        self.agent("someone-else", "idle")
        j = self.job("cmd", ["true"])
        self.assertEqual(aw.run(j, sleep=lambda s: None, clock=lambda: 1000.0), "pane-changed")
        self.assertFalse([c for c in self.herdr_calls() if " agent prompt " in c])

    def test_blocked_agent_is_retried_not_typed_over(self):
        self.agent("sess-1", "blocked")
        calls = []

        def sleep(s):
            calls.append(s)
            self.agent("sess-1", "idle")

        j = self.job("cmd", ["true"])
        self.assertEqual(aw.run(j, sleep=sleep, clock=lambda: 1000.0), "delivered")
        self.assertEqual(len([c for c in self.herdr_calls() if " agent prompt " in c]), 1)
        self.assertTrue(calls)

    def test_an_unreachable_verdict_server_stops_the_wake_silently(self):
        tool(self.bin, "verdict", "#!/bin/sh\nexit 5\n")  # cannot reach the server
        t = iter([1000.0, 1000.0, 1000.0, 1000.0 + 1801, 1000.0 + 1801])
        j = self.job("verdict", ["abc"])
        self.assertEqual(aw.run(j, sleep=lambda s: None, clock=lambda: next(t)), "unreachable")
        self.assertFalse([c for c in self.herdr_calls() if " agent prompt " in c])

    def test_deadline_sends_a_give_up_message(self):
        t = iter([1000.0, 1000.0, 10**9, 10**9, 10**9])
        j = self.job("cmd", ["false"], hours=1)
        self.assertEqual(aw.run(j, sleep=lambda s: None, clock=lambda: next(t)), "timed-out")
        prompt = [c for c in self.herdr_calls() if " agent prompt " in c][0]
        self.assertIn("gave up", prompt)


class NativeQueueTests(Base):
    def test_codex_delivery_uses_exact_native_thread_without_herdr(self):
        tool(self.bin, "codex", '#!/bin/sh\necho "$*" > "$(dirname "$0")/codex.log"\n')
        j = self.job("cmd", ["true"])
        j.update(pane=None, agent="codex", agent_session="native-thread")
        self.assertEqual(aw.deliver(j, "wake this thread", lambda s: None), "delivered")
        self.assertEqual((self.bin / "codex.log").read_text().strip(),
                         "queue --thread native-thread --message wake this thread")
        self.assertEqual(self.herdr_calls(), [])

    def test_failed_queue_is_not_reported_as_delivered(self):
        tool(self.bin, "codex", "#!/bin/sh\nexit 1\n")
        j = self.job("cmd", ["true"])
        j.update(pane=None, agent="codex", agent_session="native-thread")
        self.assertEqual(aw.deliver(j, "wake", lambda s: None), "undeliverable")

    def test_codex_target_does_not_resolve_inherited_pane(self):
        with patch.dict(os.environ, {"AGENT_SHELL": "codex", "CODEX_THREAD_ID": "native-thread"}), \
                patch.object(aw, "resolve_context", side_effect=AssertionError("unsafe pane lookup")):
            self.assertEqual(aw.resolve_target(None, "default"),
                             (None, "default", "native-thread", "codex"))

    def test_explicit_pane_keeps_existing_delivery(self):
        self.assertEqual(aw.resolve_target("w1:p2", "other"), ("w1:p2", "other", None, None))


class VerdictRouteTests(Base):
    cloud = "https://verdict.example.test"
    mini = "http://verdict-example.test:7071"
    helper = '["/installed/bin/verdict","macos-credentials","read"]'

    def test_hook_snapshots_the_route_and_passes_only_command_to_wait(self):
        self.addCleanup(patch.stopall)
        patch.object(aw, "STATE", self.tmp).start()
        patch.object(aw.subprocess, "run").start()
        for origin in (self.mini, self.cloud):
            with self.subTest(origin=origin), patch.dict(os.environ, {
                "VERDICT_URL": origin, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
                "VERDICT_PROXY_HEADERS": '{"Authorization":"synthetic"}',
                "AGENT_SHELL": "codex", "CODEX_THREAD_ID": "exact-thread",
            }, clear=True):
                aw.main(["verdict", "review-42"])
                job_path, = self.tmp.glob("*.json")
                job = json.loads(job_path.read_text())
                job_path.unlink()
                env = job["env"]
                self.assertEqual(env["VERDICT_URL"], origin)
                self.assertNotIn("VERDICT_PROXY_HEADERS", env)
                self.assertEqual(env.get("VERDICT_PROXY_HEADERS_COMMAND"),
                                 self.helper if origin == self.cloud else None)
                aw.check(job)
                self.assertEqual(aw.subprocess.run.call_args.args[0],
                                 ["verdict", "wait", "review-42", "--timeout", "3600"])
                self.assertEqual(aw.subprocess.run.call_args.kwargs["env"], env)

    def test_exact_rebind_replaces_one_running_label_and_keeps_the_receipt(self):
        job = self.job("verdict", ["review-42"], say="custom", every=38, hours=9)
        job.update(id="ab12cd34", agent="codex", agent_session="exact-thread", pane=None)
        job["env"]["VERDICT_URL"] = self.mini
        path = self.tmp / "ab12cd34.json"
        path.write_text(json.dumps(job))
        submitted = []
        registered = True

        def launchctl(argv, **kwargs):
            nonlocal registered
            if argv == ["/bin/ps", "-p", "1234"]:
                return aw.subprocess.CompletedProcess(argv, 1)
            action, label = argv[1:3] if argv[1] != "submit" else (argv[1], argv[3])
            self.assertEqual(label, "agent-wake.ab12cd34")
            if action == "list":
                return aw.subprocess.CompletedProcess(argv, 0 if registered else 113,
                                                     f'\t"PID" = 1234;\n\t"{path}";\n')
            if action == "remove":
                self.assertTrue(registered)
                registered = False
            if action == "submit":
                self.assertFalse(registered)
                self.assertEqual(Path(argv[-1]), path)
                submitted.append(json.loads(path.read_text()))
                registered = True
            return aw.subprocess.CompletedProcess(argv, 0)

        with patch.object(aw, "STATE", self.tmp), patch.object(aw.time, "time", return_value=1001), \
             patch.object(aw.subprocess, "run", side_effect=launchctl), patch.dict(os.environ, {
                 "VERDICT_URL": self.cloud, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
                 "VERDICT_PROXY_HEADERS": '{"Authorization":"synthetic"}',
             }, clear=True):
            argv = ["rebind-verdict", job["id"], "review-42", self.mini, "--source-quiescent"]
            aw.main(argv)
            with self.assertRaises(SystemExit):
                aw.main(argv)
        expected = job | {"env": job["env"] | {
            "VERDICT_URL": self.cloud, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
        }}
        self.assertEqual(submitted, [expected])
        self.assertEqual(json.loads(path.read_text()), expected)

    def test_unregistered_receipt_requires_explicit_audited_recovery(self):
        job = self.job("verdict", ["same-review"], every=38, hours=9)
        job.update(id="ab12cd34", agent="codex", agent_session="exact-thread", pane=None)
        job["env"] = self.env | {
            "VERDICT_URL": self.cloud, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
        }
        path = self.tmp / "ab12cd34.json"
        path.write_text(json.dumps(job))
        with patch.object(aw, "STATE", self.tmp), patch.object(aw.time, "time", return_value=1001), \
             patch.object(aw, "submit") as submit, patch.object(aw.subprocess, "run", return_value=
                 aw.subprocess.CompletedProcess([], 113, "")) as launchctl, patch.dict(os.environ, {
                     "VERDICT_URL": self.mini, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
                 }, clear=True):
            argv = ["rebind-verdict", job["id"], "same-review", self.cloud, "--source-quiescent"]
            with self.assertRaises(SystemExit):
                aw.main(argv)
            submit.assert_not_called()
            aw.main([*argv, "--recover-unregistered"])
            submit.assert_called_once_with(path)
            self.assertTrue(all(call.args[0][1] == "list" for call in launchctl.call_args_list))
        rebound = json.loads(path.read_text())
        self.assertEqual(rebound, job | {"env": self.env | {"VERDICT_URL": self.mini}})

    def test_rebind_keeps_the_original_receipt_if_the_old_worker_is_still_alive(self):
        job = self.job("verdict", ["review-42"], hours=9)
        job.update(id="ab12cd34", agent="codex", agent_session="exact-thread", pane=None)
        job["env"] = self.env | {"VERDICT_URL": self.mini}
        path = self.tmp / "ab12cd34.json"
        path.write_text(json.dumps(job))
        results = [
            aw.subprocess.CompletedProcess([], 0, f'"PID" = 1234;\n"{path}";\n'),
            aw.subprocess.CompletedProcess([], 0),
            aw.subprocess.CompletedProcess([], 113),
            aw.subprocess.CompletedProcess([], 0),  # ps still sees the original PID.
        ]
        with patch.object(aw, "STATE", self.tmp), patch.object(aw.time, "time", return_value=1001), \
             patch.object(aw, "submit") as submit, patch.object(aw.subprocess, "run", side_effect=results), \
             patch.dict(os.environ, {
                 "VERDICT_URL": self.cloud, "VERDICT_PROXY_HEADERS_COMMAND": self.helper,
             }, clear=True):
            with self.assertRaisesRegex(SystemExit, "stop is uncertain"):
                aw.main(["rebind-verdict", job["id"], "review-42", self.mini, "--source-quiescent"])
            submit.assert_not_called()
        self.assertEqual(json.loads(path.read_text()), job)


class ResolveTests(Base):
    def test_session_id_comes_from_the_agent_env(self):
        self.assertEqual(aw.agent_identity({"AGENT_SHELL": "claude", "AGENT_OP_SESSION": "claude-abc"}),
                         ("claude", "abc"))
        self.assertEqual(aw.agent_identity({"AGENT_SHELL": "codex", "CODEX_THREAD_ID": "t1"}), ("codex", "t1"))
        self.assertIsNone(aw.agent_identity({}))


class NativeCoreTests(Base):
    def native_job(self, agent="claude"):
        j = self.job("cmd", ["true"])
        j.update(pane=None, agent=agent, agent_session="session-example")
        return j

    def locate_reply(self):
        from types import SimpleNamespace
        return SimpleNamespace(returncode=0, stdout=json.dumps({
            "runtime": "core", "terminal_id": "peer/t9", "agent": "claude",
            "agent_session": {"value": "session-example"}}))

    def test_native_claude_target_does_not_require_tui_pane(self):
        with patch.dict(os.environ, {"AGENT_SHELL": "claude", "AGENT_OP_SESSION": "claude-session-example"}), \
                patch.object(aw.subprocess, "run", return_value=self.locate_reply()):
            self.assertEqual(aw.resolve_target(None, "default"),
                             (None, "default", "session-example", "claude"))

    def test_native_send_targets_exact_identity_and_is_idle_only(self):
        from types import SimpleNamespace
        for agent in ("claude", "pi"):
            with self.subTest(agent=agent):
                locate = self.locate_reply()
                locate.stdout = locate.stdout.replace('"claude"', json.dumps(agent))
                replies = [locate, SimpleNamespace(returncode=0, stdout='{"result":{"started":true}}')]
                with patch.object(aw, "sh", side_effect=replies) as run:
                    self.assertEqual(aw.deliver(self.native_job(agent), "literal $() `x`\nnext", lambda s: None), "delivered")
                self.assertEqual(run.call_args_list[0].args[1],
                                 ["herdr-native", "locate", "--agent", agent, "--session", "session-example"])
                self.assertEqual(run.call_args_list[1].args[1], ["herdr-core", "connect"])
                request = json.loads(run.call_args_list[1].kwargs["input"])
                self.assertEqual(request["method"], "terminal.send")
                self.assertEqual(request["params"], {"terminal": "peer/t9", "text": "literal $() `x`\nnext", "if": "idle"})

    def test_native_lookup_mismatch_never_sends(self):
        locate = self.locate_reply()
        locate.stdout = locate.stdout.replace("session-example", "other-session")
        with patch.object(aw, "sh", return_value=locate) as run:
            self.assertEqual(aw.deliver(self.native_job(), "wake", lambda s: None), "pane-changed")
        self.assertEqual(run.call_count, 1)

    def test_native_ambiguous_send_is_not_replayed(self):
        from types import SimpleNamespace
        for reply in (None, SimpleNamespace(returncode=1, stdout=""),
                      SimpleNamespace(returncode=0, stdout='[]'),
                      SimpleNamespace(returncode=0, stdout='{"result":null}'),
                      SimpleNamespace(returncode=1, stdout='{"error":{"data":{"kind":"unavailable"}}}'),
                      SimpleNamespace(returncode=0, stdout='{"result":{"started":false}}')):
            with self.subTest(reply=reply), patch.object(aw, "sh", side_effect=[self.locate_reply(), reply]) as run:
                self.assertEqual(aw.deliver(self.native_job(), "wake", lambda s: None), "undeliverable")
                self.assertEqual(run.call_count, 2)

    def test_native_blocked_relocates_before_retry(self):
        from types import SimpleNamespace
        blocked = SimpleNamespace(returncode=1, stdout='{"error":{"data":{"kind":"blocked"}}}')
        started = SimpleNamespace(returncode=0, stdout='{"result":{"started":true}}')
        sleeps = []
        with patch.object(aw, "sh", side_effect=[self.locate_reply(), blocked, self.locate_reply(), started]) as run:
            self.assertEqual(aw.deliver(self.native_job(), "wake", sleeps.append), "delivered")
        self.assertEqual(sleeps, [60])
        self.assertEqual(run.call_count, 4)

    def test_native_pi_target_preserves_absolute_session_file(self):
        session = "/tmp/synthetic-session.jsonl"
        locate = self.locate_reply()
        locate.stdout = locate.stdout.replace('"claude"', '"pi"').replace("session-example", session)
        with patch.dict(os.environ, {"AGENT_SHELL": "pi", "PI_SESSION_FILE": session}), \
                patch.object(aw.subprocess, "run", return_value=locate):
            self.assertEqual(aw.resolve_target(None, "default"), (None, "default", session, "pi"))

    def test_native_arm_refuses_different_identity(self):
        locate = self.locate_reply()
        locate.stdout = locate.stdout.replace("session-example", "different-session")
        with patch.dict(os.environ, {"AGENT_SHELL": "claude", "AGENT_OP_SESSION": "claude-session-example"}), \
                patch.object(aw.subprocess, "run", return_value=locate), self.assertRaises(SystemExit):
            aw.resolve_target(None, "default")


class RexWakeTests(Base):
    def exchange(self, replies, check):
        with tempfile.TemporaryDirectory(prefix="aw-", dir="/tmp") as directory, \
                socket.socket(socket.AF_UNIX) as server:
            path = str(Path(directory) / "socket")
            server.bind(path)
            server.listen()
            server.settimeout(2)
            requests = []

            def respond():
                for reply in replies:
                    with server.accept()[0] as client:
                        with client.makefile("rb") as stream:
                            requests.append(json.load(stream))
                        client.sendall(reply)

            responder = threading.Thread(target=respond, daemon=True)
            responder.start()
            check(path)
            responder.join(3)
            self.assertFalse(responder.is_alive())
            return requests

    def test_rex_pi_arms_against_exact_native_session(self):
        def arm(path):
            with patch.dict(os.environ, {
                "AGENT_SHELL": "pi", "PI_SESSION_FILE": "/sessions/exact.jsonl",
                "REX_BLOCK": "block:exact", "AGENT_WAKE_PI_SOCKET": path,
            }, clear=True), patch.object(aw, "STATE", self.tmp), patch.object(aw, "submit"):
                aw.main(["cmd", "true"])
            job = json.loads(next(self.tmp.glob("*.json")).read_text())
            self.assertEqual(job["pi_socket"], path)
            self.assertEqual(job["agent_session"], "/sessions/exact.jsonl")

        self.assertEqual(self.exchange([b"ready\n"], arm), [{"session": "/sessions/exact.jsonl"}])

    def test_rex_pi_only_retries_an_explicit_busy_reply(self):
        for replies, expected in [([b"busy\n", b"accepted\n"], "delivered"), ([b""], "undeliverable")]:
            with self.subTest(replies=replies):
                def deliver(path):
                    job = self.job("cmd", ["true"])
                    job.update(pi_socket=path, agent="pi", agent_session="/sessions/exact.jsonl", id="ab12cd34")
                    self.assertEqual(aw.deliver(job, "check the review", lambda _: None), expected)

                request = {"session": "/sessions/exact.jsonl", "id": "ab12cd34", "text": "check the review"}
                self.assertEqual(self.exchange(replies, deliver), [request] * len(replies))
                self.assertEqual(self.herdr_calls(), [])

    BLOCK = "block:01a2865d-5d6c-7cf0-9367-70d2c643da8f"

    def test_rex_claude_arms_any_trigger_for_live_delivery(self):
        with patch.dict(os.environ, {
            "AGENT_SHELL": "claude", "AGENT_OP_SESSION": "claude-session", "REX_BLOCK": self.BLOCK,
            "HOME": os.environ.get("HOME", "/tmp"),
        }, clear=True), patch.object(aw, "STATE", self.tmp), patch.object(aw, "rex_wake_changed"), \
                patch.object(aw, "worker_healthy", return_value=True), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            aw.main(["cmd", "true"])
        with patch.object(aw, "STATE", self.tmp):
            jobs = [job for _, job in aw.saved_jobs()]
        self.assertEqual([(j["mode"], j["rex_block"], j["agent_session"]) for j in jobs],
                         [("rex-claude", self.BLOCK, "session")])
        self.assertNotIn("verdict wait", out.getvalue())

    def rex_screen(self, typed="", suggestion="", box=True, name=""):
        rule = "\x1b[0m\x1b[38;2;136;136;136m" + "\u2500" * 20 + "\x1b[0m"
        top = rule + (f" {name} \x1b[38;2;136;136;136m\u2500\x1b[0m" if name else "")
        line = ("\x1b[0m\x1b[38;2;168;168;168m\u276f\xa0\x1b[0m" + typed
                + (f"\x1b[2m{suggestion}\x1b[0m" if suggestion else ""))
        return "\n".join(["output", top, line, rule, "status"] if box else ["Do you want to proceed?", "1. Yes"])

    def rex_claude(self, state="idle", session="claude-session", screen=None, name="claude"):
        (self.bin / "screen.vt").write_text(screen if screen is not None else self.rex_screen())
        tool(self.bin, "rex", f"""#!/bin/sh
d="$(dirname "$0")"
case "$*" in
  *" process") echo '{{"foreground": {{"pid": 7, "name": "{name}", "user_id": {os.getuid()}}}}}' ;;
  *capture*) cat "$d/screen.vt" ;;
  *) echo "$*" >> "$d/rex.log" ;;
esac
""")
        (self.tmp / "rex").mkdir(exist_ok=True)
        if state:
            aw.write_record(aw.rex_turn_path(self.BLOCK), {"session": session, "state": state, "at": 1})
        job = self.job("cmd", ["true"])
        job.update(mode="rex-claude", rex_block=self.BLOCK, agent="claude", agent_session="claude-session")
        return job

    def rex_sent(self):
        log = self.bin / "rex.log"
        return [line.split(" ", 3)[1:] for line in log.read_text().splitlines()] if log.exists() else []

    def test_rex_claude_types_the_wake_and_presses_enter_when_idle_and_empty(self):
        with patch.object(aw, "STATE", self.tmp):
            job = self.rex_claude(screen=self.rex_screen(suggestion="try this"))
            self.assertEqual(aw.deliver(job, "wake up", lambda _: None, attempts=1), "delivered")
            named = self.rex_claude(screen=self.rex_screen(name="Session Name"))
            self.assertEqual(aw.deliver(named, "wake up", lambda _: None, attempts=1), "delivered")
            self.assertEqual(aw.read_record(aw.rex_turn_path(self.BLOCK))["state"], "busy")
        log = (self.bin / "rex.log").read_text()
        self.assertIn(f"send -s {self.BLOCK} -b {self.BLOCK} wake up", log)
        self.assertIn(f"send-key -s {self.BLOCK} -b {self.BLOCK} enter", log)

    def test_rex_claude_holds_the_wake_when_busy_typing_or_in_a_dialog(self):
        for kw in ({"state": "busy"}, {"screen": self.rex_screen(typed="half a mess")},
                   {"screen": self.rex_screen(box=False)}):
            with self.subTest(kw=kw), patch.object(aw, "STATE", self.tmp):
                job = self.rex_claude(**kw)
                self.assertEqual(aw.deliver(job, "wake up", lambda _: None, attempts=1), "blocked")
                self.assertFalse((self.bin / "rex.log").exists())

    def test_rex_claude_never_types_into_another_session_or_program(self):
        for kw, expected in (({"session": "other"}, "pane-changed"), ({"state": None}, "pane-gone"),
                             ({"name": "zsh"}, "pane-gone")):
            with self.subTest(kw=kw), patch.object(aw, "STATE", self.tmp):
                aw.rex_turn_path(self.BLOCK).unlink(missing_ok=True)
                job = self.rex_claude(**kw)
                self.assertEqual(aw.deliver(job, "wake up", lambda _: None, attempts=1), expected)
                self.assertFalse((self.bin / "rex.log").exists())

    def test_rex_claude_turn_end_marks_idle_and_releases_held_wakes(self):
        with patch.object(aw, "STATE", self.tmp), patch.object(aw.time, "time", return_value=5000):
            job = self.rex_claude(state="busy")
            job.update(phase="ready", next_check=9999)
            other = dict(job, id="other", agent_session="someone-else")
            aw.write_record(self.tmp / f"{job['id']}.json", job)
            aw.write_record(self.tmp / "other.json", other)
            aw.rex_claude_turn("stop", "claude-session", self.BLOCK)
            self.assertEqual(aw.read_record(aw.rex_turn_path(self.BLOCK))["state"], "idle")
            self.assertEqual(aw.read_record(self.tmp / f"{job['id']}.json")["next_check"], 5000)
            self.assertEqual(aw.read_record(self.tmp / "other.json")["next_check"], 9999)
            aw.rex_claude_turn("start", "claude-session", self.BLOCK)
            self.assertEqual(aw.read_record(aw.rex_turn_path(self.BLOCK))["state"], "busy")

    def test_wakes_armed_before_live_delivery_are_adopted_by_the_session_pane(self):
        with patch.object(aw, "STATE", self.tmp), patch.object(aw.time, "time", return_value=5000), \
                patch.object(aw, "rex_wake_changed"):
            old = self.rex_claude()
            old.update(mode="resume-only", rex_block=None, phase="ready", next_check=None)
            closed = dict(old, id="closed", agent_session="no-open-pane")
            for job in (old, closed):
                aw.write_record(self.tmp / f"{job['id']}.json", job)
            aw.recover_interrupted()
            adopted = aw.read_record(self.tmp / f"{old['id']}.json")
            self.assertEqual((adopted["mode"], adopted["rex_block"], adopted["next_check"]),
                             ("rex-claude", self.BLOCK, 5000))
            self.assertEqual(aw.read_record(self.tmp / "closed.json"), closed)
            aw.write_record(self.tmp / f"{old['id']}.json", old)
            aw.rex_claude_turn("start", "claude-session", self.BLOCK)
            self.assertEqual(aw.read_record(self.tmp / f"{old['id']}.json")["mode"], "rex-claude")

    def test_a_session_resumed_in_another_pane_takes_its_wakes_along(self):
        moved = "block:01a2865d-5d6c-7cf0-9367-000000000002"
        with patch.object(aw, "STATE", self.tmp), patch.object(aw.time, "time", return_value=5000), \
                patch.object(aw, "rex_wake_changed"):
            job = self.rex_claude()
            job.update(phase="ready", next_check=9999)
            aw.write_record(self.tmp / f"{job['id']}.json", job)
            aw.rex_claude_turn("start", "claude-session", moved)
            saved = aw.read_record(self.tmp / f"{job['id']}.json")
            self.assertEqual((saved["rex_block"], saved["next_check"]), (moved, 5000))
            aw.write_record(self.tmp / f"{job['id']}.json", job)
            aw.recover_interrupted()
            self.assertEqual(aw.read_record(self.tmp / f"{job['id']}.json")["rex_block"], moved)

if __name__ == "__main__":
    unittest.main()
