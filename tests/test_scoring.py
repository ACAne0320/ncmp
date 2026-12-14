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
from src.core.experiment import TRIAL_TAG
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
        self.payloads = []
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
            self.payloads.append(params)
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

    def test_default_empty_and_explicit_three_are_fixed_even_for_latin_names(self):
        for setting in (None, "", "3"):
            with self.subTest(score=setting), tempfile.TemporaryDirectory() as folder, \
                    patch.dict(os.environ, NCMP_STATE_DIR=folder, SCORE_AB_TEST="true"):
                if setting is not None:
                    os.environ["SCORE"] = setting
                for item in self.service.base + self.service.extra:
                    item.update(completed=False, score=0)
                self.service.extra_count = 0
                self.service.base[0]["work"].update(name="样例", authorName="Demo")
                self.service.base[1]["work"].update(name="测试", authorName="甲")
                self.execute()
                self.assertEqual({p["score"] for p in self.service.payloads}, {"3"})
                day = next(iter(load_state(progress_path().read_bytes())["days"].values()))
                self.assertEqual({len(r) for r in day["ratings"].values()}, {2})

    def test_five_star_opt_in_midday_does_not_relabel_old_scores(self):
        self.execute()
        os.environ.update(SCORE_FIVE_TEST="true", FULL_EXTRA_TASKS="true")
        self.execute()
        day = next(iter(load_state(progress_path().read_bytes())["days"].values()))
        values = list(day["ratings"].values())
        self.assertEqual(sum(len(r) == 2 for r in values), 12)
        enrolled = [r for r in values if len(r) == 3]
        self.assertEqual(len(enrolled), 8)
        self.assertCountEqual([r[0] for r in enrolled[:5]], range(1, 6))
        self.assertEqual(len(self.service.writes), 20)

    def test_trial_assigns_one_daily_and_three_extra_per_star_regardless_of_language(self):
        os.environ.update(SCORE_FIVE_TEST="true", FULL_EXTRA_TASKS="true", SCORE="4")
        self.service.limit = 25
        self.service.extra += [row(i) for i in range(320, 330)]
        for rows in (self.service.base, self.service.extra):
            rows[0]["work"].update(name="测试", authorName="甲")
            rows[1]["work"].update(name="测试", authorName="Demo")
        public = self.execute() + self.execute()
        self.assertNotIn("Demo", public)
        self.assertEqual(len(set(self.service.writes)), 20)
        self.assertEqual(len(self.service.writes), 20)
        self.assertEqual(self.service.points, 73)
        for post in self.service.payloads:
            self.assertEqual(post["tags"], post["score"] + "-A-1")
            self.assertNotIn("trial", post)
        with Progress.open(self.service.user) as progress:
            ratings = progress.day["ratings"]
            for extra, rows in ((False, self.service.base), (True, self.service.extra[:15])):
                entries = [ratings[progress.ref(row["work"])] for row in rows]
                for i in range(0, len(entries), 5):
                    self.assertCountEqual(entries[i:i + 5], [[s, extra, TRIAL_TAG] for s in range(1, 6)])

    def test_trial_rejection_and_retry_do_not_advance_the_block(self):
        os.environ.update(SCORE_FIVE_TEST="true", FULL_EXTRA_TASKS="true")
        self.service.extra.append(row(315))

        def reject_once(wid, extra):
            if wid == 300:
                return {"code": 405, "message": "资源状态异常"}
            if wid == 301 and self.service.writes.count(301) == 1:
                return {"code": 405, "message": "频繁"}

        self.service.intercept = reject_once
        self.execute()
        scores = [p["score"] for p in self.service.payloads if "extraResource" in p]
        self.assertEqual(len(set(scores[:3])), 1)
        self.assertCountEqual(scores[2:], "12345" * 3)
        self.assertEqual(self.service.extra_count, 15)

    def test_trial_timeout_preserves_assignment_after_restart_with_switch_off(self):
        os.environ.update(SCORE_FIVE_TEST="true", FULL_EXTRA_TASKS="true")

        def interrupted(wid, extra):
            if wid == 300:
                score = int(self.service.payloads[-1]["score"])
                self.service.extra[0].update(completed=True, score=score)
                self.service.extra_count += 1
                self.service.points += 1
                raise requests.Timeout()

        self.service.intercept = interrupted
        self.execute(1)
        with Progress.open(self.service.user) as progress:
            ref, score, extra, tag = progress.day["pending"]
            self.assertEqual((extra, tag), (True, TRIAL_TAG))
        os.environ["SCORE_FIVE_TEST"] = "false"
        self.execute()
        with Progress.open(self.service.user) as progress:
            self.assertEqual(progress.day["ratings"][ref], [score, True, TRIAL_TAG])
            self.assertEqual(sum(len(r) == 3 for r in progress.day["ratings"].values()), 6)
        self.assertEqual(self.service.writes.count(300), 1)
        self.assertEqual({p["score"] for p in self.service.payloads[6:]}, {"3"})

    def test_trial_rejects_invalid_switch_or_too_many_base_slots_before_writing(self):
        os.environ["SCORE_FIVE_TEST"] = "typo"
        self.execute(1)
        os.environ["SCORE_FIVE_TEST"] = "true"
        self.assertIn("FULL_EXTRA_TASKS", self.execute(1))
        os.environ["FULL_EXTRA_TASKS"] = "true"
        self.service.base.append(row(105))
        self.execute(1)
        self.assertFalse(self.service.listen)
        self.assertFalse(self.service.writes)

    def test_trial_respects_manual_acceptances_and_a_reduced_platform_limit(self):
        os.environ.update(SCORE_FIVE_TEST="true", FULL_EXTRA_TASKS="true")
        self.service.limit = 9
        self.service.base[0].update(completed=True, score=1)
        self.service.extra[0].update(completed=True, score=5)
        self.service.extra_count = 1
        self.execute()
        self.execute()
        self.assertEqual(self.service.writes, list(range(101, 105)) + list(range(301, 309)))
        with Progress.open(self.service.user) as progress:
            self.assertEqual(len(progress.day["ratings"]), 12)
            self.assertEqual(progress.day["extra"], 9)
            self.assertNotIn(progress.ref({"id": 100}), progress.day["ratings"])
            self.assertNotIn(progress.ref({"id": 300}), progress.day["ratings"])

    def test_trial_reissued_works_are_not_rated_again_within_the_same_week(self):
        os.environ.update(SCORE_FIVE_TEST="true", FULL_EXTRA_TASKS="true")
        with patch("src.core.progress.today", return_value=date(2026, 1, 5)):
            self.execute()
        self.service.extra_count = 0
        self.service.base = [row(i) for i in range(600, 604)] + [row(300)]
        self.service.extra = [row(100), row(301)] + [row(i) for i in range(700, 715)]
        with patch("src.core.progress.today", return_value=date(2026, 1, 6)):
            self.assertIn("未重复提交", self.execute(1))
            self.assertEqual(len(self.service.writes), 20)
            self.service.base[-1] = row(604)
            self.execute()
        self.assertEqual(len(self.service.listen), 30)
        self.assertEqual(len(set(self.service.writes)), 40)
        self.assertEqual(self.service.writes[-15:], list(range(700, 715)))
        os.environ["SCORE_FIVE_TEST"] = "false"
        self.service.base = [row(601)] + [row(800 + i) for i in range(4)]
        with patch("src.core.progress.today", return_value=date(2026, 1, 7)):
            self.assertIn("未重复提交", self.execute(1))
        self.assertEqual(len(self.service.writes), 40)

    def test_trial_week_settles_once_after_opt_out_with_an_untracked_manual_hit(self):
        os.environ.update(SCORE_FIVE_TEST="true", FULL_EXTRA_TASKS="true", WEEKLY_REPORT="true")
        self.service.home_week = 1
        hits = [{"work": {"id": 9999}, "score": 5, "avgScore": 4.8}]
        for day in range(7):
            start = 1000 + day * 100
            self.service.base = [row(start + j) for j in range(5)]
            self.service.extra = [row(start + 10 + j) for j in range(15)]
            self.service.extra_count = 0
            with patch("src.core.progress.today", return_value=date(2026, 1, 5 + day)):
                self.execute()
            for tasks, expected in ((self.service.base, 1), (self.service.extra, 3)):
                self.assertCountEqual([item["score"] for item in tasks], list(range(1, 6)) * expected)
            # Synthetic outcomes make 5 stars win. A separate hand-rated work must not be counted.
            for item in self.service.base + self.service.extra:
                if item["score"] == 5 or (item["score"] == 1 and item in self.service.base):
                    hits.append({"work": item["work"], "score": item["score"], "avgScore": item["score"]})
        self.notify.assert_not_called()
        self.assertEqual(len(set(self.service.writes)), 140)
        os.environ["SCORE_FIVE_TEST"] = "false"
        self.service.home_week = 2
        self.service.points = self.service.extra_count = 0
        self.service.base = [row(2000 + i) for i in range(5)]
        self.service.extra = [row(2010 + i) for i in range(15)]
        self.service.week_report = {"period": 51, "week": 1, "accurateWorks": hits, "evaluation": {
            "evaluateCount": 141, "accurateCount": 36, "basicIntegral": 161, "accuracyIntegral": 108}}
        with patch("src.core.progress.today", return_value=date(2026, 1, 12)):
            public = self.execute() + self.execute()
        self.assertEqual(len(self.service.writes), 160)
        self.notify.assert_called_once()
        email = self.notify.call_args.args[1]
        for line in ("精准判断 36/141", "5 星 28/28", "7/28", "当前命中率最高"):
            self.assertIn(line, email)
            self.assertNotIn(line, public)
        state = load_state(progress_path().read_bytes())
        report = state["weeks"]["51-1"]
        self.assertNotIn("groups", report)
        self.assertEqual(report["trial"]["daily"], {s: [7 if s in "15" else 0, 7] for s in "12345"})
        self.assertEqual(report["trial"]["extra"], {s: [21 if s == "5" else 0, 21] for s in "12345"})
        self.assertEqual(set(tuple(r) for r in state["days"]["2026-01-12"]["ratings"].values()),
                         {(3, False), (3, True)})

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
                       {"ratings": {"a" * 32: [2, False, 4]}}, {"ratings": {"a" * 32: [3, False, "4"]}},
                       {"pending": ["b" * 32, 3, True, True]}, {"pending": ["b" * 32, 4, False, 3]},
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
        for strategy, expected in [(1, ("1", "2")), (2, ("2", "3")), (3, ("3", "3")), (4, ("4", "4"))]:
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
                         {"work": self.service.base[1]["work"], "score": 3.0, "avgScore": 3.2},
                         {"work": self.service.extra[0]["work"], "score": 3.0, "avgScore": 3.1}])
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
        for line in ("精准判断 21/84", "基础 14/35", "额外 7/49", "3星 21/84"):
            self.assertIn(line, email)
            self.assertNotIn(line, public)
        report = json.loads(progress_path().read_text())["weeks"]["51-1"]
        self.assertEqual(report["tracked"], 84)
        self.assertTrue(report["notified"])
        self.assertEqual(report["replay"], {s: [21, 84] if s == "3" else [0, 21] for s in "12345"})
        self.assertEqual(len(self.service.writes), 8 * 12)
