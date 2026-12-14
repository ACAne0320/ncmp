"""Weekly settlement, cross-period matching and offline-only evaluation."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call, patch

import evaluate
from src.core.errors import TaskError
from src.core.evaluation import aggregate, format_results, read_csv, valid_report
from src.core.progress import Progress
from src.core.settlement import format_week, update_weekly, weekly_summary


def stats(count=5, hits=2):
    return {"evaluateCount": count, "accurateCount": hits, "basicIntegral": 8,
            "accuracyIntegral": 2 * hits, "accurateRate": 0}


def work(key, score, mean):
    return {"work": {"id": key, "name": "never-persist-this-title"}, "score": score,
            "avgScore": mean, "accuracyIntegral": 0}


class SettlementTests(unittest.TestCase):
    def setUp(self):
        self.progress = Progress(None, 7, None)
        self.progress.save = Mock()
        self.progress.days["day"] = {"week": "9-4", "ratings": {
            self.progress.ref({"id": i}): [star, i > 2]
            for i, star in enumerate((3, 4, 4, 3, 4), 1)
        }}
        self.progress.days["other"] = {"week": "10-1", "ratings": {"ignored": [1, True]}}
        self.section = "MMD-1234567890123-9-4"
        self.report = {
            "period": 9, "week": 4, "evaluation": stats(), "sectionPeriod": self.section,
            "accurateWorks": [work(1, 3.0, 3.1), work(3, 4.0, 3.5)],
            "top3": [work(1, 0, 3.1), work(2, 0, 3.2), work(7, 0, 3.9)],
        }
        self.reader = Mock()
        self.reader.read.side_effect = [{"sectionPeriod": self.section}, self.report]
        self.logger = Mock()
        self.notify = Mock()
        self.config = {"weekly_report": True}

    def summarize(self):
        return weekly_summary(self.progress, "9-4", self.report)

    def update(self):
        update_weekly(self.reader, self.progress, "10-1", self.logger, self.config, self.notify)

    def test_linked_groups_and_selected_means_do_not_double_count_or_resolve_ties(self):
        result = self.summarize()
        self.assertEqual(result["accuracyIntegral"], 4)
        self.assertEqual(result["groups"], {"3": [1, 2], "4": [1, 3], "daily": [1, 2], "extra": [1, 3]})
        self.assertEqual(result["replay"], {"1": [0, 3], "2": [0, 3], "3": [2, 3], "4": [1, 4], "5": [0, 3]})
        self.assertTrue(valid_report(result))
        self.assertNotIn("never-persist", json.dumps(result) + format_week("9-4", result))
        self.assertNotIn("avgScore", json.dumps(result))
        self.report["top3"].append(work(2, 0, 3.9))
        self.assertEqual(self.summarize()["replay"]["3"], [1, 2])

    def test_unmatched_hits_manual_activity_or_repeated_works_only_allow_overall_counts(self):
        for hits in (None, [], [work(1, 3, 3.1)] * 2, [work(1, 3, 3.1), work(8, 4, 4.1)],
                     [work(1, 4, 3.1), work(3, 4, 4.1)], [None, {}]):
            with self.subTest(hits=hits):
                self.report["accurateWorks"] = hits
                self.assertNotIn("groups", self.summarize())
        self.report["accurateWorks"] = [work(1, 3, 3.1), work(3, 4, 4.1)]
        self.report["evaluation"] = stats(6, 2)
        partial = self.summarize()
        self.assertEqual(partial["tracked"], 5)
        self.assertNotIn("replay", partial)
        self.assertIn("无法完整匹配", format_week("9-4", partial))
        self.progress.days["another"] = {"week": "9-4", "ratings": {self.progress.ref({"id": 1}): [3, False]}}
        self.assertNotIn("groups", self.summarize())

    def test_invalid_counts_are_not_reported_as_zero(self):
        for data in (None, {}, stats(2, 3), stats(-1, 0), stats(2, True), stats(2.0, 1)):
            with self.subTest(data=data), self.assertRaises(TaskError):
                self.report["evaluation"] = data
                self.summarize()

    def test_period_rollover_single_fetch_single_email_private_logs(self):
        with patch.dict(os.environ, GITHUB_ACTIONS="true"):
            self.update()
            self.update()
        self.assertEqual(self.reader.read.call_args_list, [call("latest"), call("week", self.section)])
        self.notify.send_notification.assert_called_once()
        self.assertIn("精准判断 2/5", self.notify.send_notification.call_args.args[1])
        self.assertNotIn("精准判断", str(self.logger.mock_calls))
        self.assertTrue(self.progress.weeks["9-4"]["notified"])

    def test_mail_is_optional_and_failure_can_retry_from_saved_week(self):
        self.config["weekly_report"] = False
        self.update()
        self.notify.send_notification.assert_not_called()
        self.config["weekly_report"] = True
        self.notify.send_notification.side_effect = [False, True]
        with self.assertRaises(TaskError):
            self.update()
        self.assertNotIn("notified", self.progress.weeks["9-4"])
        self.update()
        self.assertTrue(self.progress.weeks["9-4"]["notified"])
        self.assertEqual(self.reader.read.call_count, 2)

    def test_late_settlement_rechecked_and_wrong_period_rejected(self):
        self.reader.read.side_effect = [{}, {"sectionPeriod": self.section[:-1] + "3"},
                                        {"sectionPeriod": self.section}, dict(self.report, period=8)]
        self.update()
        self.update()
        with self.assertRaises(TaskError):
            self.update()
        self.assertFalse(self.progress.weeks)
        self.notify.send_notification.assert_not_called()


class OfflineEvaluationTests(unittest.TestCase):
    header = ("期,周,评定数,精准数,评定基础分,评定质量分,3星精准数,3星评定数,4星精准数,4星评定数,"
              "基础精准数,基础评定数,额外精准数,额外评定数\n")
    first = "5,1,1,1,0,2,1,1,0,0,1,1,0,0\n"
    second = "5,2,9,1,12,2,0,1,1,8,1,5,0,4\n"

    def test_weighted_rates_and_unknowns_across_weeks(self):
        weeks = read_csv(io.StringIO(self.header + self.first + self.second))
        result = aggregate(weeks)
        self.assertEqual(result["accuracy"], 0.2)
        self.assertEqual(result["groups"]["3"], [1, 2])
        self.assertEqual(result["candidates"]["3"],
                         {"hits": 1, "known": 2, "unknown": 8, "lower": 0.1, "upper": 0.9})
        self.assertEqual(result["candidates"]["4"]["unknown"], 2)
        weeks["5-3"] = stats(4, 2)
        partial = aggregate(weeks)
        self.assertEqual(partial["grouped"], 10)
        self.assertEqual(partial["candidates"]["3"]["unknown"], 12)
        self.assertIn("10/14", format_results(partial))

    def test_zero_samples_have_no_estimated_accuracy(self):
        result = aggregate({"12-1": stats(0, 0)})
        self.assertIsNone(result["accuracy"])
        self.assertIsNone(result["candidates"]["4"]["upper"])
        self.assertIn("无样本", format_results(result))

    def test_invalid_or_inconsistent_exports(self):
        for rows in (self.first * 2, self.first.replace("5,1,", "5,5,"),
                     self.first.replace("5,1,1,1", "5,1,1,2"), self.first.replace("1,1,0,0\n", "0,1,0,0\n"),
                     self.first.replace("5,1,1,", "5,1,-1,"), self.first.strip() + ",0"):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                read_csv(io.StringIO(self.header + rows))
        with self.assertRaises(ValueError):
            aggregate({})

    def test_cli_reads_bom_csv_or_local_progress_and_never_connects(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"NCMP_STATE_DIR": folder}, clear=True), \
                patch("requests.sessions.Session.request") as send:
            csv_path = Path(folder) / "weekly.csv"
            csv_path.write_text(self.header + self.first + self.second, encoding="utf-8-sig")
            with Progress.open(12) as progress:
                progress.weeks["5-1"] = dict(stats(), tracked=0)
                del progress.weeks["5-1"]["accurateRate"]
                progress.save()
                path = progress.path
            original = path.read_bytes()
            for args, expected in ((["--csv", str(csv_path)], 0.2), ([], 0.4)):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(evaluate.main(args + ["--json"]), 0)
                self.assertEqual(json.loads(output.getvalue())["accuracy"], expected)
            self.assertEqual(path.read_bytes(), original)
            os.environ["GITHUB_ACTIONS"] = "true"
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                evaluate.main([])
            send.assert_not_called()
