"""Regression tests for persistence across worker and conversation restarts."""

import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from test_agent_wake import Base, aw, tool


class DurableWakeTests(Base):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        self.env.update(AGENT_SHELL="codex", CODEX_THREAD_ID="thread-for-review",
                        VERDICT_URL="https://verdict.example.test",
                        VERDICT_TASK_ID="owning-task")
        self.addCleanup(patch.stopall)
        patch.object(aw, "STATE", self.state).start()
        patch.dict(os.environ, self.env, clear=True).start()
        self.wake = Path(aw.__file__)
        tool(self.bin, "verdict", """#!/bin/sh
cat "$(dirname "$0")/review.json"
exit "$(cat "$(dirname "$0")/review-exit" 2>/dev/null || echo 0)"
""")
        tool(self.bin, "codex", """#!/bin/sh
printf '%s\\n' "$*" >> "$(dirname "$0")/queue.log"
""")

    def arm(self, *args):
        aw.main(["verdict", "review-42", *args])
        return next(self.state.glob("*.json"))

    def review(self, state="open"):
        (self.bin / "review.json").write_text(json.dumps({"status": state, "done_at": 1000}))

    def read(self, path):
        return json.loads(path.read_text())

    def test_arm_is_idempotent_and_does_not_expire_open_reviews(self):
        with patch.object(aw, "submit") as transient:
            path = self.arm()
            self.arm()
        transient.assert_not_called()
        self.assertEqual(list(self.state.glob("*.json")), [path])
        self.assertIsNone(self.read(path)["deadline"])
        self.assertEqual(self.read(path)["task"], "owning-task")

    def test_two_worker_processes_recover_a_review_and_submit_only_once(self):
        self.review("done")
        path = self.arm()
        env = self.env | {"XDG_STATE_HOME": str(self.state.parent),
                          "AGENT_WAKE_STATE_DIR": str(self.state)}
        for _ in range(2):
            subprocess.run([os.sys.executable, str(self.wake), "worker", "--once"],
                           env=env, timeout=10, check=True)
        self.assertEqual(self.read(path)["phase"], "queued")
        sent = (self.bin / "queue.log").read_text().splitlines()
        self.assertEqual(len(sent), 1)
        self.assertIn("--thread thread-for-review", sent[0])
        self.assertNotIn("--resume", sent[0])
        self.assertGreaterEqual(self.read(path)["queued_at"], self.read(path)["ready_at"])

    def test_network_failure_over_thirty_minutes_then_recovery(self):
        path = self.arm()
        self.review()
        fault = self.bin / "review-exit"
        fault.write_text("5")
        start = self.read(path)["armed"]
        aw.advance(path, start + 1)
        aw.advance(path, start + 2400)
        self.assertEqual(self.read(path)["phase"], "waiting")
        self.assertGreater(self.read(path)["next_check"], start + 2400)
        fault.unlink()
        self.review("done")
        aw.advance(path, start + 3600)
        self.assertEqual(self.read(path)["phase"], "queued")

    def test_interrupted_send_surfaces_without_automatic_replay(self):
        self.review("done")
        path = self.arm()
        with patch.object(aw, "send_saved", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            aw.advance(path, self.read(path)["armed"] + 1)
        self.assertEqual(self.read(path)["phase"], "sending")
        aw.recover_interrupted()
        aw.advance(path, self.read(path)["armed"] + 60)
        self.assertEqual(self.read(path)["phase"], "uncertain")
        self.assertFalse((self.bin / "queue.log").exists())
        self.assertIn("review-42", aw.resume_context(("codex", "thread-for-review")))
        self.assertEqual(aw.resume_context(("codex", "another-thread")), "")

    def test_resume_is_opt_in_and_records_warning_separately(self):
        self.review("done")
        tool(self.bin, "codex", """#!/bin/sh
echo "$*" > "$(dirname "$0")/queue.log"
echo "warning: resume failed" >&2
""")
        path = self.arm("--resume")
        aw.advance(path, self.read(path)["armed"] + 1)
        self.assertEqual(self.read(path)["phase"], "queued")
        self.assertEqual(self.read(path)["resume_result"], "warning")
        self.assertIn("--resume", (self.bin / "queue.log").read_text())
        aw.main(["ack", path.stem])
        self.assertEqual(self.read(path)["phase"], "acknowledged")

    def test_only_a_verified_destination_can_transfer_an_unsent_wake(self):
        path = self.arm()
        os.environ["CODEX_THREAD_ID"] = "replacement-thread"
        with self.assertRaises(SystemExit):
            aw.main(["transfer", path.stem, "--from-agent", "codex", "--from-session", "wrong-thread"])
        aw.main(["transfer", path.stem, "--from-agent", "codex", "--from-session", "thread-for-review"])
        self.assertEqual(self.read(path)["agent_session"], "replacement-thread")
        self.assertEqual(self.read(path)["id"], path.stem)

    def listing_verdict(self, reviews, list_exit=0):
        """A fake client: `show` answers one review, `list` answers them all."""
        (self.bin / "reviews.json").write_text(json.dumps(reviews))
        tool(self.bin, "verdict", f"""#!/bin/sh
here="$(dirname "$0")"
echo "$*" >> "$here/calls"
case "$1" in
  list) [ {list_exit} = 0 ] || exit {list_exit}
        {sys.executable} -c 'import json,sys; print(json.dumps([r for r in json.load(open(sys.argv[1])) if r["status"] != "closed"]))' "$here/reviews.json";;
  wait) exit 3;;
  show) {sys.executable} -c 'import json,sys; r=[r for r in json.load(open(sys.argv[1])) if r["id"]==sys.argv[2]]; print(json.dumps(r[0])) if r else sys.exit(4)' "$here/reviews.json" "$2";;
esac
""")

    def calls(self):
        log = self.bin / "calls"
        calls = log.read_text().splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return calls

    def later(self, path, seconds):
        aw.LISTINGS.clear()  # the shared listing is only reused within one pass
        aw.advance(path, self.read(path)["next_check"] + seconds)

    def test_open_reviews_are_followed_through_one_shared_listing(self):
        reviews = [{"id": "review-42", "status": "open", "number": 7, "task": "found-from-server"},
                   {"id": "review-43", "status": "open", "number": 9}]
        self.listing_verdict(reviews)
        first = self.arm()
        aw.main(["verdict", "review-43"])
        second = next(p for p in self.state.glob("*.json") if p != first)
        self.calls()
        for path in (first, second):
            aw.advance(path, self.read(path)["armed"] + 1)
        self.assertEqual(sorted(self.calls()), ["show review-42", "show review-43"])
        self.assertEqual(self.read(first)["task"], "found-from-server")
        aw.LISTINGS.clear()
        for path in (first, second):
            aw.advance(path, self.read(path)["next_check"] + 1)
        self.assertEqual(self.calls(), ["list --json --after 6"])
        self.assertEqual([self.read(p)["phase"] for p in (first, second)], ["waiting", "waiting"])
        # a listing that starts above an older review cannot answer for it
        aw.LISTINGS.clear()
        for path in (second, first):
            aw.advance(path, self.read(path)["next_check"] + 1)
        self.assertEqual(self.calls(), ["list --json --after 8", "list --json --after 6"])

    def test_a_review_marked_done_in_the_listing_is_read_in_full(self):
        reviews = [{"id": "review-42", "status": "open", "number": 7}]
        self.listing_verdict(reviews)
        path = self.arm()
        aw.advance(path, self.read(path)["armed"] + 1)
        self.listing_verdict([reviews[0] | {"status": "done", "done_at": 1000}])
        self.calls()
        with patch.object(aw, "send_saved", return_value=("queued", None, None)):
            self.later(path, 1)
        self.assertEqual(self.calls(), ["list --json --after 6", "show review-42"])
        self.assertEqual(self.read(path)["phase"], "queued")
        self.assertEqual(self.read(path)["done_at"], 1000)

    def test_a_review_missing_from_the_listing_is_checked_directly(self):
        reviews = [{"id": "review-42", "status": "open", "number": 7}]
        self.listing_verdict(reviews)
        path = self.arm()
        aw.advance(path, self.read(path)["armed"] + 1)
        self.listing_verdict([reviews[0] | {"status": "closed"}])
        self.calls()
        self.later(path, 1)
        self.assertEqual(self.calls(), ["list --json --after 6", "show review-42"])
        self.assertEqual(self.read(path)["phase"], "closed")

    def test_a_client_without_json_listing_keeps_the_long_poll(self):
        self.listing_verdict([{"id": "review-42", "status": "open", "number": 7}], list_exit=2)
        path = self.arm()
        aw.advance(path, self.read(path)["armed"] + 1)
        self.calls()
        self.later(path, 1)
        self.assertEqual(self.calls(), ["list --json --after 6", "wait review-42 --timeout 25"])
        self.assertEqual(self.read(path)["phase"], "waiting")

    def test_a_wake_saved_without_its_review_number_learns_it(self):
        self.listing_verdict([{"id": "review-42", "status": "open", "number": 7}])
        path = self.arm()
        aw.advance(path, self.read(path)["armed"] + 1)
        job = self.read(path)
        job.pop("review_number")
        aw.write_record(path, job)
        self.calls()
        self.later(path, 1)
        self.assertEqual(self.calls(), ["show review-42"])
        self.assertEqual(self.read(path)["review_number"], 7)

    def test_rex_claude_holds_a_review_wake_mid_turn_and_keeps_it_for_resume(self):
        block = "block:01a2865d-5d6c-7cf0-9367-70d2c643da8f"
        with patch.dict(os.environ, {"AGENT_SHELL": "claude", "AGENT_OP_SESSION": "claude-own",
                                     "REX_BLOCK": block}):
            aw.rex_claude_turn("start", "own", block)
            self.review("done")
            path = self.arm()
            aw.advance(path, self.read(path)["armed"] + 1)
        self.assertEqual(self.read(path)["phase"], "ready")
        self.assertEqual(self.read(path)["error"], "Agent is busy or blocked")
        self.assertIn("review-42", aw.resume_context(("claude", "own")))
        self.assertNotIn("review-42", aw.resume_context(("claude", "someone-else")))

    def test_open_review_after_update_gets_a_new_wake(self):
        self.review("done")
        path = self.arm()
        aw.advance(path, self.read(path)["armed"] + 1)
        self.arm()
        self.assertEqual(len(list(self.state.glob("*.json"))), 1)
        self.review("open")
        aw.main(["verdict", "review-42"])
        self.assertEqual(len(list(self.state.glob("*.json"))), 2)

    def test_rearming_live_legacy_review_does_not_create_second_delivery(self):
        with patch.object(aw, "legacy_labels", return_value={"agent-wake.abe43210": "42"}):
            self.state.mkdir()
            job = self.job("verdict", ["review-42"])
            job.update(id="abe43210", agent="codex", agent_session="thread-for-review", pane=None)
            job["env"]["VERDICT_URL"] = self.env["VERDICT_URL"]
            path = self.state / "abe43210.json"
            path.write_text(json.dumps(job))
            aw.main(["verdict", "review-42"])
            self.assertEqual(list(self.state.glob("*.json")), [path])

    def test_restart_checks_healthy_review_now_and_preserves_outage_backoff(self):
        self.review("open")
        path = self.arm()
        start = self.read(path)["armed"]
        aw.advance(path, start + 1)
        healthy = self.read(path)
        healthy["next_check"] = start + 300
        aw.write_record(path, healthy)
        aw.recover_interrupted()
        self.assertLess(self.read(path)["next_check"], start + 300)
        fault = self.bin / "review-exit"
        fault.write_text("5")
        aw.advance(path, start + 1)
        delayed = self.read(path)["next_check"]
        aw.recover_interrupted()
        self.assertEqual(self.read(path)["next_check"], delayed)

    def test_pi_registration_updates_only_exact_waiting_session(self):
        with patch.dict(os.environ, {"AGENT_SHELL": "pi", "PI_SESSION_FILE": "/sessions/one.jsonl",
                                     "REX_BLOCK": "block:own", "AGENT_WAKE_PI_SOCKET": "/tmp/old-inbox"}):
            with patch.object(aw, "pi_request", return_value="ready"):
                path = self.arm()
                os.environ["PI_SESSION_FILE"] = "/sessions/other.jsonl"
                aw.main(["verdict", "review-sibling"])
                other = next(record for record in self.state.glob("*.json") if record != path)
                os.environ["PI_SESSION_FILE"] = "/sessions/one.jsonl"
                os.environ["AGENT_WAKE_PI_SOCKET"] = "/tmp/verified-new-inbox"
                aw.main(["register-pi"])
        self.assertEqual(self.read(path)["pi_socket"], "/tmp/verified-new-inbox")
        self.assertEqual(self.read(other)["pi_socket"], "/tmp/old-inbox")

    def test_doctor_previews_legacy_recovery_before_exact_owner_applies(self):
        self.review("open")
        self.state.mkdir()
        path = self.state / "abe43210.json"
        job = self.job("verdict", ["review-42"])
        job.update(id=path.stem, agent="codex", agent_session="thread-for-review", pane=None)
        path.write_text(json.dumps(job))
        with patch.object(aw, "legacy_labels", return_value={}):
            aw.main(["doctor", "--recover", path.stem])
            self.assertNotIn("phase", self.read(path))
            with patch.dict(os.environ, {"CODEX_THREAD_ID": "someone-else"}), self.assertRaises(SystemExit):
                aw.main(["doctor", "--recover", path.stem, "--apply"])
            aw.main(["doctor", "--recover", path.stem, "--apply"])
        self.assertEqual(self.read(path)["phase"], "waiting")
        self.assertIsNone(self.read(path)["deadline"])

    def test_resume_can_acknowledge_finished_review_before_worker_delivers(self):
        path = self.arm()
        self.review("open")
        with self.assertRaises(SystemExit):
            aw.main(["ack", path.stem])
        self.review("closed")
        aw.main(["ack", path.stem])
        self.assertEqual(self.read(path)["phase"], "acknowledged")
        aw.advance(path, self.read(path)["armed"] + 1)
        self.assertFalse((self.bin / "queue.log").exists())
