"""离线覆盖两个入口。保留实际的 pyncm、CookieJar 和 GitHub 加密，只替换 HTTP 和邮件发送。"""

import base64
import hashlib
import json
import os
import runpy
import sys
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import nacl.public
import requests

import main as score
import refresh_cookie
from src.utils.auth import AuthService
from src.utils.logger import Logger
from src.utils.notification import NotificationService
from src.validators.cookie import CookieError, CookiePair

ACCOUNT = "/api/nuser/account/get"
TASKS = "/api/music/partner/daily/task/get"
RENEW = "/eapi/login/token/refresh"
LOGIN = "/eapi/w/login/cellphone"
SECRETS = "/repos/test/ncmp/actions/secrets/"
VALID = {"code": 200, "profile": {"userId": 17, "nickname": "test-account"}}
EXPIRED = {"code": 200, "account": None, "profile": None}
OK = {"code": 200}
CHALLENGE = {
    "code": 8821,
    "message": "需要行为验证码验证",
    "captchaId": "private-challenge-id",
    "redirectUrl": "https://example.invalid/private-redirect",
}
ROTATED = {"MUSIC_U": "rotated-music-cookie", "__csrf": "rotated-csrf-cookie"}


def response(data, status=200, cookies=None):
    result = requests.Response()
    result.status_code = status
    result._content = data if isinstance(data, bytes) else json.dumps(data).encode()
    headers = Message()
    for name, value in (cookies or {}).items():
        headers.add_header("Set-Cookie", f"{name}={value}; Domain=.music.163.com; Path=/; Secure")
    result.raw = SimpleNamespace(_original_response=SimpleNamespace(msg=headers))
    return result


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.env = {
            "GITHUB_ACTIONS": "true",
            "MUSIC_U": "initial-music-cookie",
            "CSRF": "initial-csrf-cookie",
            "NETEASE_PHONE": "12345678901",
            "NETEASE_PASSWORD": "secret-plaintext",
            "NETEASE_MD5_PASSWORD": "private-digest",
            "GH_TOKEN": "private-github-token",
            "GH_REPO": "test/ncmp",
        }
        self.key = nacl.public.PrivateKey.generate()
        self.public_key = {
            "key": base64.b64encode(bytes(self.key.public_key)).decode(),
            "key_id": "test-key",
        }
        self.send = self.start(patch("requests.adapters.HTTPAdapter.send"))
        self.notify = self.start(patch.object(NotificationService, "send_notification"))
        self.bot = self.start(patch("main.MusicPartnerBot"))
        self.bot.return_value.run.return_value = True
        self.start(patch.dict(os.environ, self.env, clear=True))

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def replies(self, *items):
        self.send.side_effect = [response(item) if isinstance(item, dict) else item for item in items]

    @property
    def paths(self):
        return [urlsplit(call.args[0].url).path for call in self.send.call_args_list]

    def writes(self):
        box = nacl.public.SealedBox(self.key)
        values = []
        for call in self.send.call_args_list:
            request = call.args[0]
            if request.method == "PUT":
                body = json.loads(request.body)
                self.assertEqual(body["key_id"], "test-key")
                data = box.decrypt(base64.b64decode(body["encrypted_value"])).decode()
                values.append((request.url.rsplit("/", 1)[1], data))
        return values

    def assert_private(self, logs):
        output = "\n".join(logs.output) + str(self.notify.call_args_list)
        for secret in (
            *[self.env[k] for k in self.env if k not in ("GITHUB_ACTIONS", "GH_REPO")],
            *ROTATED.values(),
            "rotated-mu",
            "123****8901",
            "private-challenge-id",
            "private-redirect",
        ):
            self.assertNotIn(secret, output)

    def test_weekly_renewal_never_uses_password_or_rewrites_unchanged_credentials(self):
        self.replies(VALID, OK, OK)
        with self.assertLogs(level="DEBUG") as logs:
            self.assertEqual(refresh_cookie.main(), 0)
        self.assertEqual(self.paths, [ACCOUNT, TASKS, RENEW])
        request = self.send.call_args_list[-1].args[0]
        self.assertIn("MUSIC_U=initial-music-cookie", request.headers["Cookie"])
        self.assertIn("__csrf=initial-csrf-cookie", request.headers["Cookie"])
        self.notify.assert_not_called()
        self.assert_private(logs)

    def test_changed_cookie_is_verified_and_only_rotated_field_written(self):
        self.replies(
            VALID,
            OK,
            response(OK, cookies={"MUSIC_U": "rotated-mu"}),
            VALID,
            OK,
            self.public_key,
            response({}, 204),
        )
        self.assertEqual(refresh_cookie.main(), 0)
        self.assertEqual(
            self.paths,
            [ACCOUNT, TASKS, RENEW, ACCOUNT, TASKS, SECRETS + "public-key", SECRETS + "MUSIC_U"],
        )
        self.assertEqual(self.writes(), [("MUSIC_U", "rotated-mu")])
        header = self.send.call_args_list[3].args[0].headers["Cookie"]
        self.assertIn("MUSIC_U=rotated-mu", header)
        self.assertIn("__csrf=initial-csrf-cookie", header)
        self.assertNotIn("initial-music-cookie", header)

    def test_invalid_new_cookie_does_not_overwrite_secrets_or_retry(self):
        self.replies(VALID, OK, response(OK, cookies=ROTATED), EXPIRED)
        self.assertEqual(refresh_cookie.main(), 1)
        self.assertEqual(self.paths, [ACCOUNT, TASKS, RENEW, ACCOUNT])
        self.notify.assert_called_once()

    def test_expired_login_challenge_is_reported_without_password_blame_or_leaks(self):
        self.replies(EXPIRED, CHALLENGE)
        with self.assertLogs(level="DEBUG") as logs:
            self.assertEqual(refresh_cookie.main(), 1)
        self.assertEqual(self.paths, [ACCOUNT, LOGIN])
        self.notify.assert_called_once()
        subject, body = self.notify.call_args.args
        self.assertIn("行为验证码", subject)
        self.assertIn("8821", body)
        self.assertNotIn("检查登录凭据", body)
        self.assert_private(logs)

    def test_refresh_challenge_does_not_trigger_password_login(self):
        self.replies(VALID, OK, CHALLENGE)
        with self.assertLogs(level="DEBUG") as logs:
            self.assertEqual(refresh_cookie.main(), 1)
        self.assertEqual(self.paths, [ACCOUNT, TASKS, RENEW])
        self.assertIn("8821", self.notify.call_args.args[1])
        self.assertIn("暂时无需操作", self.notify.call_args.args[1])
        self.assert_private(logs)

    def test_transient_or_indeterminate_status_never_triggers_login(self):
        for issue in (
            requests.Timeout("private-github-token"),
            response({}, 403),
            response({}, 503),
            response(b"<not-json>"),
            response([]),
            {"code": 200},
            {"code": 200, "profile": None, "account": {"id": 17}},
            {"code": 429},
            CHALLENGE,
        ):
            with self.subTest(issue=type(issue).__name__):
                self.send.reset_mock()
                self.notify.reset_mock()
                self.replies(issue)
                with self.assertLogs(level="DEBUG") as logs:
                    self.assertEqual(refresh_cookie.main(), 1)
                self.assertEqual(self.paths, [ACCOUNT])
                self.assert_private(logs)

    def test_partner_permission_failure_never_triggers_login(self):
        self.replies(VALID, {"code": 403})
        self.assertEqual(refresh_cookie.main(), 1)
        self.assertEqual(self.paths, [ACCOUNT, TASKS])
        self.assertIn("权限", self.notify.call_args.args[1])

    def test_missing_both_cookies_can_bootstrap_from_actions(self):
        os.environ.update(MUSIC_U="", CSRF="")
        self.replies(
            response(OK, cookies=ROTATED),
            VALID,
            OK,
            self.public_key,
            response({}, 201),
            response({}, 201),
        )
        with self.assertLogs(level="DEBUG") as logs:
            self.assertEqual(refresh_cookie.main(), 0)
        self.assertEqual(self.paths[:3], [LOGIN, ACCOUNT, TASKS])
        self.assertEqual(self.writes(), [("MUSIC_U", ROTATED["MUSIC_U"]), ("CSRF", ROTATED["__csrf"])])
        self.assert_private(logs)

    def test_incomplete_login_cannot_reuse_old_csrf(self):
        self.replies({"code": 301}, response(OK, cookies={"MUSIC_U": "rotated-mu"}))
        self.assertEqual(refresh_cookie.main(), 1)
        self.assertEqual(self.paths, [ACCOUNT, LOGIN])
        self.assertIn("完整", self.notify.call_args.args[1])

    def test_denied_password_and_unknown_errors_are_distinct(self):
        for failure, expected in (
            ({"code": 502, "msg": "帐号或密码错误"}, "密码错误"),
            ({"code": 460, "message": "private-github-token"}, "460"),
            (Exception(str(CHALLENGE)), "8821"),
            (requests.Timeout("initial-csrf-cookie"), "请求失败"),
        ):
            with self.subTest(expected=expected):
                self.send.reset_mock()
                self.notify.reset_mock()
                self.replies(EXPIRED, failure)
                with self.assertLogs(level="DEBUG") as logs:
                    self.assertEqual(refresh_cookie.main(), 1)
                self.assertIn(expected, self.notify.call_args.args[1])
                self.assertEqual(self.paths, [ACCOUNT, LOGIN])
                self.assert_private(logs)

    def test_password_selection_and_hashing(self):
        auth = AuthService(Logger())
        with patch("src.utils.auth.LoginViaCellphone", return_value={"code": 500}) as login:
            for digest, expected in [(None, hashlib.md5(b"pw").hexdigest()), ("provided", "provided")]:
                with self.assertRaises(CookieError):
                    auth.login("123", password="pw", md5_password=digest)
                login.assert_called_with("123", passwordHash=expected, ctcode=86)

    def test_no_credentials_does_not_attempt_missing_password(self):
        os.environ.pop("NETEASE_PHONE")
        self.replies(EXPIRED)
        self.assertEqual(refresh_cookie.main(), 1)
        self.assertEqual(self.paths, [ACCOUNT])
        self.assertIn("NETEASE_PHONE", self.notify.call_args.args[1])

    def test_second_write_failure_restores_first_and_reports_failure(self):
        self.replies(
            VALID,
            OK,
            response(OK, cookies=ROTATED),
            VALID,
            OK,
            self.public_key,
            response({}, 204),
            response({"error": "private-github-token"}, 403),
            response({}, 204),
        )
        with self.assertLogs(level="DEBUG") as logs:
            self.assertEqual(refresh_cookie.main(), 1)
        self.assertEqual(
            self.writes(),
            [
                ("MUSIC_U", ROTATED["MUSIC_U"]),
                ("CSRF", ROTATED["__csrf"]),
                ("MUSIC_U", self.env["MUSIC_U"]),
            ],
        )
        self.assertIn("保存失败", self.notify.call_args.args[0])
        self.assert_private(logs)

    def test_daily_valid_cookie_only_scores_without_new_login(self):
        self.replies(VALID, OK)
        self.assertEqual(score.main(defer_login=True), 0)
        self.assertEqual(self.paths, [ACCOUNT, TASKS])
        self.bot.return_value.run.assert_called_once()
        self.notify.assert_not_called()

    def test_daily_recovery_uses_new_pair_immediately_without_outputting_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "github-output"
            os.environ["GITHUB_OUTPUT"] = str(output)
            self.replies(
                EXPIRED,
                EXPIRED,
                response(OK, cookies=ROTATED),
                VALID,
                OK,
                self.public_key,
                response({}, 204),
                response({}, 204),
            )
            with self.assertLogs(level="DEBUG") as logs:
                self.assertEqual(score.main(defer_login=True), 0)
                self.bot.assert_not_called()
                self.notify.assert_not_called()
                self.assertEqual(score.main(recover=True), 0)
            self.assertEqual(output.read_text(), "login_required=true\n")
            self.assertEqual(self.paths.count(LOGIN), 1)
            self.bot.return_value.run.assert_called_once()
            session = self.bot.call_args.args[-1]
            self.assertEqual(session.cookies.get_dict(), ROTATED)
            self.assert_private(logs)

    def test_daily_challenge_stops_scoring_and_reports_failure(self):
        self.replies(EXPIRED, CHALLENGE)
        self.assertEqual(score.main(recover=True), 1)
        self.assertEqual(self.paths, [ACCOUNT, LOGIN])
        self.bot.assert_not_called()
        self.notify.assert_called_once()

    def test_daily_save_failure_still_scores_but_returns_failure(self):
        self.replies(EXPIRED, response(OK, cookies=ROTATED), VALID, OK, response({}, 403))
        self.assertEqual(score.main(recover=True), 1)
        self.bot.return_value.run.assert_called_once()
        self.notify.assert_called_once()
        self.assertIn("保存失败", self.notify.call_args.args[0])

    def test_daily_failure_does_not_report_success(self):
        self.replies(VALID, OK)
        self.bot.return_value.run.return_value = False
        self.assertEqual(score.main(), 1)

    def test_challenge_takes_precedence_over_http_status(self):
        for replies in (
            [response(CHALLENGE, 403)],
            [VALID, OK, response(CHALLENGE, 403)],
            [EXPIRED, response(CHALLENGE, 403)],
        ):
            with self.subTest(step=len(replies)):
                self.send.reset_mock()
                self.notify.reset_mock()
                self.replies(*replies)
                self.assertEqual(refresh_cookie.main(), 1)
                self.assertIn("8821", self.notify.call_args.args[1])
                self.assertEqual(len(self.paths), len(replies))
                self.assertFalse(self.writes())

    def test_renewal_must_preserve_account_identity(self):
        self.replies(VALID, OK, response(OK, cookies=ROTATED), {"code": 200, "profile": {"userId": 18}})
        self.assertEqual(refresh_cookie.main(), 1)
        self.assertEqual(self.paths, [ACCOUNT, TASKS, RENEW, ACCOUNT])
        self.assertIn("账号不一致", self.notify.call_args.args[1])

    def test_weekly_no_write_token_only_checks_valid_cookie(self):
        os.environ.pop("GH_TOKEN")
        self.replies(VALID, OK)
        self.assertEqual(refresh_cookie.main(), 0)
        self.assertEqual(self.paths, [ACCOUNT, TASKS])
        self.notify.assert_not_called()

    def test_failed_renewal_never_falls_back_to_password(self):
        for reply in ({"code": 301}, response(OK, status=503), requests.Timeout("sensitive detail")):
            with self.subTest(reply=type(reply).__name__):
                self.send.reset_mock()
                self.notify.reset_mock()
                self.replies(VALID, OK, reply)
                self.assertEqual(refresh_cookie.main(), 1)
                self.assertEqual(self.paths, [ACCOUNT, TASKS, RENEW])
                self.notify.assert_called_once()

    def test_recovery_rechecks_cookie_before_using_password(self):
        self.replies(VALID, OK)
        self.assertEqual(score.main(recover=True), 0)
        self.assertEqual(self.paths, [ACCOUNT, TASKS])
        self.bot.return_value.run.assert_called_once()

    def test_deferred_login_never_reports_success_without_a_handoff(self):
        self.replies(EXPIRED)
        self.assertEqual(score.main(defer_login=True), 1)
        self.bot.assert_not_called()
        self.notify.assert_called_once()

    def test_entry_point_propagates_challenge_exit_code(self):
        self.replies(EXPIRED, CHALLENGE)
        with self.assertRaises(SystemExit) as result:
            runpy.run_path(refresh_cookie.__file__, run_name="__main__")
        self.assertEqual(result.exception.code, 1)

    def test_cli_daily_recovery_scores_with_new_cookie_and_redacts_debug_output(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        os.environ.update(WAIT_TIME_MIN="0", WAIT_TIME_MAX="0", NCMP_STATE_DIR=folder.name)
        work = {"name": "demo", "id": 13, "authorName": "demo"}
        daily = {
            "id": 23,
            "count": 1,
            "completedCount": 0,
            "works": [{"completed": False, "work": work}],
            "dailyTaskScoreLimit": {"dailyMaxExtendEvaluateScore": 0},
        }
        done = {**daily, "completedCount": 1, "works": [{"completed": True, "work": work}]}
        home = {"period": 2, "week": 2}
        self.replies(
            EXPIRED,
            response(OK, cookies=ROTATED),
            VALID,
            OK,
            self.public_key,
            response({}, 204),
            response({}, 204),
            {"code": 200, "data": daily},
            {"code": 200, "data": {**home, "integral": {"currentWeekIntegral": 0}}},
            {"code": 200, "data": {"evaluateRes": True}, "debug": "private-redirect"},
            {"code": 200, "data": done},
            {"code": 200, "data": {**home, "integral": {"currentWeekIntegral": 8}}},
            {"code": 200, "data": {}},
        )
        with patch.object(sys, "argv", ["main.py", "--recover"]):
            with self.assertLogs(level="DEBUG") as logs, self.assertRaises(SystemExit) as result:
                runpy.run_path(score.__file__, run_name="__main__")
        self.assertEqual(result.exception.code, 0)
        self.assertEqual(self.paths.count(LOGIN), 1)
        post, = (call.args[0] for call in self.send.call_args_list if "/work/evaluate?" in call.args[0].url)
        self.assertIn("/work/evaluate?", post.url)
        self.assertIn(ROTATED["__csrf"], post.url)
        self.assertIn(ROTATED["MUSIC_U"], post.headers["Cookie"])
        self.assertNotIn("Authorization", post.headers)
        self.assert_private(logs)

    def test_unexpected_exception_is_sanitized_and_fails(self):
        self.replies(RuntimeError("private-github-token"))
        with self.assertLogs(level="DEBUG") as logs:
            self.assertEqual(refresh_cookie.main(), 1)
        self.assert_private(logs)
        self.assertNotIn("initial-music-cookie", repr(CookiePair("initial-music-cookie", "csrf")))


if __name__ == "__main__":
    unittest.main()
