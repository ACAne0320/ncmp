"""Offline regression checks for the opted-in five-star comparison."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from unittest.mock import Mock, mock_open, patch

import evaluate
from src.core.errors import TaskError
from src.core.evaluation import aggregate, format_results, valid_report
from src.core.experiment import (
    ARMS, TRIAL_TAG, combine_trials, empty_trial, leaders, next_arm, overall, valid_slots, valid_trial,
)
from src.core.progress import Progress, load_state, today
from src.core.settlement import format_week, update_weekly, weekly_summary
from src.utils.config import Config
from tests.test_settlement import stats, work


def balanced_trial(days=1):
    trial = empty_trial()
    for arm in ARMS:
        trial["daily"][arm] = [0, days]
        trial["extra"][arm] = [0, 3 * days]
    return trial


def old_trial():
    return {"daily": {"3": [1, 1], "4": [0, 1]}, "extra": {"3": [0, 0], "4": [0, 0]}, "unmatched": 0}


class TrialTests(unittest.TestCase):
    def test_local_opt_in_env_override_and_file_type_validation(self):
        base = {"Cookie_MUSIC_U": "placeholder", "Cookie___csrf": "placeholder"}
        with patch.dict(os.environ, {}, clear=True), patch("os.path.exists", return_value=True):
            for settings, result in (({}, False), ({"score_five_test": True}, True),
                                     ({"score_ab_test": True}, False)):
                payload = json.dumps({**base, **settings})
                with patch("builtins.open", mock_open(read_data=payload)):
                    self.assertEqual(Config().get("score"), 3)
                    self.assertIs(Config().get("score_five_test"), result)
                    with patch.dict(os.environ, SCORE_FIVE_TEST="no" if result else "yes"):
                        self.assertIs(Config().get("score_five_test"), not result)
            with patch("builtins.open", mock_open(read_data=json.dumps({**base, "score_five_test": "false"}))):
                with self.assertRaises(RuntimeError):
                    Config()

    def test_each_date_and_task_has_independent_reproducible_permutations(self):
        salt = bytes(16)
        sequences = set()
        first_star = set()
        for i in range(80):
            day = (date(2026, 1, 1) + timedelta(days=i)).isoformat()
            ratings = {"unrelated": [3, False], "legacy": [4, True, 4]}
            for extra, blocks in ((False, 1), (True, 3)):
                for block in range(blocks):
                    order = []
                    for j in range(5):
                        choice = next_arm(salt, day, ratings, extra)
                        reordered = dict(reversed(list(ratings.items())))
                        self.assertEqual(choice, next_arm(salt, day, reordered, extra))
                        ratings[extra, block, j] = [choice, extra, TRIAL_TAG]
                        order.append(choice)
                        self.assertTrue(valid_slots(ratings.values()))
                    self.assertCountEqual(order, range(1, 6))
                    if not extra:
                        first_star.add(order[0])
                    sequences.add(tuple(order))
                with self.assertRaises(TaskError):
                    next_arm(salt, day, ratings, extra)
        self.assertEqual(first_star, set(range(1, 6)))
        self.assertGreater(len(sequences), 80)
        self.assertEqual({next_arm(bytes([i]) * 16, "2026-01-01", {}, False) for i in range(80)},
                         set(range(1, 6)))

    def test_pending_is_validated_and_overfilled_or_corrupt_slots_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"NCMP_STATE_DIR": tmp}, clear=True):
            with Progress.open(1) as p:
                ratings = {p.ref({"id": n}): [n, False, TRIAL_TAG] for n in range(1, 5)}
                day = {"week": "10-2", "ratings": ratings, "task": p.ref({"id": 22}), "observed": [],
                       "expected": 0, "base_done": False, "extra": 0}
                p.days[today().isoformat()] = day
                ref = p.ref({"id": 5})
                day["pending"] = [ref, 5, False, TRIAL_TAG]
                self.assertEqual(load_state(json.dumps(p.data)), p.data)
                for bad in ([ref, 4, False, TRIAL_TAG], [ref, 0, False, TRIAL_TAG],
                            [ref, 5, False, "wrong"], [ref, True, True, TRIAL_TAG]):
                    day["pending"] = bad
                    with self.subTest(bad=bad), self.assertRaises(TaskError):
                        load_state(json.dumps(p.data))
        self.assertFalse(valid_slots([[n, True, TRIAL_TAG] for n in range(1, 6)] * 4))

    def test_combining_bins_does_not_change_the_sources_or_mix_old_trials(self):
        a, b = balanced_trial(), balanced_trial(2)
        a["daily"]["3"][0] = 1
        b["extra"]["4"][0] = 1
        b["partial"], b["unmatched"] = 7, 20
        result = combine_trials(a, old_trial(), None, b)
        self.assertTrue(valid_trial(result))
        self.assertEqual(overall(result), {s: [int(s in "34"), 12] for s in ARMS})
        self.assertEqual(result["partial"], 7)
        self.assertEqual(result["unmatched"], 20)
        self.assertEqual(a["daily"]["3"], [1, 1])
        self.assertEqual(leaders(overall(result)), ["3", "4"])
        self.assertEqual(leaders(overall(empty_trial())), [])
        self.assertIsNone(combine_trials(None, old_trial()))

    def test_legacy_progress_remains_readable_but_never_enters_five_star_comparison(self):
        p = Progress(None, 1, None)
        p.data["trial_archive"] = old_trial()
        p.weeks["9-4"] = {**stats(2, 1), "tracked": 2, "trial": old_trial(),
                          "groups": {"3": [1, 1], "4": [0, 1], "daily": [1, 2]}}
        del p.weeks["9-4"]["accurateRate"]
        p.days[today().isoformat()] = {
            "week": "10-1", "ratings": {p.ref({"id": 1}): [3, False, 4]},
            "task": p.ref({"id": 22}), "observed": [], "pending": [p.ref({"id": 2}), 4, False, 4],
            "expected": 0, "base_done": False, "extra": 0}
        restored = Progress(None, 1, load_state(json.dumps(p.data)))
        self.assertIsNone(restored.trial_totals())
        self.assertNotIn("trial", aggregate(restored.weeks))
        self.assertIsNone(weekly_summary(restored, "10-1", {
            "evaluation": stats(1, 0), "accurateWorks": []}).get("trial"))
        reader = Mock()
        old = restored.weeks["9-4"]["trial"]
        old["unmatched"], old["daily"]["4"] = 1, [0, 0]
        update_weekly(reader, restored, "10-1", Mock(), {}, None)
        reader.read.assert_not_called()

    def test_more_than_twelve_settlements_keep_totals_and_never_double_count(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"NCMP_STATE_DIR": tmp}, clear=True):
            with Progress.open(1) as journal:
                for index in range(20):
                    trial = balanced_trial()
                    trial["daily"]["1"][0] = int(index == 0)
                    trial["extra"]["5"][0] = int(index % 2 == 1)
                    week = f"{9 + index // 4}-{1 + index % 4}"
                    journal.remember_week(week, {
                        "tracked": 20, "evaluateCount": 20, "accurateCount": sum(
                            p[0] for p in overall(trial).values()),
                        "basicIntegral": 23, "accuracyIntegral": 0, "trial": trial})
                journal.save()
                self.assertEqual(len(journal.weeks), 12)
                self.assertNotIn("9-1", journal.weeks)
                self.assertIn("13-4", journal.weeks)
                self.assertEqual(overall(journal.data["five_star_archive"])["5"], [4, 32])
            with Progress.open(1) as journal:
                self.assertEqual(overall(journal.trial_totals())["1"], [1, 80])
                journal.remember_week(week, journal.weeks[week])
                journal.save()
                load_state(journal.path.read_bytes())
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(evaluate.main(["--json"]), 0)
            result = json.loads(out.getvalue())
            self.assertEqual(result["weeks"], 12)
            self.assertEqual(result["trial_days"], 20)
            self.assertEqual(result["trial_overall"]["5"], [10, 80])
            self.assertEqual(result["trial_rates"]["5"], 0.125)
            self.assertEqual(result["trial_leaders"], ["5"])
            self.assertTrue(result["trial_includes_archive"])
            self.assertIn("含早期汇总", format_results(result))


class TrialSettlementTests(unittest.TestCase):
    def setUp(self):
        self.progress = Progress(None, 1, None)
        self.progress.save = Mock()
        self.ratings = {self.progress.ref({"id": i}): [(i - 1) % 5 + 1, i > 5, TRIAL_TAG]
                        for i in range(1, 21)}
        self.progress.days["day"] = {"week": "10-1", "ratings": self.ratings}
        self.report = {"evaluation": stats(20, 3),
                       "accurateWorks": [work(1, 1, 1.2), work(6, 1, 1.4), work(20, 5, 4.8)]}

    def summary(self):
        return weekly_summary(self.progress, "10-1", self.report)

    def test_complete_days_only_excluding_partial_legacy_manual_and_unenrolled_scores(self):
        self.progress.days["other"] = {"week": "10-1", "ratings": {
            self.progress.ref({"id": 21}): [3, False],
            self.progress.ref({"id": 22}): [4, True, 4],
            self.progress.ref({"id": 23}): [2, True, TRIAL_TAG]}}
        self.report["evaluation"] = stats(24, 7)
        for n, s in ((21, 3), (22, 4), (23, 2), (24, 3)):
            self.report["accurateWorks"].append(work(n, s, s))
        summary = self.summary()
        self.assertTrue(valid_report(summary))
        self.assertNotIn("groups", summary)
        self.assertEqual(summary["trial"]["partial"], 1)
        self.assertEqual(summary["trial"]["daily"]["1"], [1, 1])
        self.assertEqual(summary["trial"]["extra"]["1"], [1, 3])
        result = aggregate({"10-1": summary})
        self.assertEqual(result["trial_leaders"], ["1"])
        self.assertEqual(result["trial_days"], 1)
        self.assertEqual(result["trial_overall"]["2"], [0, 4])
        self.assertEqual(result["trial_rates"]["1"], 0.5)
        total = combine_trials(summary["trial"], summary["trial"])
        rendered = format_week("10-1", summary, total)
        self.assertIn("五档对照累计", rendered)
        self.assertIn("1 星 4/8", rendered)
        self.assertNotIn("never-persist", rendered + json.dumps(summary))

    def test_partial_day_stays_unranked_and_never_pools_across_days(self):
        second = {k: self.ratings.pop(k) for k in list(self.ratings)[5:]}
        self.progress.days["other"] = {"week": "10-1", "ratings": second}
        summary = self.summary()
        self.assertEqual(summary["trial"]["partial"], 20)
        result = aggregate({"10-1": summary})
        self.assertEqual(result["trial_leaders"], [])
        self.assertEqual(result["trial_days"], 0)
        self.assertTrue(all(rate is None for rate in result["trial_rates"].values()))
        self.assertIn("不排名", format_results(result))

    def test_delayed_positive_list_replaces_unknown_once_without_repeating_mail(self):
        section = {"sectionPeriod": "MMD-1234567890123-10-1"}
        full = dict(self.report, period=10, week=1)
        pending = dict(full, accurateWorks=[])
        reader, mail, logger = Mock(), Mock(), Mock()
        reader.read.side_effect = [section, pending, section, pending, section, full]
        with patch.dict(os.environ, GITHUB_ACTIONS="true"):
            for unknown in (20, 20, 0, 0):
                update_weekly(reader, self.progress, "10-2", logger, {"weekly_report": True}, mail)
                self.assertEqual(self.progress.trial_totals()["unmatched"], unknown)
        self.assertEqual(reader.read.call_count, 6)
        mail.send_notification.assert_called_once()
        self.assertEqual(overall(self.progress.trial_totals())["1"], [2, 4])
        self.assertNotIn("命中率", str(logger.mock_calls))
        self.assertNotIn("never-persist", str(logger.mock_calls))

    def test_missing_conflicting_duplicate_or_excess_unknown_hits_do_not_count_as_misses(self):
        a, b, c = self.report["accurateWorks"]
        for hits in (None, [a, b], [a, b, b], [a, b, work(20, 4, 4.1)], [a, b, work(27, 3, 3)],
                     [a, b, None], [a, b, work(20, True, 3.1)]):
            with self.subTest(hits=hits):
                self.report["accurateWorks"] = hits
                result = self.summary()
                self.assertTrue(valid_report(result))
                self.assertEqual(result["trial"]["unmatched"], 20)
                self.assertEqual(overall(result["trial"]), {arm: [0, 0] for arm in ARMS})
                self.assertEqual(aggregate({"10-1": result})["trial_leaders"], [])
                self.assertIn("20 首无法核对", format_week("10-1", result))
        self.report["accurateWorks"] = [a, b, c]
        self.report["evaluation"] = stats(21, 3)
        self.progress.days["duplicate"] = {"week": "10-1", "ratings": {
            self.progress.ref({"id": 1}): [4, False]}}
        self.assertEqual(self.summary()["trial"]["unmatched"], 20)

    def test_invalid_or_impossible_trial_data_is_rejected(self):
        for pair in ([True, 1], [3, 2], [-1, 1], [0, 4], [0, 1], [1, 1, 3]):
            summary = self.summary()
            summary["trial"]["daily"]["1"] = pair
            with self.subTest(pair=pair):
                self.assertFalse(valid_report(summary))
        for key in ("partial", "unmatched"):
            summary = self.summary()
            summary["trial"][key] = 1
            self.assertFalse(valid_report(summary))

    def test_zero_real_hits_are_a_tie_and_points_cannot_change_rank(self):
        self.report["evaluation"] = dict(stats(20, 0), accuracyIntegral=20)
        self.report["accurateWorks"] = []
        self.report["top3"] = [work(1, 0, 5.0)]
        result = aggregate({"10-1": self.summary()})
        self.assertEqual(result["trial_leaders"], list(ARMS))
        self.assertEqual(result["trial_rates"], {s: 0.0 for s in ARMS})
        self.assertIn("并列最高", format_results(result))
        self.report["accurateWorks"] = [work(2, 2, 2.0), work(4, 4, 4.0)]
        self.report["evaluation"] = stats(20, 2)
        result = aggregate({"10-1": self.summary()})
        self.assertEqual(result["trial_leaders"], ["2", "4"])
        self.assertIn("2 星、4 星", format_results(result))
