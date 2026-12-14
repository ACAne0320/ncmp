import base64
import json
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
from nacl.public import PrivateKey, SealedBox

import ci_progress
import main
from src.core.experiment import TRIAL_TAG, empty_trial
from src.core.progress import Progress, progress_path, today
from tests.test_refresh_cookie import response
from tests.test_scoring import Partner, row

OLDER = {"updated_at": "2026-02-01T00:01:00Z"}
RUN = {"created_at": "2026-02-01T01:00:00Z"}
NEWER = {"updated_at": "2026-02-01T01:02:00Z"}


class CIProgressTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "test/project",
               "GITHUB_RUN_ID": "9876", "GITHUB_RUN_ATTEMPT": "1", "RUNNER_TEMP": folder.name,
               "GH_TOKEN": "private-writer", "ACTIONS_READ_TOKEN": "private-reader",
               "GITHUB_OUTPUT": str(self.root / "output")}
        self.start(patch.dict(os.environ, env, clear=True))
        self.send = self.start(patch("requests.adapters.HTTPAdapter.send"))
        self.key = PrivateKey.generate()
        self.key_reply = {"key": base64.b64encode(bytes(self.key.public_key)).decode(), "key_id": "test"}

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def replies(self, *items):
        self.send.reset_mock()
        self.send.side_effect = [response(v) if isinstance(v, dict) else v for v in items]

    def request_log(self):
        calls = []
        for call in self.send.call_args_list:
            req = call.args[0]
            parsed = urlsplit(req.url)
            self.assertEqual(parsed.hostname, "api.github.com")
            if "/actions/runs/" in parsed.path:
                self.assertEqual(req.headers["Authorization"], "Bearer private-reader")
            else:
                self.assertEqual(req.headers["Authorization"], "token private-writer")
            if req.method != "GET":
                self.assertEqual(req.method, "PUT")
                self.assertEqual(parsed.path, "/repos/test/project/actions/secrets/NCMP_PROGRESS")
            calls.append(req)
        return calls

    def state(self):
        with Progress.open(87654321) as progress:
            progress.save()
        return base64.b64encode(progress_path().read_bytes()).decode()

    def test_private_round_trip_with_pending_write_after_partial_failure(self):
        self.replies(response({}, 404), self.key_reply)
        self.assertEqual(ci_progress.main("restore"), 0)
        self.assertEqual((self.root / "output").read_text(), "enabled=true\n")
        with Progress.open(87654321) as progress:
            ref = progress.ref({"id": 92134876})
            progress.days[today().isoformat()] = {
                "week": "44-2", "task": progress.ref({"id": 22}),
                "pending": [ref, 4, True], "ratings": {}, "observed": [],
                "base_done": True, "extra": 2, "expected": 12}
            progress.save()
        payload = progress_path().read_bytes()
        self.replies(response({}, 404), self.key_reply, response({}, 201))
        with self.assertLogs(level="INFO") as logs:
            self.assertEqual(ci_progress.main("save"), 0)
        req = self.request_log()[-1]
        cipher = json.loads(req.body)["encrypted_value"]
        encoded = SealedBox(self.key).decrypt(base64.b64decode(cipher))
        self.assertEqual(base64.b64decode(encoded), payload)
        for marker in ("87654321", "92134876", "private-", ref, encoded.decode()):
            self.assertNotIn(marker, str(req.body) + str(logs.output))
        self.assertNotIn(b"92134876", payload)
        os.environ.update(NCMP_PROGRESS=encoded.decode(), GITHUB_RUN_ID="9877")
        self.replies(OLDER, RUN)
        self.assertEqual(ci_progress.main("restore"), 0)
        self.assertEqual(progress_path().read_bytes(), payload)
        self.assertEqual(progress_path().stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(self.request_log()), 2)
        self.replies()
        self.assertEqual(ci_progress.main("save"), 0)
        self.send.assert_not_called()

    def test_queue_staleness_blocks_restore_and_overwrite(self):
        os.environ["NCMP_PROGRESS"] = self.state()
        os.environ["GITHUB_RUN_ID"] = "9999"
        self.replies(NEWER, RUN)
        self.assertEqual(ci_progress.main("restore"), 1)
        self.assertFalse(progress_path().exists())
        self.assertFalse((self.root / "output").exists())
        self.state()
        self.replies(NEWER, RUN)
        self.assertEqual(ci_progress.main("save"), 1)
        self.assertTrue(all(req.method == "GET" for req in self.request_log()))

    def test_partial_day_round_trip_across_three_isolated_runners_with_replaced_lists(self):
        self._run_partial_day(trial=False)

    def test_trial_balances_across_encrypted_restores_and_replaced_lists(self):
        self._run_partial_day(trial=True)

    def _run_partial_day(self, *, trial):
        os.environ["SCORE_FIVE_TEST"] = "true" if trial else ""
        service = Partner()

        def run_score(expected):
            env = {key: os.environ[key] for key in ("GITHUB_ACTIONS", "GITHUB_RUN_ID",
                                                     "GITHUB_RUN_ATTEMPT", "RUNNER_TEMP")}
            env.update(MUSIC_U="private-session", CSRF="private-csrf", FULL_EXTRA_TASKS="",
                       SCORE_FIVE_TEST=os.environ["SCORE_FIVE_TEST"],
                       WAIT_TIME_MIN="0", WAIT_TIME_MAX="0")
            self.send.reset_mock()
            self.send.side_effect = service.send
            with patch.dict(os.environ, env, clear=True), patch("src.core.signer.encode", json.dumps), \
                    self.assertLogs(level="DEBUG") as logs:
                self.assertEqual(main.main(defer_login=True), expected)
            for marker in ("private-", "精准判断", "评定基础分", "质量分", str(service.user)):
                self.assertNotIn(marker, str(logs.output))

        def save_and_restart(number, first=False):
            if first:
                self.replies(response({}, 404), self.key_reply, response({}, 201))
            else:
                self.replies(OLDER, RUN, self.key_reply, response({}, 204))
            self.assertEqual(ci_progress.main("save"), 0)
            encrypted = json.loads(self.request_log()[-1].body)["encrypted_value"]
            encoded = SealedBox(self.key).decrypt(base64.b64decode(encrypted)).decode()
            os.environ.update(NCMP_PROGRESS=encoded, GITHUB_RUN_ID=str(number))
            self.assertFalse(progress_path().exists())
            self.replies(OLDER, RUN)
            self.assertEqual(ci_progress.main("restore"), 0)

        self.replies(response({}, 404), self.key_reply)
        self.assertEqual(ci_progress.main("restore"), 0)
        service.extra = [row(300), row(301)]
        run_score(1)
        self.assertEqual(service.extra_count, 2)
        save_and_restart(9877, first=True)
        service.extra = [row(i) for i in range(400, 415)]
        run_score(0)
        self.assertEqual(service.extra_count, 15)
        save_and_restart(9878)
        service.points += 1
        service.extra = [row(i, done=i == 500) for i in range(500, 515)]
        run_score(0)
        self.assertEqual(service.writes, list(range(100, 105)) + [300, 301] + list(range(400, 413)))
        self.assertEqual(len(service.listen), 15)
        self.assertEqual(sum(p.endswith("/week/result/get") for p in service.calls), 1)
        with Progress.open(service.user) as progress:
            records = list(progress.day["ratings"].values())
            self.assertEqual(len(records), 20)
            if trial:
                for extra, per_star in ((False, 1), (True, 3)):
                    for score in range(1, 6):
                        self.assertEqual(records.count([score, extra, TRIAL_TAG]), per_star)
            else:
                self.assertEqual({len(r) for r in records}, {2})

    def test_workflow_keeps_progress_and_write_token_out_of_ordinary_scoring(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/auto_score.yml").read_text()
        normal = workflow.split("id: score", 1)[1].split("run: python main.py --defer-login", 1)[0]
        for key in ("GH_TOKEN", "ACTIONS_READ_TOKEN", "NCMP_PROGRESS", "NETEASE_PASSWORD"):
            self.assertNotIn(key, normal)
        self.assertIn("if: always() && steps.progress.outputs.enabled == 'true'", workflow)
        self.assertIn("github.event.repository.default_branch", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertEqual(workflow.count("SCORE_FIVE_TEST: ${{ secrets.SCORE_FIVE_TEST }}"), 3)
        for key in ("actions/upload-artifact", "actions/cache"):
            self.assertNotIn(key, workflow)

    def test_secret_created_by_another_run_after_queue(self):
        self.replies(NEWER)
        self.assertEqual(ci_progress.main("restore"), 1)
        self.state()
        self.replies(NEWER)
        self.assertEqual(ci_progress.main("save"), 1)
        self.assertEqual(len(self.request_log()), 1)

    def test_first_run_requires_secret_access_even_when_metadata_is_not_found(self):
        self.replies(response({}, 404), response({}, 404))
        self.assertEqual(ci_progress.main("restore"), 1)
        self.assertFalse((self.root / "output").exists())
        self.assertTrue(all(req.method == "GET" for req in self.request_log()))

    def test_same_second_or_unreadable_queue_time_is_not_trusted(self):
        os.environ["NCMP_PROGRESS"] = self.state()
        os.environ["GITHUB_RUN_ID"] = "9999"
        for meta, created in (({"updated_at": RUN["created_at"]}, RUN), (OLDER, response({}, 403)),
                              ({"updated_at": "not-a-time"}, RUN)):
            with self.subTest(meta=meta):
                self.replies(meta, created)
                self.assertEqual(ci_progress.main("restore"), 1)
                self.assertFalse(progress_path().exists())
                self.assertTrue(all(req.method == "GET" for req in self.request_log()))

    def test_missing_token_permits_stateless_run_only_if_no_snapshot(self):
        del os.environ["GH_TOKEN"]
        self.assertEqual(ci_progress.main("restore"), 0)
        self.assertFalse((self.root / "output").exists())
        with patch.dict(os.environ, SCORE_FIVE_TEST="true"):
            self.assertEqual(ci_progress.main("restore"), 1)
        os.environ["NCMP_PROGRESS"] = self.state()
        self.assertEqual(ci_progress.main("restore"), 1)
        self.send.assert_not_called()

    def test_local_and_invalid_or_overlarge_input_cannot_write(self):
        os.environ.pop("GITHUB_ACTIONS")
        self.assertEqual(ci_progress.main("save"), 1)
        os.environ["GITHUB_ACTIONS"] = "true"
        self.state()
        with patch.object(ci_progress, "MAX_BYTES", 5):
            self.assertEqual(ci_progress.main("save"), 1)
        progress_path().write_text("{}")
        self.assertEqual(ci_progress.main("save"), 1)
        self.send.assert_not_called()

    def test_encryption_or_network_failure_preserves_privacy(self):
        self.state()
        for replies in ((response({}, 404), self.key_reply, response({}, 403)),
                        (requests.Timeout("private-network-detail"),)):
            with self.subTest(replies=len(replies)):
                self.replies(*replies)
                with self.assertLogs(level="ERROR") as logs:
                    self.assertEqual(ci_progress.main("save"), 1)
                self.assertNotIn("private-", str(logs.output))
                self.request_log()

    def test_full_rolling_window_is_below_secret_limit(self):
        with Progress.open(1) as progress:
            trial = empty_trial()
            trial["daily"] = {s: [3, 7] for s in "12345"}
            trial["extra"] = {s: [11, 21] for s in "12345"}
            progress.data["five_star_archive"] = trial
            for i in range(14):
                refs = [progress.ref({"id": 1000 + i * 20 + j}) for j in range(20)]
                progress.days[(today() - timedelta(days=i)).isoformat()] = {
                    "week": "100-4", "task": progress.ref({"id": 22}), "base_done": True, "expected": 150,
                    "ratings": {r: [j % 5 + 1, j >= 5, TRIAL_TAG] for j, r in enumerate(refs)},
                    "observed": refs[5:], "attempted": refs[5:], "extra": 15}
            for i in range(12):
                progress.weeks[f"{100 + i}-4"] = {
                    "evaluateCount": 140, "accurateCount": 70, "basicIntegral": 161,
                    "accuracyIntegral": 140, "tracked": 140, "notified": True,
                    "groups": {**{k: [14, 28] for k in "12345"},
                               "daily": [15, 35], "extra": [55, 105]},
                    "replay": {s: [30, 65] for s in "12345"}, "trial": trial}
            progress.save()
        ci_progress.load_state(progress_path().read_bytes())
        self.assertLess(len(base64.b64encode(progress_path().read_bytes())), ci_progress.MAX_BYTES)
