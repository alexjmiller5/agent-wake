"""Tests for the cloud store: with AGENT_WAKE_URL set, wakes live in the service."""

import http.server
import json
import os
import re
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import test_durable_wake as durable
from test_agent_wake import aw

BLOCK = "block:01a2a4b2-a204-7d52-88e0-fc8b0e4dcc9c"


class Service(http.server.BaseHTTPRequestHandler):
    """The service's contract, in memory. cloud/test/service.test.js holds the real one to it."""

    def log_message(self, *_):
        pass

    def answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_one(self):
        server = self.server
        url = urlsplit(self.path)
        server.calls.append(f"{self.command} {url.path}")
        body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or "null")
        if server.down:
            return self.answer(503, {})
        if self.headers.get("authorization") != "Bearer t":
            return self.answer(401, {})
        query = dict(parse_qsl(url.query))
        wake = re.fullmatch(r"/v1/wakes/([0-9a-f]{8})", url.path)
        wakes = server.wakes
        if url.path == "/v1/wakes":
            found = [{"v": v, "job": {k: x for k, x in job.items() if k != "env" or "slim" not in query}}
                     for _, (v, job) in sorted(wakes.items())
                     if all(job.get(column) == query[name] for name, column in
                            (("host", "host"), ("agent", "agent"), ("session", "agent_session")) if name in query)]
            return self.answer(200, {"wakes": found})
        if wake and self.command == "GET":
            if wake[1] not in wakes:
                return self.answer(404, {})
            return self.answer(200, dict(zip(("v", "job"), wakes[wake[1]])))
        if wake and self.command == "PUT":
            current = wakes.get(wake[1], (0, None))[0]
            if current != body["v"] or not body["job"].get("host"):
                return self.answer(409, {"v": current})
            wakes[wake[1]] = (current + 1, body["job"])
            return self.answer(200, {"v": current + 1})
        if url.path == "/v1/sync":
            server.hosts[body["host"]] = time.time() * 1000
            known = body.get("known", {})
            for name, times in body.get("touch", {}).items():
                if name in wakes and wakes[name][0] == known.get(name) and wakes[name][1]["host"] == body["host"]:
                    wakes[name][1].update(times)
            live = {name: entry for name, entry in wakes.items()
                    if entry[1]["host"] == body["host"] and entry[1].get("phase") in ("waiting", "ready", "sending")}
            return self.answer(200, {
                "changed": [{"v": v, "job": job} for name, (v, job) in live.items() if known.get(name) != v],
                "gone": [name for name in known if name not in live]})
        if url.path == "/v1/hosts":
            return self.answer(200, {"hosts": [{"name": n, "seen_at": at} for n, at in server.hosts.items()]})
        self.answer(404, {})

    do_GET = do_PUT = do_POST = handle_one


class CloudBase(durable.DurableWakeTests):
    def setUp(self):
        super().setUp()
        self.service = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Service)
        self.service.wakes, self.service.hosts, self.service.calls, self.service.down = {}, {}, [], False
        threading.Thread(target=self.service.serve_forever, daemon=True).start()
        self.addCleanup(self.service.server_close)
        self.addCleanup(self.service.shutdown)
        self.env.update(AGENT_WAKE_URL=f"http://127.0.0.1:{self.service.server_port}",
                        AGENT_WAKE_TOKEN_COMMAND='["/bin/echo", "t"]', AGENT_WAKE_HOST="mini")
        os.environ.update(self.env)
        for state in (aw.VERSIONS, aw.UNSAVED, aw.UNSENT, aw.TOUCHED, aw.TOKEN):
            state.clear()
        aw.MIRROR = None
        self.addCleanup(setattr, aw, "MIRROR", None)

    def arm(self, *args):
        aw.main(["verdict", "review-42", *args])
        return self.state / f"{max(self.service.wakes, key=lambda name: self.service.wakes[name][1]['armed'])}.json"

    def read(self, path):
        return json.loads(json.dumps(self.service.wakes[path.stem][1]))

    def version(self, path):
        return self.service.wakes[path.stem][0]

    def writes(self):
        return [call for call in self.service.calls if call.startswith("PUT")]


class CloudStoreTests(CloudBase):
    def test_an_armed_wake_lives_in_the_service_and_not_on_this_mac(self):
        path = self.arm()
        self.arm()
        self.assertEqual(len(self.service.wakes), 1)
        self.assertEqual(list(self.state.glob("*.json")), [])
        job = self.read(path)
        self.assertEqual((job["host"], job["phase"], job["agent_session"]), ("mini", "waiting", "thread-for-review"))
        self.assertEqual([row["id"] for row in aw.status_rows()], [path.stem])
        self.assertEqual(aw.status_rows(("codex", "another-thread")), [])

    def test_the_worker_delivers_a_finished_review_and_the_agent_acknowledges_it(self):
        self.review("done")
        path = self.arm()
        aw.worker(once=True)
        self.assertEqual(self.read(path)["phase"], "queued")
        self.assertIn("--thread thread-for-review", (self.bin / "queue.log").read_text())
        self.assertIn("mini", self.service.hosts)
        aw.main(["ack", path.stem])
        self.assertEqual(self.read(path)["phase"], "acknowledged")
        aw.worker(once=True)
        self.assertEqual(len((self.bin / "queue.log").read_text().splitlines()), 1)

    def test_routine_checks_stay_on_the_worker_and_are_saved_by_the_next_sync(self):
        self.review()
        path = self.arm()
        aw.MIRROR = {}
        aw.cloud_sync()
        start = self.read(path)["armed"]
        aw.advance(path, start + 1)
        aw.mark_worker_error(path)  # anything but a check time is saved at once
        self.assertEqual(self.read(path)["error"], "Worker could not check the job")
        aw.advance(path, start + 100)
        self.assertIsNone(self.read(path)["error"])
        version = self.version(path)
        self.service.calls.clear()
        aw.advance(path, start + 200)
        aw.advance(path, start + 300)
        self.assertEqual(self.service.calls, [])
        self.assertEqual(aw.read_record(path)["checked_at"], start + 300)
        aw.cloud_sync()
        self.assertEqual(self.read(path)["checked_at"], start + 100)  # saved at most every few minutes
        with patch.object(aw, "TOUCH_SECONDS", 0):
            aw.cloud_sync()
        self.assertEqual((self.read(path)["checked_at"], self.version(path)), (start + 300, version))
        self.assertEqual(self.writes(), [])

    def test_a_sync_brings_wakes_armed_meanwhile_and_drops_finished_ones(self):
        aw.MIRROR = {}
        aw.cloud_sync()
        self.assertEqual(aw.due_jobs(time.time() + 1, {}), [])
        with patch.object(aw, "MIRROR", None):
            path = self.arm()
        self.assertTrue((self.state / "nudge").exists())
        marks = {}
        aw.cloud_round(time.time(), time.time(), marks, set())  # the arm left a note for this Mac's worker
        self.assertEqual([found for _, found in aw.due_jobs(time.time() + 1, {})], [path])
        self.service.calls.clear()
        aw.cloud_round(time.time(), time.time(), marks, set())
        self.assertEqual(self.service.calls, [])  # no note, synced a moment ago: nothing to ask
        aw.cloud_round(1000 + aw.SYNC_SECONDS, 1000, marks, set())
        self.assertEqual(self.service.calls, ["POST /v1/sync"])
        self.service.wakes[path.stem] = (2, self.read(path) | {"phase": "cancelled"})
        aw.cloud_sync()
        self.assertEqual(aw.due_jobs(time.time() + 1, {}), [])
        self.service.wakes["0000000a"] = (1, self.read(path) | {"id": "0000000a", "host": "laptop", "phase": "waiting"})
        aw.cloud_sync()
        self.assertEqual(aw.MIRROR, {})

    def test_a_sync_leaves_a_wake_alone_while_the_worker_is_handling_it(self):
        path = self.arm()
        aw.MIRROR = {}
        aw.cloud_sync()
        self.service.wakes[path.stem] = (2, self.read(path) | {"phase": "ready"})
        aw.cloud_sync(busy={path.stem})
        self.assertEqual(aw.read_record(path)["phase"], "waiting")
        self.service.wakes[path.stem] = (3, self.read(path) | {"phase": "cancelled"})
        aw.cloud_sync(busy={path.stem})
        self.assertEqual(aw.read_record(path)["phase"], "waiting")
        aw.cloud_sync()
        self.assertEqual(aw.MIRROR, {})

    def test_a_wake_changed_elsewhere_is_not_overwritten(self):
        path = self.arm()
        job = aw.read_record(path)
        self.service.wakes[path.stem] = (2, job | {"phase": "cancelled"})
        with self.assertRaises(aw.Conflict):
            aw.write_record(path, job | {"phase": "ready"})
        self.assertEqual(self.read(path)["phase"], "cancelled")
        self.assertEqual([row["phase"] for row in aw.status_rows()], ["cancelled"])
        aw.read_record(path)
        with self.assertRaises(ValueError):  # a listing without environments is not a basis for a write
            aw.write_record(path, next(aw.saved_jobs(slim=True))[1] | {"phase": "ready"})
        self.assertIn("env", self.read(path))

    def test_the_worker_delivers_while_the_service_is_down_and_saves_afterward(self):
        self.review("done")
        path = self.arm()
        aw.MIRROR = {}
        aw.cloud_sync()
        self.service.down = True
        aw.advance(path, self.read(path)["armed"] + 1)
        self.assertIn("--thread thread-for-review", (self.bin / "queue.log").read_text())
        self.assertEqual((self.read(path)["phase"], aw.read_record(path)["phase"]), ("waiting", "queued"))
        self.assertEqual(len(self.writes()), 2)  # the arm, then one failed save: later changes wait for a sync
        with self.assertRaises(aw.Unreachable):
            aw.cloud_sync()
        aw.cloud_round(time.time(), 0, {}, set())  # the worker's own pass reports it and carries on
        self.service.down = False
        aw.cloud_sync()
        self.assertEqual(self.read(path)["phase"], "queued")
        self.assertEqual((aw.MIRROR, aw.UNSENT), ({}, set()))
        aw.advance(path, self.read(path)["armed"] + 100)
        self.assertEqual(len((self.bin / "queue.log").read_text().splitlines()), 1)

    def test_a_delivered_wake_leaves_the_worker(self):
        self.review("done")
        path = self.arm()
        aw.MIRROR = {}
        aw.cloud_sync()
        aw.advance(path, self.read(path)["armed"] + 1)
        self.assertEqual((self.read(path)["phase"], aw.MIRROR), ("queued", {}))

    def test_arming_fails_plainly_when_the_service_is_down_or_refuses_the_token(self):
        self.service.down = True
        with self.assertRaisesRegex(aw.Unreachable, "HTTP 503"):
            aw.main(["verdict", "review-42"])
        self.service.down = False
        aw.TOKEN.clear()
        with patch.dict(os.environ, {"AGENT_WAKE_TOKEN_COMMAND": '["/bin/echo", "wrong"]'}), \
                self.assertRaisesRegex(aw.Unreachable, "HTTP 401"):
            aw.main(["verdict", "review-42"])
        aw.TOKEN.clear()
        with patch.dict(os.environ, {"AGENT_WAKE_TOKEN_COMMAND": '["/usr/bin/false"]'}), \
                self.assertRaisesRegex(aw.Unreachable, "token"):
            aw.main(["verdict", "review-42"])
        self.assertEqual((self.service.wakes, list(self.state.glob("*.json"))), ({}, []))

    def test_wakes_saved_on_this_mac_move_into_the_service_once(self):
        with patch.dict(os.environ, {"AGENT_WAKE_URL": ""}):
            aw.main(["verdict", "review-42"])
            local = next(self.state.glob("*.json"))
            saved = json.loads(local.read_text())
            (self.state / "0000000b.json").write_text(json.dumps(saved | {"id": "0000000b", "phase": None}))
        self.assertEqual(sorted(row["id"] for row in aw.status_rows()), sorted(["0000000b", local.stem]))
        self.assertEqual(aw.read_record(local)["phase"], "waiting")
        aw.main(["migrate"])
        self.assertEqual(self.read(local), saved | {"host": "mini"})
        self.assertEqual([path.name for path in self.state.glob("*.json")], ["0000000b.json"])
        self.assertTrue((self.state / "migrated" / local.name).exists())
        self.assertEqual(sorted(row["id"] for row in aw.status_rows()), sorted(["0000000b", local.stem]))
        self.assertEqual(aw.migrate_local(), 0)

    def test_a_full_disk_does_not_stop_delivery(self):
        self.review("done")
        path = self.arm()
        real = aw.write_record

        def write(target, data):
            if target.name == "worker-heartbeat":
                raise OSError(28, "No space left on device")
            real(target, data)

        with patch.object(aw, "write_record", write):
            aw.worker(once=True)
        self.assertEqual(self.read(path)["phase"], "queued")

    def test_the_worker_moves_this_macs_wakes_when_it_first_starts_with_the_service(self):
        self.review("done")
        with patch.dict(os.environ, {"AGENT_WAKE_URL": ""}):
            aw.main(["verdict", "review-42"])
            local = next(self.state.glob("*.json"))
        aw.worker(once=True)
        self.assertEqual((self.read(local)["phase"], self.read(local)["host"], local.exists()), ("queued", "mini", False))

    def test_a_wake_still_on_this_mac_moves_when_it_is_next_written(self):
        with patch.dict(os.environ, {"AGENT_WAKE_URL": ""}):
            self.review("done")
            aw.main(["verdict", "review-42"])
            local = next(self.state.glob("*.json"))
            aw.advance(local, json.loads(local.read_text())["armed"] + 1)
        aw.main(["ack", local.stem])
        self.assertEqual(self.read(local)["phase"], "acknowledged")
        self.assertFalse(local.exists())

    def test_a_conversation_resumed_on_another_mac_brings_its_open_wakes(self):
        path = self.arm()
        with patch.dict(os.environ, {"CODEX_THREAD_ID": "another-thread"}):
            other = self.arm()
        with patch.dict(os.environ, {"AGENT_WAKE_HOST": "laptop", "AGENT_ACCOUNT": "on-laptop"}):
            aw.resume_context(("codex", "thread-for-review"))
        moved = self.read(path)
        self.assertEqual((moved["host"], moved["env"]["AGENT_ACCOUNT"]), ("laptop", "on-laptop"))
        self.assertEqual(moved["env"]["VERDICT_URL"], "https://verdict.example.test")
        self.assertEqual(self.read(other)["host"], "mini")
        self.service.calls.clear()
        with patch.dict(os.environ, {"AGENT_WAKE_HOST": "laptop"}):
            aw.resume_context(("codex", "thread-for-review"))
        self.assertEqual(self.writes(), [])  # already there
        aw.resume_context(("codex", "thread-for-review"))
        self.assertEqual((self.writes(), self.read(path)["host"]), (["PUT /v1/wakes/" + path.stem], "mini"))

    def test_turn_hooks_make_no_service_call_and_the_worker_releases_held_wakes(self):
        path = self.arm()
        held = self.read(path) | {"agent": "claude", "agent_session": "sess", "mode": "rex-claude", "phase": "ready",
                                   "rex_block": BLOCK, "sending_at": 50, "next_check": time.time() + 900}
        self.service.wakes[path.stem] = (2, held)
        self.service.calls.clear()
        aw.rex_claude_turn("stop", "sess", BLOCK)
        self.assertEqual(self.service.calls, [])
        aw.MIRROR = {}
        marks = {}
        with patch.object(aw, "adopt_rex_claude"):
            aw.cloud_round(time.time(), 0, marks, set())
            self.assertLessEqual(aw.read_record(path)["next_check"], time.time())
            aw.MIRROR[path.stem]["next_check"] = time.time() + 900
            aw.cloud_round(time.time(), time.time(), marks, set())  # nothing happened since
            self.assertGreater(aw.read_record(path)["next_check"], time.time())
            aw.rex_claude_turn("start", "sess", BLOCK)
            aw.cloud_round(time.time(), time.time(), marks, set())  # mid-turn: still held
            self.assertGreater(aw.read_record(path)["next_check"], time.time())

    def test_doctor_shows_when_each_mac_last_asked(self):
        import contextlib
        import io
        aw.MIRROR = {}
        aw.cloud_sync()
        aw.MIRROR = None
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            aw.main(["doctor"])
        self.assertRegex(out.getvalue(), r"Mac mini: its worker last asked the service \d+ s ago")


class DurableWakesInTheCloud(CloudBase):
    """Every durable-wake test again, with the service as the store."""

    # About records that stay on the Mac, or asserting on the files themselves.
    LOCAL_ONLY = ("legacy", "rebind", "rebound", "migration", "unregistered", "transient",
                  "test_arm_is_idempotent_and_does_not_expire_open_reviews",
                  "test_open_review_after_update_gets_a_new_wake",
                  "test_open_reviews_are_followed_through_one_shared_listing",
                  "test_pi_registration_updates_only_exact_waiting_session")

    def setUp(self):
        if any(word in self._testMethodName for word in self.LOCAL_ONLY):
            self.skipTest("about records that stay on the Mac")
        super().setUp()


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(CloudStoreTests(name) for name in loader.getTestCaseNames(CloudStoreTests)
                               if name in vars(CloudStoreTests))
    suite.addTests(loader.loadTestsFromTestCase(DurableWakesInTheCloud))
    return suite
