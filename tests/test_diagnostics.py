"""Offline tests. Intercept HTTP below the session so cookies and redirects are real."""

import json
import os
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import requests

from src.core.diagnostics import collect
from src.core.partner import PartnerReader
from src.utils.config import Config


def response(data, code=200, http=200):
    r = requests.Response()
    r.status_code = http
    r._content = json.dumps({"code": code, "data": data, "profile": {"nickname": "private-user"},
                             "message": "private-error"}).encode()
    return r


class ReadOnlyTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {"MUSIC_U": "private-token", "CSRF": "private-csrf"},
                                       clear=True))
        self.session = stack.enter_context(requests.Session())
        self.send = stack.enter_context(patch("requests.adapters.HTTPAdapter.send"))
        self.config = Config()
        self.logger = Mock()
        self.salt = bytes(16)

    def run_report(self, *responses, periods=()):
        self.send.side_effect = list(responses)
        report = collect(self.session, self.config, self.logger, periods, salt=self.salt)
        output = json.dumps(report) + str(self.logger.mock_calls)
        for private in ("private-", "987654321", "song title", "MMD-"):
            self.assertNotIn(private, output)
        return report

    def test_read_only_and_linkable_without_raw_identity(self):
        row = {"work": {"id": 987654321, "name": "song title", "authorName": "private-artist",
                        "supportExtraEvaTypes": [3, 2]}, "score": 3, "avgScore": 2.8,
               "completed": True, "evaluateCount": 123, "scoreStats": {"3": 48, "id": 987654321}}
        base = "MMD-1617552000000-42"
        week = {"period": 42, "week": 1, "sectionPeriod": base + "-1",
                "evaluation": {"accurateRate": 20, "accurateCount": 1, "userId": 987654321},
                "accurateWorks": [row], "top3": [row], "user": {"nickName": "private-user"}}
        with patch("src.core.partner.encode", return_value={"params": "encoded"}) as encode:
            result = self.run_report(
                response({}), response({"integral": 10, "userId": 987654321}),
                response({"period": 42, "integral": {"currentWeekIntegral": 8}}),
                response({"sectionPeriod": base + "-1"}), response({"period": 41}),
                response(week), response({"works": [row]}), response([row]), response([]),
                periods=[42])
        self.assertEqual([c.args[0] for c in encode.call_args_list],
                         [{"csrf_token": "private-csrf"}] * 4 +
                         [{"csrf_token": "private-csrf", "period": base + "-1"},
                          {"csrf_token": "private-csrf"}])
        self.assertEqual(result["home"]["currentWeekIntegral"], 8)
        self.assertEqual(result["daily"]["dimensions"], {"2,3": 1})
        self.assertEqual(result["extra"]["completed"], 1)
        info = result["weeks"]["42-1"]
        self.assertEqual(info["evaluation"], {"accurateRate": 20, "accurateCount": 1})
        self.assertEqual(info["accurateWorks"]["withAverage"], 1)
        self.assertEqual(info["accurateWorks"]["items"][0]["ref"], info["top3"]["items"][0]["ref"])
        operations = []
        for call in self.send.call_args_list:
            req = call.args[0]
            url = urlsplit(req.url)
            self.assertIn(url.hostname, ("music.163.com", "interface.music.163.com"))
            self.assertEqual(url.scheme, "https")
            self.assertIn("timeout", call.kwargs)
            operations.append((req.method, url.path))
        self.assertEqual(operations, [
            ("GET", "/api/nuser/account/get"),
            ("POST", "/weapi/music/partner/user/info/get"),
            ("POST", "/weapi/music/partner/home/get"),
            ("POST", "/weapi/music/partner/latest/settle/period/get"),
            ("POST", "/weapi/music/partner/period/result/get"),
            ("POST", "/weapi/music/partner/week/result/get"),
            ("GET", "/api/music/partner/daily/task/get"),
            ("GET", "/api/music/partner/extra/wait/evaluate/work/list"),
            ("POST", "/weapi/music/partner/song/pick/right/get"),
        ])

    def test_untrusted_endpoint_and_period_never_leave_process(self):
        reader = PartnerReader(self.session)
        with self.assertRaises(KeyError):
            reader.read("work/evaluate")
        with self.assertRaises(ValueError):
            reader.read("week", "https://example.invalid/redirect")
        with self.assertRaises(ValueError):
            reader.read("home", "MMD-1617552000000-41-3")
        self.send.assert_not_called()

    def test_no_credentials_no_request(self):
        self.config.config_data["Cookie_MUSIC_U"] = ""
        self.assertEqual(self.run_report()["error"], "missing_cookie")
        self.send.assert_not_called()

    def test_expired_or_challenge_stops_without_recovery(self):
        for code in (301, 8821):
            with self.subTest(code=code):
                self.send.reset_mock()
                result = self.run_report(response({}, code=code))
                self.assertIn(result["error"], ("expired_cookie", "verification_required"))
                self.assertEqual(self.send.call_count, 1)

    def test_redirect_challenge_and_network_error_stop_remaining_queries(self):
        redirect = response({}, http=302)
        redirect.request = requests.Request("POST", "https://interface.music.163.com/").prepare()
        redirect.headers["Location"] = "https://example.invalid/"
        for bad in (redirect, response({}, code=8821), response({}, http=429),
                    requests.Timeout("private-url")):
            with self.subTest(error=type(bad).__name__):
                self.send.reset_mock()
                result = self.run_report(response({}), bad)
                self.assertEqual(result["error"], "stopped")
                self.assertEqual(self.send.call_count, 2)

    def test_wrong_week_is_not_counted_and_no_further_history_is_queried(self):
        latest = {"sectionPeriod": "MMD-1617552000000-42-1"}
        week = {"period": 42, "week": 1, "evaluation": {"accurateCount": 3}}
        result = self.run_report(response({}), response({}), response({}), response(latest),
                                 response({}), response(week), response(week),
                                 response({}), response([]), response([]), periods=[41])
        self.assertEqual(result["weeks"]["42-1"]["evaluation"]["accurateCount"], 3)
        self.assertEqual(result["weeks"]["41-4"]["error"], "unexpected_week")
        self.assertNotIn("evaluation", result["weeks"]["41-4"])
        self.assertNotIn("week_41_3", result["queries"])

    def test_challenge_recognized_even_on_http_error(self):
        result = self.run_report(response({}), response({}, code=8821, http=403))
        self.assertEqual(result["queries"]["user"], 8821)
        self.assertEqual(result["error"], "stopped")
        self.assertEqual(self.send.call_count, 2)

    def test_missing_data_cannot_be_interpreted_as_zero_points(self):
        result = self.run_report(response({}), response({}), response({}), response(None),
                                 response(None), response(None), response(None), response(None))
        self.assertEqual(result["queries"]["latest"], "no_data")
        self.assertIn("error", result["weeks"])
        self.assertNotIn("period", result)
        self.assertNotIn("extra", result)
