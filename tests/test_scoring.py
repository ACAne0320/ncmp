"""Offline HTTP-level regression tests for the complete scoring entry point."""

import json
import os
import tempfile
import unittest
from datetime import date
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import requests

import main
from src.core.errors import TaskError
from src.core.progress import Progress, legacy_ref, load_state, progress_path, today
from src.core.signer import Signer
from tests.test_refresh_cookie import response


def row(number, *, done=False):
    return {"work": {"id": number, "resourceId": 1000 + number,
                     "name": "private-track", "authorName": "private-artist"},
            "completed": done, "score": 4 if done else 0}


class Partner:
    """The extra list is a replaceable window, not the day's transaction history."""

    def __init__(self):
        self.base = [row(100 + i) for i in range(5)]
        self.extra = [row(300 + i) for i in range(15)]
        self.points = 50
        self.limit = 15
        self.extra_count = 0
        self.calls = []
        self.writes = []
        self.listen = []
        self.listen_timeout = False
        self.intercept = lambda n, extra: None
        self.hide_points = False
        self.home_week = 2
        self.week_report = None
        self.user = 76281
        self.task_id = 91
        self.invalid_daily = None

    def send(self, req, **kw):
        assert kw.get("timeout") and "Authorization" not in req.headers
        path = urlsplit(req.url).path
        self.calls.append(path)
        if path.endswith("/nuser/account/get"):
            return response({"code": 200, "profile": {"userId": self.user}})
        if path.endswith("/daily/task/get"):
            if self.invalid_daily is not None:
                return response(self.invalid_daily)
            data = {"id": self.task_id, "count": len(self.base), "works": self.base,
                    "completedCount": sum(r["completed"] for r in self.base), "integral": 8,
                    "dailyTaskScoreLimit": {"dailyMaxExtendEvaluateScore": self.limit,
                                            "dailyExtendEvaluateScore": 1, "dailyBasicTaskScore": 8}}
        elif path.endswith("/home/get"):
            data = {"period": 51, "week": self.home_week,
                    "integral": {"currentWeekIntegral": 50 if self.hide_points else self.points}}
        elif path.endswith("/extra/wait/evaluate/work/list"):
            data = self.extra
        elif path.endswith("/interact/report"):
            self.listen.append(req.body)
            if self.listen_timeout:
                raise requests.Timeout("private-interaction-timeout")
            return response({"code": 200})
        elif path.endswith("/work/evaluate"):
            params = json.loads(req.body)
            wid = params["workId"]
            is_extra = params.get("extraResource") == "true"
            self.writes.append(wid)
            replacement = self.intercept(wid, is_extra)
            if replacement is not None:
                return response(replacement)
            tasks = self.extra if is_extra else self.base
            item = next(x for x in tasks if x["work"]["id"] == wid)
            assert not item["completed"]
            item.update(completed=True, score=int(params["score"]))
            if is_extra:
                self.extra_count += 1
                self.points += 1
            elif all(r["completed"] for r in self.base):
                self.points += 8
            data = {"evaluateRes": True, "todayExtendEvaNum": self.extra_count,
                    "curScore": 1 if is_extra else None}
        elif path.endswith("/latest/settle/period/get"):
            data = {"sectionPeriod": "MMD-1617552000000-51-1"}
        elif path.endswith("/week/result/get"):
            data = self.week_report or {"period": 51, "week": 1, "evaluation": {
                "evaluateCount": 12, "accurateCount": 2, "basicIntegral": 15, "accuracyIntegral": 4}}
        else:
            raise AssertionError(path)
        return response({"code": 200, "data": data})


class ScoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.start(patch.dict(os.environ, {"NCMP_STATE_DIR": folder.name, "WAIT_TIME_MIN": "0",
                                         "WAIT_TIME_MAX": "0", "GITHUB_ACTIONS": "true",
                                         "FULL_EXTRA_TASKS": "false",
                                         "MUSIC_U": "private-session", "CSRF": "private-csrf"}, clear=True))
        self.service = Partner()
        self.start(patch("requests.adapters.HTTPAdapter.send", side_effect=self.service.send))
        self.start(patch("src.core.signer.encode", side_effect=lambda data: json.dumps(data)))
        self.notify = self.start(patch.object(main.NotificationService, "send_notification"))

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def execute(self, expected=0):
        with self.assertLogs(level="DEBUG") as logs:
            actual = main.main()
        self.assertEqual(actual, expected, logs.output)
        public = "\n".join(logs.output)
        self.assertNotIn("private-", public + str(self.notify.call_args_list))
        if expected:
            self.assertNotIn("评分执行成功", public)
        return public

    def test_whole_day_and_replacement_list_on_repeated_run(self):
        public = self.execute()
        self.assertEqual(self.service.points, 65)
        self.assertEqual(len(self.service.writes), 12)
        self.assertEqual(len(self.service.listen), 7)
        self.assertEqual(sum(p.endswith("/daily/task/get") for p in self.service.calls), 2)
        self.assertNotIn("精准判断", public)
        saved = progress_path().read_text()
        self.assertFalse(any(word in saved for word in ["private-", "authorName", "workId", "userId"]))
        self.assertEqual(progress_path().stat().st_mode & 0o777, 0o600)
        self.service.extra = [row(700 + i, done=i == 0) for i in range(15)]
        self.service.points += 1
        self.execute()
        self.assertEqual(len(self.service.writes), 12)
        self.assertEqual(sum(p.endswith("/week/result/get") for p in self.service.calls), 1)

    def test_full_option_honors_explicit_server_limit_and_manual_completions(self):
        os.environ["FULL_EXTRA_TASKS"] = "true"
        self.service.extra[0]["completed"] = True
        self.service.extra_count = 1
        self.service.limit = 9
        self.execute()
        self.assertEqual(self.service.writes[5:], list(range(301, 309)))

    def test_missing_or_empty_setting_targets_the_scoring_limit_without_repeating(self):
        del os.environ["FULL_EXTRA_TASKS"]
        self.execute()
        self.assertEqual(len(self.service.writes), 20)
        self.assertEqual(self.service.points, 50 + 23)
        os.environ["FULL_EXTRA_TASKS"] = ""
        self.service.extra = [row(700 + i) for i in range(15)]
        self.execute()
        self.assertEqual(len(self.service.writes), 20)
        self.assertEqual(len(self.service.listen), 15)

    def test_switch_from_explicit_seven_to_default_resumes_only_the_difference(self):
        self.execute()
        self.assertEqual(self.service.extra_count, 7)
        self.service.extra = [row(700 + i) for i in range(15)]
        os.environ["FULL_EXTRA_TASKS"] = ""
        self.execute()
        self.assertEqual(self.service.extra_count, 15)
        self.assertEqual(self.service.writes[12:], list(range(700, 708)))

    def test_local_config_defaults_to_full_and_preserves_explicit_opt_out(self):
        with patch.dict(os.environ, {}, clear=True), patch("os.path.exists", return_value=True):
            for setting, expected in (({}, True), ({"full_extra_tasks": False}, False)):
                data = {"Cookie_MUSIC_U": "placeholder", "Cookie___csrf": "placeholder", **setting}
                with patch("builtins.open", unittest.mock.mock_open(read_data=json.dumps(data))):
                    self.assertIs(main.Config().get("full_extra_tasks"), expected)

    def test_reported_cumulative_count_takes_priority_when_list_is_incomplete(self):
        self.service.extra_count = 5
        self.execute()
        self.assertEqual(self.service.writes[5:], [300, 301])

    def test_skips_do_not_consume_quota(self):
        self.service.intercept = lambda wid, _: {"code": 405, "message": "资源状态异常"} if wid == 300 else None
        self.execute()
        self.assertEqual(self.service.extra_count, 7)
        self.assertEqual(self.service.writes[-1], 307)

    def test_all_skipped_fail_even_with_a_normal_transport_response(self):
        self.service.intercept = lambda _, extra: {"code": 405, "message": "资源状态异常"} if extra else None
        self.execute(1)
        self.assertEqual(self.service.extra_count, 0)
        self.assertEqual(len(self.service.listen), 15)
        self.notify.assert_called_once()
        self.execute(1)
        self.assertEqual(len(self.service.listen), 15)

    def test_uncertain_interaction_is_not_repeated_after_restart(self):
        self.service.listen_timeout = True
        self.execute(1)
        self.assertEqual(len(self.service.writes), 5)
        self.service.listen_timeout = False
        self.execute()
        listened = [json.loads(data)["workId"] for data in self.service.listen]
        self.assertEqual(listened, list(range(300, 308)))
        self.assertEqual(self.service.writes[5:], list(range(301, 308)))

    def test_partial_base_cannot_be_silently_replaced(self):
        self.service.intercept = lambda wid, _: {"code": 405, "message": "资源状态异常"} if wid == 101 else None
        self.execute(1)
        self.service.base = [row(400 + i) for i in range(5)]
        self.execute(1)
        self.assertEqual(self.service.writes, [100, 101])

    def test_evaluate_false_and_too_few_tasks_cannot_pass(self):
        self.service.extra = [row(300), row(301)]
        self.service.intercept = lambda wid, _: {"code": 200, "data": {"evaluateRes": False}} if wid == 301 else None
        self.execute(1)
        self.assertEqual(self.service.extra_count, 1)
        self.service.extra = [row(i) for i in range(500, 515)]
        self.execute()
        self.assertEqual(self.service.extra_count, 7)
        self.assertEqual(len(self.service.writes[7:]), 6)

    def test_rejection_of_all_extras_is_not_success(self):
        self.service.intercept = lambda _, extra: {"code": 400, "msg": "private-error"} if extra else None
        self.execute(1)
        self.assertEqual(self.service.writes[5:], [300])

    def test_unconfirmed_base_skips_extras(self):
        self.service.intercept = lambda *_: {"code": 200, "data": {"evaluateRes": True}}
        self.execute(1)
        self.assertEqual(len(self.service.writes), 5)
        self.assertFalse(self.service.listen)
        self.execute(1)
        self.assertEqual(len(self.service.writes), 5)

    def test_lost_reply_blocks_replay_even_when_extra_list_changes(self):
        def interrupted(wid, extra):
            if extra:
                raise requests.Timeout("private-response")
        self.service.intercept = interrupted
        self.execute(1)
        self.service.intercept = lambda *_: None
        self.service.extra = [row(500 + i) for i in range(15)]
        self.execute(1)
        self.assertEqual(self.service.writes[5:], [300])
        self.assertEqual(len(self.service.listen), 1)

    def test_missing_receipt_is_not_success(self):
        self.service.intercept = lambda *_: {"code": 200}
        self.execute(1)
        self.execute(1)
        self.assertEqual(self.service.writes, [100])

    def test_lost_final_base_reply_requires_credit_before_resuming(self):
        def lost(wid, extra):
            if wid == 104:
                self.service.base[-1].update(completed=True, score=4)
                raise requests.Timeout("private-lost")
        self.service.intercept = lost
        self.execute(1)
        self.execute(1)
        self.assertEqual(len(self.service.writes), 5)
        self.service.points += 8
        self.execute()
        self.assertEqual(self.service.writes, list(range(100, 105)) + list(range(300, 307)))

    def test_lost_extra_reply_requires_balance_and_matching_row_exactly_once(self):
        def lost(wid, extra):
            if wid == 301:
                self.service.extra[1].update(completed=True, score=4)
                self.service.extra_count += 1
                raise requests.Timeout("private-lost")
        self.service.intercept = lost
        self.execute(1)
        self.execute(1)
        self.assertEqual(self.service.writes[5:], [300, 301])
        self.service.points += 1
        old = self.service.extra
        self.service.extra = [row(401)]
        self.execute(1)
        self.service.extra = old
        self.execute()
        self.assertEqual(self.service.writes[5:], list(range(300, 307)))
        self.assertEqual(self.service.points, 65)

    def test_invalid_write_reply_stays_pending(self):
        for payload in ({}, {"code": "bad"}, {"code": 502}, {"code": 200, "data": {"evaluateRes": 1}}):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as folder, \
                    patch.dict(os.environ, NCMP_STATE_DIR=folder):
                self.service.writes.clear()
                self.service.intercept = lambda *_: payload
                self.execute(1)
                self.execute(1)
                self.assertEqual(self.service.writes, [100])

    def test_base_reset_or_task_change_on_same_day_cannot_start_again(self):
        self.execute()
        self.service.task_id += 1
        self.execute(1)
        self.service.task_id -= 1
        self.service.base = [row(500 + i) for i in range(5)]
        self.execute(1)
        self.assertEqual(len(self.service.writes), 12)

    def test_damaged_day_cannot_lower_count_or_clear_pending(self):
        self.execute()
        state = json.loads(progress_path().read_text())
        day = next(iter(state["days"].values()))
        for change in ({"extra": 0}, {"extra": True}, {"pending": []},
                       {"observed": ["plain-song-id"]}, {"ratings": {"bad": [9, False]}}):
            with self.subTest(fields=list(change)):
                broken = {**state, "days": {next(iter(state["days"])): {**day, **change}}}
                progress_path().write_text(json.dumps(broken))
                self.assertIn("进度文件已损坏", self.execute(1))
        self.assertEqual(len(self.service.writes), 12)

    def test_rate_limit_has_one_retry_and_challenge_none(self):
        self.service.intercept = lambda *_: {"code": 405, "message": "频繁 private-message"}
        self.execute(1)
        self.assertEqual(self.service.writes, [100, 100])
        self.service.intercept = lambda *_: {"code": 8821, "message": "频繁 private-message"}
        self.assertIn("8821", self.execute(1))
        self.assertEqual(self.service.writes, [100, 100, 100])

    def test_missing_points_stop_without_blind_resubmission(self):
        self.service.intercept = lambda _, extra: {"code": 200, "data": {
            "evaluateRes": True, "curScore": 0, "todayExtendEvaNum": 1}} if extra else None
        self.execute(1)
        self.assertEqual(self.service.writes[5:], [300])
        self.execute(1)
        self.assertEqual(self.service.writes[5:], [300])

    def test_balance_lag_is_checked_again_without_duplicate_posts(self):
        self.service.hide_points = True
        self.execute(1)
        self.execute(1)
        self.service.hide_points = False
        self.execute()
        self.assertEqual(len(self.service.writes), 12)

    def test_already_completed_base_without_history_cannot_authorize_more_extras(self):
        self.service.base = [row(i, done=True) for i in range(5)]
        self.execute(1)
        self.assertFalse(self.service.writes)

    def legacy_day(self):
        os.environ["FULL_EXTRA_TASKS"] = ""
        self.service.base = [row(i + 100, done=True) for i in range(5)]
        self.service.extra_count = 3
        self.service.limit = 9
        self.service.extra[1].update(completed=True, score=5)
        for item in self.service.base + self.service.extra:
            item["work"]["name"] += str(item["work"]["id"])
        salt = bytes(range(16))
        initial = {
            "version": "legacy-day", "date": today().isoformat(), "salt": salt.hex(),
            "week": "51-2", "rules": [8, 1, 9], "expected": self.service.points,
            "base": [legacy_ref(salt, r["work"], r["score"]) for r in self.service.base],
            "prior": [legacy_ref(salt, r["work"]) for r in self.service.extra[:3]],
        }
        progress_path().write_text(json.dumps(initial))
        return initial

    def test_verified_legacy_day_binds_account_and_fills_only_remaining_slots(self):
        self.legacy_day()
        self.service.base.reverse()
        self.service.base[0]["score"] = 4.0
        self.service.extra[0]["work"]["id"] = 98765  # redisplayed under another ID
        first = self.execute()
        later = self.execute()
        self.assertIn("全部剩余额度", first)
        self.assertNotIn("全部剩余额度", later)
        self.assertEqual(self.service.writes, list(range(303, 309)))
        self.assertEqual(self.service.extra_count, 9)
        self.assertEqual(self.service.points, 56)
        saved = progress_path().read_text()
        self.assertNotIn("private-", saved)
        self.assertEqual(load_state(saved)["version"], 1)
        self.service.user += 1
        self.execute(1)
        self.assertEqual(len(self.service.writes), 6)

    def test_mismatched_or_unverifiable_legacy_import_never_adds_a_rating(self):
        initial = self.legacy_day()
        for change in ({"week": "50-2"}, {"expected": 49}, {"rules": [8, 1, 8]},
                       {"date": "2000-01-01"}, {"date": "2099-01-01"},
                       {"prior": initial["prior"] * 2}, {"base": ["0" * 32]}, {"prior": 3}):
            with self.subTest(fields=list(change)):
                progress_path().write_text(json.dumps({**initial, **change}))
                self.execute(1)
        for field, value in (("score", None), ("score", 3), ("completed", False)):
            self.service.base[0].update(completed=True, score=4)
            self.service.base[0][field] = value
            progress_path().write_text(json.dumps(initial))
            self.execute(1)
        self.service.base[0].update(completed=True, score=4)
        self.service.extra[6].update(completed=True, score=4)
        self.execute(1)
        self.assertFalse(self.service.listen)
        self.assertFalse(self.service.writes)

    def test_bad_or_empty_daily_tasks_never_produce_a_false_success(self):
        for data in ({}, {"count": 0, "completedCount": 0, "id": 1},
                     {"count": 1, "completedCount": 1}, {"count": 1, "completedCount": 0, "id": 2}):
            with self.subTest(data=data):
                self.service.invalid_daily = {"code": 200, "data": data}
                self.execute(1)
        self.assertFalse(self.service.writes)

    def test_invalid_extra_list_and_duplicate_ids_fail_closed(self):
        self.service.extra = [row(1001), row(1001)]
        self.execute(1)
        self.assertFalse(self.service.listen)

    def test_corrupt_state_and_different_account_cannot_resume(self):
        self.execute()
        self.service.user += 1
        self.execute(1)
        progress_path().write_text("{}")
        self.execute(1)
        self.assertEqual(len(self.service.writes), 12)

    def test_crossing_midnight_stops_before_post_and_prevents_overlapping_jobs(self):
        with Progress.open(5):
            with self.assertRaises(TaskError), Progress.open(5):
                pass
        with patch("src.core.progress.today", side_effect=[
                date(2026, 1, 1), date(2026, 1, 1), date(2026, 1, 2)]):
            self.execute(1)
        self.assertFalse(self.service.writes)

    def test_original_strategy_ranges(self):
        config = Mock()
        signer = Signer(None, "", None, config)
        for strategy, expected in [(1, ("1", "2")), (2, ("2", "3")), (3, ("3", "4")), (4, ("4", "4"))]:
            config.get.return_value = strategy
            values = tuple(signer._get_score_and_tag({"name": t, "authorName": "甲"})[0]
                           for t in ("测试", "测试A"))
            self.assertEqual(values, expected)

    def test_new_day_resets_quota_and_older_details_expire_without_losing_week(self):
        for number in (1, 2, 15):
            self.service.base = [row(100 + i) for i in range(5)]
            self.service.extra = [row(300 + i) for i in range(15)]
            self.service.extra_count = 0
            with patch("src.core.progress.today", return_value=date(2026, 1, number)):
                self.execute()
        self.assertEqual(len(self.service.writes), 36)
        data = json.loads(progress_path().read_text())
        self.assertEqual(list(data["days"]), ["2026-01-02", "2026-01-15"])
        self.assertEqual(list(data["weeks"]), ["51-1"])
        self.assertNotIn("attempted", data["days"]["2026-01-02"])

    def test_seven_daily_runs_settle_next_monday_with_one_private_weekly_email(self):
        os.environ["WEEKLY_REPORT"] = "true"
        self.service.home_week = 1
        hits = []
        for i in range(7):
            start = i * 100 + 1000
            self.service.base = [row(start + j) for j in range(5)]
            self.service.extra = [row(start + 10 + j) for j in range(15)]
            self.service.extra_count = 0
            first = self.service.base[0]["work"]
            first.update(name="测试", authorName="甲")
            hits.extend([{"work": first, "score": 3.0, "avgScore": 2.9},
                         {"work": self.service.base[1]["work"], "score": 4.0, "avgScore": 4.2},
                         {"work": self.service.extra[0]["work"], "score": 4.0, "avgScore": 4.1}])
            with patch("src.core.progress.today", return_value=date(2026, 1, i + 5)):
                self.execute()
        self.notify.assert_not_called()
        self.service.home_week = 2
        self.service.points = 0
        self.service.extra_count = 0
        self.service.base = [row(2000 + i) for i in range(5)]
        self.service.extra = [row(2010 + i) for i in range(15)]
        self.service.week_report = {"period": 51, "week": 1, "accurateWorks": hits, "evaluation": {
            "evaluateCount": 84, "accurateCount": 21, "basicIntegral": 105, "accuracyIntegral": 42}}
        with patch("src.core.progress.today", return_value=date(2026, 1, 12)):
            public = self.execute() + self.execute()
        self.notify.assert_called_once()
        email = self.notify.call_args.args[1]
        for line in ("精准判断 21/84", "基础 14/35", "额外 7/49", "3星 7/7", "4星 14/77"):
            self.assertIn(line, email)
            self.assertNotIn(line, public)
        report = json.loads(progress_path().read_text())["weeks"]["51-1"]
        self.assertEqual(report["tracked"], 84)
        self.assertTrue(report["notified"])
        self.assertEqual(report["replay"], {"3": [7, 21], "4": [14, 84]})
        self.assertEqual(len(self.service.writes), 8 * 12)
